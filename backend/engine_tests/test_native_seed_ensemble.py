"""Protected PostgreSQL/Temporal seed ensemble with actual owned native children."""
import asyncio
import json
from hashlib import sha256
from time import monotonic
from uuid import uuid4

import pytest

from app import create_app
from app.services.knowledge_preparation_facade import KnowledgePreparationFacade
from app.services.knowledge_read_facade import ReadHostSettings
from app.services.native_launch_facade import NativeLaunchFacade
from nexaweave_execution.native_launch_contracts import NativeBudgetReceipt
from nexaweave_execution.native_run_store import NativeRunStore
from nexaweave_execution.preparation_store import migrate
from nexaweave_execution.temporal_native_host import NativeWorkflowRef, TemporalNativeHost
from nexaweave_execution.temporal_preparation_host import TemporalPreparationHost
from test_connected_preparation_native_launch import RichConnectedChat
from test_native_launch_api import reference
from test_native_launch_store import factory, launch_host, migrate_all
from test_preparation_store import real_host, reference as preparation_reference, request
from test_temporal_connected_launch import loopback_client, temporal_bridge


pytestmark = [pytest.mark.postgres, pytest.mark.native_launch_engine]


@pytest.mark.asyncio
async def test_protected_seed_ensemble_settles_in_order_and_replays(factory, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('NEXAWEAVE_APP_MODE', 'research_local')
    monkeypatch.delenv('FLASK_HOST', raising=False)
    monkeypatch.delenv('NEXAWEAVE_ALLOWED_ORIGINS', raising=False)
    migrate_all(factory)
    with factory() as connection:
        migrate(connection, seed_ensembles=True)
        migrate(connection)
    loop = asyncio.get_running_loop()
    temporal = await loopback_client()
    prep, _, retained, chat, _, transport = real_host(factory, tmp_path, cap=12, chat=RichConnectedChat())
    host = launch_host(prep, factory)
    prep_worker = TemporalPreparationHost(
        client=temporal, task_queue='mf-seed-ensemble-prep-' + uuid4().hex,
        trusted_host=prep, allow_dispatch=lambda: True,
    )
    prep.scheduler = prep_worker.scheduler_for(loop)
    supervisors = {}
    launched = []

    def construct(native_request):
        assert native_request.run_id not in supervisors
        supervisor = host.supervisor_factory(native_request)
        supervisors[native_request.run_id] = supervisor
        return supervisor

    native = TemporalNativeHost(
        client=temporal, task_queue='mf-seed-ensemble-' + uuid4().hex, trusted_principal='owner',
        supervisor_factory=construct, allow_dispatch=lambda: True,
    )
    host.attach_temporal(native, temporal_bridge(native, loop))
    monkeypatch.setattr(ReadHostSettings, 'from_config', classmethod(lambda cls, config: prep.settings))
    headers = {'Authorization': 'Bearer ' + prep.settings.token}
    graph = prep.display_graph_id

    def http_client(preparation, launch):
        return create_app(
            preparation_facade=KnowledgePreparationFacade(prep.settings, host=preparation),
            native_launch_facade=NativeLaunchFacade(prep.settings, host=launch),
        ).test_client()

    async def post(client, route, payload, *, status=200, code=None):
        response = await asyncio.wait_for(
            asyncio.to_thread(client.post, route, json=payload, headers=headers), 30,
        )
        assert response.status_code == status
        assert response.headers['Cache-Control'] == 'no-store'
        if code is not None:
            assert response.json == {'success': False, 'error': {'code': code}}
        else:
            assert response.json['success'] is True
            return response.json['data']

    client = http_client(prep, host)
    prep_route = f'/api/preparation/{graph}'
    launch_route = '/api/native-launch'
    try:
        async with prep_worker.worker(), native.worker():
            payload = request(retained)
            payload['options'].update(types=['Person', 'Organization'], max_agents=2, max_rounds=1)
            plan = await post(client, prep_route + '/plan', payload)
            parent_ref = preparation_reference(plan)
            await post(client, prep_route + '/start', parent_ref)
            parent = prep.store.get('owner', plan['operation_id'])
            await asyncio.wait_for(temporal.get_workflow_handle(parent.dispatch.workflow_id).result(), 60)
            ready = await post(client, prep_route + '/status', parent_ref)
            assert ready['state'] == 'ready'
            parent = prep.store.get('owner', plan['operation_id'])
            parent_root = tmp_path / ready['receipt']['simulation_id']
            original = {pin['name']: (parent_root / pin['name']).read_bytes() for pin in ready['receipt']['files']}
            calls = (len(chat.calls), transport.calls)
            seed = payload['options']['seed']
            declaration = {**parent_ref, 'idempotency_key': str(uuid4()),
                           'seeds': [(seed + 1) % 2**32, (seed + 2) % 2**32]}
            route = prep_route + '/seed_ensemble'
            issue = prep.seed_ensemble
            stage = 'before_host'
            detail = ()
            exception_names = {
                'AttributeError', 'KeyError', 'NameError', 'OSError', 'PermissionError',
                'PreparationAuthorityError', 'PreparationError', 'TypeError', 'ValueError',
            }
            source_functions = {
                'seed_ensemble', '_seed_variants', '_seed_variant', '_publish_seed_alternate',
                'issue_seed_ensemble', '_lock_settled_seed_donor', 'publish',
                '_artifacts', 'validate_result', 'seed_ensemble_ids',
            }

            def observe_first_issue(payload):
                nonlocal stage, detail
                stage = 'host_entered'
                try:
                    value = issue(payload)
                except Exception as error:
                    cause = error.__cause__ or error.__context__ or error
                    frame = cause.__traceback__
                    while frame is not None and frame.tb_next is not None:
                        frame = frame.tb_next
                    kind = type(cause).__name__
                    function = frame.tb_frame.f_code.co_name if frame is not None else None
                    detail = (
                        kind if kind in exception_names else 'other',
                        function if function in source_functions else 'other',
                        frame.tb_lineno if function in source_functions else None,
                    )
                    raise
                stage = 'host_returned'
                return value

            with monkeypatch.context() as observation:
                observation.setattr(prep, 'seed_ensemble', observe_first_issue)
                try:
                    pair = await post(client, route, declaration)
                except AssertionError as error:
                    raise AssertionError(f'First seed ensemble issue: {stage}, {detail}') from error
            assert pair['state'] == 'ready' and [member['seed'] for member in pair['members']] == declaration['seeds']
            assert (len(chat.calls), transport.calls) == calls
            await post(client, route, {**declaration, 'seeds': declaration['seeds'][::-1]},
                       status=409, code='conflict')
            plans = []
            for member in pair['members']:
                preparation = {key: member[key] for key in ('operation_id', 'plan_sha256')}
                launch = {'schema_version': 1, 'launch_id': member['launch_id'], 'preparation': preparation}
                dto = await post(client, f'{launch_route}/plan/{graph}', launch)
                assert dto['request']['seed'] == member['seed']
                assert dto['request']['artifact_sha256'] == member['receipt']['artifact_sha256']
                row = prep.store.get('owner', member['operation_id'], member['plan_sha256'])
                assert row.state == 'ready' and row.receipt == member['receipt']
                assert row.attempt_id is row.budget_attempt_id is None and not row.model_calls_started
                plans.append(dto)

            await post(client, f'{launch_route}/start/{graph}', reference(plans[1]), status=503, code='busy')
            with factory() as connection:
                reserved = connection.execute(
                    'SELECT operation_id FROM mf_execution.reservations WHERE account_id=%s', (host.account_id,),
                ).fetchall()
            assert reserved == [(parent.operation_id,)] and not supervisors

            children = []
            for dto, member in zip(plans, pair['members'], strict=True):
                ref = reference(dto)
                await post(client, f'{launch_route}/start/{graph}', ref)
                row = host.store.get('owner', member['launch_id'])
                launched.append(row.request)
                receipt = await asyncio.wait_for(native.result(row.request, NativeWorkflowRef(**row.workflow)), 180)
                assert receipt.outcome == 'completed'
                local = await asyncio.wait_for(native.retry_cleanup(row.request), 20)
                assert not local.cleanup_pending and not local.owner_thread_alive
                final = await post(client, f'{launch_route}/status/{graph}', ref)
                record = NativeRunStore(factory).get('owner', row.run_id)
                assert final['state'] == 'completed' and final['receipt'] == record.receipt.to_wire() == receipt.to_wire()
                assert record.child.instance_id == receipt.instance_id
                children.append(record.child.instance_id)
                with factory() as connection:
                    budget = host.budget._row(connection, host.account_id, row.run_id)
                assert budget.state.value == 'settled' and budget.attempt_id == row.budget_attempt_id
                assert type(budget.receipt) is NativeBudgetReceipt
                assert budget.receipt.launch_sha256 == row.launch_sha256 and budget.receipt.native_receipt == receipt
                driver = supervisors[row.run_id].coordinator.driver
                assert driver._closed and driver._owned is None
                root = tmp_path / member['receipt']['simulation_id']
                assert (root / '.native_prepared_start_claim').is_file()
                assert all((root / (platform + '_simulation.db')).is_file() for platform in row.request.platforms)
            assert len(set(children)) == 2
            assert len({ready['receipt']['simulation_id'], *(member['receipt']['simulation_id']
                                                              for member in pair['members'])}) == 3
            assert not (parent_root / '.native_prepared_start_claim').exists()

            reopened = type(prep)(
                settings=prep.settings, connection_factory=factory, read_facade=prep.reader,
                artifact_root=prep.root, account_id=prep.account_id,
            )
            recovered_host = launch_host(reopened, factory)
            recovered_host.attach_temporal(native, temporal_bridge(native, loop))
            recovered = http_client(reopened, recovered_host)
            assert await post(recovered, route, declaration) == pair
            for dto in plans:
                replay = await post(recovered, f'{launch_route}/start/{graph}', reference(dto))
                assert replay['state'] == 'completed'
            assert len(supervisors) == 2 and prep.store.get('owner', parent.operation_id) == parent
            assert {name: (parent_root / name).read_bytes() for name in original} == original
    finally:
        for supervisor in supervisors.values():
            assert await asyncio.to_thread(supervisor.close, 20)
        for native_request in launched:
            local = await asyncio.wait_for(native.retry_cleanup(native_request), 20)
            assert not local.cleanup_pending and not local.owner_thread_alive


@pytest.mark.asyncio
async def test_protected_round_limit_pair_preserves_missing_member_and_shared_cap(factory, tmp_path, monkeypatch):
    from dataclasses import replace
    from importlib.metadata import version
    import os
    from pathlib import Path
    import sys

    from app.services.durable_native_launch_host import DurableNativeLaunchHost
    from app.services.native_experiment_contracts import ExperimentCohort, ExperimentMember, RecordingPin, canonical
    from app.services.native_experiment_http_client import catalog, comparison
    from app.services.native_launch_models import BoundedNativeModelFactory
    from app.services.native_recording_contracts import RecordingAnchors
    from app.services.native_recordings import capture_recording
    from nexaweave_execution.native_run_contracts import RunState
    from psycopg.conninfo import conninfo_to_dict
    from test_connected_preparation_native_launch import CheckpointConnectedChat, _interview_twitter_backends
    from test_durable_native_launch import LIMITS
    from test_preparation_store import configuration_reference

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('NEXAWEAVE_APP_MODE', 'research_local')
    monkeypatch.delenv('FLASK_HOST', raising=False)
    monkeypatch.delenv('NEXAWEAVE_ALLOWED_ORIGINS', raising=False)
    migrate_all(factory)
    loop = asyncio.get_running_loop()
    temporal = await loopback_client()
    prep, _, retained, _, _, _ = real_host(factory, tmp_path, cap=16, chat=CheckpointConnectedChat())
    prep_worker = TemporalPreparationHost(
        client=temporal, task_queue='mf-round-limit-prep-' + uuid4().hex,
        trusted_host=prep, allow_dispatch=lambda: True,
    )
    prep.scheduler = prep_worker.scheduler_for(loop)
    model = BoundedNativeModelFactory(('twitter',), dict(LIMITS), _interview_twitter_backends,
                                      cooperative_transport=True, transport_timeout_seconds=1)

    def native_host(preparation, *, interview_gated=False):
        return DurableNativeLaunchHost(
            preparation_host=preparation, connection_factory=factory, runtime_sha256='c' * 64,
            model_label='scripted', limits=LIMITS, model_factory=model, account_id=prep.account_id,
            ceiling_microusd=4, authorize=lambda: True,
            audited_scripted_interview='PRIVATE_TWITTER_ANSWER_25d8' if interview_gated else None,
        )

    host = native_host(prep)
    # The existing audited interview gate holds the one-round child after GO.
    # The test cancels it through the real route without submitting an interview.
    gate = native_host(prep, interview_gated=True)
    supervisors, cancelled_children, launched = {}, {}, []

    def construct(native_request):
        stopping = native_request.max_rounds == 1
        supervisor = (gate if stopping else host).supervisor_factory(native_request)
        assert native_request.run_id not in supervisors
        supervisors[native_request.run_id] = supervisor
        if stopping:
            driver = supervisor.coordinator.driver
            genuine_cancel = driver.cancel

            def cancel(req, attempt, child):
                owned = driver._owned
                assert owned is not None and owned.request == req and owned.attempt == attempt
                assert owned.child == child and owned.sent_go and owned.process.is_alive()
                result = genuine_cancel(req, attempt, child)
                assert result.status == 'cancelled' and not owned.process.is_alive()
                assert owned.process.exitcode is not None and req.run_id not in cancelled_children
                cancelled_children[req.run_id] = owned, result.receipt
                return result

            driver.cancel = cancel
        return supervisor

    native = TemporalNativeHost(
        client=temporal, task_queue='mf-round-limit-native-' + uuid4().hex, trusted_principal='owner',
        supervisor_factory=construct, allow_dispatch=lambda: True,
    )
    bridge = temporal_bridge(native, loop)
    host.attach_temporal(native, bridge)
    gate.attach_temporal(native, bridge)
    monkeypatch.setattr(ReadHostSettings, 'from_config', classmethod(lambda cls, config: prep.settings))
    graph = prep.display_graph_id
    headers = {'Authorization': 'Bearer ' + prep.settings.token}
    deadline = monotonic() + 300

    def remaining(limit):
        seconds = min(limit, deadline - monotonic() - 20)
        assert seconds > 0, 'round-limit witness reached its cleanup reserve'
        return seconds

    def http_client(preparation, launch):
        return create_app(
            preparation_facade=KnowledgePreparationFacade(prep.settings, host=preparation),
            native_launch_facade=NativeLaunchFacade(prep.settings, host=launch),
        ).test_client()

    async def post(client, route, payload):
        response = await asyncio.wait_for(
            asyncio.to_thread(client.post, route, json=payload, headers=headers), remaining(30),
        )
        assert response.status_code == 200 and response.headers['Cache-Control'] == 'no-store'
        assert response.json['success'] is True
        return response.json['data']

    def reservations():
        with factory() as connection:
            return {row[0] for row in connection.execute(
                'SELECT operation_id FROM mf_execution.reservations WHERE account_id=%s', (host.account_id,),
            ).fetchall()}

    client = http_client(prep, host)
    native_clients = {1: http_client(prep, gate), 2: client}
    prep_route = f'/api/preparation/{graph}'
    members, ready_rows, dispositions = [], [], []
    template = request(retained)['options']
    template.update(platforms=['twitter'], types=['Person', 'Organization'], max_agents=2)
    try:
        async with prep_worker.worker(), native.worker():
            for rounds in (1, 2):
                payload = request(retained)
                payload['operation_id'] = str(uuid4())
                payload['options'] = dict(template, max_rounds=rounds)
                plan = await post(client, prep_route + '/plan', payload)
                preparation = preparation_reference(plan)
                await post(client, prep_route + '/start', preparation)
                row = prep.store.get('owner', plan['operation_id'])
                await asyncio.wait_for(temporal.get_workflow_handle(row.dispatch.workflow_id).result(), remaining(60))
                ready = await post(client, prep_route + '/status', preparation)
                assert ready['state'] == 'ready' and ready['options'] == payload['options']
                assert ready['scope'] == host.scope_dto and len(ready['actors']) == 2
                assert not ready['simulation_executed']
                root = prep.root / ready['receipt']['simulation_id']
                pin, = [pin for pin in ready['receipt']['files'] if pin['name'] == 'simulation_config.json']
                raw = (root / pin['name']).read_bytes()
                assert (len(raw), sha256(raw).hexdigest()) == (pin['size'], pin['sha256'])
                config = json.loads(raw)
                selector = configuration_reference(ready)
                readback = await post(client, prep_route + '/configuration', selector)
                assert {key: readback[key] for key in selector} == selector
                assert readback['display_graph_id'] == graph and readback['scope'] == ready['scope']
                assert readback['project_revision'] == ready['project_revision']
                launch_reference = {key: preparation[key] for key in ('operation_id', 'plan_sha256')}
                launch = {'schema_version': 1, 'launch_id': str(uuid4()), 'preparation': launch_reference}
                dto = await post(native_clients[rounds], f'/api/native-launch/plan/{graph}', launch)
                assert dto['request']['max_rounds'] == rounds and dto['request']['seed'] == template['seed']
                assert dto['request']['artifact_sha256'] == ready['receipt']['artifact_sha256']
                assert dto['preparation']['artifact_sha256'] == ready['receipt']['artifact_sha256']
                assert readback['effective_controls'] == {
                    key: dto['request'][key] for key in ('platforms', 'seed', 'max_rounds')
                }
                assert len(config['agent_configs']) == 2
                ready_rows.append((row.operation_id, ready, config))
                members.append((dto, root, raw))

            assert ready_rows[0][1]['project_revision'] == ready_rows[1][1]['project_revision']
            assert ready_rows[0][1]['actors'] == ready_rows[1][1]['actors']
            for field in ('agent_configs', 'time_config', 'event_config', 'llm_model', 'llm_base_url'):
                assert ready_rows[0][2][field] == ready_rows[1][2][field]
            preparation_ids = {row[0] for row in ready_rows}
            assert len(preparation_ids) == 2 and reservations() == preparation_ids and not supervisors

            # Complete the two-round member first. Cohort order stays (1, 2).
            for rounds in (2, 1):
                dto, root, _ = members[rounds - 1]
                ref = reference(dto)
                native_client = native_clients[rounds]
                await post(native_client, f'/api/native-launch/start/{graph}', ref)
                row = host.store.get('owner', ref['launch_id'])
                assert row.request.max_rounds == rounds
                assert row.request.project_revision == ready_rows[rounds - 1][1]['project_revision']
                assert row.dispatch_claimed and row.workflow is not None and row.budget_attempt_id is not None
                launched.append(row.request)
                if rounds == 1:
                    until = monotonic() + remaining(120)
                    while row.run_id not in supervisors or not supervisors[row.run_id].interview_ready:
                        assert monotonic() < until, 'one-round native child did not reach its after-GO gate'
                        await asyncio.sleep(0.05)
                    active = NativeRunStore(factory).get('owner', row.run_id)
                    assert active.state == RunState.running and active.request == row.request
                    assert active.attempt_id is not None and active.child is not None and active.receipt is None
                    assert not active.cancel_requested
                    cancel = await post(native_client, f'/api/native-launch/cancel/{graph}', ref)
                    assert cancel['cancel_requested']
                expected = 'completed' if rounds == 2 else 'cancelled'
                receipt = await asyncio.wait_for(native.result(row.request, NativeWorkflowRef(**row.workflow)), remaining(150))
                assert receipt.outcome == expected and receipt.request_fingerprint == row.request.fingerprint
                local = await asyncio.wait_for(native.retry_cleanup(row.request), remaining(20))
                assert not local.cleanup_pending and not local.owner_thread_alive
                saved = NativeRunStore(factory).get('owner', row.run_id)
                final = await post(native_client, f'/api/native-launch/status/{graph}', ref)
                assert saved.state == RunState(expected) and saved.receipt == receipt
                assert saved.request == row.request and saved.child.instance_id == receipt.instance_id
                assert final['state'] == expected and final['receipt'] == receipt.to_wire()
                assert final['cleanup'] == {'known': True, 'pending': False, 'owner_thread_alive': False}
                settled = host.store.get('owner', row.run_id)
                assert settled.state == expected and settled.receipt == receipt.to_wire()
                assert settled.budget_attempt_id == row.budget_attempt_id
                if rounds == 2:
                    events = [json.loads(line) for line in (root / 'twitter/actions.jsonl').read_text(encoding='utf-8').splitlines()]
                    # Round zero records setup before the counted model rounds.
                    for marker in ('round_start', 'round_end'):
                        assert [event['round'] for event in events if event.get('event_type') == marker] == [0, 1, 2]
                else:
                    assert saved.cancel_requested and saved.child == active.child and saved.attempt_id == active.attempt_id
                    owned, reaped = cancelled_children[row.run_id]
                    assert owned.child == saved.child and reaped == receipt
                    assert owned.pipe.closed and not owned.reader.thread.is_alive()
                    assert owned.private_pipe.closed and not owned.private_reader.thread.is_alive()
                driver = supervisors[row.run_id].coordinator.driver
                assert driver._closed and driver._owned is None
                with factory() as connection:
                    budget = host.budget._row(connection, host.account_id, row.run_id)
                assert budget.state.value == 'settled' and budget.attempt_id == row.budget_attempt_id
                assert type(budget.receipt) is NativeBudgetReceipt
                assert budget.receipt.attempt_id == budget.attempt_id
                assert budget.receipt.launch_sha256 == dto['launch_sha256'] == row.launch_sha256
                assert budget.receipt.native_receipt == receipt
                dispositions.insert(0, (expected, row.run_id, ref, final, budget))

            assert [member[0] for member in dispositions] == ['cancelled', 'completed']
            run_ids = {member[1] for member in dispositions}
            assert len(run_ids) == len(supervisors) == 2 and len(cancelled_children) == 1
            assert len({member[4].attempt_id for member in dispositions}) == 2
            assert reservations() == preparation_ids | run_ids
            assert host.budget.status('owner', host.account_id).accounted_ceiling_microusd == 16
            reopened = type(prep)(settings=prep.settings, connection_factory=factory, read_facade=prep.reader,
                                  artifact_root=prep.root, account_id=prep.account_id)
            recovered_clients = {}
            for rounds in (1, 2):
                recovered_host = native_host(reopened, interview_gated=rounds == 1)
                recovered_host.attach_temporal(native, bridge)
                recovered_clients[rounds] = http_client(reopened, recovered_host)
            for rounds, (expected, run_id, ref, final, budget) in enumerate(dispositions, start=1):
                replay = await post(recovered_clients[rounds], f'/api/native-launch/start/{graph}', ref)
                assert replay['state'] == expected and replay['receipt'] == final['receipt']
                with factory() as connection:
                    assert host.budget._row(connection, host.account_id, run_id) == budget
            assert reservations() == preparation_ids | run_ids and set(supervisors) == run_ids
            for (operation, ready, _), (_, root, raw) in zip(ready_rows, members, strict=True):
                assert (root / 'simulation_config.json').read_bytes() == raw
                assert reopened.store.get('owner', operation).receipt == ready['receipt']
    finally:
        for supervisor in supervisors.values():
            assert await asyncio.to_thread(supervisor.close, 20)
        for native_request in launched:
            local = await asyncio.wait_for(native.retry_cleanup(native_request), 20)
            assert not local.cleanup_pending and not local.owner_thread_alive

    store = NativeRunStore(factory)
    ordered_run_ids = [run_id for _, run_id, _, _, _ in dispositions]
    records = [store.get('owner', run_id) for run_id in ordered_run_ids]
    cancelled, completed = records
    assert [record.state for record in records] == [RunState.cancelled, RunState.completed]
    complete_request = completed.request
    _, completed_root, _ = members[1]
    bundle = tmp_path / 'round-limit-completed-recording'
    anchors = RecordingAnchors(graph, complete_request.simulation_id, str(complete_request.run_id),
                               'round-limit-completed', str(complete_request.project_id),
                               complete_request.project_revision)
    recording_revision = capture_recording(
        completed_root, bundle, anchors=anchors, platforms=complete_request.platforms,
        closed_run_confirmed=True, runtime_versions={'oasis': version('camel-oasis'), 'camel': version('camel-ai')},
        runtime_sha256=complete_request.runtime_sha256,
    )
    cohort = ExperimentCohort('owner', (
        ExperimentMember('round-limit-1', 'One round', 'round-limit', cancelled.request),
        ExperimentMember('round-limit-2', 'Two rounds', 'round-limit', complete_request,
                         RecordingPin(str(bundle), recording_revision, anchors)),
    ))
    manifest = tmp_path / 'round-limit-cohort.json'
    manifest_bytes = canonical(cohort.wire())
    manifest.write_bytes(manifest_bytes)
    manifest_sha256 = sha256(manifest_bytes).hexdigest()
    assert manifest_sha256 == cohort.digest
    member_ids = [member.member_id for member in cohort.members]
    selection = {'version': 1, 'title': 'Round limit sensitivity', 'member_ids': member_ids}

    pg = conninfo_to_dict(os.environ['PROJECT_STORE_POSTGRES_TEST_DSN'])
    environment = {f'KNOWLEDGE_PG_{key}': pg[field] for key, field in (
        ('HOST', 'host'), ('PORT', 'port'), ('DATABASE', 'dbname'), ('USER', 'user'), ('PASSWORD', 'password'),
    )}
    # The native launch qualification supplies an installed interpreter. The
    # public facade starts its own isolated PG-only child with that executable.
    experiment_settings = replace(prep.settings, python=str(Path(sys.executable).absolute()),
                                  child_environment=environment)
    with monkeypatch.context() as experiment:
        experiment.setenv('KNOWLEDGE_EXPERIMENT_MANIFEST', str(manifest))
        experiment.setenv('KNOWLEDGE_EXPERIMENT_MANIFEST_SHA256', manifest_sha256)
        experiment.setattr(ReadHostSettings, 'from_config', classmethod(lambda cls, config: experiment_settings))
        with create_app().test_client() as experiment_client:
            result = experiment_client.get('/api/experiments/catalog', headers=headers)
            assert result.status_code == 200 and result.json['success'] is True
            cat = catalog(result.json['data'], prep.scope_dto['project_id'])
            result = experiment_client.post('/api/experiments/compare', headers=headers, json=selection)
            assert result.status_code == 200 and result.json['success'] is True
            assert result.headers['Cache-Control'] == 'no-store'
            observed = comparison(result.json['data'], cat, selection)
        with create_app().test_client() as replay_client:
            replay = replay_client.post('/api/experiments/compare', headers=headers, json=selection)
            assert replay.status_code == 200 and replay.json['success'] is True
            replayed = comparison(replay.json['data'], cat, selection)

    assert cat['cohort_manifest_digest'] == observed['cohort_manifest_digest'] == manifest_sha256
    assert [(m['member_id'], m['run_id'], m['max_rounds'], m['state']) for m in cat['members']] == [
        (member_id, str(record.request.run_id), rounds, str(record.state))
        for rounds, (member_id, record) in enumerate(zip(member_ids, records, strict=True), start=1)
    ]
    missing, successful = observed['members']
    assert missing['disposition'] == 'cancelled' and missing['cancel_requested']
    assert missing['metrics'] is None and missing['recording'] is None
    assert successful['disposition'] == 'successful'
    assert successful['recording']['recording_revision'] == recording_revision
    action_total = sum('action_type' in event and 'event_type' not in event for event in events)
    assert successful['metrics']['twitter']['logged_action_total'] == action_total
    assert observed['accounting'] == dict(successful=1, failed=0, pending=0, cancelled=1, uncertain=0)
    distribution, = observed['distributions']
    assert distribution['case_label'] == 'round-limit' and distribution['platform'] == 'twitter'
    total = distribution['metrics']['logged_action_total']
    assert (total['sample_count'], total['missing_count'], total['min'], total['max']) == (1, 1, action_total, action_total)
    for key in ('cohort_manifest_digest', 'native_result_digest', 'public_projection_digest'):
        assert replayed[key] == observed[key]
    assert replayed == observed and manifest.read_bytes() == manifest_bytes
    assert [store.get('owner', run_id) for run_id in ordered_run_ids] == records
    assert reservations() == preparation_ids | run_ids
