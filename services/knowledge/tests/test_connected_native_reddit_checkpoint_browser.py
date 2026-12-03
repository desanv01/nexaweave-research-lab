"""Authenticated standalone Reddit V4 Capture, Continue and Inspect witness."""
import asyncio
from hashlib import sha256
import json
from multiprocessing import active_children
import os
from pathlib import Path
from time import monotonic
from uuid import UUID, uuid4

import pytest

import test_connected_native_report as shared
from app.services.durable_native_launch_host import DurableNativeLaunchHost
from app.services.native_launch_models import BoundedNativeModelFactory
from native_reddit_checkpoint_fixture import (
    _COMMENT_TICK, _DB, _EPOCH, _MANIFEST, _NAMES, _SEED_TICK, _SIGNUP_TICK, _pin, _read, _rows,
)
from nexaweave_execution.native_launch_contracts import NativeBudgetReceipt
from nexaweave_execution.native_reddit_checkpoint_binding import NativeRedditCheckpointFactory
from nexaweave_execution.native_run_contracts import NativeRunDenied, RunState
from nexaweave_execution.preparation_contracts import PreparedBudgetReceipt
from nexaweave_execution.temporal_native_host import NativeWorkflowRef, TemporalNativeHost
from nexaweave_execution.temporal_preparation_host import TemporalPreparationHost
from research_browser_fixture import ResearchBrowserSession
from test_connected_preparation_native_launch import RichConnectedChat
from test_durable_native_launch import LIMITS
from test_native_launch_store import factory, migrate_all
from test_preparation_store import real_host, request
from test_protected_reddit_checkpoint import _reddit_backends
from test_temporal_connected_launch import loopback_client, temporal_bridge


pytestmark = [pytest.mark.postgres, pytest.mark.connected_report_temporal]
_reddit_checkpoint_browser = False
_fixture_phase_sink = None
_ARTIFACT_BYTES = 2097152
_CHECKPOINT_OPTIONS = {
    'comment': 'One fresh comment after restoration.',
    'seed_post': {'poster_agent_id': 0, 'content': 'One retained Reddit opening.'},
}


@pytest.mark.asyncio
async def test_owned_reddit_checkpoint_browser_journey(factory, tmp_path, monkeypatch):
    assert _reddit_checkpoint_browser, 'select through --reddit-checkpoint-browser'
    monkeypatch.setattr(shared, '_actual_graph_journey', True)
    monkeypatch.setattr(shared, '_research_browser_journey', True)
    monkeypatch.setattr(shared, '_fixture_phase_sink', _fixture_phase_sink)
    phases = shared.FixturePhases('workbench-reddit-checkpoint-ordinary')
    phases.start('setup')
    deadline = monotonic() + 480

    def remaining(limit):
        available = min(limit, deadline - monotonic() - 25)
        assert available > 0, 'Reddit browser witness reached its cleanup reserve'
        return available

    monkeypatch.chdir(tmp_path)
    migrate_all(factory)
    temporal = await loopback_client()
    input_root = tmp_path / 'native-inputs'
    input_root.mkdir()
    cap = 14
    prep, source_scope, _, chat, _, transport = real_host(
        factory, input_root, cap=cap, chat=RichConnectedChat(), ceiling=2)
    with shared._actual_graph_sources(factory, tmp_path, monkeypatch, prep, source_scope, cap=cap) as selected:
        loop = asyncio.get_running_loop()
        preparation = TemporalPreparationHost(client=temporal, task_queue='mf-reddit-browser-prep-' + uuid4().hex,
                                              trusted_host=prep, allow_dispatch=lambda: True)
        prep.scheduler = preparation.scheduler_for(loop)
        model = BoundedNativeModelFactory(('reddit',), dict(LIMITS), _reddit_backends, cooperative_transport=True)
        host = DurableNativeLaunchHost(preparation_host=prep, connection_factory=factory, runtime_sha256='c' * 64,
                                      model_label='scripted Reddit checkpoint', limits=LIMITS, model_factory=model,
                                      account_id=prep.account_id, ceiling_microusd=4, authorize=lambda: True)
        owners, dispatches = {}, []

        def construct(native_request):
            assert native_request.run_id not in owners
            owner = host.supervisor_factory(native_request)
            assert type(owner.coordinator.driver._factory) is NativeRedditCheckpointFactory
            owners[native_request.run_id] = owner
            return owner

        native = TemporalNativeHost(client=temporal, task_queue='mf-reddit-browser-native-' + uuid4().hex,
                                    trusted_principal='owner', supervisor_factory=construct, allow_dispatch=lambda: True)
        bridge = temporal_bridge(native, loop)

        def dispatch(method, native_request, ref):
            if method == 'start':
                dispatches.append(native_request.run_id)
            return bridge(method, native_request, ref)

        host.attach_temporal(native, dispatch)
        report_log = tmp_path / 'actual-report-sdk-requests.jsonl'
        browser = ResearchBrowserSession(tmp_path, prep, host, None, selected, report_log,
                                         single_platform='reddit', reddit_checkpoint=True)

        async def perform(stage, payload=None):
            remaining(60)
            return await asyncio.to_thread(browser.perform, stage, payload)

        async def finish(stage, binding):
            reviewed = await perform(stage + '-review')
            launch_id = UUID(reviewed['request']['run_id'])
            row = host.store.get('owner', launch_id)
            assert reviewed['preparation'] == binding == row.frozen['identity']['preparation']
            assert row.state == 'planned' and not row.dispatch_claimed
            assert row.workflow is None and row.budget_attempt_id is None
            assert launch_id not in owners and launch_id not in dispatches
            with pytest.raises(NativeRunDenied):
                host.native.get('owner', launch_id)
            started = await perform(stage + '-start')
            row = host.store.get('owner', launch_id)
            assert row.dispatch_claimed and row.budget_attempt_id is not None
            assert started['request'] == reviewed['request'] == row.request.to_wire()
            assert row.workflow == started['workflow'] and row.launch_sha256 == reviewed['launch_sha256']
            receipt = await asyncio.wait_for(native.result(row.request, NativeWorkflowRef(**row.workflow)), remaining(90))
            cleanup = await asyncio.wait_for(native.retry_cleanup(row.request), remaining(20))
            assert not cleanup.cleanup_pending and not cleanup.owner_thread_alive
            final = await perform(stage + '-ready')
            run = host.native.get('owner', launch_id)
            settled = host.store.get('owner', launch_id)
            assert run.state is RunState.completed and run.request == row.request and run.lease_until is None
            assert run.receipt == receipt and receipt.instance_id == run.child.instance_id
            assert run.child.process_id not in {child.pid for child in active_children()}
            assert final['state'] == receipt.outcome == 'completed'
            assert final['receipt'] == receipt.to_wire() == settled.receipt
            assert final['workflow'] == row.workflow == settled.workflow
            assert final['preparation'] == binding and final['launch_sha256'] == settled.launch_sha256
            assert final['cleanup'] == dict(known=True, pending=False, owner_thread_alive=False)
            with factory() as conn:
                budget = host.budget._row(conn, host.account_id, launch_id)
            assert budget.state.value == 'settled' and type(budget.receipt) is NativeBudgetReceipt
            assert budget.attempt_id == row.budget_attempt_id and budget.ceiling_microusd == 4
            assert budget.receipt.launch_sha256 == row.launch_sha256 and budget.receipt.native_receipt == receipt
            driver = owners[launch_id].coordinator.driver
            assert driver._closed and driver._owned is None
            return final, run, driver._factory

        phases.end('setup')
        try:
            async with preparation.worker(), native.worker():
                try:
                    async with browser:
                        browser.ordered_sources()
                        await asyncio.to_thread(shared._browse_saved_pdf, browser, factory, prep, source_scope, selected, cap=cap)
                        phases.start('preparation-plan-start')
                        payload = dict(request(selected.records[0]), schema_version=2, source_revisions=selected.revisions[:])
                        payload['options'].update(platforms=['reddit'], types=['Person', 'Organization'],
                            max_agents=2, seed=7, max_rounds=1, reddit_checkpoint=_CHECKPOINT_OPTIONS,
                            simulation_requirement='Study the retained evidence. Use Reddit.')
                        planned = await perform('preparation-plan', payload)
                        assert planned['state'] == 'planned' and len(planned['actors']) == 2
                        await perform('preparation-start')
                        prep_row = prep.store.get('owner', planned['operation_id'])
                        phases.end('preparation-plan-start')

                        phases.start('preparation-result')
                        workflow = temporal.get_workflow_handle(prep_row.dispatch.workflow_id)
                        await asyncio.wait_for(workflow.result(), remaining(60))
                        ready = await perform('preparation-ready')
                        assert ready['state'] == 'ready' and ready['simulation_executed'] is False
                        assert ready['options'] == planned['options'] == payload['options']
                        assert ready['scope'] == planned['scope'] and ready['project_revision'] == planned['project_revision']
                        assert prep_row.frozen['sources'] == selected.snapshots and not owners and not dispatches
                        prepared = ready['receipt']
                        root = prep.root / prepared['simulation_id']
                        binding = {**browser.references['preparation-ready']}
                        files = prepared['files']
                        assert tuple(item['name'] for item in files) == _NAMES
                        originals = {name: _read(root / name, _ARTIFACT_BYTES) for name in _NAMES}
                        for entry in files:
                            raw = originals[entry['name']]
                            assert (len(raw), sha256(raw).hexdigest()) == (entry['size'], entry['sha256'])
                        config = json.loads(originals['simulation_config.json'])
                        assert len(config['agent_configs']) == len(json.loads(originals['reddit_profiles.json'])) == 2
                        assert config['event_config']['initial_posts'] == [_CHECKPOINT_OPTIONS['seed_post']]
                        assert config['reddit_checkpoint_comment'] == _CHECKPOINT_OPTIONS['comment']
                        with factory() as conn:
                            prep_budget = prep.budget._row(conn, prep.account_id, UUID(ready['operation_id']))
                        assert prep_budget.state.value == 'settled' and type(prep_budget.receipt) is PreparedBudgetReceipt
                        assert prep_budget.receipt.artifact_sha256 == prepared['artifact_sha256']
                        initial_calls = (len(chat.calls), transport.calls)
                        shared._assert_accounted(prep, 6, cap=cap)
                        phases.end('preparation-result')

                        phases.start('reddit-capture')
                        capture, producer, producer_factory = await finish('reddit-capture', binding)
                        checkpoint, output = Path(producer_factory.checkpoint_dir), Path(producer_factory.output_dir)
                        assert checkpoint.parent == output.parent == root.parent and len({checkpoint, output, root}) == 3
                        manifest_raw = _read(checkpoint / _MANIFEST, 7200)
                        manifest = json.loads(manifest_raw)
                        assert capture['checkpoint'] == {'mode': 'capture'} and producer.request.schema_version == 1
                        assert sha256(manifest_raw).hexdigest() == producer.receipt.evidence_sha256
                        assert manifest['clock'] == {'epoch': _EPOCH, 'elapsed_seconds': 60}
                        assert manifest['actor_ids'] == [0, 1] and manifest['owner']['request'] == producer.request.to_wire()
                        assert manifest['config_sha256'] == sha256(originals['simulation_config.json']).hexdigest()
                        capture_pin = _pin(checkpoint / _DB)
                        assert manifest['database'] == capture_pin == _pin(output / _DB)
                        captured = _rows(checkpoint / _DB)
                        assert _rows(output / _DB) == captured
                        assert not captured[2] and len(captured[3]) == 3
                        assert dispatches == [producer.request.run_id]
                        shared._assert_accounted(prep, 10, cap=cap)
                        phases.end('reddit-capture')

                        phases.start('reddit-continue')
                        continued, restored, restore_factory = await finish('reddit-continue', binding)
                        child = Path(restore_factory.output_dir)
                        assert child.parent == root.parent and child not in {root, checkpoint, output}
                        assert Path(restore_factory.checkpoint_dir) == checkpoint and restore_factory.producer == producer.child
                        assert restored.request.schema_version == 4 and restored.request.source_run_id == producer.request.run_id
                        assert restored.request.checkpoint_sha256 == producer.receipt.evidence_sha256
                        assert restored.receipt.evidence_sha256 != producer.receipt.evidence_sha256
                        assert restored.child.instance_id != producer.child.instance_id and restored.owner_id != producer.owner_id
                        pids = {producer.child.process_id, restored.child.process_id}
                        assert len(pids) == 2 and os.getpid() not in pids
                        assert not pids & {process.pid for process in active_children()}
                        assert dispatches == list(owners) == [producer.request.run_id, restored.request.run_id]
                        pin = _pin(child / _DB)
                        assert restored.receipt.evidence_sha256 == pin['sha256']
                        assert not any((child / _DB).samefile(path / _DB) for path in (checkpoint, output))
                        users, posts, comments, trace, recs = _rows(child / _DB)
                        actor = producer.request.seed % 2
                        assert (users, posts) == captured[:2]
                        assert comments == [(1, 1, actor, _CHECKPOINT_OPTIONS['comment'], _COMMENT_TICK)]
                        assert trace[:3] == captured[3] and recs == [(0, 1), (1, 1)]
                        shared._assert_accounted(prep, 14, cap=cap)
                        phases.end('reddit-continue')

                        phases.start('reddit-inspect')
                        assert len(trace) == 4 and [record[4] for record in trace] == [
                            _SIGNUP_TICK, _SIGNUP_TICK, _SEED_TICK, _COMMENT_TICK]
                        expected_records = [
                            dict(index=index, trace_id=trace_id, actor_id=owner, action=action, simulated_at=tick,
                                 data={} if action == 'sign_up' else data)
                            for index, (trace_id, owner, action, data, tick) in enumerate(trace)
                        ]
                        for stage, offset, count, next_offset in (
                            ('reddit-inspect', 0, 3, 3), ('reddit-inspect-next', 3, 1, None),
                        ):
                            observed = await perform(stage)
                            assert (observed['schema_version'], observed['platform']) == (4, 'reddit')
                            assert (observed['offset'], observed['limit'], observed['total_records'],
                                    observed['next_offset']) == (offset, 3, 4, next_offset)
                            for field in ('request', 'preparation', 'checkpoint', 'workflow', 'receipt', 'launch_sha256'):
                                assert observed['launch'][field] == continued[field]
                            assert observed['evidence'] == {'kind': 'reddit_sqlite_trace_v1', 'file': {
                                'name': _DB, 'sha256': pin['sha256'], 'size': pin['bytes'],
                            }}
                            assert observed['records'] == expected_records[offset:offset + count]
                        assert _read(checkpoint / _MANIFEST, 7200) == manifest_raw
                        assert _pin(checkpoint / _DB) == _pin(output / _DB) == capture_pin
                        assert _pin(child / _DB) == pin
                        assert {name: _read(root / name, _ARTIFACT_BYTES) for name in _NAMES} == originals
                        assert not report_log.exists() and (len(chat.calls), transport.calls) == initial_calls
                        assert not (root / '.native_prepared_start_claim').exists()
                        assert browser.reddit_requests == {
                            'reddit-capture-review', 'reddit-capture-start', 'reddit-capture-ready',
                            'reddit-continue-review', 'reddit-continue-start', 'reddit-continue-ready',
                            'reddit-inspect', 'reddit-inspect-next',
                        }
                        phases.end('reddit-inspect')
                finally:
                    drained = await asyncio.wait_for(native.drain_retained(15), 20)
                    assert drained.complete and drained.admission_closed and not drained.pending_run_ids
                    assert drained.retained_count == drained.closed_count
            assert browser.closed and browser.last_proof == dict(
                context_closed=True, browser_closed=True, private_tree_removed=True)
        finally:
            closed = await asyncio.gather(*(asyncio.to_thread(owner.close, 20) for owner in owners.values()),
                                          return_exceptions=True)
            assert all(item is True for item in closed)
        phases.observed_closed()
