"""Verify an existing retained-source write without loading ingestion clients."""
from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from uuid import UUID

from .operations import CompletionReceipt, Conflict, OperationState, _receipt, _transaction
from .provider_errors import ReconciliationRequired


# A second row is already ambiguous. Never pick the first of several matches.
COMPLETION_QUERY = (
    "MATCH (e:Episodic {uuid: $uuid}), (o:MiroFishIngest {uuid: $uuid}) "
    "RETURN e.group_id AS episode_group, e.content AS content, "
    "e.source_description AS episode_sha256, o.group_id AS marker_group, "
    "o.sha256 AS marker_sha256, o.fingerprint AS fingerprint, "
    "o.status AS status, o.evidence_ids AS evidence_ids LIMIT 2"
)


def verified_completion(rows, expected: CompletionReceipt, content: str, digest: str):
    """Identical completion criteria for the original writer and cold reader."""
    if len(rows) != 1:
        raise ReconciliationRequired("knowledge completion proof missing or ambiguous")
    row = rows[0]
    if (row["episode_group"] != expected.group_id or row["marker_group"] != expected.group_id
            or not isinstance(row["content"], str) or row["content"] != content
            or hashlib.sha256(row["content"].encode("utf-8")).hexdigest() != digest
            or row["episode_sha256"] != digest or row["marker_sha256"] != digest
            or row["fingerprint"] != expected.fingerprint or row["status"] != "complete"
            or not isinstance(row["evidence_ids"], list)
            or row["evidence_ids"] != [str(item) for item in expected.evidence_ids]):
        raise ReconciliationRequired("knowledge completion proof does not match request")
    return expected


@dataclass(frozen=True, repr=False)
class _Candidate:
    attempt: UUID
    budget_attempt: UUID
    ceiling: int
    receipt: CompletionReceipt
    revision: UUID
    retained_sha256: str
    content: str
    digest: str
    window: object


def _retained(conn, principal, scope, evidence):
    from nexaweave_storage import SourceStore
    from .source_bridge import _retained_window
    from .source_library import SourceError

    # The reservation contains ordered immutable evidence, never browser offsets
    # or a reference to whichever source or project revision is current today.
    rows = conn.execute(
        "SELECT e.source_revision FROM mf_app.passage_evidence e "
        "JOIN mf_app.source_revisions s USING (project_id,source_revision) "
        "JOIN mf_app.projects p ON p.project_id=e.project_id "
        "WHERE p.principal=%s AND p.workspace_id=%s AND p.project_id=%s AND e.evidence_id=%s "
        "LIMIT 2 FOR SHARE OF p,s,e",
        (principal, scope.workspace_id, scope.project_id, evidence[0])).fetchall()
    if len(rows) != 1:
        raise SourceError("uncertain")
    source = SourceStore._read_source(conn, principal, scope.project_id, rows[0][0])
    if source.codepoint_length > 32768 or (len(evidence) == 1 and len(source.passages) > 1):
        if len(evidence) != 1:
            raise SourceError("uncertain")
        window, content = _retained_window(source, evidence[0])
        digest = window.sha256
    else:
        if tuple(item.evidence_id for item in source.passages) != evidence:
            raise SourceError("uncertain")
        window, content, digest = None, source.text, source.text_sha256
    return source.source_revision, source.text_sha256, content, digest, window


def _locked(host, scope, operation_id, fingerprint, *, verified=None):
    """Snapshot, or compare and repair. Never hold a PG lock during Neo4j I/O."""
    from nexaweave_execution.budget import ReservationState
    from .source_library import SourceError

    settings = host.settings
    principal, account_id = settings.source.principal, settings.account_id
    if (scope.layer.value != "source" or scope.run_id is not None or scope.branch_id is not None
            or scope != settings.source.scope or settings.enabled is not True):
        raise SourceError("source_denied")
    if account_id is None:
        raise SourceError("budget_denied")
    ledger, budget = host.ledger, host.budget
    with _transaction(host.connect) as conn:
        ledger._scope(conn, scope)
        host.bridge._bindings.resolve_for_write(conn, principal, settings.source.display_graph_id, scope)
        if budget._account(conn, principal, account_id, lock=True)[2] != scope.project_id:
            raise SourceError("budget_denied")
        reservation = budget._row(conn, account_id, operation_id)
        record = ledger._operation(conn, scope, operation_id)
        # The stored execution fingerprint already commits to the complete
        # ontology (including saved project revision) and source envelope.
        # Do not reconstruct a newer plan or accept replacement input here.
        if record.fingerprint != fingerprint:
            raise Conflict("knowledge operation fingerprint conflict")
        if (reservation is None or not reservation.evidence_ids or reservation.fingerprint != fingerprint
                or reservation.scope_group_id != scope.group_id
                or reservation.episode_id != scope.episode_uuid(operation_id)
                or reservation.state not in (ReservationState.started, ReservationState.uncertain,
                                              ReservationState.settled)):
            raise SourceError("uncertain")
        expected = _receipt(CompletionReceipt(scope.group_id, reservation.episode_id, fingerprint,
                                              reservation.evidence_ids), scope, operation_id, fingerprint)
        if ((reservation.state == ReservationState.uncertain
                and reservation.error_code not in {"dispatch_cancelled", "dispatch_uncertain"})
                or (reservation.state != ReservationState.uncertain and reservation.error_code is not None)
                or (reservation.state == ReservationState.settled and reservation.receipt != expected)
                or (reservation.state != ReservationState.settled and reservation.receipt is not None)):
            raise SourceError("uncertain")
        attempt = record.current_attempt
        if attempt is None:
            raise SourceError("uncertain")
        outcome = conn.execute(
            "SELECT outcome,error_code FROM mf_knowledge.attempts "
            "WHERE group_id=%s AND operation_id=%s AND attempt_id=%s FOR UPDATE",
            (scope.group_id, operation_id, attempt)).fetchone()
        candidate = _Candidate(attempt, reservation.attempt_id, reservation.ceiling_microusd, expected,
                               *_retained(conn, principal, scope, reservation.evidence_ids))
        if verified is not None and candidate != verified:
            raise SourceError("uncertain")
        if record.state == OperationState.completed:
            if (record.receipt != expected or record.error_code is not None or outcome != ("completed", None)
                    or ledger._admission(conn, scope) == (operation_id, attempt)):
                raise SourceError("uncertain")
            return None  # Original writer or a concurrent verifier already acknowledged it.
        if (reservation.state == ReservationState.settled or record.receipt is not None
                or ledger._admission(conn, scope) != (operation_id, attempt)):
            raise SourceError("uncertain")
        # The source marker binds the operation, not an attempt UUID. It cannot
        # distinguish two attempts for that operation after a replacement.
        if conn.execute(
                "SELECT 1 FROM mf_knowledge.attempts WHERE group_id=%s AND operation_id=%s "
                "AND attempt_id<>%s LIMIT 1", (scope.group_id, operation_id, attempt)).fetchone():
            raise SourceError("uncertain")
        if record.state == OperationState.running:
            if record.error_code is not None or outcome != (None, None):
                raise SourceError("uncertain")
        elif record.state == OperationState.uncertain:
            if (record.error_code not in {"dispatch_uncertain", "provider_timeout", "provider_cancelled"}
                    or outcome != ("uncertain", record.error_code)):
                raise SourceError("uncertain")
        else:
            raise SourceError("uncertain")
        if verified is None:
            return candidate
        # This is the original fenced attempt. Never claim, reserve, settle,
        # release or classify an absent proof as a failed/no-effect write.
        completed = ledger._finish_completion(conn, scope, operation_id, attempt, expected)
        if completed.state != OperationState.completed or completed.receipt != expected:
            raise SourceError("uncertain")
        return None


async def _read_rows(settings, episode_id):
    from .read_runtime import ReadSettings

    values = settings.provider_environment or {}
    reader = ReadSettings.from_mapping(values)
    if (reader.scope != settings.source.scope or reader.principal != settings.source.principal
            or reader.display_graph_id != settings.source.display_graph_id):
        raise ValueError
    profile = values.get("KNOWLEDGE_OPERATING_PROFILE", "hybrid")
    if profile == "local_only":
        from .local_transport import local_endpoint
        local_endpoint(reader.neo4j_uri, bolt=True)
    elif profile != "hybrid":
        raise ValueError
    driver = reader.driver()
    try:
        rows, _, _ = await driver.execute_query(
            COMPLETION_QUERY, parameters_={"uuid": str(episode_id)}, routing_="r")
        return rows
    finally:
        await driver.close()


def verify_graph(host, scope, operation_id, fingerprint):
    from .source_library import SourceError

    candidate = _locked(host, scope, operation_id, fingerprint)
    if candidate is not None:
        try:
            rows = asyncio.run(asyncio.wait_for(
                _read_rows(host.settings, candidate.receipt.episode_id), timeout=20))
            verified_completion(rows, candidate.receipt, candidate.content, candidate.digest)
        except Exception:
            raise SourceError("uncertain") from None
        _locked(host, scope, operation_id, fingerprint, verified=candidate)
    result = host.status(operation_id)
    if (result["state"] != "completed" or result["fingerprint"] != fingerprint
            or result["budget_state"] not in {"started", "uncertain", "settled"}):
        raise SourceError("uncertain")
    return result
