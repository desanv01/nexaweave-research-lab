"""Deterministic comparison reporting without models, file access or a graph connection."""
from copy import deepcopy
from uuid import UUID

import pytest

from app.services.experiment_recording import _comparison
from app.services.experiment_report import build_report
from app.services.native_observations_client import NativeObservationsError
from app.services.preparation_client import digest, encoded


def _id(n):
    return str(UUID(int=n, version=4))


def _recording(run, actor, parent=None, *, copies=1, applied=True, no_journal=False):
    mode = {1: 'capture', 2: 'continue', 3: 'fork'}[run]
    scope = dict(schema_version=1, project_id=_id(10), workspace_id=_id(11), graph_id=_id(12),
                 layer='source', run_id=None, branch_id=None)
    item = dict(platform='twitter', index=0, kind='round_end', round=1, actor_id=None,
                sha256=digest({'round': 1}), success=None, record={'round': 1})
    events, journal = [item], []
    change = receipt = None
    status = 'none'
    if mode == 'fork':
        change = dict(kind='withhold_turn_v1', platform='twitter', round=2, actor_id=0)
        status = 'applied' if applied else 'not_applied'
        receipt = dict(event_id=_id(31), kind='diagnostic', platform_index=0, seq=1,
                       action='', platform='twitter', actor_id=0, round=2, outcome='observed',
                       graph_state='verified', sha256='e' * 64, native_id=None,
                       data=dict(status=status, intervention=change, natural_selection=[0, 1] if applied else [1],
                                 effective_selection=[1], reason='turn_withheld' if applied else 'not_selected'))
        journal.append(receipt)
    if parent:
        for i in range(1, copies + 1):
            data = dict(content='<script>SIBLING_ONLY</script>', post_id=i)
            record = dict(action_type='CREATE_POST', agent_id=actor, action_args=data)
            events.append(dict(platform='twitter', index=i, kind='CREATE_POST', actor_id=actor, round=2,
                               record=record, sha256=digest(record), success=True))
            if not no_journal:
                journal.append(dict(event_id=_id(1000 * run + i), kind='action', platform_index=len(journal),
                                    seq=len(journal) + 1, platform='twitter', actor_id=actor, round=2,
                                    outcome='committed', action='CREATE_POST', data=data, native_id=i,
                                    sha256=digest(data), graph_state='verified'))
    manifest = dict(mode=mode, launch_id=_id(run), launch_sha256=digest({'run': run}),
                    project_revision=9, runtime_sha256='b' * 64, artifact_sha256='c' * 64,
                    parent_revision=parent['revision'] if parent else None, cut=1, prefix_records={'twitter': 1},
                    native_sha256='a' * 64, attempt_id=_id(100 + run), instance_id=_id(200 + run),
                    event_sha256=digest(events),
                    journal_sha256=digest([{k: v for k, v in r.items() if k != 'graph_state'} for r in journal]))
    return dict(launch_id=_id(run), parent_id=_id(1) if parent else None, cut=1,
                checkpoint_sha256='a' * 64, intervention=change, receipt=receipt, application=status,
                coverage=['journal_unavailable'] if no_journal else [], manifest=manifest, revision=digest(manifest),
                graph=dict(state='unavailable' if no_journal else 'verified', verified=len(journal),
                           total=len(journal), projection_sha256=digest([])),
                ceiling_microusd='1000', _journal=journal, _events=events, _lanes={'twitter': events}, _scope=scope)


def _pair(*, copies=1, applied=True, no_journal=False):
    parent = _recording(1, None)
    control = _recording(2, 0 if applied else 1, parent, copies=copies, no_journal=no_journal)
    fork = _recording(3, 1, parent, applied=applied)
    return _comparison(parent, control, fork), control, fork


def _claim(report, area):
    return next(r for r in report['claims'] if r['area'] == area)


@pytest.mark.parametrize('language', ['en', 'zh', 'ms'])
def test_report_revisions_reopen_exact_occurrences(language):
    pair = _pair(copies=2)
    snapshot = deepcopy(pair)
    summary = build_report(*pair, language=language, question='summary')
    assert summary == build_report(*pair, language=language, question='summary')
    assert summary['parent_digest'] == pair[0]['digest'] and summary['parent_revision'] is None
    challenge, followup = (build_report(*pair, language=language, question=q, parent_revision=summary['revision'])
                           for q in ('challenge', 'followup'))
    assert len({r['revision'] for r in (summary, challenge, followup)}) == 3
    assert _claim(challenge, 'causality')['verdict'] == 'unsupported'
    assert followup['parent_revision'] == challenge['parent_revision'] == summary['revision']
    assert (_claim(followup, 'publications')['control'], _claim(followup, 'publications')['fork']) == (2, 1)
    assert any(m['metric'] == 'actions' and m['delta'] == -1 for m in _claim(summary, 'counts')['metrics'])
    assert pair == snapshot
    for report in (summary, challenge, followup):
        assert report['revision'] == digest({k: v for k, v in report.items() if k != 'revision'})
        assert len(encoded(report)) <= 60000 and b'SIBLING_ONLY' not in encoded(report)
        refs = {r['id']: r for r in report['evidence']}
        assert {r['arm'] for r in refs.values()} == {'control', 'fork'}
        assert len({r['branch_id'] for r in refs.values()}) == 1
        assert len({r['run_id'] for r in refs.values()}) == 2
        assert all(key in refs for claim in report['claims'] for key in claim['citations'])
        for ref in refs.values():
            side = pair[1] if ref['arm'] == 'control' else pair[2]
            assert ref['scope']['run_id'] == ref['run_id'] == side['launch_id']
            assert ref['parent_id'] == _id(1) and ref['recording_revision'] == side['revision']
            if ref['stream'] == 'journal':
                row = side['_journal'][ref['seq'] - 1]
                assert row['event_id'] == ref['event_id'] and row['platform_index'] == ref['index']
            else:
                assert ref['index'] >= 1 and ref['seq'] is None
                row = side['_lanes'][ref['platform']][ref['index']]
            assert row['sha256'] == ref['sha256'] and row['actor_id'] == ref['actor_id']


def test_unapplied_change_has_no_fabricated_difference_and_preserves_duplicates():
    same = build_report(*_pair(applied=False), language='en', question='summary')
    assert _claim(same, 'intervention')['status'] == 'not_applied'
    assert _claim(same, 'first_difference')['index'] is None
    assert _claim(same, 'publications')['control'] == _claim(same, 'publications')['fork'] == 0
    repeated = build_report(*_pair(applied=False, copies=15), language='en', question='summary')
    different = _claim(repeated, 'publications')
    assert different['control'] == 14 and different['fork'] == 0 and different['omitted'] == 12
    assert len(different['citations']) == 2
    limited = build_report(*_pair(no_journal=True), language='en', question='summary')
    assert _claim(limited, 'publications')['control'] is None


@pytest.mark.parametrize('field', ['scope', 'digest', 'event', 'journal', 'swapped'])
def test_report_rejects_mixed_or_changed_evidence(field):
    comparison, control, fork = _pair()
    if field == 'scope':
        fork['_scope']['workspace_id'] = _id(45)
    elif field == 'digest':
        comparison['digest'] = '0' * 64
    elif field == 'event':
        control['_events'][1]['actor_id'] = 7
    elif field == 'journal':
        fork['_journal'][1]['data']['content'] = 'changed'
    else:
        control, fork = fork, control
    with pytest.raises(NativeObservationsError, match='evidence_invalid'):
        build_report(comparison, control, fork, language='zh', question='summary')


@pytest.mark.parametrize('language,question,parent', [
    ('ms', 'summary', 'a' * 64), ('en', 'challenge', None), ('zh', 'followup', 'bad'),
    ('en', 'freeform', None), ('other', 'summary', None),
])
def test_fixed_intents_and_parent_binding(language, question, parent):
    with pytest.raises(NativeObservationsError, match='invalid_request'):
        build_report(*_pair(), language=language, question=question, parent_revision=parent)
