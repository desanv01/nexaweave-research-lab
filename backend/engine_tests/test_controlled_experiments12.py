"""Protected Riverside run set with separate SQL/log observations and a cold reader."""
import asyncio
import csv
from contextlib import ExitStack, closing
from dataclasses import replace
from functools import partial
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from types import SimpleNamespace
from uuid import uuid4

import pytest
from werkzeug.serving import make_server

from app.services.durable_native_launch_host import DurableNativeLaunchHost
from app.services.native_launch_models import BoundedNativeModelFactory
from app.services.run_activity import ActivityService
from nexaweave_execution.controlled_store import migrate
from nexaweave_execution.preparation_store import migrate as preparations_migrate
from nexaweave_execution.temporal_native_host import NativeWorkflowRef, TemporalNativeHost
from nexaweave_execution.temporal_preparation_host import TemporalPreparationHost
from nexaweave_knowledge.project_access import resolve
from nexaweave_knowledge.contracts import Layer
from test_connected_experiment11_browser import _api, _serving, _riverside, Assets, Quiet
from test_connected_preparation_native_launch import _interview_twitter_backends
from test_durable_native_launch import LIMITS, scripted_native_backends
from test_native_launch_store import factory, migrate_all
import test_preparation_store as preparations
from test_protected_reddit_checkpoint import _reddit_backends
from test_source_ingestion_http_integration import neo_scope
from test_temporal_connected_launch import loopback_client, temporal_bridge


pytestmark = [pytest.mark.postgres, pytest.mark.native_launch_engine, pytest.mark.asyncio]
ROOT = Path(__file__).resolve().parents[2]


def _observed(directory, platform, population, rounds):
    path = directory / (platform + '_simulation.db')
    if platform == 'twitter':
        with (directory / 'twitter_profiles.csv').open(encoding='utf8', newline='') as stream:
            profiles = [(int(p['user_id']), p['username'], p['description']) for p in csv.DictReader(stream)]
    else:
        profiles = [(p['user_id'], p['username'], p['bio'])
                    for p in json.loads((directory / 'reddit_profiles.json').read_bytes())]
    agents = json.loads((directory / 'simulation_config.json').read_bytes())['agent_configs']
    assert [p['agent_id'] for p in agents] == list(range(population))
    assert len({p['entity_uuid'] for p in agents}) == population
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        rows = db.execute('SELECT agent_id,name,bio FROM user ORDER BY agent_id').fetchall()
        assert rows == profiles and len(profiles) == population
        assert db.execute('SELECT count(*) FROM trace').fetchone()[0] >= population
    logs = [json.loads(line) for line in (directory / platform / 'actions.jsonl').read_bytes().splitlines()]
    assert [e['round'] for e in logs if e.get('event_type') == 'round_end'] == list(range(rounds + 1))
    return sum(1 for e in logs if e.get('round', 0) and 'action_type' in e
               and 'propagation' not in e['action_args'] and 'seed_transfer' not in e['action_args'])


async def _browser(app, token, site, graph, key, phase, digest):
    safe = {k: v for k, v in os.environ.items() if k.upper() in {
        'PATH', 'PATHEXT', 'TEMP', 'TMP', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'APPDATA', 'LOCALAPPDATA',
        'USERPROFILE', 'NEXAWEAVE_EXPERIMENT_CHROMIUM', 'PLAYWRIGHT_BROWSERS_PATH'}}
    with _serving(make_server('127.0.0.1', 0, app, threaded=True, request_handler=Quiet)) as origin:
        data = dict(site=site, origin=origin, token=token, graph=graph, experiment_id=key, phase=phase,
                    digest=digest)
        result = await asyncio.to_thread(subprocess.run, ['node', 'tests/research-browser-controlled.mjs'],
            cwd=ROOT / 'frontend', env=safe, input=json.dumps(data).encode(), capture_output=True, timeout=300)
    if result.returncode:
        pytest.fail(result.stderr.replace(token.encode(), b'[private]')[-1500:].decode('utf8', 'replace'))
    proof = json.loads(result.stdout)
    assert proof['phase'] == phase and proof['closed'] is True and proof['digest'] == digest
    print('controlled-browser', json.dumps(proof), flush=True)
    return proof['swap']


@pytest.mark.parametrize('case', ['twitter', 'reddit', 'paired', 'live', 'seeds', 'horizon'])
async def test_controlled_experiment(factory, tmp_path, monkeypatch, case):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('NEXAWEAVE_APP_MODE', 'research_local')
    monkeypatch.delenv('KNOWLEDGE_EXPERIMENT_MANIFEST', raising=False)
    monkeypatch.delenv('KNOWLEDGE_EXPERIMENT_MANIFEST_SHA256', raising=False)
    migrate_all(factory)
    for _ in range(2):
        with factory() as db:
            preparations_migrate(db, controlled_variants=True)
            migrate(db)
    platforms = (case,) if case in ('twitter', 'reddit') else ('twitter', 'reddit')
    original = preparations.real_host
    monkeypatch.setattr(preparations, 'real_host', lambda *a, **kw: original(*a, **dict(kw, cap=48)))
    prep, scope, chat, payload = _riverside(factory, tmp_path, monkeypatch)
    opts = payload['options']
    opts.update(seed=7, platforms=list(platforms))
    if case != 'live':
        opts.pop('paired_checkpoint_round')
        opts.pop('dynamic_bridge')
    adapter = {'twitter': _interview_twitter_backends, 'reddit': _reddit_backends}.get(case, scripted_native_backends)
    model = BoundedNativeModelFactory(platforms, dict(LIMITS), adapter, cooperative_transport=True)

    def connect(enabled, driver=None):
        host = DurableNativeLaunchHost(preparation_host=prep, connection_factory=factory,
            runtime_sha256='c' * 64, model_label='scripted', limits=LIMITS,
            model_factory=model if enabled else None, account_id=prep.account_id,
            ceiling_microusd=4, authorize=lambda: enabled)
        host.activity = ActivityService(host, driver)
        return host

    host = connect(True)
    host.activity.journal.migrate()
    temporal, loop = await loopback_client(), asyncio.get_running_loop()
    planner = TemporalPreparationHost(client=temporal, task_queue='roster-prep-' + uuid4().hex,
                                      trusted_host=prep, allow_dispatch=lambda: True)
    prep.scheduler = planner.scheduler_for(loop)
    owners = {}

    def construct(req):
        assert req.run_id not in owners
        owners[req.run_id] = host.supervisor_factory(req)
        return owners[req.run_id]

    native = TemporalNativeHost(client=temporal, task_queue='roster-native-' + uuid4().hex,
                                trusted_principal='owner', supervisor_factory=construct, allow_dispatch=lambda: True)
    host.attach_temporal(native, temporal_bridge(native, loop))
    graph = prep.display_graph_id
    route = '/api/native-launch/experiments/' + graph
    key = str(uuid4())

    async def post(value, path=route, error=None):
        reply = await asyncio.to_thread(app.test_client().post, path, json=value,
                                        headers={'Authorization': 'Bearer ' + token})
        assert reply.headers['Cache-Control'] == 'no-store'
        if error:
            assert reply.status_code >= 400 and reply.json['error']['code'] == error, reply.json.get('error')
            return
        assert reply.status_code == 200, (path, value.get('action'), reply.json.get('error'))
        return reply.json['data']

    async def action(verb, **kw):
        return await post(dict(action=verb, experiment_id=key, **kw))

    with ExitStack() as stack:
        browser = case == 'paired' and os.getenv('NEXAWEAVE_CONTROLLED_BROWSER') == '1'
        site = 'http://127.0.0.1:3000'
        if browser:
            # Browser delivery requires a fresh lookup against the original
            # project binding. The injected facades have no reader by default.
            def project_access(settings, mode, initialize):
                assert initialize is None and settings.scope == scope.model_dump(mode='json')
                source = SimpleNamespace(principal=settings.principal,
                                         display_graph_id=settings.display_graph_id,
                                         scope=scope, connection=factory)
                return resolve(source, mode)

            prep.settings = replace(prep.settings, access_reader=project_access)
            site = stack.enter_context(_serving(ThreadingHTTPServer(('127.0.0.1', 0),
                partial(Assets, directory=os.environ['NEXAWEAVE_EXPERIMENT_BUILD']))))
        app, token = _api(host, site, monkeypatch)
        async with planner.worker(), native.worker():
            try:
                path = f'/api/preparation/{graph}/'
                planned = await post(payload, path + 'plan')
                ref = preparations.reference(planned)
                await post(ref, path + 'start')
                pending = prep.store.get('owner', planned['operation_id'])
                await asyncio.wait_for(temporal.get_workflow_handle(pending.dispatch.workflow_id).result(), 60)
                ready = await post(ref, path + 'status')
                assert ready['state'] == 'ready' and len(ready['actors']) == 3
                factor = {'seeds': 'seed', 'horizon': 'horizon'}.get(case, 'population')
                specs = [dict(seed=seed, actors=n, rounds=h, model='scripted') for seed, n, h in (
                    [(i, 2, 3) for i in (11, 23, 37, 11)] if case == 'seeds' else
                    [(11, 2, 2), (11, 2, 3)] if case == 'horizon' else
                    [(i, n, 3) for i in ((11, 23, 37) if case == 'live' else (11,)) for n in (2, 3)])]
                request = dict(action='plan', experiment_id=key, factor=factor, members=specs,
                               title='Riverside staffing', preparation={k: ref[k] for k in ('operation_id','plan_sha256')})
                launch = await post(request)
                revision = launch['revision']
                assert (await post(request)) == launch
                assert (await post({'action': 'list'}))['plans'][0]['revision'] == revision
                await post(dict(request, title='Changed'), error='conflict')
                await post(dict(action='advance', experiment_id=key, revision=revision, ordinal=2), error='busy')
                await post(dict(action='advance', experiment_id=key, revision='0'*64, ordinal=1), error='conflict')
                first = launch['members'][0]
                await post(dict(schema_version=1, launch_id=first['launch_id'], launch_sha256=first['launch_sha256']),
                           '/api/native-launch/start/' + graph, error='conflict')
                query = dict(revision=revision, left=1, right=2, language='en', question='summary', parent_revision=None)
                before = await action('report', **query)
                assert all(entry['delta'] is None for entry in before['metrics'])
                totals, children = {}, set()
                for slot in launch['members']:
                    ordinal = slot['ordinal']
                    await action('advance', revision=revision, ordinal=ordinal)
                    row = host.store.get('owner', slot['launch_id'])
                    assert row.dispatch_claimed and row.workflow
                    if ordinal == 1:
                        duplicate = await action('advance', revision=revision, ordinal=1)
                        assert duplicate['members'][0]['launch_id'] == slot['launch_id']
                    receipt = await asyncio.wait_for(native.result(row.request, NativeWorkflowRef(**row.workflow)), 180)
                    cleanup = await asyncio.wait_for(native.retry_cleanup(row.request), 20)
                    assert not cleanup.cleanup_pending and not cleanup.owner_thread_alive
                    run = host.native.get('owner', row.run_id)
                    assert run.receipt == receipt and receipt.outcome == 'completed' and run.lease_until is None
                    assert run.child.instance_id not in children
                    children.add(run.child.instance_id)
                    driver = owners[row.run_id].coordinator.driver
                    assert driver._closed and driver._owned is None
                    opened = await action('open')
                    member = opened['members'][ordinal - 1]
                    assert member['state'] == 'completed' and member['charge'] == 'settled'
                    directory = prep.root / row.request.simulation_id
                    for p in platforms:
                        totals[ordinal, p] = _observed(directory, p, slot['actors'], slot['rounds'])
                    simulation = scope.model_copy(update=dict(layer=Layer.simulation, run_id=row.run_id))
                    host.activity.driver = stack.enter_context(neo_scope(simulation))
                    project = host.activity.journal.project
                    if ordinal == 1:
                        pending_report = await action('report', **query)
                        assert pending_report['roster'][0]['graph']['state'] == 'pending'
                    expected = sum(m['latest'] for m in member['progress'].values())
                    assert expected > 0
                    projected = 0
                    while projected < expected:
                        batch = await asyncio.to_thread(project, row.request, host.scope_dto, host.activity.driver)
                        assert 0 < batch <= 50
                        projected += batch
                    assert projected == expected
                    assert await asyncio.to_thread(project, row.request, host.scope_dto, host.activity.driver) == 0
                    if ordinal == 1:
                        assert await action('read', digest=pending_report['digest']) == pending_report
                assert len(owners) == len(specs)
                report = await action('report', **query)
                assert len(report['roster']) == len(specs)
                for metric in report['metrics']:
                    if metric['metric'] == 'logged_actions' and case != 'horizon':
                        p = metric['platform']
                        assert metric['left'] == totals[1, p] and metric['right'] == totals[2, p]
                        assert metric['delta'] == totals[2, p] - totals[1, p]
                assert (await action('read', digest=before['digest'])) == before
                follow = await action('report', **dict(query, question='followup', parent_revision=report['digest']))
                assert follow['parent_revision'] == report['digest']
                if browser:
                    reversed_digest = await _browser(app, token, site, graph, key, 'compare', report['digest'])
                if case == 'twitter':
                    cancelled = await post(dict(request, experiment_id=str(uuid4())))
                    stopped = await post(dict(action='cancel', experiment_id=cancelled['experiment_id'],
                                              revision=cancelled['revision'], ordinal=0))
                    assert all(m['state'] == 'cancelled' for m in stopped['members'])
            finally:
                drained = await asyncio.wait_for(native.drain_retained(15), 20)
                assert drained.complete and drained.admission_closed and not drained.pending_run_ids
        balance = host.budget.status('owner', prep.account_id)
        assert balance.accounted_ceiling_microusd == 4 * (1 + len(specs)) and not balance.reserved_microusd
        cold = connect(False, host.activity.driver)
        app, token = _api(cold, site, monkeypatch)
        assert (await action('read', digest=report['digest'])) == report
        assert (await action('read', digest=follow['digest'])) == follow
        if browser:
            assert await _browser(app, token, site, graph, key, 'restart', report['digest']) == reversed_digest
        assert cold.budget.status('owner', prep.account_id) == balance
        if case == 'twitter':
            # The final slot was still omitted in the first report. Even a
            # historical omission must not reveal its saved status after revocation.
            with factory() as db:
                assert db.execute('UPDATE mf_knowledge.scopes SET tombstoned=true '
                                  'WHERE group_id=%s AND NOT tombstoned', (simulation.group_id,)).rowcount == 1
            await post(dict(action='read', experiment_id=key, digest=before['digest']), error='not_found')
            denied = await asyncio.to_thread(app.test_client().post, route, json=dict(
                action='read', experiment_id=key, digest=report['digest']),
                headers={'Authorization': 'Bearer ' + token})
            assert denied.status_code >= 400 and 'data' not in denied.json
            assert cold.budget.status('owner', prep.account_id) == balance
