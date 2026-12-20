"""Owned Workbench capture, continuation and paired observation witness."""
import asyncio
from hashlib import sha256
import json
from multiprocessing import active_children
from pathlib import Path
from uuid import UUID, uuid4

import pytest

import test_connected_native_report as shared
from app.services.durable_native_launch_host import DurableNativeLaunchHost
from app.services.native_launch_models import BoundedNativeModelFactory
from nexaweave_execution.native_launch_contracts import NativeBudgetReceipt
from nexaweave_execution.native_paired_checkpoint_binding import NativePairedCheckpointFactory
from nexaweave_execution.native_run_contracts import NativeRunDenied, RunState
from nexaweave_execution.preparation_contracts import PreparedBudgetReceipt
from nexaweave_execution.temporal_native_host import NativeWorkflowRef, TemporalNativeHost
from nexaweave_execution.temporal_preparation_host import TemporalPreparationHost
from research_browser_fixture import ResearchBrowserSession
from test_connected_native_single_platform_browser import _read_artifact
from test_connected_preparation_native_launch import CheckpointConnectedChat
from test_durable_native_launch import LIMITS, scripted_native_backends
from test_native_launch_store import factory, migrate_all
from test_preparation_store import real_host, request
from test_temporal_connected_launch import loopback_client, temporal_bridge


pytestmark = [pytest.mark.postgres, pytest.mark.connected_report_temporal]
_paired_browser = None
_fixture_phase_sink = None
_ARTIFACT_BYTES = 2097152
_PLATFORMS = ('twitter', 'reddit')


class _ThreeRoundChat(CheckpointConnectedChat):
    """Extend only the scripted preparation clock and the actor schedules."""
    def create(self, **kwargs):
        reply = super().create(**kwargs)
        message = reply.choices[0].message
        payload = json.loads(message.content)
        if 'agent_configs' in payload:
            for actor in payload['agent_configs']:
                actor['active_hours'] = [0, 1, 2]
        elif 'total_simulation_hours' in payload:
            payload.update(total_simulation_hours=3, peak_hours=[0, 1, 2])
        message.content = json.dumps(payload, ensure_ascii=False)
        return reply


def _checkpoint_members(checkpoint, manifest):
    expected = {f'{platform}.{extension}' for platform in _PLATFORMS for extension in ('sqlite3', 'jsonl')}
    assert set(manifest['members']) == expected
    assert {path.name for path in checkpoint.parent.iterdir()} == expected | {'manifest.json'}
    logs = {}
    for name in expected:
        path = checkpoint.parent / name
        assert path.is_file() and not path.is_symlink()
        raw = _read_artifact(path, (8 if name.endswith('.jsonl') else 64) * 1024**2)
        assert manifest['members'][name] == {'bytes': len(raw), 'sha256': sha256(raw).hexdigest()}
        if name.endswith('.jsonl'):
            logs[name] = raw
    return logs


def _restored_manifest(output, receipt):
    files, logs = [], {}
    for platform in _PLATFORMS:
        for name in (f'{platform}_simulation.db', f'{platform}/actions.jsonl'):
            path = output / name
            assert path.is_file() and not path.is_symlink()
            raw = _read_artifact(path, (8 if name.endswith('.jsonl') else 64) * 1024**2)
            files.append({'name': name, 'size': len(raw), 'sha256': sha256(raw).hexdigest()})
            if name.endswith('.jsonl'):
                logs[platform] = raw
    manifest = {'schema_version': 1, 'files': files}
    encoded = json.dumps(manifest, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')
    assert sha256(encoded).hexdigest() == receipt.evidence_sha256
    return manifest, logs


def _check_rediscovery(browser, capture, ready, prefixes):
    parent_id = capture['request']['run_id']
    digest = capture['receipt']['evidence_sha256']
    assert browser.last_proof == {'rediscovered': {
        'launch_id': parent_id, 'launch_sha256': capture['launch_sha256'], 'evidence_sha256': digest,
    }}
    graph = browser.prep.display_graph_id
    with browser.lock:
        checks = [(path, data) for stage, path, data in browser.events
                  if stage == 'paired-continue-review' and path.startswith(('/api/operations/', '/api/preparation/'))]
        replies = [(path, data) for stage, path, data in browser.events
                   if stage == 'paired-continue-review' and path.startswith('/api/native-launch/')]
    history_path = f'/api/operations/{graph}/recent'
    assert [path for path, _ in checks] == [history_path] * 3 + [f'/api/preparation/{graph}/status']
    assert checks[-1][1]['receipt'] == ready['receipt']
    for index, (kind, operation, fingerprint) in enumerate((
            ('native', parent_id, capture['launch_sha256']),
            ('preparation', ready['operation_id'], ready['plan_sha256'])), start=1):
        match, = [item for item in checks[0][1]['items']
                  if item['kind'] == kind and item['operation_id'] == operation]
        assert match['fingerprint'] == fingerprint and match['work'] == 'completed'
        assert checks[index][1] == {'items': [match], 'next_cursor': None}
    assert [path for path, _ in replies] == [
        f'/api/native-launch/{method}/{graph}' for method in ('history', 'reopen', 'plan')]
    history, reopened = replies[0][1], replies[1][1]
    assert history['offset'] == 0 and any(
        item['launch_id'] == parent_id and item['launch_sha256'] == capture['launch_sha256']
        and item['state'] == 'completed' and item['rounds'] == 3 for item in history['items'])
    assert reopened['continuation'] is None
    for field in ('request', 'preparation', 'checkpoint', 'workflow', 'receipt', 'launch_sha256'):
        assert reopened['capture'][field] == capture[field]
    for field in ('operation_id', 'plan_sha256', 'scope', 'receipt', 'options'):
        assert reopened['preparation'][field] == ready[field]
    assert reopened['checkpoint_info'] == {
        'source_run_id': parent_id, 'checkpoint_sha256': digest, 'completed_round': 1,
        'prefix_records': {platform: prefixes[platform + '.jsonl'].count(b'\n') for platform in _PLATFORMS},
    }


def _check_three_round_pages(browser, platform, prefix, journal, manifest, continuation):
    # Check the bytes against the two independent receipts before comparing the
    # complete series of browser responses to the physical lines.
    assert journal.startswith(prefix) and prefix.endswith(b'\n') and journal.endswith(b'\n')
    lines = journal.split(b'\n')[:-1]
    cut = prefix.count(b'\n')
    assert 0 < cut < len(lines) <= 64
    records = [json.loads(line) for line in lines]
    assert records[cut - 1]['event_type'] == 'round_end'
    assert records[-1]['event_type'] == 'simulation_end' and records[-1]['total_rounds'] == 3
    for segment, rounds in ((records[:cut], [0, 1]), (records[cut:], [2, 3])):
        for marker in ('round_start', 'round_end'):
            assert [item['round'] for item in segment if item.get('event_type') == marker] == rounds
        assert all(type(item['round']) is int and item['round'] in rounds for item in segment if 'round' in item)
    assert not any(item.get('event_type') == 'simulation_start' for item in records[cut:])
    for number in (2, 3):
        assert any(item.get('round') == number and item.get('action_type') == 'CREATE_POST'
                   and item.get('success') is True for item in records[cut:])
    route = '/api/native-observations/page/' + browser.prep.display_graph_id
    with browser.lock:
        pages = [data for stage, path, data in browser.events
                 if stage == 'paired-inspect-' + platform and path == route]
    offset = 0
    for page in pages:
        assert page['platform'] == platform and page['schema_version'] == 5
        assert page['manifest'] == manifest and page['total_records'] == len(lines)
        assert page['offset'] == offset and page['limit'] == 20
        assert 0 < len(page['records']) == min(20, len(lines) - offset)
        for field in ('request', 'preparation', 'checkpoint', 'workflow', 'receipt', 'launch_sha256'):
            assert page['launch'][field] == continuation[field]
        for record in page['records']:
            raw = lines[offset].removesuffix(b'\r')
            assert record['index'] == offset
            assert record['record_sha256'] == sha256(raw).hexdigest()
            assert record['raw_json'].encode('utf-8') == raw
            offset += 1
        assert page['next_offset'] == (offset if offset < len(lines) else None)
    assert offset == len(lines)


@pytest.mark.asyncio
async def test_owned_paired_checkpoint_browser_journey(factory, tmp_path, monkeypatch):
    assert _paired_browser == 'paired-checkpoint', 'select through --paired-checkpoint-browser'
    await _paired_checkpoint_browser_journey(factory, tmp_path, monkeypatch, rounds=2)


@pytest.mark.asyncio
async def test_owned_paired_three_round_checkpoint_browser_journey(factory, tmp_path, monkeypatch):
    assert _paired_browser == 'paired-checkpoint-three-round', 'select through --paired-checkpoint-three-round-browser'
    await _paired_checkpoint_browser_journey(factory, tmp_path, monkeypatch, rounds=3)


async def _paired_checkpoint_browser_journey(factory, tmp_path, monkeypatch, *, rounds):
    monkeypatch.setattr(shared, '_actual_graph_journey', True)
    monkeypatch.setattr(shared, '_research_browser_journey', True)
    monkeypatch.setattr(shared, '_fixture_phase_sink', _fixture_phase_sink)
    phases = shared.FixturePhases(f'workbench-{_paired_browser}-ordinary')
    phases.start('setup')
    monkeypatch.chdir(tmp_path)
    migrate_all(factory)
    temporal = await loopback_client()
    input_root = tmp_path / 'native-inputs'
    input_root.mkdir()
    chat = _ThreeRoundChat() if rounds == 3 else CheckpointConnectedChat()
    prep, source_scope, _, _, _, _ = real_host(factory, input_root, cap=12, chat=chat, ceiling=2)
    with shared._actual_graph_sources(factory, tmp_path, monkeypatch, prep, source_scope) as selected:
        loop = asyncio.get_running_loop()
        preparation = TemporalPreparationHost(client=temporal, task_queue='mf-paired-browser-prep-' + uuid4().hex,
                                              trusted_host=prep, allow_dispatch=lambda: True)
        prep.scheduler = preparation.scheduler_for(loop)
        model = BoundedNativeModelFactory(_PLATFORMS, dict(LIMITS), scripted_native_backends, cooperative_transport=True)
        host = DurableNativeLaunchHost(preparation_host=prep, connection_factory=factory, runtime_sha256='c' * 64,
                                      model_label='scripted paired checkpoint', limits=LIMITS, model_factory=model,
                                      account_id=prep.account_id, ceiling_microusd=2, authorize=lambda: True)
        owners, dispatches = {}, []

        def construct(native_request):
            assert native_request.run_id not in owners
            owner = host.supervisor_factory(native_request)
            assert type(owner.coordinator.driver._factory) is NativePairedCheckpointFactory
            owners[native_request.run_id] = owner
            return owner

        native = TemporalNativeHost(client=temporal, task_queue='mf-paired-browser-native-' + uuid4().hex,
                                    trusted_principal='owner', supervisor_factory=construct, allow_dispatch=lambda: True)
        bridge = temporal_bridge(native, loop)

        def dispatch(method, native_request, ref):
            if method == 'start':
                dispatches.append(native_request.run_id)
            return bridge(method, native_request, ref)

        host.attach_temporal(native, dispatch)
        report_log = tmp_path / 'actual-report-sdk-requests.jsonl'
        browser = ResearchBrowserSession(tmp_path, prep, host, None, selected, report_log, paired=True)
        browser.paired_checkpoint_rounds = rounds

        async def finish(reviewed, stage):
            launch_id = UUID(reviewed['request']['run_id'])
            row = host.store.get('owner', launch_id)
            assert row.state == 'planned' and not row.dispatch_claimed
            assert row.request.max_rounds == rounds and row.request.platforms == _PLATFORMS
            assert row.workflow is None and row.budget_attempt_id is None
            assert launch_id not in owners and launch_id not in dispatches
            with pytest.raises(NativeRunDenied):
                host.native.get('owner', launch_id)
            started = await asyncio.to_thread(browser.perform, stage + '-start')
            assert started['request'] == reviewed['request'] and started['launch_sha256'] == reviewed['launch_sha256']
            row = host.store.get('owner', launch_id)
            assert row.dispatch_claimed and row.workflow == started['workflow']
            assert row.budget_attempt_id is not None
            receipt = await asyncio.wait_for(native.result(row.request, NativeWorkflowRef(**row.workflow)), 180)
            cleanup = await asyncio.wait_for(native.retry_cleanup(row.request), 20)
            assert not cleanup.cleanup_pending and not cleanup.owner_thread_alive
            final = await asyncio.to_thread(browser.perform, stage + '-ready')
            run = host.native.get('owner', launch_id)
            settled = host.store.get('owner', launch_id)
            assert run.state is RunState.completed and run.request == row.request and run.lease_until is None
            assert run.receipt == receipt and receipt.instance_id == run.child.instance_id
            assert run.child.process_id not in {child.pid for child in active_children()}
            assert final['state'] == receipt.outcome == 'completed'
            assert final['receipt'] == receipt.to_wire() == settled.receipt
            assert final['workflow'] == row.workflow == settled.workflow
            assert final['launch_sha256'] == row.launch_sha256 == settled.launch_sha256
            assert final['preparation'] == reviewed['preparation'] == settled.frozen['identity']['preparation']
            with factory() as conn:
                reservation = host.budget._row(conn, host.account_id, launch_id)
            assert type(reservation.receipt) is NativeBudgetReceipt and reservation.state.value == 'settled'
            assert reservation.receipt.native_receipt == receipt and reservation.receipt.launch_sha256 == row.launch_sha256
            assert reservation.attempt_id == row.budget_attempt_id and reservation.ceiling_microusd == 2
            driver = owners[launch_id].coordinator.driver
            assert driver._closed and driver._owned is None
            return final, run, driver._factory

        phases.end('setup')
        try:
            async with preparation.worker(), native.worker():
                try:
                    async with browser:
                        browser.ordered_sources()
                        await asyncio.to_thread(shared._browse_saved_pdf, browser, factory, prep, source_scope, selected)
                        phases.start('preparation-plan-start')
                        payload = dict(request(selected.records[0]), schema_version=2, source_revisions=selected.revisions[:])
                        payload['options'].update(platforms=list(_PLATFORMS), types=['Person', 'Organization'],
                            max_agents=2, seed=7, max_rounds=rounds,
                            simulation_requirement='Study the retained evidence. Use Twitter and Reddit.')
                        planned = await asyncio.to_thread(browser.perform, 'preparation-plan', payload)
                        assert planned['state'] == 'planned' and len(planned['actors']) == 2
                        await asyncio.to_thread(browser.perform, 'preparation-start')
                        prep_row = prep.store.get('owner', planned['operation_id'])
                        phases.end('preparation-plan-start')

                        phases.start('preparation-result')
                        await asyncio.wait_for(temporal.get_workflow_handle(prep_row.dispatch.workflow_id).result(), 60)
                        ready = await asyncio.to_thread(browser.perform, 'preparation-ready')
                        assert ready['state'] == 'ready' and ready['simulation_executed'] is False
                        assert ready['options'] == planned['options'] == payload['options'] and len(ready['actors']) == 2
                        assert ready['scope'] == planned['scope'] and ready['project_revision'] == planned['project_revision']
                        source_fields = ('source_revision', 'source_name', 'source_sha256')
                        assert ready['sources'] == [{key: source[key] for key in source_fields} for source in selected.snapshots]
                        assert prep_row.frozen['sources'] == selected.snapshots and not owners and not dispatches
                        prepared = ready['receipt']
                        root = prep.root / prepared['simulation_id']
                        files = prepared['files']
                        assert [entry['name'] for entry in files] == ['state.json', 'simulation_config.json',
                            'source_grounding.json', 'twitter_profiles.csv', 'reddit_profiles.json']
                        for entry in files:
                            raw = _read_artifact(root / entry['name'], _ARTIFACT_BYTES)
                            assert (len(raw), sha256(raw).hexdigest()) == (entry['size'], entry['sha256'])
                        with factory() as conn:
                            prep_budget = prep.budget._row(conn, prep.account_id, UUID(ready['operation_id']))
                        assert type(prep_budget.receipt) is PreparedBudgetReceipt and prep_budget.state.value == 'settled'
                        assert prep_budget.receipt.artifact_sha256 == prepared['artifact_sha256']
                        shared._assert_accounted(prep, 6)
                        phases.end('preparation-result')

                        phases.start('paired-capture')
                        reviewed = await asyncio.to_thread(browser.perform, 'paired-capture-review')
                        capture, producer, capture_factory = await finish(reviewed, 'paired-capture')
                        parent_id = producer.request.run_id
                        assert dispatches == [parent_id] and list(owners) == dispatches
                        assert capture['request']['schema_version'] == 1 and capture['checkpoint'] == {'mode': 'capture'}
                        checkpoint = Path(capture_factory.checkpoint_dir) / 'manifest.json'
                        checkpoint_bytes = _read_artifact(checkpoint, _ARTIFACT_BYTES)
                        checkpoint_manifest = json.loads(checkpoint_bytes)
                        assert checkpoint_manifest['completed_round'] == 1
                        assert sha256(checkpoint_bytes).hexdigest() == producer.receipt.evidence_sha256
                        if rounds == 3:
                            anchors = checkpoint_manifest['anchors']
                            assert anchors['round_limit'] == rounds and anchors['prepared_sha256'] == prepared['artifact_sha256']
                            assert anchors['scope']['producer_run_id'] == str(parent_id)
                            prefixes = _checkpoint_members(checkpoint, checkpoint_manifest)
                        shared._assert_accounted(prep, 8)
                        phases.end('paired-capture')

                        phases.start('paired-continue')
                        before_review = len(chat.calls), len(selected.model_records)
                        reviewed = await asyncio.to_thread(browser.perform, 'paired-continue-review')
                        assert (len(chat.calls), len(selected.model_records)) == before_review
                        if rounds == 3:
                            _check_rediscovery(browser, capture, ready, prefixes)
                            assert dispatches == [parent_id] and list(owners) == dispatches
                            shared._assert_accounted(prep, 8)
                        continuation, restored, restore_factory = await finish(reviewed, 'paired-continue')
                        assert dispatches == [parent_id, restored.request.run_id] and list(owners) == dispatches
                        assert restored.request.schema_version == 5 and restored.request.source_run_id == parent_id
                        assert restored.request.checkpoint_sha256 == producer.receipt.evidence_sha256
                        assert restored.receipt.evidence_sha256 != producer.receipt.evidence_sha256
                        assert restored.child.instance_id != producer.child.instance_id
                        assert restore_factory.expected_producer_instance_id == producer.child.instance_id
                        if rounds == 3:
                            output = Path(restore_factory.output_dir)
                            assert output != Path(capture_factory.output_dir)
                            manifest, journals = _restored_manifest(output, restored.receipt)
                        shared._assert_accounted(prep, 10)
                        phases.end('paired-continue')

                        phases.start('paired-inspect')
                        for platform in _PLATFORMS:
                            observed = await asyncio.to_thread(browser.perform, 'paired-inspect-' + platform)
                            assert observed['platform'] == platform and observed['schema_version'] == 5
                            for field in ('request', 'preparation', 'checkpoint', 'workflow', 'receipt', 'launch_sha256'):
                                assert observed['launch'][field] == continuation[field]
                            assert observed['counts']['action_records'] >= 2
                            if rounds == 3:
                                _check_three_round_pages(browser, platform, prefixes[platform + '.jsonl'],
                                                         journals[platform], manifest, continuation)
                        assert _read_artifact(checkpoint, _ARTIFACT_BYTES) == checkpoint_bytes
                        if rounds == 3:
                            assert _checkpoint_members(checkpoint, checkpoint_manifest) == prefixes
                            assert _restored_manifest(output, restored.receipt)[0] == manifest
                            shared._assert_accounted(prep, 10)
                        for entry in files:
                            raw = _read_artifact(root / entry['name'], _ARTIFACT_BYTES)
                            assert (len(raw), sha256(raw).hexdigest()) == (entry['size'], entry['sha256'])
                        assert not report_log.exists()
                        assert dispatches == [parent_id, restored.request.run_id]
                        phases.end('paired-inspect')
                finally:
                    drained = await asyncio.wait_for(native.drain_retained(15), 20)
                    assert drained.complete and drained.admission_closed and not drained.pending_run_ids
                    assert drained.retained_count == drained.closed_count
            assert browser.closed and browser.last_proof == dict(
                context_closed=True, browser_closed=True, private_tree_removed=True)
        finally:
            for owner in owners.values():
                assert await asyncio.to_thread(owner.close, 20)
        phases.observed_closed()
