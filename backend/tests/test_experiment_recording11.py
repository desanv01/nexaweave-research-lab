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


def test_child_census_requires_authenticated_exact_reply(monkeypatch):
    from app.services.experiment_recording import _remote_census
    from app.services.preparation_client import canonical
    from nexaweave_knowledge import graph_channel
    from uuid import uuid4

    row = SimpleNamespace(run_id=uuid4(), launch_sha256='a' * 64,
                          request=SimpleNamespace(runtime_sha256='b' * 64))
    def census(endpoint, role, token, op, payload, **kwargs):
        assert role == 'observe' and op == 'activity_census'
        assert json.loads(payload)['run_id'] == str(row.run_id)
        return canonical(dict(json.loads(payload), result=22, nodes=51, edges=30))
    monkeypatch.setattr(graph_channel, 'call', census)
    assert _remote_census(('loopback', 'test'), row, 22) == (51, 30)
    with pytest.raises(NativeObservationsError, match='evidence_invalid'):
        _remote_census(('loopback', 'test'), row, 21)

    def offline(*args, **kwargs):
        raise graph_channel.Unavailable()
    monkeypatch.setattr(graph_channel, 'call', offline)
    with pytest.raises(NativeObservationsError, match='observations_unavailable'):
        _remote_census(('loopback', 'test'), row, 22)


def test_graph_interpreter_loads_checkpoint_readers_without_engine(tmp_path):
    import os
    from pathlib import Path
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[2]
    script = """
import runpy, sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path.insert(0, str(root / 'services/knowledge/src'))
runtime = runpy.run_path(str(root / 'tools/personal/runtime.py'))
before = list(sys.path)
assert 'app' not in sys.modules
runtime['_bind_checkpoint_readers'](root / 'backend')
assert before == sys.path
from app.services.native_twitter_restore import _read_lineage_input
from app.services.native_paired_checkpoint_bundle import load_paired_checkpoint, paired_anchors
assert not {'torch', 'camel', 'oasis', 'flask'} & sys.modules.keys()
"""
    subprocess.run([sys.executable, '-IB', '-c', script, str(root)], check=True,
                   env=dict(os.environ, PYTHON_DOTENV_DISABLED='1'), cwd=tmp_path, timeout=30)


def test_empty_child_rounds_reconcile_the_prefix_once():
    original = fixture()[:-1]
    following = [dict(event_type='round_start', round=2), dict(event_type='round_end', round=2, actions_count=0),
                 dict(event_type='round_start', round=3), dict(event_type='round_end', round=3, actions_count=0),
                 dict(event_type='simulation_end')]
    logs = read(original + following)
    trace = {1: (0, 'CREATE_POST'), 2: (0, 'CREATE_POST')}
    assert _reconcile('twitter', logs, trace, [], prefix=len(original), final=3, reddit=False)
    assert _counts(logs[len(original):])['actions'] == 0
    assert not _reconcile('twitter', logs[:-2], trace, [], prefix=len(original), final=3, reddit=False)


def test_paired_children_reopen_independently_and_preserve_parent(tmp_path, monkeypatch):
    """Real files and trace verification with a fixed offline launch and journal."""
    from contextlib import closing
    import sqlite3
    from uuid import uuid4
    from app.services import experiment_recording as reader
    from nexaweave_execution.native_owned_binding import _manifest

    root = tmp_path.resolve()
    (root / 'prepared').mkdir()
    platforms = ('twitter', 'reddit')
    names = tuple(name for p in platforms for name in (p + '_simulation.db', p + '/actions.jsonl'))
    with closing(sqlite3.connect(':memory:')) as db:
        db.execute('CREATE TABLE trace (user_id INTEGER, action TEXT)')
        db.executemany('INSERT INTO trace VALUES (?, ?)', [(0, 'create_post')] * 2)
        db.commit()
        image = db.serialize()
    prefix = fixture()[:-1]
    suffix = [dict(event_type='round_start', round=2), dict(event_type='round_end', round=2, actions_count=0),
              dict(event_type='simulation_end')]
    raw = lambda rows: b''.join(json.dumps(item).encode() + b'\n' for item in rows)
    prep = SimpleNamespace(receipt={'state': 'ready'})
    rows, native = {}, {}
    change = dict(kind='withhold_turn_v1', actor_id=0, platform='twitter', round=2)
    parent_id = uuid4()
    for mode in ('capture', 'continue', 'fork'):
        run = parent_id if mode == 'capture' else uuid4()
        identity = dict(schema_version=5, scope={}, checkpoint=dict(mode=mode), ceiling_microusd='10')
        req = SimpleNamespace(simulation_id='prepared', max_rounds=2, platforms=platforms, schema_version=5,
                              artifact_sha256='a'*64, runtime_sha256='b'*64, project_revision=1,
                              fingerprint='c'*64, source_run_id=None, checkpoint_sha256=None, intervention=None)
        evidence = 'd'*64
        if mode != 'capture':
            req.source_run_id, req.checkpoint_sha256 = parent_id, evidence
            if mode == 'fork':
                req.intervention = SimpleNamespace(to_wire=lambda: change)
            directory = root / ('native_paired_run_' + run.hex)
            for p in platforms:
                (directory / p).mkdir(parents=True)
                (directory / (p + '_simulation.db')).write_bytes(image)
                (directory / p / 'actions.jsonl').write_bytes(raw(prefix + suffix))
            evidence = _manifest(directory, names, 2**20)
        receipt = dict(evidence_sha256=evidence)
        rows[str(run)] = SimpleNamespace(request=req, receipt=receipt, run_id=run, launch_sha256='e'*64,
            frozen={'identity': identity}, state='completed', dispatch_claimed=True, cancel_requested=False,
            preparation_id=1)
        instance, attempt = uuid4(), uuid4()
        native[run] = SimpleNamespace(request=req, lease_until=None, child=SimpleNamespace(instance_id=instance),
            attempt_id=attempt, state=SimpleNamespace(value='completed'), cancel_requested=False,
            receipt=SimpleNamespace(instance_id=instance, attempt_id=attempt, to_wire=lambda saved=receipt: saved))
    launch = SimpleNamespace(principal='test', _current=lambda row: (prep, {}),
        preparation=SimpleNamespace(root=root, _artifacts=lambda *_: prep.receipt),
        native=SimpleNamespace(get=lambda _, run: native[run]),
        store=SimpleNamespace(get=lambda _, run: rows[str(run)]))
    sources = reader._sources

    def authenticated_sources(host, row, *args):
        if row.run_id == parent_id:
            return 1, dict.fromkeys(platforms, image), dict.fromkeys(platforms, raw(prefix))
        return sources(host, row, *args)

    def journal(host, row, *args):
        events = []
        if row.request.intervention:
            events.append(dict(kind='diagnostic', platform='twitter', actor_id=0, native_id=None, round=2, outcome='observed',
                data=dict(intervention=change, status='not_applied', natural_selection=[],
                          effective_selection=[], reason='not_selected')))
        return events, dict(state='verified'), None

    monkeypatch.setattr(reader, '_sources', authenticated_sources)
    monkeypatch.setattr(reader, '_authorized', lambda _, ref: rows[ref['launch_id']])
    monkeypatch.setattr(reader, '_journal', journal)
    monkeypatch.setattr(reader, '_pin', lambda host, row, manifest, persist: reader.digest(manifest))
    parent, control, fork = [reader._load(launch, row) for row in rows.values()]
    for child in (control, fork):
        assert child['manifest']['parent_revision'] == parent['revision']
        assert child['manifest']['prefix_records'] == dict.fromkeys(platforms, len(prefix))
        assert 'partial' not in child['coverage']
    comparison = reader._comparison(parent, control, fork)
    assert comparison['first_difference'] is None and comparison['application'] == 'not_applied'
    assert [m['delta'] for m in comparison['metrics'] if m['metric'] == 'actions'] == [0, 0]

    control_row = rows[control['launch_id']]
    log = root / ('native_paired_run_' + control_row.run_id.hex) / 'twitter/actions.jsonl'
    log.write_bytes(raw(prefix[1:] + suffix))
    with pytest.raises(NativeObservationsError, match='evidence_invalid'):
        reader._load(launch, control_row)
    log.unlink()
    with pytest.raises(NativeObservationsError, match='observations_unavailable'):
        reader._load(launch, control_row)
    assert reader._load(launch, rows[str(parent_id)]) == parent
    assert reader._load(launch, rows[fork['launch_id']]) == fork
