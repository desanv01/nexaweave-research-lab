"""Trusted completed native receipt → frozen narrative → immutable artifacts."""
import base64
import hashlib
import json
from functools import partial
from pathlib import Path
import pickle
import time
from uuid import UUID
from .connected_report_client import (ReportError, DEFAULT_LIMITS, IDENTITY, encoded, digest,
    validate_limits, validate_payload, validate_result, validate_read, validate_download, artifact_name, text, strict_json)
from .connected_report_context import freeze_context, native_evidence, validate_context, validate_references
from .report_models import BoundedReportModelFactory


class DurableReportHost:
    def __init__(self, settings, connection_factory, read_facade, native_launch_host, artifact_root,
                 account_id=None, ceiling_microusd=None, authorize=None, model_factory=None,
                 model_label=None, limits=None, scheduler=None, *, event_runtime=None):
        from nexaweave_execution.report_store import ReportStore
        from .native_observations_host import NativeObservationsHost
        if not callable(connection_factory) or not Path(artifact_root).is_absolute():
            raise ReportError('report_unavailable')
        self.settings, self.principal, self.display_graph_id = settings, settings.principal, settings.display_graph_id
        self.scope_dto = json.loads(encoded(settings.scope))
        self.observations = NativeObservationsHost(launch_host=native_launch_host)
        if (self.observations.principal != self.principal or self.observations.display_graph_id != self.display_graph_id
                or self.observations.scope_dto != self.scope_dto or read_facade._settings.principal != self.principal
                or read_facade._settings.scope != self.scope_dto or read_facade._settings.display_graph_id != self.display_graph_id):
            raise ReportError('unauthorized')
        self.reader, self.root, self.store = read_facade, Path(artifact_root), ReportStore(connection_factory)
        self.account_id, self.ceiling, self.authorize, self.scheduler = account_id, ceiling_microusd, authorize, scheduler
        self.limits = dict(validate_limits(limits if limits is not None else DEFAULT_LIMITS))
        self.model_label = text(model_label if model_label is not None else 'unconfigured', 200)
        if model_factory is not None and type(model_factory) is not BoundedReportModelFactory:
            raise ReportError('report_unavailable')
        self.model_factory = model_factory
        self.event_runtime = event_runtime

    def bind_event_runtime(self, event_runtime):
        """Supply the configured reader before protected report requests arrive."""
        if self.event_runtime is None:
            self.event_runtime = event_runtime

    def _freeze(self, payload, **kwargs):
        if 'native_event' in payload:
            from .native_observations_event_runtime import EventRuntime

            if type(self.event_runtime) is not EventRuntime:
                raise ReportError('report_unavailable')
            kwargs['completed_event'] = partial(
                self.event_runtime.completed_report_event, self.settings, self.observations.launch)
        return freeze_context(self.observations, self.reader, payload, **kwargs)

    def _configuration(self):
        raw = pickle.dumps(self.model_factory)
        if len(raw) > 65536:
            raise ReportError('report_unavailable')
        return dict(account_id=str(self.account_id) if self.account_id is not None else None,
                    factory_sha256=hashlib.sha256(raw).hexdigest())

    def authorization(self, row=None):
        try:
            budget = (type(self.account_id) is UUID and self.account_id == self.observations.launch.preparation.account_id
                      and type(self.ceiling) is int and 1 <= self.ceiling <= 2**63 - 1)
            enabled = (budget and callable(self.authorize) and self.authorize() is True
                and self.model_factory is not None and self.model_factory.configured()
                and self.model_factory.limits == self.limits and callable(self.scheduler))
            if row is not None:
                identity = row.frozen['identity']
                enabled = enabled and (identity['limits'] == self.limits and identity['model_label'] == self.model_label
                    and identity['ceiling_microusd'] == self.ceiling and row.frozen['configuration'] == self._configuration())
                budget = budget and identity['ceiling_microusd'] == self.ceiling and row.frozen['configuration']['account_id'] == str(self.account_id)
            return dict(model_calls_enabled=bool(enabled), budget_configured=bool(budget))
        except Exception:
            return dict(model_calls_enabled=False, budget_configured=False)

    def _dto(self, row, payload, method):
        return validate_result(row.public(self.authorization(row)), self.display_graph_id, self.scope_dto, payload, method, self.principal)

    def _row(self, payload):
        row = self.store.get(self.principal, payload['report_id'], payload.get('plan_sha256'))
        binding = row.frozen['identity']['binding']
        if binding['display_graph_id'] != self.display_graph_id or binding['scope'] != self.scope_dto or binding['principal'] != self.principal:
            raise ReportError('not_found')
        return row

    def _reauthorize(self, row, *, deadline=None, tick=None):
        if tick is not None:
            tick()
        validate_context(row.frozen['context'], row.frozen['identity']['binding'])
        with self._freeze(row.frozen['declaration'], deadline=deadline, tick=tick) as current:
            if current != row.frozen['context'] or digest(current) != row.frozen['identity']['context_sha256']:
                raise ReportError('conflict')
        if tick is not None:
            tick()
        return row

    def plan(self, payload):
        payload = validate_payload('plan', payload)
        try:
            prior = self.store.get(self.principal, payload['report_id'])
        except ReportError as error:
            if error.code != 'not_found':
                raise
        else:
            if prior.declaration_sha256 != digest(payload):
                raise ReportError('conflict')
            self._reauthorize(prior)
            return self._dto(prior, payload, 'plan')
        with self._freeze(payload) as context:
            identity = dict(schema_version=1, report_id=payload['report_id'], binding=context['binding'],
                options={k: payload[k] for k in ('requirement', 'output_language', 'native_windows')},
                context_sha256=digest(context), source_projection_sha256=digest(context['graph']),
                model_label=self.model_label, limits=dict(self.limits),
                ceiling_microusd=self.ceiling if type(self.ceiling) is int and 1 <= self.ceiling <= 2**63 - 1 else None)
            row = self.store.put(self.principal, payload, identity, context, self._configuration())
        return self._dto(row, payload, 'plan')

    def start(self, payload):
        payload = validate_payload('start', payload)
        row = self._reauthorize(self._row(payload))
        if row.state != 'planned':
            return self._dto(self._recover_workflow(row), payload, 'start')
        if not self.authorization(row)['model_calls_enabled']:
            raise ReportError('model_calls_disabled')
        from nexaweave_knowledge.contracts import KnowledgeScope
        row, claimed = self.store.queue(self.principal, row.report_id, row.plan_sha256,
            KnowledgeScope.model_validate_json(json.dumps(self.scope_dto)), self.account_id)
        if claimed:
            wire = self._dispatch(row)
            try:
                workflow = self.scheduler(dict(wire))
                row = self.store.workflow(self.principal, row.report_id, workflow, wire=wire)
            except Exception:
                # The original activity may already have claimed or completed.
                # Keep its queue open for a delayed first claim, never a retry.
                if callable(getattr(self.scheduler, 'recover', None)):
                    row = self._recover_workflow(self._row(wire))
                    if row.workflow is None and row.state == 'queued':
                        raise ReportError('report_uncertain') from None
                else:
                    try:
                        self.store.finish(self.principal, wire, state='uncertain', dispatch_lost=True,
                            error_code='report_uncertain', cleanup=dict(known=False, pending=None, owner_thread_alive=None))
                    except Exception:
                        pass
                    raise ReportError('report_uncertain') from None
        return self._dto(row, payload, 'start')

    @staticmethod
    def _dispatch(row):
        return dict(schema_version=1, report_id=str(row.report_id), plan_sha256=row.plan_sha256,
                    attempt_id=str(row.attempt_id))

    def _recover_workflow(self, row):
        recover = getattr(self.scheduler, 'recover', None)
        if not callable(recover) or row.attempt_id is None or row.workflow is not None:
            return row
        wire = self._dispatch(row)
        try:
            ref = recover(dict(wire))
        except Exception:
            # A missing history or a successor proves nothing about the owner.
            return self._row(wire)
        return self.store.workflow(self.principal, row.report_id, ref, wire=wire)

    def status(self, payload):
        payload = validate_payload('status', payload)
        row = self._recover_workflow(self._reauthorize(self._row(payload)))
        row = self.store.recover_expired(self.principal, row.report_id, row.plan_sha256)
        if row.state == 'uncertain' and row.manifest is not None and not row.cancel_requested:
            row = self._recover_publication(row)
        return self._dto(row, payload, 'status')

    def _recover_publication(self, row):
        """Only a closed owner's pinned manifest can be rechecked without generation."""
        from .report_process import ProcessOutcome
        wire = self._dispatch(row)
        deadline = time.monotonic() + min(20, row.frozen['identity']['limits']['max_run_seconds'])

        def tick():
            if time.monotonic() >= deadline:
                raise ReportError('timeout')

        outcome = ProcessOutcome('completed', row.cleanup, None, row.manifest)
        try:
            return self._publish(row, wire, outcome, deadline, tick, tick)
        except Exception:
            # Preserve a competing completion, or keep the original held proof.
            return self._reauthorize(self._row(wire))

    def cancel(self, payload):
        payload = validate_payload('cancel', payload)
        self._reauthorize(self._row(payload))
        row = self.store.cancel(self.principal, payload['report_id'], payload['plan_sha256'])
        return self._dto(row, payload, 'cancel')

    def _output_root(self, row):
        return self.root / row.report_id.hex / 'output' / str(row.report_id)

    def generate(self, wire, *, heartbeat=None, cancelled=None):
        """Trusted Temporal activity: claim once, never resume a partial child."""
        from nexaweave_execution.report_contracts import dispatch
        from .report_process import ReportProcess
        from ..utils.safe_paths import ensure_directory
        dispatch(wire)
        try:
            row = self.store.claim(self.principal, wire)
        except ReportError as error:
            if error.code != 'conflict':
                raise
            row = self._row(wire)
            if (str(row.attempt_id) != wire['attempt_id'] or row.state not in ('completed', 'cancelled', 'failed')
                    or row.cleanup != dict(known=True, pending=False, owner_thread_alive=False)):
                raise
            # A delayed activity gets the winning terminal receipt, never another owner.
            return self._reauthorize(row).public(self.authorization(row))
        deadline = time.monotonic() + row.frozen['identity']['limits']['max_run_seconds']
        try:
            def checkpoint():
                if time.monotonic() >= deadline:
                    raise ReportError('timeout')
                current = self._row(wire)
                if current.cancel_requested or callable(cancelled) and cancelled():
                    raise ReportError('report_cancelled')
                if not self.authorization(current)['model_calls_enabled']:
                    raise ReportError('model_calls_disabled')
                if (current.state != 'generating' or str(current.attempt_id) != wire['attempt_id']
                        or not current.owner_claimed):
                    raise ReportError('report_uncertain')
                if time.monotonic() >= deadline:
                    raise ReportError('timeout')
            def tick():
                if time.monotonic() >= deadline:
                    raise ReportError('timeout')
                if heartbeat is not None:
                    try:
                        heartbeat()
                    except (KeyboardInterrupt, SystemExit):
                        raise
                    except BaseException:
                        raise ReportError('report_uncertain') from None
                checkpoint()
            checkpoint()
            self._reauthorize(row, deadline=deadline, tick=tick)
            operation = Path(ensure_directory(str(self.root), row.report_id.hex))
            from .report_gateway import managed_calls
            def reauthorize():
                self._reauthorize(self._row(wire), deadline=deadline, tick=tick)
            with managed_calls(self, row, checkpoint, reauthorize) as (factory, frozen):
                outcome = ReportProcess(frozen=frozen, model_factory=factory, operation_root=operation).run(
                    checkpoint=checkpoint, first_call=lambda: self.store.first_request(self.principal, wire),
                    progress=lambda value: self.store.progress(self.principal, wire, value),
                    cancelled=lambda: self._row(wire).cancel_requested or bool(callable(cancelled) and cancelled()),
                    heartbeat=heartbeat, reauthorize=reauthorize, deadline=deadline)
            if outcome.state != 'completed':
                if frozen.get('_price_refused') is True and outcome.cleanup == dict(
                        known=True, pending=False, owner_thread_alive=False):
                    return self.store.finish(self.principal, wire, state='failed',
                        cleanup=outcome.cleanup, error_code='budget_denied',
                        price_refused=True).public(self.authorization(row))
                code = outcome.error_code
                if outcome.state == 'failed' and code in ('report_failed', 'report_provider_response', 'report_provider_transport',
                        'report_tool_execution', 'report_outline_validation'):
                    code = frozen.get('_provider_failure', code)
                return self.store.finish(self.principal, wire, state=outcome.state, cleanup=outcome.cleanup,
                    error_code=code).public(self.authorization(row))
            self.store.stage_publication(self.principal, wire, outcome.manifest, outcome.cleanup)
            completed = self._publish(row, wire, outcome, deadline, checkpoint, tick)
            from .report_gateway import settle_drained
            settle_drained(frozen, completed)
            return completed.public(self.authorization(completed))
        except Exception as error:
            code = getattr(error, 'code', 'report_uncertain')
            state = 'cancelled' if code == 'report_cancelled' else 'uncertain'
            # Before any ReportProcess exists, no child/request can exist. Once
            # it has returned, its durable local outcome supplies cleanup proof.
            known = 'outcome' in locals()
            no_process = 'operation' not in locals()
            cleanup = outcome.cleanup if known else (dict(known=True, pending=False, owner_thread_alive=False) if no_process else dict(known=False, pending=None, owner_thread_alive=None))
            if (cleanup['known'] and not cleanup['pending'] and code not in ('report_uncertain', 'timeout')
                    and not (known and outcome.state == 'completed')):
                state = 'cancelled' if code == 'report_cancelled' else 'failed'
            final = self.store.finish(self.principal, wire, state=state, cleanup=cleanup,
                error_code=code if code in ('report_cancelled', 'conflict', 'model_calls_disabled', 'unauthorized', 'result_too_large', 'timeout') else 'report_uncertain')
            return final.public(self.authorization(final))

    @staticmethod
    def _verify_selected_archive(row, content):
        context = row.frozen['context']
        if 'source_context' not in context:
            return
        frozen_digest = row.frozen['identity']['context_sha256']
        if digest(context) != frozen_digest:
            raise ReportError('conflict')
        expected = native_evidence(context, frozen_digest)
        try:
            actual = strict_json(content['native_evidence.json'])
        except (KeyError, ValueError, TypeError, RecursionError):
            raise ReportError('conflict') from None
        if digest(actual) != digest(expected):
            raise ReportError('conflict')
        from .connected_report_context import validate_full_report
        validate_full_report(content['full_report.md'].decode('utf-8'), context)

    def _publish(self, row, wire, outcome, deadline, checkpoint, tick):
        from .report_process import report_files
        checkpoint()
        self._reauthorize(self._row(wire), deadline=deadline, tick=tick)
        with report_files(self._output_root(row), outcome.manifest) as content:
            self._verify_selected_archive(row, content)
            validate_references(content['full_report.md'].decode('utf-8'), row.frozen['context'])
            for name in content:
                if name.startswith('section_'):
                    validate_references(content[name].decode('utf-8'), row.frozen['context'], require_native=False)
            checkpoint()
            receipt = dict(schema_version=1, report_id=str(row.report_id), plan_sha256=row.plan_sha256,
                context_sha256=row.frozen['identity']['context_sha256'], manifest_sha256=digest(outcome.manifest),
                output_language=row.frozen['identity']['options']['output_language'],
                reference_integrity='validated', semantic_support_status='not_reviewed')
        # The lease's final descriptor/path checks must succeed before a
        # completed journal transition can commit. A changed output cannot
        # raise after completion has already been persisted.
        checkpoint()
        self._reauthorize(self._row(wire), deadline=deadline, tick=tick)
        def verify_output():
            if time.monotonic() >= deadline:
                raise ReportError('timeout')
            with report_files(self._output_root(row), outcome.manifest) as final_content:
                self._verify_selected_archive(row, final_content)
                validate_references(final_content['full_report.md'].decode('utf-8'), row.frozen['context'])
                for name in final_content:
                    if name.startswith('section_'):
                        validate_references(final_content[name].decode('utf-8'), row.frozen['context'], require_native=False)
            if time.monotonic() >= deadline:
                raise ReportError('timeout')
        completed = self.store.finish(self.principal, wire, state='completed', cleanup=outcome.cleanup,
            receipt=receipt, manifest=outcome.manifest, verify_output=verify_output)
        return completed

    def read(self, payload):
        payload = validate_payload('read', payload)
        row = self._reauthorize(self._row(payload))
        if row.state != 'completed':
            raise ReportError('conflict')
        from .report_process import report_files
        with report_files(self._output_root(row), row.manifest) as content:
            self._reauthorize(row)
            self._verify_selected_archive(row, content)
            if self._row(payload) != row:
                raise ReportError('conflict')
            result = validate_read(dict(schema_version=1, report=self._dto(row, payload, 'read'),
                content=content['full_report.md'].decode('utf-8')), self.display_graph_id, self.scope_dto, payload, self.principal)
        return result

    def download(self, payload):
        payload = validate_payload('download', payload)
        row = self._reauthorize(self._row(payload))
        if row.state != 'completed':
            raise ReportError('conflict')
        from .report_process import report_files
        name = artifact_name(payload['kind'], payload['section_index'])
        with report_files(self._output_root(row), row.manifest) as content:
            if name not in content:
                raise ReportError('invalid_request')
            self._reauthorize(row)
            self._verify_selected_archive(row, content)
            if self._row(payload) != row:
                raise ReportError('conflict')
            file = next(f for f in row.manifest['files'] if f['name'] == name)
            result = dict(schema_version=1, report_id=str(row.report_id), plan_sha256=row.plan_sha256,
                receipt_sha256=digest(row.receipt), artifact=dict(file, mime='text/markdown' if name.endswith('.md') else 'application/json',
                content_base64=base64.b64encode(content[name]).decode('ascii')))
            result = validate_download(result, payload, self._dto(row, payload, 'download'))
        return result
