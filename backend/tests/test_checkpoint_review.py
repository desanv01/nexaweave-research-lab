"""Offline restored review. No engine, launch, budget reservation or provider."""
from contextlib import contextmanager
from importlib.machinery import PathFinder
from multiprocessing import Pipe
import sys
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.services.actor_operations import ActorOperations
from app.services.actor_owner import Endpoint, _finish_restored, _restore, _review
from app.services.native_actor_boundary import _Boundary
from app.services.native_launch_client import NativeLaunchError


def _slot(platform):
    return dict(platform=platform, agent_id=0, entity_id=str(uuid4()), name='A')


@pytest.mark.parametrize('recipients', [(), None])
@pytest.mark.parametrize('failed', [False, True])
def test_restore_defers_recommender_only_inside_isolated_rebuild(monkeypatch, recipients, failed):
    from app.services import actor_owner, native_actor_boundary
    from nexaweave_execution import native_isolation, native_process_worker as worker

    # Exercise the child entry point without changing this interpreter's
    # environment, starting an engine or opening a provider channel.
    monkeypatch.delitem(sys.modules, 'oasis.social_platform.recsys', raising=False)
    before = list(sys.meta_path)
    monkeypatch.setattr(sys, 'meta_path', before.copy())
    events = []
    monkeypatch.setattr(worker, 'scrub_child_environment', lambda: events.append('scrub'))
    monkeypatch.setattr(native_isolation, 'restrict_engine', lambda: events.append('isolate'))

    def rebuild(*args, **kwargs):
        assert events == ['scrub', 'isolate']
        assert isinstance(sys.meta_path[sys.meta_path.index(PathFinder) - 1], worker._RecommenderFinder)
        events.append('restore')
        if failed:
            raise ValueError
        return object()

    def serve(*args):
        assert sys.meta_path == before
        events.append('serve')

    monkeypatch.setattr(native_actor_boundary, 'restored_boundary', rebuild)
    monkeypatch.setattr(actor_owner, '_review' if recipients is not None else '_serve', serve)
    pipe = Mock()
    _restore(pipe, None, None, {}, recipients)
    assert events == ['scrub', 'isolate', 'restore'] + ([] if failed else ['serve'])
    assert sys.meta_path == before
    assert pipe.send_bytes.called == failed
    pipe.close.assert_called_once()


def _review_copy(slots, recipients):
    records = [(slot, dict(slot, round=1, memory=[slot['platform']]), {}) for slot in slots]
    boundary = _Boundary(records, 1, dict(mode='restored'))
    endpoint = Endpoint(SimpleNamespace(run_id=uuid4()))
    endpoint.owner = dict(run_id=str(endpoint.request.run_id))
    endpoint.pipe, sender = Pipe(duplex=False)
    with sender:
        _review(sender, boundary, endpoint.owner, recipients)
    with pytest.raises(ValueError, match='inactive'):
        boundary.describe()
    endpoint.read_review(recipients)
    assert endpoint.closed
    return endpoint


def test_review_uses_only_requested_account_and_matches_start_binding():
    slots = [_slot('reddit'), _slot('twitter')]
    key = ('twitter', 0, slots[1]['entity_id'])
    roster = _review_copy(slots, ())
    owner = _review_copy(slots, (key,))
    assert roster.info == owner.info and roster.contexts == []
    assert owner.contexts == [dict(slots[1], round=1, memory=['twitter'])]
    with pytest.raises(NativeLaunchError, match='conflict'):
        _review_copy(slots, (('twitter', 0, slots[0]['entity_id']),))
    plan = dict(mode='restored', recipients=[slots[1]], round=1, kind='interview',
                language='en', questions=['What did you see?'], hosted=True, model='test',
                input_bytes=12288, output_tokens=512)
    ops = object.__new__(ActorOperations)
    start = Mock()
    start.call.return_value = owner.contexts[0]
    assert ops.inputs(owner, plan, 0, []) == ops.inputs(start, plan, 0, [], 'command')
    start.call.assert_called_once_with('context', platform='twitter', agent_id=0, command_id='command')
    with pytest.raises(NativeLaunchError, match='conflict'):
        ops.inputs(owner, dict(plan, recipients=[slots[0]]), 0, [])


@pytest.mark.parametrize('failure', ['cleanup', 'revoked', None])
def test_restored_plan_saved_only_after_reader_exit_and_reauthorization(failure):
    ops = object.__new__(ActorOperations)
    ops.binding, ops.store = ('owner', {}), Mock()
    ops.freeze = Mock(return_value=({'recipients': [1]}, []))
    ops.inputs = Mock(return_value=(b'private', ['context', 'prompt']))
    ops.summary = lambda result: result
    row, order = object(), []

    @contextmanager
    def boundary(payload, *, review):
        assert review
        yield object(), row
        if failure == 'cleanup':
            raise NativeLaunchError('native_launch_unavailable')
        order.append('closed')

    def authorize(ref, *, generate):
        assert generate and order == ['closed']
        if failure == 'revoked':
            raise NativeLaunchError('unauthorized')
        order.append('authorized')
        return row

    ops.boundary, ops.source = boundary, authorize
    payload = dict(source={}, mode='restored')
    if failure:
        with pytest.raises(NativeLaunchError):
            ops.plan(payload)
        ops.store.put.assert_not_called()
    else:
        ops.plan(payload)
        assert order == ['closed', 'authorized']
        ops.store.put.assert_called_once_with(*ops.binding, {'recipients': [1], 'bindings': [['context', 'prompt']]})


@pytest.mark.parametrize('alive, code', [([True, False], 'native_launch_unavailable'),
                                       ([True, True], 'native_launch_uncertain')])
def test_forced_reader_shutdown_is_not_a_success(alive, code):
    endpoint, process = Mock(), Mock(pid=1)
    process.is_alive.side_effect = alive
    with pytest.raises(NativeLaunchError, match=code):
        _finish_restored(endpoint, process, review=True)
    endpoint.call.assert_not_called()
    process.terminate.assert_called_once()
    assert process.close.called == (not alive[-1])
