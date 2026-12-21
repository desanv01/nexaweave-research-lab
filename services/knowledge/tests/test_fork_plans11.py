"""Focused request, restart and protected review contracts for single-change forks."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from nexaweave_execution.native_launch_contracts import (
    LaunchAuthorityError, digest, validate_declaration, validate_identity,
)
from nexaweave_execution.native_run_contracts import InvalidNativeRun, NativeRunRequest
from nexaweave_execution.native_run_store import _row


def _plan(version):
    operation, run, source, project = (str(uuid4()) for _ in range(4))
    event = dict(platform='reddit', index=0, sha256='d' * 64)
    changes = {
        3: dict(kind='swap_active_actor_v1', manifest_sha256='e' * 64, runner_state_sha256='f' * 64),
        4: dict(kind='replace_commenter_v1', actor_id=0, selected_event=event),
        5: dict(kind='withhold_turn_v1', actor_id=7, round=3, platform='twitter', selected_event=event),
    }
    platforms = {3: ['twitter'], 4: ['reddit'], 5: ['twitter', 'reddit']}[version]
    prep = dict(operation_id=operation, plan_sha256='a' * 64)
    binding = dict(source_run_id=source, checkpoint_sha256='c' * 64, intervention=changes[version])
    checkpoint = dict(mode='fork', **binding)
    payload = dict(schema_version=version, launch_id=run, preparation=prep, checkpoint=checkpoint)
    request = dict(schema_version=version, run_id=run, project_id=project, project_revision=1,
                   principal='owner', runtime_sha256='1' * 64, artifact_sha256='2' * 64,
                   platforms=platforms, seed=1, max_rounds=3 if version == 5 else 1,
                   simulation_id='sim_' + UUID(operation).hex, **deepcopy(binding))
    scope = dict(schema_version=1, workspace_id=str(uuid4()), project_id=project, graph_id=str(uuid4()),
                 layer='source', run_id=None, branch_id=None)
    identity = dict(schema_version=version, display_graph_id='test', scope=scope, request=request,
                    preparation=dict(**prep, simulation_id=request['simulation_id'],
                                     artifact_sha256=request['artifact_sha256']),
                    checkpoint=checkpoint, ceiling_microusd='4', model_label='scripted',
                    limits=dict(max_calls=1, max_input_bytes=100, max_output_tokens=10, max_run_seconds=30))
    return payload, identity


@pytest.mark.parametrize('version', [3, 4, 5])
def test_fork_roundtrip_reopens_with_correct_native_profile(version):
    payload, identity = _plan(version)
    assert validate_declaration(payload) == payload
    assert validate_identity(identity) == identity
    wire = identity['request']
    req = NativeRunRequest.from_wire(wire)
    assert req.to_wire() == wire and req.fingerprint == digest(wire)
    # This is the native runs SELECT order. The intervention column alone
    # cannot tell a Twitter V3 request from a Reddit V4 or paired V5 request.
    record = _row((req.run_id, req.principal, req.project_id, req.project_revision, req.simulation_id,
                   req.artifact_sha256, req.runtime_sha256, list(req.platforms), req.seed, req.max_rounds,
                   req.fingerprint, 'declared', False, None, None, None, None, None, None, None, None, None,
                   req.source_run_id, req.checkpoint_sha256, wire['intervention']))
    assert record.request == req
    control = dict(wire, schema_version=2 if version == 3 else version, run_id=str(uuid4()))
    del control['intervention']
    ordinary = NativeRunRequest.from_wire(control)
    assert ordinary.to_wire() == control and ordinary.fingerprint == digest(control)
    assert ordinary.fingerprint != req.fingerprint


@pytest.mark.parametrize('version', [4, 5])
def test_preview_and_plan_bind_the_reviewed_occurrence(version):
    from app.services.native_launch_client import (
        NativeLaunchError, validate_fork_preview_result, validate_payload, validate_result,
    )
    payload, identity = _plan(version)
    checkpoint = payload['checkpoint']
    preview = dict(schema_version=version, launch_id=checkpoint['source_run_id'], launch_sha256='b' * 64,
                   intervention=checkpoint['intervention'], fork_launch_id=payload['launch_id'])
    assert validate_payload('fork_preview', preview) == preview
    assert validate_fork_preview_result(payload, preview) == payload
    result = dict(**identity, launch_sha256=digest(identity), state='planned', workflow=None,
                  receipt=None, cancel_requested=False, error_code=None,
                  authorization={'model_calls_enabled': False},
                  cleanup=dict(known=False, pending=None, owner_thread_alive=None))
    assert validate_result(result, 'test', identity['scope'], payload, 'plan') == result
    other = deepcopy(preview)
    other['intervention']['selected_event']['index'] += 1
    with pytest.raises(NativeLaunchError, match='invalid_reply'):
        validate_fork_preview_result(payload, other)
    identity['request']['intervention'] = other['intervention']
    with pytest.raises(LaunchAuthorityError, match='invalid_request'):
        validate_identity(identity)
    with pytest.raises(NativeLaunchError, match='invalid_reply'):
        validate_result(dict(result, launch_sha256=digest(identity)), 'test', identity['scope'], payload, 'plan')


@pytest.mark.parametrize('version,bad', [
    (3, {'actor_id': 1}), (4, {'actor_id': True}), (4, {'actor_id': -1}), (4, {'actor_id': 8}),
    (4, {'selected_event': None}), (4, {'selected_event': dict(platform='twitter', index=0, sha256='a' * 64)}),
    (4, {'round': 1}), (5, {'platform': 'both'}), (5, {'round': 1}), (5, {'round': 4}),
    (5, {'selected_event': dict(platform='reddit', index=False, sha256='a' * 64)}),
    (5, {'selected_event': dict(platform='reddit', index=0, sha256='a' * 63)}),
    (5, {'kind': 'replace_commenter_v1'}), (5, {'replacement': 0}),
])
def test_fork_rejects_unbound_changes(version, bad):
    _, identity = _plan(version)
    identity['request']['intervention'].update(bad)
    with pytest.raises(InvalidNativeRun):
        NativeRunRequest.from_wire(identity['request'])


def test_reddit_review_excludes_original_commenter_and_outside_roster():
    from app.services.durable_native_launch_host import DurableNativeLaunchHost
    from app.services.native_launch_client import NativeLaunchError

    payload, identity = _plan(4)
    wire = identity['request']
    options = dict(platforms=['reddit'], max_rounds=1, seed=1, max_agents=8, reddit_checkpoint=dict(
        seed_post=dict(poster_agent_id=0, content='Question'), comment='Answer'))
    prep = SimpleNamespace(frozen={'public': dict(actors=[{}, {}, {}], options=options, schema_version=2)},
                           project_id=UUID(wire['project_id']), project_revision=1, receipt=identity['preparation'])
    host = SimpleNamespace(principal='owner', runtime_sha256=wire['runtime_sha256'])
    for actor in range(8):
        checkpoint = dict(payload['checkpoint'], intervention=dict(kind='replace_commenter_v1', actor_id=actor))
        args = host, prep, payload['launch_id'], checkpoint
        if actor in (0, 2):
            req = DurableNativeLaunchHost._checkpoint_request(*args, reddit=True)
            assert req.to_wire()['intervention'] == checkpoint['intervention']
        else:
            with pytest.raises(NativeLaunchError, match='conflict'):
                DurableNativeLaunchHost._checkpoint_request(*args, reddit=True)
