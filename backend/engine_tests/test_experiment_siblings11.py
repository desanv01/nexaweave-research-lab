"""Installed, loopback-only sibling runs with independent native and graph readback."""
import asyncio
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest

from app import create_app
from app.services.durable_native_launch_host import DurableNativeLaunchHost
from app.services.knowledge_preparation_facade import KnowledgePreparationFacade
from app.services.knowledge_read_facade import ReadHostSettings
from app.services.native_launch_facade import NativeLaunchFacade
from app.services.native_launch_models import BoundedNativeModelFactory
from app.services.native_observations_facade import NativeObservationsFacade
from app.services.native_observations_host import NativeObservationsHost
from app.services.run_activity import ActivityService
from native_reddit_checkpoint_fixture import _COMMENT_TICK, _rows
from native_twitter_fork_witness import assert_fresh_child_identity
from nexaweave_execution.activity_journal import migrate
from nexaweave_execution.temporal_native_host import TemporalNativeHost
from nexaweave_execution.temporal_preparation_host import TemporalPreparationHost
from nexaweave_knowledge.contracts import Layer
from test_connected_preparation_native_launch import (
    CheckpointConnectedChat, RichConnectedChat, _interview_twitter_backends,
)
from test_durable_native_launch import LIMITS, scripted_native_backends
from test_interventions11 import _paired_suffix
from test_native_launch_api import reference
from test_native_launch_store import declaration, factory, migrate_all
from test_native_round_capture import _native_rows
from test_preparation_store import real_host, reference as preparation_reference, request
from test_protected_reddit_checkpoint import _reddit_backends
from test_source_ingestion_http_integration import neo_scope
from test_temporal_connected_launch import loopback_client, temporal_bridge


pytestmark = [pytest.mark.postgres, pytest.mark.native_launch_engine, pytest.mark.asyncio]
COMMENT = 'Which Riverside shifts are confirmed?'


class PairedChat(CheckpointConnectedChat):
    """Only actor zero is eligible at the cut. The seed posts retain both speakers."""

    def create(self, **kwargs):
        answer = super().create(**kwargs)
        message = answer.choices[0].message
        payload = json.loads(message.content)
        if 'agent_configs' in payload:
            for actor in payload['agent_configs']:
                actor['active_hours'] = [0, 1, 2] if actor['agent_id'] == 0 else [3]
        if 'total_simulation_hours' in payload:
            payload.update(total_simulation_hours=3, peak_hours=[0, 1, 2])
        message.content = json.dumps(payload, ensure_ascii=False)
        return answer


def _digest(value):
    return sha256(json.dumps(value, allow_nan=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _inventory(*roots):
    return {p: (p.stat().st_size, sha256(p.read_bytes()).hexdigest())
            for root in roots for p in root.rglob('*') if p.is_file()}


def _graph(driver, group, journal, req, scope):
    """Read Neo4j directly, including the exact occurrence and directed native effects."""
    before = journal.page(req, 0, 50)
    count = before['latest']
    assert 0 < count <= 50 and before['coverage']['pending'] == count
    assert journal.project(req, scope, driver) == count
    assert journal.project(req, scope, driver) == 0
    rows, _, _ = driver.execute_query(
        'MATCH (r:NexaActivityReceipt {group_id:$group}), (e:Episodic {group_id:$group}) '
        'WHERE r.uuid=e.uuid RETURN properties(r) AS marker, properties(e) AS episode ORDER BY r.seq',
        group=group.group_id, routing_='r')
    assert len(rows) == count
    expected = []
    for row, event in zip(rows, before['events'], strict=True):
        marker, episode = row['marker'], row['episode']
        assert json.loads(marker['scope_json']) == group.model_dump(mode='json')
        assert marker['request_sha256'] == req.fingerprint and marker['status'] == 'complete'
        for key in ('seq', 'platform_index', 'sha256', 'platform'):
            assert marker[key] == event[key]
        assert marker['operation_id'] == episode['operation_id'] == event['event_id']
        assert episode['created_at'] == event['recorded_at']
        body = {k: event[k] for k in ('actor_id', 'kind', 'round', 'platform', 'action',
                                      'outcome', 'native_id', 'simulated_minutes', 'data')}
        assert json.loads(episode['content']) == body
        if event['outcome'] != 'committed' or event['data'].get('inherited'):
            continue
        data, operation = event['data'], event['event_id']
        actor = event['actor_id']
        if event['action'] == 'CREATE_COMMENT':
            expected.extend([(operation, actor, 'AUTHORED', data['comment_id']),
                             (operation, data['comment_id'], 'COMMENT_ON', data['post_id'])])
        else:
            assert event['action'] == 'CREATE_POST'
            relation = {'seed': 'SEEDED', 'transfer': 'DELIVERED', 'action': 'AUTHORED'}[event['kind']]
            if actor is not None:
                expected.append((operation, actor, relation, data['post_id']))
            if event['kind'] == 'transfer':
                expected.append((operation, data['post_id'], 'TRANSFERRED_FROM',
                                 data.get('source_object_id', data.get('source_post_id'))))
    edges, _, _ = driver.execute_query(
        "MATCH (a)-[r:RELATES_TO {group_id:$group}]->(b) WHERE r.name <> 'RECORDED_ACTIVITY' "
        "RETURN r.operation_id,a.native_id,r.name,b.native_id", group=group.group_id, routing_='r')
    assert sorted(map(tuple, edges)) == sorted(expected)
    return before['events']


def _lane(folder, version, platform, capture):
    """Derive occurrences from unmodified JSONL lines or a direct read-only SQL query."""
    if version == 5:
        db = folder / (platform + '.sqlite3' if capture else platform + '_simulation.db')
        log = folder / (platform + '.jsonl') if capture else folder / platform / 'actions.jsonl'
    else:
        db, log = folder / 'native.sqlite3', folder / 'actions.jsonl'
    inventory = dict(database_sha256=sha256(db.read_bytes()).hexdigest())
    events = []
    if version == 4:
        for i, (cursor, actor, action, data, tick) in enumerate(_rows(db)[3]):
            item = dict(index=i, trace_id=cursor, actor_id=actor, action=action,
                        simulated_at=tick, data={} if action == 'sign_up' else data)
            events.append(dict(index=i, platform=platform, record=item, actor_id=actor, kind=action.upper(),
                               round=int(action == 'create_comment'), sha256=_digest(item),
                               success=None if action == 'sign_up' else True))
    else:
        raw = log.read_bytes()
        inventory['log_sha256'] = sha256(raw).hexdigest()
        for i, line in enumerate(raw.splitlines()):
            item = json.loads(line)
            events.append(dict(index=i, platform=platform, record=item, actor_id=item.get('agent_id'),
                               kind=item.get('event_type', item.get('action_type')), round=item.get('round'),
                               success=item.get('success'), sha256=sha256(line).hexdigest()))
    return inventory, events


def _assert_change(version, capture, control, fork, target, cut, live, receipt):
    if version == 5:
        _paired_suffix(capture, control, fork, cut, cut + 1, target, 0, live, False)
        assert receipt['natural_selection'] == [0] and receipt['effective_selection'] == []
        return
    db, ordinary, altered = (folder / 'native.sqlite3' for folder in (capture, control, fork))
    assert not any(a.samefile(b) for a, b in ((db, ordinary), (db, altered), (ordinary, altered)))
    if version == 4:
        users, posts, comments, trace, _ = _rows(db)
        assert not comments and len(trace) == 3
        for path, actor in ((ordinary, 1), (altered, 0)):
            rows = _rows(path)
            assert rows[:2] == (users, posts) and rows[3][:-1] == trace
            assert rows[2] == [(1, 1, actor, COMMENT, _COMMENT_TICK)]
            assert rows[3][-1] == (4, actor, 'create_comment', dict(comment_id=1, content=COMMENT), _COMMENT_TICK)
        natural = 1
    else:
        _, traces, posts, _ = _native_rows(db)
        suffix = []
        for path in (ordinary, altered):
            _, trace, result, _ = _native_rows(path)
            assert trace[:len(traces)] == traces and result[:-1] == posts
            created, = (r for r in trace[len(traces):] if r[2] == 'create_post')
            assert (created[1], json.loads(created[3])['content'], created[4]) == result[-1][1:]
            suffix.append(result[-1])
        (post_id, natural, text, tick), replacement = suffix
        assert replacement == (post_id, 1 - natural, text, tick)
        assert tick == json.loads((capture / 'manifest.json').read_bytes())['engine_clock']['after_step']
    assert receipt['natural_selection'] == [natural] and receipt['effective_selection'] == [1 - natural]


def _http(host):
    prep = host.preparation
    observations = NativeObservationsHost(launch_host=host)
    client = create_app(
        preparation_facade=KnowledgePreparationFacade(prep.settings, host=prep),
        native_launch_facade=NativeLaunchFacade(prep.settings, host=host),
        native_observations_facade=NativeObservationsFacade(prep.settings, host=observations),
    ).test_client()

    async def post(method, payload, *, error=None, graph=host.display_graph_id):
        if method.startswith('prepare-'):
            path = f"preparation/{graph}/{method.removeprefix('prepare-')}"
        elif method in ('recording', 'compare', 'experiment-report', 'page', 'activity'):
            path = f'native-observations/{method}/{graph}'
        else:
            path = f'native-launch/{method}/{graph}'
        response = await asyncio.wait_for(asyncio.to_thread(
            client.post, '/api/' + path, json=payload,
            headers={'Authorization': 'Bearer ' + prep.settings.token}), 45)
        assert response.headers['Cache-Control'] == 'no-store'
        if error:
            status, code = error
            assert response.status_code == status, (method, response.status_code, response.json.get('error'))
            assert response.json == {'success': False, 'error': {'code': code}}
            return
        assert response.status_code == 200 and response.json['success'], (method, response.json.get('error'))
        return response.json['data']

    return post


async def _read(post, ref):
    events = []
    first = None
    while True:
        page = await post('recording', dict(ref, offset=len(events), limit=7))
        first = first or page
        assert page['revision'] == first['revision'] and page['launch_id'] == ref['launch_id']
        assert page['events'] and len(page['events']) <= 7
        events.extend(page['events'])
        if page['next'] is None:
            break
        assert page['next'] == len(events) < first['total']
    assert len(events) == first['total']
    return dict(first, events=events, next=None)


def _audit_recording(data, folder, version, row, saved, journal, cut):
    manifest = data['manifest']
    assert data['revision'] == _digest(manifest)
    assert data['cut'] == manifest['cut'] == cut
    assert manifest['instance_id'] == str(saved.child.instance_id)
    assert manifest['attempt_id'] == str(saved.attempt_id)
    assert manifest['request_sha256'] == row.request.fingerprint
    assert manifest['native_sha256'] == saved.receipt.evidence_sha256
    assert data['graph']['state'] == 'verified'
    assert data['graph']['verified'] == data['graph']['total'] == data['journal_count'] == len(journal)
    assert manifest['journal_sha256'] == _digest([
        {k: v for k, v in event.items() if k != 'graph_state'} for event in journal])
    assert data['mode'] == row.frozen['identity']['checkpoint']['mode']
    all_events = []
    for platform in row.request.platforms:
        inventory, lane = _lane(folder, version, platform, data['mode'] == 'capture')
        assert inventory.items() <= manifest['inventory'][platform].items()
        actions = [e for e in lane if e['success'] is not None]
        assert data['counts'][platform] == dict(
            actions=len(actions), successes=sum(e['success'] for e in actions),
            failures=sum(not e['success'] for e in actions), actors=len({e['actor_id'] for e in actions}))
        all_events.extend(lane)
    if version == 5:
        def order(e):
            number = e['round']
            if number is None:
                number = -1 if e['kind'] == 'simulation_start' else 99
            return number, e['platform'] == 'reddit', e['index']
        all_events.sort(key=order)
    assert data['events'] == all_events and manifest['event_sha256'] == _digest(all_events)
    changes = [e for e in journal if e['kind'] == 'diagnostic' and 'intervention' in e['data']]
    if row.request.intervention is None:
        assert not changes and data['application'] == 'none' and data['receipt'] is None
    else:
        change, = changes
        assert change['data']['intervention'] == row.request.intervention.to_wire()
        assert data['application'] == 'applied' and data['receipt'] == dict(change, graph_state='verified')


def _assert_comparison(result, parent, control, fork, cut, target, paired, live):
    assert result['digest'] == _digest({k: v for k, v in result.items() if k != 'digest'})
    assert result['application'] == 'applied' and result['receipt'] == fork['receipt']
    assert result['cut'] == cut and result['parent_id'] == parent['launch_id']
    assert (result['control_id'], result['fork_id']) == (control['launch_id'], fork['launch_id'])
    assert result['checkpoint_sha256'] == parent['checkpoint_sha256']
    for source, replay in zip(result['sources'], (parent, control, fork), strict=True):
        assert source['revision'] == replay['revision'] and source['manifest'] == replay['manifest']
        assert source['revision'] in result['markdown']
    diff = result['first_difference']
    assert diff and diff['index'] >= result['prefix_records'][diff['platform']]
    for arm, replay in (('control', control), ('fork', fork)):
        assert diff[arm] == next((e for e in replay['events'] if e['platform'] == diff['platform']
                                  and e['index'] == diff['index']), None)
        assert replay['manifest']['parent_revision'] == parent['revision']
    metrics = {}
    for m in result['metrics']:
        a, b = m['control'], m['fork']
        assert m['delta'] == (None if a is None or b is None else b - a)
        metrics[m['platform'], m['metric']] = (a, b)
    for platform in parent['counts']:
        prefix = [e for e in parent['events'] if e['platform'] == platform]
        assert result['prefix_records'][platform] == len(prefix)
        for replay in (control, fork):
            assert [e for e in replay['events'] if e['platform'] == platform][:len(prefix)] == prefix
        expected = (1, int(not paired or platform != target))
        if paired:
            assert metrics[platform, 'selected'] == expected
            assert metrics[platform, 'transfers'] == (int(live), int(live))
        assert metrics[platform, 'actions'] == tuple(n + int(live) for n in expected)
        assert metrics[platform, 'failures'] == (0, 0)
        assert metrics[platform, 'charged_microusd'] == (None, None)


@pytest.mark.parametrize('case', ['twitter', 'reddit', 'off-twitter', 'off-reddit', 'live-twitter', 'live-reddit'])
async def test_experiment_siblings(factory, tmp_path, monkeypatch, case):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('NEXAWEAVE_APP_MODE', 'research_local')
    monkeypatch.delenv('FLASK_HOST', raising=False)
    monkeypatch.delenv('NEXAWEAVE_ALLOWED_ORIGINS', raising=False)
    migrate_all(factory)
    with factory() as conn:
        migrate(conn)
    paired, live, target = '-' in case, case.startswith('live-'), case.split('-')[-1]
    platforms = ('twitter', 'reddit') if paired else (target,)
    version = 5 if paired else 4 if target == 'reddit' else 2
    cut = (2 if live else 1) if paired else int(version == 2)
    chat = {2: CheckpointConnectedChat, 4: RichConnectedChat, 5: PairedChat}[version]()
    backend = {2: _interview_twitter_backends, 4: _reddit_backends, 5: scripted_native_backends}[version]
    model = BoundedNativeModelFactory(platforms, dict(LIMITS), backend, cooperative_transport=True)
    prep, scope, retained, _, _, transport = real_host(factory, tmp_path, cap=16, chat=chat)
    monkeypatch.setattr(ReadHostSettings, 'from_config', classmethod(lambda cls, config: prep.settings))
    loop = asyncio.get_running_loop()
    temporal = await loopback_client()
    planner = TemporalPreparationHost(client=temporal, task_queue='siblings-prep-' + uuid4().hex,
                                      trusted_host=prep, allow_dispatch=lambda: True)
    prep.scheduler = planner.scheduler_for(loop)

    def connect(*, enabled, driver=None):
        owner = DurableNativeLaunchHost(
            preparation_host=prep, connection_factory=factory, runtime_sha256='c' * 64,
            model_label='scripted siblings', limits=LIMITS, model_factory=model if enabled else None,
            account_id=prep.account_id, ceiling_microusd=4, authorize=lambda: enabled)
        owner.activity = ActivityService(owner, driver)
        return owner

    host = connect(enabled=True)
    supervisors, children = {}, []

    def construct(req):
        assert req.run_id not in supervisors
        supervisors[req.run_id] = host.supervisor_factory(req)
        return supervisors[req.run_id]

    native = TemporalNativeHost(client=temporal, task_queue='siblings-native-' + uuid4().hex,
                                trusted_principal='owner', supervisor_factory=construct, allow_dispatch=lambda: True)
    host.attach_temporal(native, temporal_bridge(native, loop))
    post = _http(host)

    async def run(dto, *, lose_reply=False):
        ref = reference(dto)
        if lose_reply:
            # Lose the scheduler acknowledgement after admission. Recover the
            # existing workflow from history before the second tab sends Start.
            bridge, started = host.temporal_call, []

            def drop(method, req, prior):
                reply = bridge(method, req, prior)
                if method == 'start':
                    started.append(reply)
                    raise ConnectionError('lost scheduler acknowledgement')
                return reply

            with monkeypatch.context() as lost:
                lost.setattr(host, 'temporal_call', drop)
                await post('start', ref, error=(503, 'native_launch_uncertain'))
            recovered = await post('status', ref)
            workflow, = started
            assert recovered['workflow']['temporal_run_id'] == workflow.temporal_run_id
        launch = await post('start', ref)
        row = host.store.get('owner', ref['launch_id'], ref['launch_sha256'])
        assert row.dispatch_claimed and launch['workflow'] == row.workflow
        handle = temporal.get_workflow_handle(row.workflow['workflow_id'])
        await asyncio.wait_for(handle.result(), 120)
        cleanup = await asyncio.wait_for(native.retry_cleanup(row.request), 20)
        assert not cleanup.cleanup_pending and not cleanup.owner_thread_alive
        final = await post('status', ref)
        assert final['state'] == 'completed', (case, dto['checkpoint']['mode'], final['error_code'])
        saved = host.native.get('owner', row.run_id)
        assert saved.request == row.request and saved.receipt.to_wire() == final['receipt']
        assert_fresh_child_identity(saved.child, *children)
        children.append(saved.child)
        driver = supervisors[row.run_id].coordinator.driver
        assert driver._closed and driver._owned is None
        binding = driver._factory
        producer = row.request.source_run_id or row.run_id
        branch = uuid5(NAMESPACE_URL, 'mirofish:native-checkpoint:v1:' + str(producer))
        group = scope.model_copy(update=dict(layer=Layer.simulation, branch_id=branch, run_id=row.run_id))
        with factory() as conn:
            budget = host.budget._row(conn, host.account_id, row.run_id)
            seal = conn.execute('SELECT revision FROM mf_activity.recordings WHERE run_id=%s',
                                (row.run_id,)).fetchone()
        assert budget.state.value == 'settled' and budget.receipt.native_receipt == saved.receipt
        assert seal is not None, (case, dto['checkpoint']['mode'], 'completion did not seal the recording')
        pending = await post('recording', dict(ref, offset=0, limit=1))
        assert pending['graph']['state'] == 'pending' and pending['graph']['verified'] == 0
        assert 'graph_pending' in pending['coverage']
        graph = graphs.enter_context(neo_scope(group))
        host.activity.driver = graph
        events = await asyncio.to_thread(_graph, graph, group, host.activity.journal, row.request, host.scope_dto)
        data = await _read(post, ref)
        assert data['revision'] == pending['revision'] == seal[0]
        if row.request.source_run_id is None:
            folder = Path(binding.checkpoint_dir)
        else:
            folder = Path(binding.output_dir if version != 2 else binding.child_dir)
            page = await post('page', dict(ref, platform=target, offset=0, limit=20))
            assert reference(page['launch']) == ref and page['records']
        _audit_recording(data, folder, version, row, saved, events, cut)
        assert 'partial' not in data['coverage'], data['coverage']
        replay = []
        for start in range(0, len(events), 5):
            page = await post('recording', dict(ref, offset=start, limit=5, stream='journal'))
            assert page['revision'] == data['revision'] and page['total'] == len(events)
            replay.extend(page['events'])
        assert replay == [dict(e, graph_state='verified') for e in events]
        assert (await post('start', ref))['receipt'] == final['receipt']
        return data, folder, binding

    with ExitStack() as graphs:
        async with planner.worker(), native.worker():
            try:
                payload = request(retained)
                opts = payload['options']
                opts.update(platforms=list(platforms), types=['Person', 'Organization'],
                            seed=7, max_agents=2, max_rounds=cut + 1 if paired else 1)
                if paired:
                    opts.update(paired_checkpoint_round=cut, dynamic_bridge=dict(
                        enabled=live, direction='both', events=['CREATE_POST'], actors=None,
                        delay_rounds=1, max_per_round=1, max_hops=2, transform='quote'))
                elif version == 4:
                    payload.update(schema_version=2, source_revisions=[str(retained.source_revision)])
                    opts['reddit_checkpoint'] = dict(
                        comment=COMMENT, seed_post=dict(poster_agent_id=0, content='Five of eight shifts confirmed.'))
                planned = await post('prepare-plan', payload)
                prep_ref = preparation_reference(planned)
                await post('prepare-start', prep_ref)
                owner = prep.store.get('owner', planned['operation_id'])
                await asyncio.wait_for(temporal.get_workflow_handle(owner.dispatch.workflow_id).result(), 60)
                ready = await post('prepare-status', prep_ref)
                assert ready['state'] == 'ready' and len(ready['actors']) == 2
                prepared = prep.root / ready['receipt']['simulation_id']
                originals = _inventory(prepared)
                calls = len(chat.calls), transport.calls

                async def plan(checkpoint):
                    return await post('plan', dict(declaration(planned), schema_version=version, checkpoint=checkpoint))

                capture = await plan(dict(mode='capture'))
                parent, checkpoint, binding = await run(capture)
                assert all(sha256(p.read_bytes()).hexdigest() == pin for p, (_, pin) in originals.items())
                roots = (prepared, checkpoint, Path(binding.lineage_dir if version == 2 else binding.output_dir))
                frozen = _inventory(*roots)
                selector = dict(mode='continue', source_run_id=parent['launch_id'],
                                checkpoint_sha256=parent['checkpoint_sha256'])
                control = await plan(selector)
                normal, baseline, _ = await run(control)
                assert _inventory(*roots) == frozen
                before = _inventory(baseline)
                account = host.budget.status('owner', host.account_id)
                assert account.accounted_ceiling_microusd == 12
                preview = dict(reference(capture), fork_launch_id=str(uuid4()))
                if version != 2:
                    selected = next(e for e in parent['events'] if e['kind'] == 'CREATE_POST'
                                    and e['round'] == cut and e['actor_id'] == 0
                                    and 'propagation' not in e['record'].get('action_args', {}))
                    event = {key: selected[key] for key in ('platform', 'index', 'sha256')}
                    change = dict(kind='replace_commenter_v1', actor_id=0, selected_event=event)
                    if paired:
                        change.update(kind='withhold_turn_v1', platform=target, round=cut + 1)
                    preview['intervention'] = change
                    wrong = dict(change, selected_event=dict(event, sha256='0' * 64))
                    await post('fork-preview', dict(preview, intervention=wrong), error=(409, 'conflict'))
                    invalid = dict(change, round=cut + 2) if paired else dict(change, actor_id=1)
                    await post('fork-preview', dict(preview, intervention=invalid), error=(409, 'conflict'))
                proposal = await post('fork-preview', preview)
                assert proposal['checkpoint']['checkpoint_sha256'] == parent['checkpoint_sha256']
                fork = await post('plan', proposal)
                assert await post('plan', proposal) == fork
                assert host.budget.status('owner', host.account_id) == account and len(supervisors) == 2
                alternate, changed, _ = await run(fork, lose_reply=True)
                assert _inventory(*roots) == frozen and _inventory(baseline) == before
                _assert_change(version, checkpoint, baseline, changed, target, cut, live, alternate['receipt']['data'])
                query = dict(control=reference(control), fork=reference(fork))
                result = await post('compare', query)
                _assert_comparison(result, parent, normal, alternate, cut, target, paired, live)
                assert result['first_decision']['fork'] == alternate['receipt']
                turn = dict(query, digest=result['digest'], language='en', question='summary', parent_revision=None)
                summary = await post('experiment-report', turn)
                assert summary['revision'] == _digest({k: v for k, v in summary.items() if k != 'revision'})
                for question in ('challenge', 'followup'):
                    reply = await post('experiment-report', dict(turn, question=question,
                                                                 parent_revision=summary['revision']))
                    assert reply['parent_revision'] == summary['revision'] and reply['question'] == question
                await post('experiment-report', dict(turn, question='followup', parent_revision='a' * 64),
                           error=(409, 'conflict'))
                settled = host.budget.status('owner', host.account_id)
                assert settled.accounted_ceiling_microusd == 16
                assert settled.reserved_microusd == settled.uncertain_microusd == 0
            finally:
                drained = await asyncio.wait_for(native.drain_retained(15), 20)
                assert drained.complete and drained.admission_closed and not drained.pending_run_ids
                assert drained.retained_count == drained.closed_count

        # No scheduler, model factory or surviving Flask session on the reopened host.
        cold = connect(enabled=False, driver=host.activity.driver)
        read = _http(cold)
        monkeypatch.setenv('NEXAWEAVE_DISABLE_SEALS', '1')
        monkeypatch.setenv('NEXAWEAVE_DISABLE_COMPARISONS', '1')
        reopened = await read('reopen', reference(capture))
        assert reopened['checkpoint_info']['completed_round'] == cut
        assert reopened['checkpoint_info']['prefix_records'] == result['prefix_records']
        for mode, dto, previous in (('capture', capture, parent), ('continuation', control, normal),
                                    ('fork', fork, alternate)):
            ref = reference(reopened[mode])
            assert ref == reference(dto) and not reopened[mode]['authorization']['model_calls_enabled']
            assert await _read(read, ref) == previous
        assert await read('compare', query) == result
        assert await read('experiment-report', turn) == summary
        await read('compare', dict(control=query['fork'], fork=query['control']), error=(409, 'conflict'))
        await read('compare', dict(control=query['fork'], fork=query['fork']), error=(400, 'invalid_request'))
        await read('compare', query, graph='other-project', error=(404, 'not_found'))
        stale = dict(query['fork'], launch_sha256=query['control']['launch_sha256'])
        await read('recording', dict(stale, offset=0, limit=1), error=(409, 'conflict'))
        # Tamper only with the disposable fork. An unrelated sibling remains readable.
        file = changed / (target + '_simulation.db' if paired else 'native.sqlite3')
        original = file.read_bytes()
        try:
            file.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
            await read('compare', query, error=(502, 'evidence_invalid'))
            assert await _read(read, query['control']) == normal
        finally:
            file.write_bytes(original)
        assert await read('compare', query) == result
        assert _inventory(*roots) == frozen and _inventory(baseline) == before
        assert host.budget.status('owner', host.account_id) == settled
        assert (len(chat.calls), transport.calls) == calls and len(supervisors) == len(children) == 3
