"""Built Workbench witness. Requires the owned PG, Neo4j and Temporal fixtures.

Select this file explicitly with the native runtime, backend/tests,
backend/engine_tests and knowledge/tests on the import path. Provide the
absolute Vite build directory in NEXAWEAVE_EXPERIMENT_BUILD. The Playwright
driver accepts NEXAWEAVE_EXPERIMENT_CHROMIUM for an installed executable.
"""
import asyncio
from contextlib import contextmanager, ExitStack
from dataclasses import replace
from functools import partial
from hashlib import sha256
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import subprocess
from threading import Thread
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
from werkzeug.serving import make_server, WSGIRequestHandler

from app import Config, create_app
from app.services.knowledge_preparation_facade import KnowledgePreparationFacade
from app.services.knowledge_read_facade import ReadHostSettings
from app.services.native_launch_facade import NativeLaunchFacade
from app.services.native_observations_facade import NativeObservationsFacade
from app.services.native_observations_host import NativeObservationsHost
from app.services.run_activity import ActivityService
from nexaweave_execution.temporal_native_host import TemporalNativeHost, NativeWorkflowRef
from nexaweave_execution.temporal_preparation_host import TemporalPreparationHost
from nexaweave_knowledge.contracts import Layer
from test_connected_native_paired_checkpoint_browser import (
    _ThreeRoundChat, _checkpoint_members, _restored_manifest,
)
from test_connected_native_report import _assert_accounted
from test_native_launch_api import reference
from test_native_launch_store import declaration, factory, launch_host, migrate_all
import test_preparation_store as preparations
from test_provider_neutral_preparation import uid
from test_source_ingestion_http_integration import neo_scope
from test_temporal_connected_launch import loopback_client, temporal_bridge


pytestmark = [pytest.mark.postgres, pytest.mark.neo4j, pytest.mark.connected_report_temporal]
ROOT = Path(__file__).resolve().parents[3]
DRIVER = ROOT / 'frontend/tests/research-browser-experiment11.mjs'
BULLETIN = 'Riverside Library confirmed five of eight shifts. A repost is simulated evidence only.'
PLATFORMS = ('twitter', 'reddit')


class RiversideChat(_ThreeRoundChat):
    """Actor zero always has a scheduled turn. Other actors retain their own identities."""
    def create(self, **kwargs):
        reply = super().create(**kwargs)
        message = reply.choices[0].message
        payload = json.loads(message.content)
        if 'agent_configs' in payload:
            actors = payload['agent_configs']
            actors.append(dict(actors[1], agent_id=2))
            for actor in actors[1:]:
                actor['active_hours'] = [3]
        elif 'initial_posts' in payload:
            payload['initial_posts'][0]['content'] = BULLETIN
        message.content = json.dumps(payload, ensure_ascii=False)
        return reply


def _riverside(factory, tmp_path, monkeypatch):
    original = preparations.owned_fixture

    def source(connection, **_):
        return original(connection, text=BULLETIN,
                        passages=[dict(start=0, end=len(BULLETIN), evidence_id=str(uuid4()))])

    monkeypatch.setattr(preparations, 'owned_fixture', source)
    prep, scope, retained, chat, _, transport = preparations.real_host(
        factory, tmp_path, chat=RiversideChat(), cap=16)
    projected = transport.call

    def three_actors(raw):
        result = json.loads(projected(raw))
        if json.loads(raw)['payload']['kind'] == 'node':
            nodes = result['result']['facts']
            nodes.append(dict(nodes[0], provider_id=uid(12), name='Riverside volunteer'))
        return json.dumps(result).encode()

    transport.call = three_actors
    payload = preparations.request(retained)
    payload['options'].update(
        max_agents=3, max_rounds=3, paired_checkpoint_round=2, types=['Person', 'Organization'],
        simulation_requirement=BULLETIN, dynamic_bridge=dict(
            enabled=True, direction='both', events=['CREATE_POST'], actors=None,
            delay_rounds=1, max_per_round=1, max_hops=2, transform='quote'))
    return prep, scope, chat, payload


class Assets(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, '.js': 'text/javascript', '.css': 'text/css'}

    def do_GET(self):
        if self.path == '/research':
            self.path = '/index.html'
        elif not self.path.startswith('/assets/') or '..' in self.path:
            return self.send_error(404)
        super().do_GET()

    def log_message(self, *args):
        pass


class Quiet(WSGIRequestHandler):
    def log(self, *args, **kwargs):
        pass


@contextmanager
def _serving(server):
    thread = Thread(target=server.serve_forever, args=(.05,))
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
        assert not thread.is_alive()


def _api(host, site, monkeypatch):
    class Local(Config):
        DEBUG = TESTING = False
        NEXAWEAVE_APP_MODE = MIROFISH_APP_MODE = 'research_local'
        NEXAWEAVE_ALLOWED_ORIGINS = MIROFISH_ALLOWED_ORIGINS = (site,)

    auth = replace(host.preparation.settings, token=secrets.token_hex(32))
    monkeypatch.setattr(ReadHostSettings, 'from_config', classmethod(lambda cls, config: auth))
    app = create_app(Local, read_facade=host.preparation.reader,
        preparation_facade=KnowledgePreparationFacade(auth, host=host.preparation),
        native_launch_facade=NativeLaunchFacade(auth, host=host),
        native_observations_facade=NativeObservationsFacade(auth, host=NativeObservationsHost(launch_host=host)))
    return app, auth.token


async def _post(app, token, path, body):
    response = await asyncio.to_thread(app.test_client().post, path, json=body,
                                       headers={'Authorization': 'Bearer ' + token})
    assert response.status_code == 200 and response.headers['Cache-Control'] == 'no-store'
    return response.json['data']


async def _drive(site, app, token, graph, phase, runs):
    # Child receives no database, model, provider or simulator credentials.
    environment = {key: value for key, value in os.environ.items() if key.upper() in {
        'PATH', 'PATHEXT', 'HOME', 'USERPROFILE', 'LOCALAPPDATA', 'APPDATA', 'TEMP', 'TMP',
        'TMPDIR', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PLAYWRIGHT_BROWSERS_PATH',
        'NEXAWEAVE_EXPERIMENT_CHROMIUM'}}
    with _serving(make_server('127.0.0.1', 0, app, threaded=True, request_handler=Quiet)) as origin:
        command = dict(phase=phase, site=site, origin=origin, graph=graph, token=token,
                       runs={name: reference(dto) for name, dto in runs.items()})
        result = await asyncio.to_thread(subprocess.run, ['node', str(DRIVER)], cwd=ROOT / 'frontend',
            env=environment, input=json.dumps(command).encode(), capture_output=True, timeout=250)
    if result.returncode:
        pytest.fail(f'{phase}: ' + result.stderr.replace(token.encode(), b'[private]')[-1600:].decode('utf8', 'replace'))
    assert len(result.stdout) < 8192
    witness = json.loads(result.stdout)
    assert witness['phase'] == phase and witness['closed'] is True
    print('experiment-browser', json.dumps(witness), flush=True)
    return witness


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                             ensure_ascii=True, allow_nan=False).encode('ascii')).hexdigest()


def _snapshot(owned, run):
    native = owned.coordinator.driver._factory
    if not run.request.source_run_id:
        manifest = Path(native.checkpoint_dir) / 'manifest.json'
        data = manifest.read_bytes()
        assert sha256(data).hexdigest() == run.receipt.evidence_sha256
        saved = json.loads(data)
        assert saved['completed_round'] == 2
        logs = _checkpoint_members(manifest, saved)
        return {p: logs[p + '.jsonl'] for p in PLATFORMS}
    return _restored_manifest(Path(native.output_dir), run.receipt)[1]


def _check_archive(factory, witness, runs, logs):
    # Reopen the actual browser download and compare with the trusted database
    # receipt and the independently read native log bytes. No provider is involved.
    with factory() as conn:
        (result,), = conn.execute('SELECT result FROM mf_activity.comparisons WHERE digest=%s',
                                  (witness['digest'],)).fetchall()
    assert result['digest'] == _digest({k: v for k, v in result.items() if k != 'digest'})
    assert result['digest'] == witness['digest']
    assert _digest(result) == witness['json']
    assert sha256(result['markdown'].encode()).hexdigest() == witness['markdown']
    assert result['application'] == 'applied' and result['cut'] == 2
    assert result['receipt']['data']['natural_selection'] == [0]
    assert result['receipt']['data']['effective_selection'] == []
    assert result['prefix_records'] == {p: len(logs['capture'][p].splitlines()) for p in PLATFORMS}
    for arm, source in zip(('capture', 'control', 'fork'), result['sources'], strict=True):
        assert source['launch_id'] == runs[arm]['request']['run_id']
        assert source['revision'] == _digest(source['manifest'])
        assert source['graph']['state'] == 'verified'
        assert source['graph']['verified'] == source['graph']['total'] > 0
        for p, raw in logs[arm].items():
            assert source['manifest']['inventory'][p]['log_sha256'] == sha256(raw).hexdigest()
            assert raw.startswith(logs['capture'][p])
            assert witness['lanes'][arm][p] == sha256(b''.join(
                sha256(line).digest() for line in raw.splitlines())).hexdigest()
    difference = result['first_difference']
    assert difference and difference['platform'] == 'twitter'
    for arm in ('control', 'fork'):
        event = difference[arm]
        line = logs[arm]['twitter'].splitlines()[difference['index']]
        assert event['sha256'] == sha256(line).hexdigest() and event['record'] == json.loads(line)
    for p, expected in (('twitter', -1), ('reddit', 0)):
        actions, = [m for m in result['metrics'] if m['platform'] == p and m['metric'] == 'actions']
        assert actions['delta'] == actions['fork'] - actions['control'] == expected


@pytest.mark.asyncio
async def test_built_experiment_playback_fork_and_cold_reopen(factory, tmp_path, monkeypatch):
    build = Path(os.environ['NEXAWEAVE_EXPERIMENT_BUILD'])
    assert build.is_absolute() and (build / 'index.html').is_file() and (build / 'assets').is_dir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('NEXAWEAVE_APP_MODE', 'research_local')
    migrate_all(factory)
    prep, scope, chat, payload = _riverside(factory, tmp_path, monkeypatch)
    host = launch_host(prep, factory)
    host.activity = ActivityService(host, None)
    host.activity.journal.migrate()
    loop, client = asyncio.get_running_loop(), await loopback_client()
    preparation = TemporalPreparationHost(client=client, task_queue='exp-prep-' + uuid4().hex,
                                          trusted_host=prep, allow_dispatch=lambda: True)
    prep.scheduler = preparation.scheduler_for(loop)
    owners, runs, logs, closed = {}, {}, {}, {}

    def construct(request):
        assert request.run_id not in owners
        owners[request.run_id] = host.supervisor_factory(request)
        return owners[request.run_id]

    native = TemporalNativeHost(client=client, task_queue='exp-native-' + uuid4().hex,
                                trusted_principal='owner', supervisor_factory=construct, allow_dispatch=lambda: True)
    host.attach_temporal(native, temporal_bridge(native, loop))
    graph = prep.display_graph_id

    async def complete(arm, ref):
        row = host._row(ref)
        assert row.dispatch_claimed and row.workflow
        receipt = await asyncio.wait_for(native.result(row.request, NativeWorkflowRef(**row.workflow)), 180)
        cleanup = await asyncio.wait_for(native.retry_cleanup(row.request), 20)
        assert not cleanup.cleanup_pending and not cleanup.owner_thread_alive
        run = host.native.get('owner', row.run_id)
        assert run.receipt == receipt and receipt.outcome == 'completed' and run.lease_until is None
        assert run.child.instance_id not in {old.child.instance_id for old in closed.values()}
        driver = owners[row.run_id].coordinator.driver
        assert driver._closed and driver._owned is None
        closed[arm] = run
        logs[arm] = _snapshot(owners[row.run_id], run)
        # Keep all three independent simulation scopes alive through the second browser read.
        branch = uuid5(NAMESPACE_URL, 'mirofish:native-checkpoint:v1:' + str(row.request.source_run_id or row.run_id))
        simulation = scope.model_copy(update=dict(layer=Layer.simulation, run_id=row.run_id, branch_id=branch))
        host.activity.driver = stack.enter_context(neo_scope(simulation))
        runs[arm] = await _post(app, token, f'/api/native-launch/status/{graph}', ref)
        assert runs[arm]['receipt'] == receipt.to_wire()
        with factory() as conn:
            reservation = host.budget._row(conn, prep.account_id, row.run_id)
            assert reservation.state.value == 'settled' and reservation.receipt.native_receipt == receipt
            assert conn.execute('SELECT count(*) FROM mf_activity.recordings WHERE run_id=%s',
                                (row.run_id,)).fetchone() == (1,)
        service = host.activity
        while await asyncio.to_thread(service.journal.project, row.request, host.scope_dto, service.driver,
                                       authorize=lambda: service.authorize(row)):
            pass
        _assert_accounted(prep, 4 + 4 * len(runs), cap=16)
        assert len(owners) == len(runs)

    def unchanged():
        for arm, run in closed.items():
            assert logs[arm] == _snapshot(owners[run.request.run_id], run)

    with ExitStack() as stack:
        site = stack.enter_context(_serving(ThreadingHTTPServer(
            ('127.0.0.1', 0), partial(Assets, directory=str(build)))))
        app, token = _api(host, site, monkeypatch)
        try:
            async with preparation.worker(), native.worker():
                try:
                    path = f'/api/preparation/{graph}/'
                    plan = await _post(app, token, path + 'plan', payload)
                    await _post(app, token, path + 'start', preparations.reference(plan))
                    pending = prep.store.get('owner', plan['operation_id'])
                    await asyncio.wait_for(client.get_workflow_handle(pending.dispatch.workflow_id).result(), 60)
                    ready = await _post(app, token, path + 'status', preparations.reference(plan))
                    assert ready['state'] == 'ready' and len(ready['actors']) == 3
                    calls = len(chat.calls)
                    capture = await _post(app, token, f'/api/native-launch/plan/{graph}',
                        dict(declaration(plan), schema_version=5, checkpoint={'mode': 'capture'}))
                    await _post(app, token, f'/api/native-launch/start/{graph}', reference(capture))
                    await complete('capture', reference(capture))
                    for arm in ('control', 'fork'):
                        reply = await _drive(site, app, token, graph, arm, runs)
                        await complete(arm, reply['started'])
                        unchanged()
                finally:
                    drained = await asyncio.wait_for(native.drain_retained(15), 20)
                    assert drained.complete and drained.admission_closed and not drained.pending_run_ids
        finally:
            for owner in owners.values():
                assert await asyncio.to_thread(owner.close, 20)

        compared = await _drive(site, app, token, graph, 'compare', runs)
        _check_archive(factory, compared, runs, logs)
        unchanged()
        # No Temporal attachment, native model factory, preparation dispatch,
        # new seal or new comparison is available to this new application.
        prep.authorize = lambda: False
        prep.client_factory = prep.scheduler = None
        cold = launch_host(prep, factory, enabled=False)
        cold.model_factory = None
        cold.activity = ActivityService(cold, host.activity.driver)
        monkeypatch.setenv('NEXAWEAVE_DISABLE_COMPARISONS', '1')
        monkeypatch.setenv('NEXAWEAVE_DISABLE_SEALS', '1')
        fresh, new_token = _api(cold, site, monkeypatch)
        reopened = await _drive(site, fresh, new_token, graph, 'restart', runs)
        assert reopened == dict(compared, phase='restart')
        _check_archive(factory, reopened, runs, logs)
        unchanged()
        _assert_accounted(prep, 16, cap=16)
        assert len(owners) == 3 and len(chat.calls) == calls
