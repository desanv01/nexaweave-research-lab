"""Independent occurrence key for the closed recording reader."""
import json
from types import SimpleNamespace
import pytest

from app.services.experiment_recording import (
    _application, _counts, _difference, _log, _ordered, _reconcile, validate_request,
)
from app.services.native_observations_client import NativeObservationsError


def fixture():
    def post():
        return dict(round=0, timestamp='2026-01-01T00:00:00', agent_id=0,
                    action_type='CREATE_POST', action_args={'content': 'A'}, success=True)
    return [
        dict(event_type='simulation_start'), dict(event_type='round_start', round=0),
        post(), post(), dict(post(), agent_id=1, success=False, action_type='LIKE_POST'),
        dict(event_type='round_end', round=0, actions_count=3),
        dict(event_type='round_start', round=1),
        dict(event_type='round_end', round=1, actions_count=0),
        dict(event_type='simulation_end')]


def read(rows, coverage=None):
    return _log('twitter', b'\n'.join(json.dumps(row).encode() for row in rows),
                set() if coverage is None else coverage, boundary='simulation_end')


@pytest.mark.parametrize("action,ids", [("SEARCH_USER", {"user_ids": []}),
                                        ("SEARCH_POSTS", {"post_ids": [], "comment_ids": []})])
def test_empty_search_needs_all_three_witnesses(action, ids):
    args = dict(ids, query="library")
    item = dict(round=1, actor_id=2, kind=action, success=False,
                record=dict(result="empty", action_args=args))
    trace = {9: (2, action)}
    event = dict(round=1, actor_id=2, kind="action", action=action, platform="reddit",
                 native_id=9, data=dict(args), outcome="empty")
    def matches(events):
        return _reconcile("reddit", [item], trace, events, prefix=0, final=1, reddit=True)
    assert matches([event])
    assert not matches([]) and not matches([event, event])
    assert not matches([dict(event, round=2)]) and not matches([dict(event, native_id=10)])
    assert not matches([dict(event, data=dict(args, query="foreign"))])
    assert not matches([dict(event, outcome="committed")])
    assert not matches([dict(event, data={})])
    assert _reconcile("reddit", [item], trace, [], prefix=1, final=1, reddit=True)
    assert not _reconcile("reddit", [item, item], {9: trace[9], 10: trace[9]},
                          [event, event], prefix=0, final=1, reddit=True)
    args[next(iter(ids))] = [42]
    assert not matches([event])


def test_rebuild_preserves_round_zero_failed_and_identical_occurrences():
    rows = read(fixture())
    assert [r['index'] for r in rows if r['success'] is not None] == [2, 3, 4]
    assert rows[2]['sha256'] == rows[3]['sha256']
    assert _counts(rows) == dict(actors=2, actions=3, successes=2, failures=1)
    assert _counts(rows[6:]) == dict(actors=0, actions=0, successes=0, failures=0)
    assert _ordered({'twitter': rows}, False) == rows


def test_tampering_missing_and_false_end():
    original = fixture()
    partial = set()
    read(original[:3] + original[4:], partial)
    assert 'unverified_totals' in partial
    read(original[:-1], partial)
    assert 'missing_boundary' in partial
    for broken in (original[:2] + [dict(original[2], event_type=None)] + original[3:],
                   original[:-2], original[:5] + original[6:], original + [original[-1]],
                   original[:1] + [dict(original[1], round=True)] + original[2:]):
        with pytest.raises(NativeObservationsError):
            read(broken)


def test_intervention_absence_and_false_claim():
    change = dict(platform='twitter', actor_id=0, round=2, kind='withhold_turn_v1')
    request = SimpleNamespace(schema_version=5, intervention=SimpleNamespace(to_wire=lambda: change))
    event = dict(kind='diagnostic', outcome='observed', actor_id=0, platform='twitter', round=2,
                 data=dict(intervention=change, status='not_applied', natural_selection=[1],
                           effective_selection=[1]))
    assert _application(request, [event], set())[0] == 'not_applied'
    for bad in ([], [event, event], [dict(event, data=dict(event['data'], status='applied'))]):
        with pytest.raises(NativeObservationsError):
            _application(request, bad, set())


def test_first_difference_ignores_only_wall_clock_and_keeps_evidence():
    a, b = fixture(), fixture()
    b[2]['timestamp'] = '2026-12-21T00:00:00'
    lane = lambda sequence: {'_lanes': {'twitter': read(sequence)}}
    assert _difference(lane(a), lane(b), {'twitter': 0}) is None
    b[3]['agent_id'] = 1
    diff = _difference(lane(a), lane(b), {'twitter': 0})
    assert diff['index'] == 3 and diff['control']['actor_id'] == 0 and diff['fork']['actor_id'] == 1


def test_exact_registry_reference_and_conflict():
    ref = dict(launch_id='6d1e6c19-628e-46d5-8790-cd3883a7c487', launch_sha256='a' * 64,
               schema_version=3)
    payload = dict(ref, offset=0, limit=20)
    assert validate_request('recording', payload) == payload
    for invalid in (dict(payload, offset=False), dict(payload, limit=51), dict(payload, scope={})):
        with pytest.raises(NativeObservationsError):
            validate_request('recording', invalid)
    with pytest.raises(NativeObservationsError):
        validate_request('compare', dict(control=ref, fork=ref))
