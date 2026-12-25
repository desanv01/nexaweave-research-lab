"""Trusted host adapter between retained source ingestion and budget admission."""
from __future__ import annotations

import asyncio
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from nexaweave_knowledge.contracts import OntologySpec
from nexaweave_knowledge.ingestion import KnowledgeIngestionCoordinator
from nexaweave_knowledge.operations import CompletionReceipt, OperationState, Conflict, InvalidTransition, _receipt
from nexaweave_knowledge.source_bridge import IngestionPlan, SourceIngestionBridge

from .budget import covers, same_ingestion_window
from .budget import (BudgetBusy, BudgetConflict, BudgetDenied, BudgetLedger,
                     BudgetUncertain, ReservationState, _money, _transaction)


class BudgetedIngestion:
    def __init__(self, bridge: SourceIngestionBridge, ledger: BudgetLedger,
                 coordinator: KnowledgeIngestionCoordinator):
        if (not isinstance(bridge, SourceIngestionBridge) or not isinstance(ledger, BudgetLedger)
                or not isinstance(coordinator, KnowledgeIngestionCoordinator)):
            raise TypeError("trusted ingestion components required")
        self._bridge = bridge
        self._ledger = ledger
        self._coordinator = coordinator
        self._cleanup_tasks: set[asyncio.Task] = set()

    def _quarantine(self, principal: str, account_id: UUID, operation_id: UUID,
                    attempt_id: UUID, code: str) -> asyncio.Task:
        """Keep cancellation cleanup alive; started money stays held if DB fails."""
        task = asyncio.create_task(asyncio.to_thread(self._ledger.mark_uncertain,
                                  principal, account_id, operation_id, attempt_id, code))
        self._cleanup_tasks.add(task)
        def finished(done: asyncio.Task) -> None:
            self._cleanup_tasks.discard(done)
            if not done.cancelled():
                done.exception()
        task.add_done_callback(finished)
        return task

    async def _mark_uncertain(self, principal: str, account_id: UUID,
                              operation_id: UUID, attempt_id: UUID, code: str) -> None:
        task = self._quarantine(principal, account_id, operation_id, attempt_id, code)
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=15)
        except Exception:
            # The started row remains unavailable even without an uncertainty
            # acknowledgment. Never release it or permit a retry.
            pass

    @staticmethod
    def _same_plan(first: IngestionPlan, second: IngestionPlan) -> bool:
        return (isinstance(second, IngestionPlan) and first.principal == second.principal
                and first.display_graph_id == second.display_graph_id
                and first.scope == second.scope and first.source == second.source
                and first.ontology == second.ontology
                and first.request_fingerprint == second.request_fingerprint
                and first.source_byte_length == second.source_byte_length
                and first.source_codepoint_length == second.source_codepoint_length
                and first.source_provenance == second.source_provenance
                and first.window == second.window)

    async def ingest(self, principal: str, display_graph_id: str, source_revision: UUID,
                     operation_id: UUID, ontology: OntologySpec, *, account_id: UUID,
                     ceiling_microusd: int, evidence_id: UUID | None = None) -> CompletionReceipt:
        """The host supplies a defensible maximum; no default authorizes spending."""
        ceiling = _money(ceiling_microusd)
        selector = {} if evidence_id is None else {"evidence_id": evidence_id}
        plan = await asyncio.to_thread(self._bridge.plan, principal, display_graph_id,
                                       source_revision, operation_id, ontology, **selector)
        reservation = await asyncio.to_thread(self._ledger.reserve, principal, account_id,
                                              plan.scope, plan.source.operation_id,
                                              plan.request_fingerprint, ceiling,
                                              plan.source.evidence_ids)
        if reservation.state == ReservationState.settled:
            if reservation.receipt is None:
                raise BudgetUncertain()
            try:
                saved = _receipt(reservation.receipt, plan.scope, plan.source.operation_id,
                                 plan.request_fingerprint)
            except (AttributeError, TypeError, ValueError):
                raise BudgetUncertain() from None
            if saved.evidence_ids != plan.source.evidence_ids:
                raise BudgetUncertain()
            return saved
        if reservation.state != ReservationState.reserved:
            raise BudgetBusy()
        # This transaction ends before any bridge/coordinator/provider work. Only
        # the winner receives a callback bound to the exact freshly owned plan.
        start_task = asyncio.create_task(asyncio.to_thread(self._ledger.start, principal, account_id,
                                         plan.source.operation_id, reservation.attempt_id))
        try:
            await asyncio.shield(start_task)
        except asyncio.CancelledError:
            async def after_start() -> None:
                try:
                    await start_task
                except Exception:
                    return  # Reserved, never dispatched; still unavailable.
                self._quarantine(principal, account_id, plan.source.operation_id,
                                 reservation.attempt_id, "dispatch_cancelled")
            cleanup = asyncio.create_task(after_start())
            self._cleanup_tasks.add(cleanup)
            def cleanup_finished(done: asyncio.Task) -> None:
                self._cleanup_tasks.discard(done)
                if not done.cancelled():
                    done.exception()
            cleanup.add_done_callback(cleanup_finished)
            raise
        return await self._finish(principal, account_id, plan, reservation, source_revision, operation_id, ontology, selector)

    def _admit_saved(self, principal, account_id, ceiling, plan, authorize_admission):
        scope, operation = plan.scope, plan.source.operation_id
        fingerprint, evidence = plan.request_fingerprint, plan.source.evidence_ids
        with _transaction(self._ledger._connect) as conn:
            self._coordinator._ledger._scope(conn, scope)
            authorize_admission(conn)
            account = self._ledger._account(conn, principal, account_id, lock=True)
            if account[2] != scope.project_id:
                raise BudgetDenied()
            prior = self._ledger._row(conn, account_id, operation)
            if prior is not None:
                if (prior.fingerprint != fingerprint or not same_ingestion_window(account_id, prior.ceiling_microusd, ceiling)
                        or prior.scope_group_id != scope.group_id or prior.episode_id != scope.episode_uuid(operation)
                        or prior.evidence_ids != evidence):
                    raise BudgetConflict()
                if prior.state == ReservationState.settled:
                    record = self._coordinator._ledger._operation(conn, scope, operation)
                    if (record.state != OperationState.completed or prior.receipt is None
                            or record.fingerprint != fingerprint or record.receipt != prior.receipt):
                        raise BudgetUncertain()
                    return prior
                if prior.state == ReservationState.uncertain:
                    raise BudgetUncertain()
                if prior.state == ReservationState.released:
                    raise InvalidTransition("reservation released")
                if prior.state != ReservationState.reserved:
                    raise BudgetBusy()
            else:
                accounted, reserved, _ = self._ledger._totals(conn, account_id)
                if not covers(account, accounted, reserved, ceiling):
                    raise BudgetDenied()
            conn.execute(
                "INSERT INTO mf_knowledge.operations(group_id,operation_id,fingerprint,state) "
                "VALUES (%s,%s,%s,'pending') ON CONFLICT (group_id,operation_id) DO NOTHING",
                (scope.group_id, operation, fingerprint))
            record = self._coordinator._ledger._operation(conn, scope, operation)
            if record.fingerprint != fingerprint:
                raise Conflict("knowledge operation fingerprint conflict")
            if record.state == OperationState.uncertain:
                raise BudgetUncertain()
            if record.state == OperationState.cancelled:
                raise InvalidTransition("operation cancelled")
            if record.state not in (OperationState.pending, OperationState.failed_no_effect):
                raise BudgetBusy()
            if prior is None:
                conn.execute(
                    "INSERT INTO mf_execution.reservations(account_id,operation_id,fingerprint,ceiling_microusd,"
                    "state,attempt_id,scope_group_id,episode_id,evidence_ids) VALUES (%s,%s,%s,%s,'started',%s,%s,%s,%s)",
                    (account_id, operation, fingerprint, ceiling, uuid4(), scope.group_id,
                     scope.episode_uuid(operation), Jsonb([str(value) for value in evidence])))
            else:
                conn.execute(
                    "UPDATE mf_execution.reservations SET state='started',updated_at=now() "
                    "WHERE account_id=%s AND operation_id=%s", (account_id, operation))
            return self._ledger._row(conn, account_id, operation)

    async def ingest_saved(self, plan, *, account_id, ceiling_microusd, authorize_admission):
        principal, operation = plan.principal, plan.source.operation_id
        admission = asyncio.create_task(asyncio.to_thread(
            self._admit_saved, principal, account_id, _money(ceiling_microusd), plan, authorize_admission))
        try:
            reservation = await asyncio.shield(admission)
        except asyncio.CancelledError:
            async def after_admission():
                try:
                    started = await admission
                except Exception:
                    return
                if started.state == ReservationState.started:
                    await self._mark_uncertain(principal, account_id, operation, started.attempt_id, "dispatch_cancelled")
            task = asyncio.create_task(after_admission())
            self._cleanup_tasks.add(task)
            task.add_done_callback(self._cleanup_tasks.discard)
            raise
        if reservation.state == ReservationState.settled:
            return _receipt(reservation.receipt, plan.scope, operation, plan.request_fingerprint)
        return await self._finish(principal, account_id, plan, reservation, plan.source.source_revision,
                                  operation, plan.ontology, {}, authorize_admission=authorize_admission)

    def _request_meter(self, principal, account_id, plan, reservation, selector, authorize_admission):
        from .metering import RequestMeter

        operation = plan.source.operation_id
        knowledge = self._coordinator._ledger
        knowledge_attempt = None

        def allowed():
            # RequestMeter invokes this outside its spending transactions. A
            # changed binding, source, reviewed ontology or write claim fences
            # later hidden calls, even when the parent reservation still exists.
            nonlocal knowledge_attempt
            fresh = self._bridge.plan(principal, plan.display_graph_id, plan.source.source_revision,
                                      operation, plan.ontology, **selector)
            if not self._same_plan(plan, fresh):
                return False
            with _transaction(self._ledger._connect) as conn:
                knowledge._scope(conn, plan.scope)
                if authorize_admission is not None:
                    authorize_admission(conn)
                record = knowledge._operation(conn, plan.scope, operation)
                if (record.state != OperationState.running or record.current_attempt is None
                        or record.fingerprint != plan.request_fingerprint):
                    return False
                if knowledge_attempt is None:
                    knowledge_attempt = record.current_attempt
                knowledge._matching_attempt(conn, plan.scope, record, knowledge_attempt)
                account = self._ledger._account(conn, principal, account_id)
                parent = self._ledger._row(conn, account_id, operation)
                return (account[2] == plan.scope.project_id and parent is not None
                        and parent.state == ReservationState.started
                        and parent.attempt_id == reservation.attempt_id
                        and same_ingestion_window(account_id, parent.ceiling_microusd, reservation.ceiling_microusd)
                        and parent.scope_group_id == plan.scope.group_id
                        and parent.episode_id == plan.scope.episode_uuid(operation)
                        and parent.fingerprint == plan.request_fingerprint
                        and parent.evidence_ids == plan.source.evidence_ids)

        # The knowledge write claim and the financial attempt are distinct.
        return RequestMeter(self._ledger._connect, principal, account_id, operation,
                            reservation.attempt_id, domain="ingestion", allowed=allowed)

    async def _finish(self, principal, account_id, plan, reservation, source_revision,
                      operation_id, ontology, selector, *, authorize_admission=None):
        try:
            from nexaweave_knowledge.provider_metering import metered_requests
            meter = self._request_meter(principal, account_id, plan, reservation,
                                        selector, authorize_admission)
            with metered_requests(meter, plan.scope, fingerprint=plan.request_fingerprint):
                receipt = await self._bridge.dispatch(
                    principal, plan.display_graph_id, source_revision, operation_id, ontology,
                    self._coordinator, authorize_model_call=lambda fresh: self._same_plan(plan, fresh),
                    **selector,
                )
            await asyncio.to_thread(self._ledger.settle, principal, account_id, plan.scope,
                                    plan.source.operation_id, reservation.attempt_id,
                                    plan.request_fingerprint, plan.source.evidence_ids, receipt)
            # All child requests are fenced by the closed window. A pending
            # sent request still retains its own maximum until reconciled.
            await asyncio.to_thread(meter.finish_paid, plan.request_fingerprint)
            return receipt
        except asyncio.CancelledError:
            self._quarantine(principal, account_id, plan.source.operation_id,
                             reservation.attempt_id, "dispatch_cancelled")
            raise
        except Exception:
            await self._mark_uncertain(principal, account_id, plan.source.operation_id,
                                       reservation.attempt_id, "dispatch_uncertain")
            raise BudgetUncertain() from None
