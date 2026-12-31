"""Main actual inherited source/native/report/followup journey; scripted offline transport."""
import asyncio
import base64
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
from threading import local
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from followup_recovery_timings import RecoveryTimings

pytestmark = [pytest.mark.postgres, pytest.mark.connected_followup_temporal]


_fixture_phase_sink = None
_followup_browser_journey = False
_followup_browser_completed = False


class FixturePhases:
    """Bounded diagnostics only; no lifecycle or qualification authority."""
    def __init__(self, suite):
        self.suite = suite
        self.count = 0
        self.started = {}

    def emit(self, phase, event, started, *, cleanup=False, elapsed_seconds=None):
        active_error = sys.exception() if cleanup else None
        try:
            if self.count >= 128:
                return
            now = time.monotonic()
            elapsed = max(0.0, now - started) if elapsed_seconds is None else elapsed_seconds
            if not math.isfinite(now) or not math.isfinite(elapsed) or now < 0 or elapsed < 0:
                return
            self.count += 1
            record = dict(
                schema_version=1, suite=self.suite, phase=phase, event=event,
                monotonic_seconds=now, elapsed_seconds=elapsed)
            if _fixture_phase_sink is not None:
                _fixture_phase_sink(record)
            else:
                print('NEXAWEAVE_FIXTURE_PHASE ' + json.dumps(record, allow_nan=False), flush=True)
        except (KeyboardInterrupt, SystemExit):
            # Called only after all original cleanup assertions have succeeded.
            # An existing work/cleanup exception must retain its exact identity.
            if not cleanup or active_error is None:
                raise
        except Exception:
            pass

    def start(self, phase):
        try:
            started = time.monotonic()
            self.started[phase] = started
            self.emit(phase, 'start', started)
        except Exception:
            pass

    def end(self, phase):
        try:
            started = self.started.pop(phase, None)
            if started is not None:
                self.emit(phase, 'end', started)
        except Exception:
            pass

    def observed_closed(self):
        active_error = sys.exception()
        try:
            self.emit('cleanup', 'observed_closed', time.monotonic(), cleanup=True)
        except (KeyboardInterrupt, SystemExit):
            if active_error is None:
                raise
        except Exception:
            pass


@dataclass(frozen=True)
class ScriptedReportTransportFactory:
    log_path: str

    def __call__(self, *, max_retries, timeout):
        assert type(max_retries) is int and max_retries == 0 and 0 < timeout <= 15
        return ScriptedReportTransport(self.log_path)


class ScriptedReportTransport:
    """Actual inherited ReportAgent consumes these raw cooperative SDK replies."""
    max_retries = 0

    def __init__(self, log_path):
        self.path, self.count, self.prose_count = Path(log_path), 0, 0
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kwargs):
        assert kwargs['stream'] is False and 0 < kwargs['timeout'] <= 15
        tokens = kwargs.get('max_tokens', kwargs.get('max_completion_tokens'))
        assert type(tokens) is int and 1 <= tokens <= 4096
        self.count += 1
        assert self.count <= 64
        all_text = '\n'.join(message['content'] for message in kwargs['messages'])
        refs = re.findall(r'source:[0-9a-f-]{36}|native:(?:twitter|reddit):[0-9]+:[0-9a-f]{64}', all_text)
        sources = [value for value in refs if value.startswith('source:')]
        natives = [value for value in refs if value.startswith('native:')]
        if kwargs.get('response_format') is not None:
            assert not refs, 'Planning must not receive evidence keys before retrieval'
            content = json.dumps(dict(title='Recorded evidence report', summary='Source and native evidence are distinct.',
                sections=[dict(title='Source evidence'), dict(title='Observed native records')]))
        else:
            assert sources and natives, 'Connected prose must include both admitted reference types'
            slot = self.prose_count % 4
            self.prose_count += 1
            if slot == 0:
                content = '<tool_call>{"name":"quick_search","parameters":{"query":"source"}}</tool_call>'
            elif slot == 1:
                content = '<tool_call>{"name":"panorama_search","parameters":{"query":"source"}}</tool_call>'
            elif slot == 2:
                match = re.fullmatch(r'native:([^:]+):([0-9]+):([0-9a-f]{64})', natives[0])
                content = '<tool_call>' + json.dumps(dict(name='recorded_native_events',
                    parameters=dict(platform=match[1], offset=int(match[2]), limit=1))) + '</tool_call>'
            else:
                content = ('Final Answer: Retained source assertions remain source evidence [[' + sources[0]
                    + ']]. The selected native log record is observed execution evidence [[' + natives[0]
                    + ']]. This narrative is interpretation, not a real-world prediction or billed-cost statement. '
                    'Literal hostile text <img src=x onerror=alert(1)> <script>inert</script> 猫 😀 stays quoted.')
        with self.path.open('a', encoding='utf-8', newline='\n') as output:
            output.write(json.dumps(dict(call=self.count, response_format=kwargs.get('response_format'),
                timeout=kwargs['timeout'], max_tokens=tokens, stream=False, reference_keys=refs), ensure_ascii=True)+'\n')
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason='stop')],
                               usage=SimpleNamespace(completion_tokens=128, total_tokens=256))

    def close(self):
        with self.path.open('a', encoding='utf-8', newline='\n') as output:
            output.write(json.dumps(dict(closed=True, calls=self.count))+'\n')



@dataclass(frozen=True)
class ScriptedFollowupTransportFactory:
    log_path: str
    def __call__(self, *, max_retries, timeout):
        assert type(max_retries) is int and max_retries == 0 and 0 < timeout <= 15
        return ScriptedFollowupTransport(self.log_path)

class ScriptedFollowupTransport:
    max_retries = 0
    def __init__(self, log_path):
        self.path, self.count = Path(log_path), 0
        self.chat = SimpleNamespace(completions=self)
    def create(self, **kwargs):
        assert kwargs['stream'] is False and 0 < kwargs['timeout'] <= 15
        tokens = kwargs.get('max_tokens', kwargs.get('max_completion_tokens'))
        assert type(tokens) is int and 1 <= tokens <= 4096
        self.count += 1
        assert self.count <= 3
        messages = kwargs['messages']
        all_text = '\n'.join(message['content'] for message in messages)
        refs = re.findall(r'source:[0-9a-f-]{36}|native:(?:twitter|reddit):[0-9]+:[0-9a-f]{64}', all_text)
        sources = [value for value in refs if value.startswith('source:')]
        natives = [value for value in refs if value.startswith('native:')]
        assert sources and natives
        if self.count == 1:
            content = '<tool_call>{"name":"quick_search","parameters":{"query":"source"}}</tool_call>'
        elif self.count == 2:
            match = re.fullmatch(r'native:([^:]+):([0-9]+):([0-9a-f]{64})', natives[0])
            content = '<tool_call>' + json.dumps(dict(name='recorded_native_events',
                parameters=dict(platform=match[1], offset=int(match[2]), limit=1))) + '</tool_call>'
        else:
            languages = {
                match.group(1)
                for message in messages if message['role'] == 'system'
                for match in re.finditer(r'^Connected report: write in (English|Malay)\.(?= |$)',
                                         message['content'], re.MULTILINE)
            }
            assert languages in ({'English'}, {'Malay'})
            if languages == {'Malay'}:
                content = ('Final Answer: Jawapan ini merujuk kepada bukti yang direkodkan. '
                           f'Sumber [[{sources[0]}]] dan pelaksanaan yang direkodkan [[{natives[0]}]]. '
                           '猫 😀 <script>inert</script>')
            else:
                content = ('Final Answer: This answer refers to the recorded evidence. '
                           f'Source [[{sources[0]}]] and observed execution [[{natives[0]}]]. '
                           + 'Context ' * 650 + '猫 😀 <script>inert</script>')
        with self.path.open('a', encoding='utf-8', newline='\n') as output:
            output.write(json.dumps(dict(call=self.count, timeout=kwargs['timeout'],
                max_tokens=tokens, reference_keys=refs, messages=messages), ensure_ascii=True)+'\n')
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content),finish_reason='stop')],
            usage=SimpleNamespace(completion_tokens=1400,total_tokens=2000))
    def close(self):
        with self.path.open('a',encoding='utf-8',newline='\n') as output:
            output.write(json.dumps(dict(closed=True,calls=self.count))+'\n')

class WindowsRecoveryConnections:
    """Reuse authentication within one synchronous recovery call on its worker thread."""

    def __init__(self, factory):
        from psycopg.pq import TransactionStatus

        self.factory = factory
        self.thread = local()
        self.status = TransactionStatus

    def __call__(self):
        lease = getattr(self.thread, 'lease', None)
        return self.factory() if lease is None else self._borrow(lease)

    def _open(self, lease):
        connection = self.factory()
        lease.opens += 1
        return connection

    @staticmethod
    def _close(lease, connection):
        if not connection.closed:
            connection.close()
        if not connection.closed:
            raise RuntimeError('windows_recovery_pg_close_incomplete')
        lease.closes += 1

    def _require_idle(self, connection):
        if (connection.closed or connection.broken or connection.autocommit
                or connection.isolation_level is not None or connection.read_only is not None
                or connection.deferrable is not None
                or connection.info.transaction_status != self.status.IDLE):
            raise RuntimeError('windows_recovery_pg_lease_not_idle')

    @contextmanager
    def _borrow(self, lease):
        if getattr(self.thread, 'lease', None) is not lease or not lease.usable:
            raise RuntimeError('windows_recovery_pg_lease_outside_owner')
        lease.acquisitions += 1
        if lease.in_use:
            # A nested store must keep its original, separate transaction and locks.
            nested = self._open(lease)
            lease.nested += 1
            try:
                with nested as connection:
                    yield connection
            finally:
                self._close(lease, nested)
            return
        if lease.connection is None:
            lease.connection = self._open(lease)
        connection = lease.connection
        self._require_idle(connection)
        lease.in_use = True
        try:
            # Yield the real connection. Store transaction contexts remain top-level.
            yield connection
        except BaseException as error:
            try:
                if not connection.closed and connection.info.transaction_status in (
                        self.status.INTRANS, self.status.INERROR):
                    connection.rollback()
                self._require_idle(connection)
            except Exception as cleanup_error:
                lease.usable = False
                error.add_note(f'windows_recovery_pg_rollback_failed: {type(cleanup_error).__name__}')
            raise
        else:
            try:
                if not connection.closed and connection.info.transaction_status == self.status.INTRANS:
                    connection.commit()
                self._require_idle(connection)
            except Exception:
                lease.usable = False
                raise
        finally:
            lease.in_use = False

    def run(self, operation, payload):
        if getattr(self.thread, 'lease', None) is not None:
            raise RuntimeError('windows_recovery_pg_nested_operation')
        lease = SimpleNamespace(connection=None, in_use=False, usable=True, acquisitions=0,
                                opens=0, nested=0, closes=0)
        self.thread.lease = lease
        try:
            result = operation(payload)
        finally:
            try:
                if lease.connection is not None:
                    self._close(lease, lease.connection)
            finally:
                del self.thread.lease
        assert lease.usable and not lease.in_use
        assert 0 < lease.opens == lease.closes == 1 + lease.nested <= lease.acquisitions
        return result, (lease.acquisitions, lease.opens, lease.nested, lease.closes)


@pytest.fixture(scope='module')
def factory():
    from test_native_launch_store import factory as actual_factory
    return actual_factory.__wrapped__()


@pytest.mark.asyncio
async def test_actual_report_followup_history_and_disabled_exports(factory, tmp_path, monkeypatch):
    global _followup_browser_completed
    browser_mode = _followup_browser_journey is True
    recovery_connections = WindowsRecoveryConnections(factory) if sys.platform == 'win32' and not browser_mode else None
    if recovery_connections is not None:
        factory = recovery_connections
    _followup_browser_completed = False
    browser = None
    deadline = float(os.environ['NEXAWEAVE_FOLLOWUP_BROWSER_DEADLINE']) if browser_mode else None
    if browser_mode:
        assert sys.platform == 'linux' and math.isfinite(deadline)
        assert 0 < deadline - time.monotonic() <= 570
    def remaining(maximum):
        if not browser_mode:
            return maximum
        seconds = min(maximum, deadline - time.monotonic())
        assert seconds > 0, 'followup_browser_case_deadline'
        return seconds
    def accounted(prep, expected):
        status = prep.budget.status('owner', prep.account_id)
        assert status.cap_microusd == 12 and status.accounted_ceiling_microusd == expected
        assert status.reserved_microusd == status.uncertain_microusd == 0
        assert status.remaining_microusd == 12 - expected and status.actual_usage_microusd is None
    slow_authorization = False
    from test_connected_preparation_native_launch import RichConnectedChat
    from test_preparation_store import real_host, request, reference as prep_reference
    from test_native_launch_store import migrate_all, launch_host, declaration
    from test_native_launch_api import reference as native_reference
    from test_temporal_connected_launch import loopback_client, temporal_bridge
    from nexaweave_execution.temporal_preparation_host import TemporalPreparationHost
    from nexaweave_execution.temporal_native_host import TemporalNativeHost, NativeWorkflowRef
    from nexaweave_execution.temporal_report import TemporalReportHost
    from nexaweave_execution.report_store import migrate as migrate_reports
    from app.services.durable_report_host import DurableReportHost
    from app.services.report_models import BoundedReportModelFactory
    from app.services.connected_report_client import digest, validate_read, validate_download, ReportError

    class SeedChat(RichConnectedChat):
        def create(self, **kwargs):
            response = super().create(**kwargs)
            if 'hot_topics' in kwargs['messages'][-1]['content']:
                response.choices[0].message.content = json.dumps(dict(hot_topics=['recorded evidence'],
                    narrative_direction='Offline native-to-report binding', initial_posts=[
                        dict(poster_type='Person', content='Repeated seed 猫 😀'),
                        dict(poster_type='Organization', content='Organisation B'),
                        dict(poster_type='Person', content='Repeated seed 猫 😀'),
                        dict(poster_type='Organization', content='Organisation D'),
                        dict(poster_type='Person', content='Final same actor E')]), ensure_ascii=False)
            return response

    phases = FixturePhases('followup')
    recovery_timings = RecoveryTimings(recovery_connections, phases.emit) if recovery_connections is not None else None
    phases.start('setup')
    monkeypatch.chdir(tmp_path)
    migrate_all(factory)
    with factory() as conn:
        migrate_reports(conn)
    temporal = await loopback_client()
    input_artifacts = tmp_path/'native-inputs'
    input_artifacts.mkdir()
    if browser_mode:
        prep, _, retained, chat, _, projection_transport = real_host(
            factory, input_artifacts, cap=12, ceiling=1, chat=SeedChat())
        accounted(prep, 0)
    else:
        prep, _, retained, chat, _, projection_transport = real_host(factory, input_artifacts, cap=20, chat=SeedChat())
    loop = asyncio.get_running_loop()
    preparation = TemporalPreparationHost(client=temporal, task_queue='mf-report-prep-'+uuid4().hex,
        trusted_host=prep, allow_dispatch=lambda: True)
    prep.scheduler = preparation.scheduler_for(loop)
    native_host = launch_host(prep, factory, ceiling=1) if browser_mode else launch_host(prep, factory)
    native_owners = []
    def construct(native_request):
        owner = native_host.supervisor_factory(native_request)
        native_owners.append(owner)
        return owner
    native = TemporalNativeHost(client=temporal, task_queue='mf-report-native-'+uuid4().hex,
        trusted_principal='owner', supervisor_factory=construct, allow_dispatch=lambda: True)
    native_host.attach_temporal(native, temporal_bridge(native, loop))
    native_row = None
    report_enabled = [True]
    report_log = tmp_path/'actual-report-sdk-requests.jsonl'
    limits = dict(max_calls=64, max_input_bytes=262144, max_output_tokens=4096, max_run_seconds=120)
    report_reader = prep.reader
    reader_wait_log = tmp_path/'owned-reader-waits.jsonl'
    slow_counter = tmp_path/'first-authorization-reader-count'
    if slow_authorization:
        # Main fixture replaces only the existing synthetic projection byte
        # transport with actual owned children. It does not claim graph quality.
        from dataclasses import replace
        from app.services.knowledge_read_facade import KnowledgeReadFacade
        facts = {}
        for kind in ('node', 'edge'):
            wire = json.dumps(dict(payload=dict(kind=kind), request_id=str(uuid4()))).encode()
            facts[kind] = json.loads(projection_transport.call(wire))['result']['facts']
        bootstrap = tmp_path/'slow-projection-child.py'
        bootstrap.write_text(
            'import json,sys,time\nfrom pathlib import Path\n'
            f'facts={facts!r}\ncounter=Path({str(slow_counter)!r})\nlog=Path({str(reader_wait_log)!r})\n'
            'header=sys.stdin.buffer.read(4)\nrequest=json.loads(sys.stdin.buffer.read(int.from_bytes(header,"big")))\n'
            'remaining=int(counter.read_text()) if counter.exists() else 0\n'
            'if remaining:\n counter.write_text(str(remaining-1))\n start=time.monotonic()\n time.sleep(4.25)\n'
            ' with log.open("a",encoding="utf-8") as stream: stream.write(json.dumps(dict(elapsed=time.monotonic()-start))+"\\n")\n'
            'reply=json.dumps(dict(version=1,request_id=request["request_id"],ok=True,result=dict(schema_version=1,facts=facts[request["payload"]["kind"]],next_cursor=None)),ensure_ascii=False).encode()\n'
            'sys.stdout.buffer.write(len(reply).to_bytes(4,"big")+reply)\nsys.stdout.buffer.flush()\n', encoding='utf-8')
        settings = replace(prep.settings, python=str(Path(sys.executable).resolve()),
                           bootstrap=str(bootstrap), child_environment={})
        report_reader = KnowledgeReadFacade(settings)
    reports = DurableReportHost(settings=prep.settings, connection_factory=factory, read_facade=report_reader,
        native_launch_host=native_host, artifact_root=tmp_path/'reports', account_id=prep.account_id,
        ceiling_microusd=2 if browser_mode else 4, authorize=lambda: report_enabled[0], model_label='scripted offline inherited report',
        limits=limits, model_factory=BoundedReportModelFactory(ScriptedReportTransportFactory(str(report_log)),
            'scripted-report', limits), scheduler=lambda _: None)
    report_temporal = TemporalReportHost(client=temporal, task_queue='mf-report-body-'+uuid4().hex,
        trusted_host=reports, allow_dispatch=lambda: report_enabled[0])
    if slow_authorization:
        original_generate = reports.generate
        def generate_with_slow_first_authorization(wire, *, heartbeat=None, cancelled=None):
            slow_counter.write_text('4', encoding='ascii')
            return original_generate(wire, heartbeat=heartbeat, cancelled=cancelled)
        reports.generate = generate_with_slow_first_authorization
    reports.scheduler = report_temporal.scheduler_for(loop)
    try:
        phases.end('setup')
        async with preparation.worker(), native.worker(), report_temporal.worker():
            phases.start('preparation-plan-start')
            payload = request(retained)
            payload['options'].update(types=['Person','Organization'], max_agents=2, max_rounds=1)
            planned = await asyncio.to_thread(prep.plan, payload)
            await asyncio.to_thread(prep.start, prep_reference(planned))
            preparation_row = prep.store.get('owner', planned['operation_id'])
            phases.end('preparation-plan-start')
            phases.start('preparation-result')
            await asyncio.wait_for(temporal.get_workflow_handle(preparation_row.dispatch.workflow_id).result(), remaining(60))
            ready = await asyncio.to_thread(prep.status, prep_reference(planned))
            assert ready['state']=='ready' and not ready['simulation_executed']
            if browser_mode:
                from nexaweave_execution.preparation_contracts import PreparedBudgetReceipt
                with factory() as conn:
                    capacity = prep.budget._row(conn, prep.account_id, preparation_row.operation_id)
                assert capacity.state.value == 'settled' and capacity.ceiling_microusd == 1
                assert type(capacity.receipt) is PreparedBudgetReceipt
                assert capacity.receipt.operation_id == preparation_row.operation_id
                assert capacity.receipt.attempt_id == capacity.attempt_id
                assert capacity.receipt.fingerprint == capacity.fingerprint
                assert capacity.receipt.artifact_sha256 == ready['receipt']['artifact_sha256']
                accounted(prep, 1)
            phases.end('preparation-result')
            input_root = prep.root/ready['receipt']['simulation_id']
            original_inputs = {f['name']:(input_root/f['name']).read_bytes() for f in ready['receipt']['files']}
            phases.start('native-plan-start')
            launch = await asyncio.to_thread(native_host.plan, declaration(planned))
            await asyncio.to_thread(native_host.start, native_reference(launch))
            native_row = native_host.store.get('owner', launch['request']['run_id'])
            phases.end('native-plan-start')
            phases.start('native-result')
            native_receipt = await asyncio.wait_for(native.result(native_row.request, NativeWorkflowRef(**native_row.workflow)), remaining(180))
            assert native_receipt.outcome=='completed' and len(native_owners)==1
            launch = await asyncio.to_thread(native_host.status, native_reference(launch))
            assert launch['state']=='completed' and launch['receipt']==native_receipt.to_wire()
            if browser_mode:
                from nexaweave_execution.native_launch_contracts import NativeBudgetReceipt
                with factory() as conn:
                    capacity = prep.budget._row(conn, prep.account_id, native_row.run_id)
                assert capacity.state.value == 'settled' and capacity.ceiling_microusd == 1
                assert type(capacity.receipt) is NativeBudgetReceipt and capacity.receipt.native_receipt == native_receipt
                assert capacity.receipt.operation_id == native_row.run_id
                assert capacity.receipt.attempt_id == capacity.attempt_id
                assert capacity.receipt.launch_sha256 == launch['launch_sha256']
                assert capacity.receipt.fingerprint == capacity.fingerprint
                accounted(prep, 2)
            phases.end('native-result')
            original_outputs = {name:(input_root/name).read_bytes() for platform in ('twitter','reddit')
                for name in (platform+'_simulation.db', platform+'/actions.jsonl')}
            phases.start('report-plan-start')
            declared = dict(schema_version=1, report_id=str(uuid4()), launch_id=str(native_row.run_id),
                launch_sha256=launch['launch_sha256'], requirement='Distinguish retained source and actual observed records.',
                output_language='en', native_windows=None)
            reviewed = await asyncio.to_thread(reports.plan, declared)
            assert reviewed['state']=='planned' and not report_log.exists()
            reference = dict(schema_version=1, report_id=reviewed['report_id'], plan_sha256=reviewed['plan_sha256'])
            await asyncio.to_thread(reports.start, reference)
            row = reports.store.get('owner', reference['report_id'], reference['plan_sha256'])
            phases.end('report-plan-start')
            phases.start('report-result-proof')
            await asyncio.wait_for(temporal.get_workflow_handle(row.workflow['workflow_id']).result(), remaining(180))
            completed = await asyncio.to_thread(reports.status, reference)
            assert completed['state']=='completed' and completed['cleanup']==dict(known=True,pending=False,owner_thread_alive=False)
            assert completed['receipt']['manifest_sha256']==digest(completed['manifest'])
            assert completed['receipt_sha256']==digest(completed['receipt'])
            assert completed['receipt']['semantic_support_status']=='not_reviewed'
            if slow_authorization:
                waits = [json.loads(line)['elapsed'] for line in reader_wait_log.read_text().splitlines()]
                assert len(waits) == 4 and sum(waits) > 15
                assert all(4.25 <= seconds < 15 for seconds in waits)
                assert slow_counter.read_text() == '0'
                # Real Temporal server accepted the unchanged 15-second
                # heartbeat workflow while initial full authorization exceeded it.
                from temporalio.api.enums.v1 import EventType
                history = await temporal.get_workflow_handle(row.workflow['workflow_id']).fetch_history()
                assert not any(event.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_TIMED_OUT
                               for event in history.events)
            from nexaweave_execution.report_contracts import ReportBudgetReceipt, budget_episode, budget_fingerprint
            from nexaweave_execution.budget import ReservationState
            with factory() as conn:
                report_capacity = native_host.budget._row(conn, prep.account_id, row.report_id)
            assert report_capacity.state == ReservationState.settled and type(report_capacity.receipt) is ReportBudgetReceipt
            assert report_capacity.attempt_id == row.attempt_id and report_capacity.receipt.operation_id == row.report_id
            assert report_capacity.receipt.attempt_id == row.attempt_id and report_capacity.receipt.plan_sha256 == completed['plan_sha256']
            assert report_capacity.fingerprint == report_capacity.receipt.fingerprint == budget_fingerprint(completed['plan_sha256'])
            assert report_capacity.episode_id == budget_episode(report_capacity.scope_group_id, row.report_id)
            assert report_capacity.evidence_ids == ()
            if browser_mode:
                assert report_capacity.ceiling_microusd == 2
                accounted(prep, 4)
            else:
                assert report_capacity.ceiling_microusd == 4
            assert report_capacity.receipt.report_receipt == completed['receipt']
            assert report_capacity.receipt.report_receipt_sha256 == completed['receipt_sha256']
            assert ReportBudgetReceipt.from_wire(report_capacity.receipt.json_value()) == report_capacity.receipt
            calls = [json.loads(line) for line in report_log.read_text(encoding='utf-8').splitlines()]
            assert calls[-1]['closed'] and 1<=calls[-1]['calls']<=64 and any(c.get('response_format') for c in calls)
            phases.end('report-result-proof')
            phases.start('report-protected-reads-exports-recovery')
            report_enabled[0]=False
            before_calls=report_log.read_bytes()
            before_budget=native_host.budget.status('owner',prep.account_id)
            if browser_mode:
                assert before_budget.accounted_ceiling_microusd == 4 and before_budget.cap_microusd == 12
            else:
                assert before_budget.accounted_ceiling_microusd==12
            assert before_budget.remaining_microusd == 8 and before_budget.actual_usage_microusd is None
            before_journal=reports.store.get('owner',reference['report_id'],reference['plan_sha256'])
            read=await asyncio.to_thread(reports.read,reference)
            validate_read(read,prep.display_graph_id,reports.scope_dto,reference,'owner')
            assert read['report']['receipt']==completed['receipt'] and '[[source:' in read['content'] and '[[native:' in read['content']
            assert not read['report']['authorization']['model_calls_enabled']
            for kind in ('report','outline','evidence','native_evidence','metadata','section'):
                body=dict(reference,kind=kind,section_index=1 if kind=='section' else None)
                downloaded=await asyncio.to_thread(reports.download,body)
                validate_download(downloaded,body,completed)
                artifact=downloaded['artifact'];raw=base64.b64decode(artifact['content_base64'],validate=True)
                assert len(raw)==artifact['size'] and hashlib.sha256(raw).hexdigest()==artifact['sha256']
            assert reports.store.get('owner',reference['report_id'],reference['plan_sha256'])==before_journal
            assert native_host.budget.status('owner',prep.account_id)==before_budget and report_log.read_bytes()==before_calls
            assert all((input_root/name).read_bytes()==raw for name,raw in {**original_inputs,**original_outputs}.items())
            recovered=await asyncio.to_thread(reports.start,reference)
            assert recovered['receipt']==completed['receipt'] and report_log.read_bytes()==before_calls
            phases.end('report-protected-reads-exports-recovery')

            phases.start('followup-setup')
            # Original API fixture: allowance20 covers prior12 + two followup4.
            # Explicit browser mode: a fresh12 account covers parent1+1+2 then4+4.
            # Both keep actual usage unknown and preserve the original report case.
            from nexaweave_execution.followup_store import migrate as migrate_followups
            from nexaweave_execution.temporal_followup import TemporalFollowupHost
            from nexaweave_execution.followup_contracts import (FollowupError, FollowupBudgetReceipt,
                validate_read as validate_turn_read, validate_download as validate_turn_download,
                next_head, empty_head)
            from app.services.durable_followup_host import DurableFollowupHost
            from followup_allowance_fixture import (AllowanceBrowserSession, race_last_allowance,
                scoped_allowance, settled_allowance)
            from nexaweave_execution.spending import SpendingLedger
            ceilings = {preparation_row.operation_id: prep.ceiling, native_row.run_id: native_host.ceiling,
                        row.report_id: report_capacity.ceiling_microusd}
            allowance = settled_allowance(factory, before_budget, ceilings)
            saved_costs = {}
            browser_exports = {}
            with factory() as conn:
                migrate_followups(conn)
            follow_enabled = [True]
            follow_log = tmp_path/'actual-followup-sdk-requests.jsonl'
            follow_limits = dict(max_calls=8,max_input_bytes=1048576,max_output_tokens=4096,max_run_seconds=120)
            followups = DurableFollowupHost(settings=prep.settings,connection_factory=factory,
                parent_host=reports,artifact_root=tmp_path/'followups',account_id=prep.account_id,
                ceiling_microusd=4,authorize=lambda:follow_enabled[0],model_label='scripted offline inherited followup',
                limits=follow_limits,model_factory=BoundedReportModelFactory(
                    ScriptedFollowupTransportFactory(str(follow_log)),'scripted-followup',follow_limits),scheduler=lambda _:None)
            follow_temporal = TemporalFollowupHost(client=temporal,task_queue='mf-followup-'+uuid4().hex,
                trusted_host=followups,allow_dispatch=lambda:follow_enabled[0])
            followups.scheduler = follow_temporal.scheduler_for(loop)
            parent_root = reports._output_root(before_journal)
            parent_files = {file['name']:(parent_root/file['name']).read_bytes() for file in completed['manifest']['files']}
            head = empty_head(reference['report_id'],reference['plan_sha256'])
            finished = []
            stale = None
            phases.end('followup-setup')
            async with follow_temporal.worker():
                if browser_mode:
                    browser_root = tmp_path / 'followup-browser'
                    browser_root.mkdir()
                    browser = AllowanceBrowserSession(directory=browser_root, prep=prep, native_host=native_host,
                        reports=reports, followups=followups, report_reference=reference,
                        report_result=completed, deadline=deadline)
                    browser.expected_summary = allowance
                    await asyncio.to_thread(browser.__enter__)
                    for locale in ('en', 'zh', 'ms'):
                        proof = await asyncio.to_thread(browser.perform, 'locale', dict(locale=locale))
                        assert proof == dict(locale=locale, lang=locale)
                for ordinal,language in enumerate(('en','ms'),1):
                    turn_phase = 'followup-turn-1' if ordinal == 1 else 'followup-turn-2'
                    phases.start(turn_phase + '-plan-start')
                    body = dict(schema_version=1,turn_id=str(uuid4()),report_id=reference['report_id'],
                        report_plan_sha256=reference['plan_sha256'],question='Explain selected evidence 猫 😀 '+str(ordinal),
                        output_language=language,expected_history_sha256=head)
                    if browser:
                        turn = await asyncio.to_thread(browser.perform, 'followup-plan',
                            dict(question=body['question'], output_language=language, expected_history_sha256=head))
                        observed = browser.last_request
                        assert observed['question'] == body['question'] and observed['output_language'] == language
                        assert observed['report_id'] == reference['report_id']
                        assert observed['report_plan_sha256'] == reference['plan_sha256']
                        assert observed['expected_history_sha256'] == head
                        body = dict(observed)
                        assert body['turn_id'] == turn['turn_id']
                    else:
                        turn = await asyncio.to_thread(followups.plan,body)
                    assert turn['state']=='planned' and turn['history']['total_completed']==ordinal-1
                    if ordinal==2:
                        pair=turn['history']['pairs'][0]
                        assert pair['truncated'] and pair['admitted_characters']==4000 and pair['answer_characters']>4000
                        stale = await asyncio.to_thread(followups.plan,{**body,'turn_id':str(uuid4())})
                    identity = dict(schema_version=1,turn_id=turn['turn_id'],plan_sha256=turn['plan_sha256'])
                    if ordinal == 2 and not browser_mode:
                        from followup_predecessor_budget_fixture import assert_refuses_predecessor_budget
                        await asyncio.to_thread(assert_refuses_predecessor_budget, factory, followups,
                                                prep.account_id, finished[0][0], identity, follow_log)
                    if browser:
                        await asyncio.to_thread(browser.perform, 'followup-start', identity)
                    elif ordinal == 2:
                        await asyncio.to_thread(race_last_allowance, factory, prep, payload, followups, identity)
                    else:
                        await asyncio.to_thread(followups.start,identity)
                    owned = followups.store.get('owner',identity['turn_id'],identity['plan_sha256'])
                    phases.end(turn_phase + '-plan-start')
                    phases.start(turn_phase + '-result-proof')
                    await asyncio.wait_for(temporal.get_workflow_handle(owned.workflow['workflow_id']).result(),remaining(180))
                    result = await asyncio.to_thread(followups.status,identity)
                    if browser:
                        observed = await asyncio.to_thread(browser.perform, 'followup-ready', identity)
                        assert observed['receipt'] == result['receipt'] and observed['state'] == 'completed'
                    assert result['state']=='completed' and result['cleanup']==dict(known=True,pending=False,owner_thread_alive=False)
                    assert result['receipt_sha256']==digest(result['receipt'])
                    assert result['receipt']['manifest_sha256']==digest(result['manifest'])
                    assert result['receipt']['semantic_support_status']=='not_reviewed'
                    phases.end(turn_phase + '-result-proof')
                    phases.start(turn_phase + '-protected-read-publication-proof')
                    ceilings[owned.turn_id] = 4
                    status = native_host.budget.status('owner', prep.account_id)
                    allowance = settled_allowance(factory, status, ceilings)
                    cost = SpendingLedger(factory).summary('owner', status.project_id, operation_id=owned.turn_id)
                    assert cost == scoped_allowance(allowance, identity['turn_id'])
                    saved_costs[owned.turn_id] = cost['operations'][0]
                    if browser:
                        browser.expected_summary = allowance
                    read_turn = (await asyncio.to_thread(browser.perform, 'followup-read', identity) if browser
                                 else await asyncio.to_thread(followups.read,identity))
                    validate_turn_read(read_turn,prep.display_graph_id,followups.scope_dto,identity,'owner')
                    assert '[[source:' in read_turn['content'] and '[[native:' in read_turn['content']
                    if language == 'ms':
                        assert 'Jawapan ini merujuk kepada bukti yang direkodkan.' in read_turn['content']
                    else:
                        assert 'This answer refers to the recorded evidence.' in read_turn['content']
                    answer_sha = hashlib.sha256(read_turn['content'].encode()).hexdigest()
                    head=digest(dict(schema_version=1,report_id=reference['report_id'],report_plan_sha256=reference['plan_sha256'],
                        predecessor_head_sha256=head,ordinal=ordinal,turn_id=identity['turn_id'],plan_sha256=identity['plan_sha256'],
                        question_sha256=hashlib.sha256(body['question'].encode()).hexdigest(),answer_sha256=answer_sha,
                        receipt_sha256=result['receipt_sha256']))
                    assert result['published_history_head_sha256']==head
                    with factory() as conn:
                        reservation=native_host.budget._row(conn,prep.account_id,owned.turn_id)
                    assert reservation.state==ReservationState.settled and type(reservation.receipt) is FollowupBudgetReceipt
                    assert reservation.ceiling_microusd==4 and reservation.attempt_id==owned.attempt_id
                    assert reservation.receipt.followup_receipt==result['receipt'] and reservation.receipt.followup_receipt_sha256==result['receipt_sha256']
                    assert FollowupBudgetReceipt.from_wire(reservation.receipt.json_value())==reservation.receipt
                    if browser:
                        accounted(prep, 4 + ordinal * 4)
                        for kind in ('answer', 'conversation'):
                            proof = await asyncio.to_thread(browser.perform, 'followup-export', {**identity, 'kind':kind})
                            body_download = {**identity, 'kind':kind}
                            downloaded = await asyncio.to_thread(followups.download, body_download)
                            validate_turn_download(downloaded, body_download, result)
                            artifact = downloaded['artifact']
                            assert proof == dict(turn_id=identity['turn_id'], plan_sha256=identity['plan_sha256'],
                                kind=kind, name=artifact['name'], size=artifact['size'], sha256=artifact['sha256'])
                            browser_exports[identity['turn_id'], kind] = proof
                        history = await asyncio.to_thread(browser.perform, 'followup-history',
                            dict(schema_version=1,report_id=reference['report_id'],report_plan_sha256=reference['plan_sha256'],before_ordinal=None))
                        assert history['total_completed'] == ordinal and history['head_sha256'] == head
                    finished.append((identity,result,read_turn['content']))
                    phases.end(turn_phase + '-protected-read-publication-proof')
                phases.start('followup-stale-start-refusal')
                before_follow_calls=follow_log.read_bytes()
                with pytest.raises(FollowupError,match='history_changed'):
                    await asyncio.to_thread(followups.start,dict(schema_version=1,turn_id=stale['turn_id'],plan_sha256=stale['plan_sha256']))
                assert follow_log.read_bytes()==before_follow_calls
                phases.end('followup-stale-start-refusal')
            recovery_counts = []

            async def recover(operation, body):
                if recovery_connections is None:
                    return await asyncio.to_thread(operation, body)
                result, counts, records = await asyncio.to_thread(
                    recovery_timings.run, operation, body, monkeypatch)
                recovery_counts.append(counts)
                recovery_timings.report(records)
                return result

            phases.start('followup-disabled-history-exports-recovery')
            rows=[json.loads(line) for line in follow_log.read_text().splitlines()]
            assert sum('call' in row for row in rows)==6 and sum(row.get('closed',False) for row in rows)==2
            assert [row.get('call') for row in rows] == [1, 2, 3, None] * 2
            assert [row['calls'] for row in rows if row.get('closed')] == [3, 3]
            follow_enabled[0]=False
            final_budget=native_host.budget.status('owner',prep.account_id)
            if browser_mode:
                accounted(prep, 12)
                assert final_budget.accounted_ceiling_microusd == 12
            else:
                assert final_budget.accounted_ceiling_microusd==20
            assert final_budget.remaining_microusd==0 and final_budget.actual_usage_microusd is None
            final_log=follow_log.read_bytes()
            page=await recover(followups.history,dict(schema_version=1,report_id=reference['report_id'],
                report_plan_sha256=reference['plan_sha256'],before_ordinal=None))
            assert page['total_completed']==2 and page['head_sha256']==head and [p['ordinal'] for p in page['pairs']]==[1,2]
            for identity,result,answer in finished:
                if browser:
                    recovered_browser = await asyncio.to_thread(browser.perform, 'followup-recover', {**identity, 'reload':True})
                    assert recovered_browser['receipt'] == result['receipt']
                    assert recovered_browser['receipt_sha256'] == result['receipt_sha256']
                    assert recovered_browser['published_history_head_sha256'] == result['published_history_head_sha256']
                    read_browser = await asyncio.to_thread(browser.perform, 'followup-read', identity)
                    validate_turn_read(read_browser, prep.display_graph_id, followups.scope_dto, identity, 'owner')
                    assert read_browser['content'] == answer
                    assert not read_browser['turn']['authorization']['model_calls_enabled']
                    history_browser = await asyncio.to_thread(browser.perform, 'followup-history',
                        dict(schema_version=1, report_id=reference['report_id'],
                            report_plan_sha256=reference['plan_sha256'], before_ordinal=None))
                    assert history_browser == page
                    for kind in ('answer', 'conversation'):
                        proof = await asyncio.to_thread(browser.perform, 'followup-export', {**identity, 'kind':kind})
                        assert proof == browser_exports[identity['turn_id'], kind]
                retained=followups.store.get('owner',identity['turn_id'],identity['plan_sha256'])
                restored = SpendingLedger(factory).summary(
                    'owner', final_budget.project_id, operation_id=retained.turn_id)
                assert restored == scoped_allowance(allowance, identity['turn_id'])
                assert restored['operations'] == [saved_costs[retained.turn_id]]
                again=await recover(followups.start,identity)
                assert again['receipt']==result['receipt']
                reread=await recover(followups.read,identity)
                assert reread['content']==answer and not reread['turn']['authorization']['model_calls_enabled']
                for kind in ('answer','metadata','conversation','evidence','native_evidence','tools'):
                    body={**identity,'kind':kind}
                    artifact_reply=await recover(followups.download,body)
                    validate_turn_download(artifact_reply,body,result)
                    artifact=artifact_reply['artifact'];raw=base64.b64decode(artifact['content_base64'],validate=True)
                    assert len(raw)==artifact['size'] and hashlib.sha256(raw).hexdigest()==artifact['sha256']
                    if kind=='conversation':
                        conversation=json.loads(raw)
                        assert conversation['pairs'][-1]['answer']==answer
                        assert conversation['pairs'][-1]['receipt_sha256'] is None and conversation['pairs'][-1]['published_head_sha256'] is None
                        assert all(p['receipt_sha256'] is not None and p['published_head_sha256'] is not None for p in conversation['pairs'][:-1])
                    if kind=='tools':
                        assert [item['tool'] for item in json.loads(raw)['executed']]==['quick_search','recorded_native_events']
                assert followups.store.get('owner',identity['turn_id'],identity['plan_sha256'])==retained
            assert native_host.budget.status('owner',prep.account_id)==final_budget and follow_log.read_bytes()==final_log
            assert settled_allowance(factory, final_budget, ceilings) == allowance
            assert all((parent_root/name).read_bytes()==raw for name,raw in parent_files.items())
            assert all((input_root/name).read_bytes()==raw for name,raw in {**original_inputs,**original_outputs}.items())
            assert report_log.read_bytes()==before_calls
            phases.end('followup-disabled-history-exports-recovery')
            if recovery_connections is not None:
                assert len(recovery_counts) == 17
                acquisitions, opens, nested, closes = map(sum, zip(*recovery_counts, strict=True))
                assert opens == closes == len(recovery_counts) + nested and opens < acquisitions
                phases.emit(f'windows-recovery-pg-calls-17-acquisitions-{acquisitions}'
                            f'-opens-{opens}-nested-{nested}-closed-{closes}', 'end', time.monotonic())

            phases.start('foreign-report-read-refusal')
            foreign=dict(reference,report_id=str(uuid4()))
            with pytest.raises(ReportError):
                await asyncio.to_thread(reports.read,foreign)
            assert report_log.read_bytes()==before_calls
            phases.end('foreign-report-read-refusal')
    finally:
        if browser_mode:
            primary = sys.exception()
            failures = [primary] if primary is not None else []
            cleanup_failed = False
            # Runner started the570-second work deadline before its child.
            # Its existing thirty-second reserve is part of the same600 lifetime.
            cleanup_end = deadline + 30
            if browser is not None:
                try:
                    await asyncio.to_thread(browser.__exit__, type(primary) if primary else None,
                                            primary, primary.__traceback__ if primary else None)
                except BaseException as error:
                    # __exit__ already preserves a work primary inside its group.
                    failures = [error]
                    cleanup_failed = True
            for owner in native_owners:
                try:
                    seconds = min(20, max(0, cleanup_end - time.monotonic()))
                    assert await asyncio.to_thread(owner.close, seconds)
                    assert time.monotonic() <= cleanup_end, 'followup_browser_cleanup_deadline'
                except BaseException as error:
                    failures.append(error)
                    cleanup_failed = True
            if native_row is not None:
                try:
                    seconds = cleanup_end - time.monotonic()
                    assert seconds > 0, 'followup_browser_cleanup_deadline'
                    local = await asyncio.wait_for(native.retry_cleanup(native_row.request), seconds)
                    assert not local.cleanup_pending and not local.owner_thread_alive
                except BaseException as error:
                    failures.append(error)
                    cleanup_failed = True
            if not cleanup_failed:
                phases.observed_closed()
            if cleanup_failed:
                raise BaseExceptionGroup('followup_browser_work_and_owned_cleanup', failures) from None
        else:
            for owner in native_owners:
                assert await asyncio.to_thread(owner.close,20)
            if native_row is not None:
                local=await native.retry_cleanup(native_row.request)
                assert not local.cleanup_pending and not local.owner_thread_alive
            phases.observed_closed()
    if browser_mode:
        assert browser is not None
        _followup_browser_completed = True
        print(json.dumps(dict(followup_browser_account=12, declared_ceilings=[1,1,2,4,4],
            actual_usage_microusd=None, actual_graph_journey=False, completed_turns=2,
            browser_cleanup_complete=True), sort_keys=True))
