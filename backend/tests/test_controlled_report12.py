"""Illustrative controlled comparisons over synthetic, sealed reader DTOs."""
from copy import deepcopy
from math import sqrt
from uuid import UUID

import pytest

from app.services.controlled_report import build_report
from app.services.native_observations_client import NativeObservationsError
from app.services.preparation_client import digest, encoded


def _id(n):
    return str(UUID(int=n, version=4))


def _plan(*specs, factor='seed', platforms=('twitter',)):
    members = []
    for k, (seed, actors, rounds, state) in enumerate(specs, 1):
        replicate = 1 + sum((seed, actors, rounds) == (m['seed'], m['actors'], m['rounds']) for m in members)
        members.append(dict(ordinal=k, seed=seed, actors=actors, rounds=rounds, state=state,
                            model='fixture', launch_id=_id(k), replicate=replicate, ceiling_microusd='1000',
                            charge='settled' if state == 'completed' else 'none'))
    return dict(experiment_id=_id(100), project_id=_id(101), project_revision=8,
                revision='f' * 64, title='<script>FORBIDDEN</script>', factor=factor,
                platforms=list(platforms), members=members)


def _seal(side):
    journal = side['_journal']
    manifest = side['manifest']
    manifest.update(event_sha256=digest(side['_events']), journal_count=len(journal),
                    journal_sha256=digest([{k: v for k, v in row.items() if k != 'graph_state'} for row in journal]))
    side['revision'] = digest(manifest)
    side['graph'] = dict(state='verified' if journal else 'unavailable', total=len(journal),
                         verified=len(journal), projection_sha256=digest([]))
    return side


def _side(plan, ordinal, actions, *, exposed=(), responses=(), no_journal=False, seed_post=True):
    """Actions are actor IDs for round one, or (round, actor) tuples."""
    member = plan['members'][ordinal - 1]
    events, journal, lanes, inventory = [], [], {}, {}
    for platform, items in actions.items():
        lane = lanes[platform] = []
        inventory[platform] = dict(database_sha256='a' * 64, log_sha256='b' * 64,
                                   tables={'user': dict(rows=member['actors'], sha256='c' * 64)})
        offset = len(journal)

        def log(kind, actor=None):
            payload = dict(action_args={}, content='UNTRUSTED_TEXT', kind=kind, actor_id=actor)
            lane.append(dict(index=len(lane), platform=platform, kind=kind, actor_id=actor,
                             round=number, success=None if actor is None else True, sha256=digest(payload),
                             record=payload))

        def emit(kind, outcome, actor=None, action='', **data):
            seq = len(journal) + 1
            item = dict(platform=platform, round=number, actor_id=actor, kind=kind, action=action,
                        outcome=outcome, native_id=seq, data=data, platform_index=len(journal) - offset,
                        seq=seq, event_id=_id(seq + ordinal * 10000), graph_state='verified')
            journal.append(dict(item, sha256=digest(item)))

        for number in range(member['rounds'] + 1):
            log('round_start')
            emit('round_start', 'started')
            if number == 0:
                for actor in range(member['actors']):
                    emit('diagnostic', 'observed', actor, reason='signup', user_id=actor)
                if seed_post:
                    emit('seed', 'committed', 0, 'CREATE_POST', post_id=11)
                    log('CREATE_POST', 0)
            else:
                for actor in range(member['actors']):
                    emit('selection', 'selected', actor)
                    if (number, actor) in exposed:
                        emit('exposure', 'observed', actor, 'REFRESH', post_ids=[11, 11])
                for item in items:
                    r, actor = (1, item) if isinstance(item, int) else item
                    if r == number:
                        if (r, actor) in responses:
                            emit('action', 'committed', actor, 'CREATE_COMMENT', post_id=11, comment_id=len(journal))
                            log('CREATE_COMMENT', actor)
                        else:
                            emit('action', 'committed', actor, 'CREATE_POST', post_id=100 + len(journal))
                            log('CREATE_POST', actor)
            emit('round_end', 'completed')
            log('round_end')
        events.extend(lane)
    manifest = dict(mode='ordinary', launch_id=member['launch_id'], project_revision=plan['project_revision'],
                    parent_revision=None, launch_sha256='c' * 64, request_sha256='a' * 64, runtime_sha256='b' * 64,
                    artifact_sha256='c' * 64, native_sha256='d' * 64, inventory=inventory, reconstructed_graph=None,
                    attempt_id=_id(200 + ordinal), instance_id=_id(300 + ordinal))
    scope = dict(project_id=plan['project_id'], workspace_id=_id(501), graph_id=_id(502),
                 layer='source', run_id=None, branch_id=None)
    return _seal(dict(launch_id=member['launch_id'], parent_id=None, manifest=manifest, _lanes=lanes,
                      _events=events, _journal=[] if no_journal else journal, _scope=scope,
                      coverage=['journal_unavailable'] if no_journal else [], ceiling_microusd='1000'))


def _metric(report, name, platform='twitter'):
    return next(row for row in report['metrics'] if row['platform'] == platform and row['metric'] == name)


def _report(plan, sides, left=1, right=2, language='en', **kwargs):
    return build_report(plan, sides, left=left, right=right, language=language, **kwargs)


@pytest.mark.parametrize('language', ['en', 'zh', 'ms'])
def test_mixed_signed_matched_population_reversal_and_pinned_questions(language):
    plan = _plan((11, 2, 1, 'completed'), (11, 3, 1, 'completed'),
                 factor='population', platforms=('twitter', 'reddit'))
    sides = {1: _side(plan, 1, dict(twitter=[0, 0, 1, 1], reddit=[0] * 5)),
             2: _side(plan, 2, dict(twitter=[0, 0, 1, 2, 2, 2], reddit=[1] * 4))}
    saved = deepcopy((plan, sides))
    report = _report(plan, sides, language=language)
    assert report['direction'] == 'mixed'
    assert report['digest'] == digest({k: v for k, v in report.items() if k != 'digest'})
    assert 'FORBIDDEN' not in report['markdown'] and b'UNTRUSTED_TEXT' not in encoded(report)
    reverse = _report(plan, sides, left=2, right=1, language=language)
    for platform, delta in [('twitter', 2), ('reddit', -1)]:
        assert _metric(report, 'logged_actions', platform)['delta'] == delta
        assert _metric(reverse, 'logged_actions', platform)['delta'] == -delta
    assert _metric(report, 'matched_actions')['delta'] == -1
    assert _metric(report, 'unmatched_actions')['delta'] == 3
    assert _metric(report, 'per_actor')['left'] == _metric(report, 'per_actor')['right'] == 2
    refs = [report['citations'][key] for key in _metric(report, 'logged_actions')['left_citations']]
    copies = [row for row in refs if row['actor_id'] == 0]
    assert len(copies) == 2 and copies[0]['sha256'] == copies[1]['sha256'] and copies[0]['index'] != copies[1]['index']
    assert all(key in report['citations'] for claim in report['claims'] for key in claim['citations'])
    assert _report(plan, sides, language=language) == report
    for question in ('followup', 'challenge'):
        result = _report(plan, sides, language=language, question=question, parent_revision=report['digest'])
        assert result['parent_revision'] == report['digest'] != result['digest']
        assert result['metrics'] == report['metrics']
        assert result['limits'][0] in result['answer'] if question == 'challenge' else '+3' in result['answer']
        with pytest.raises(NativeObservationsError, match='conflict'):
            _report(plan, sides, language=language, question=question, parent_revision=reverse['digest'])
    assert saved == (plan, sides)


def test_eligible_turn_rates_are_deduplicated_and_pooled_separately():
    plan = _plan((11, 2, 3, 'completed'), (23, 2, 3, 'completed'))
    turns = [(1, 0), (1, 1), (2, 0), (2, 1), (3, 0)]
    sides = {1: _side(plan, 1, dict(twitter=[*turns, (1, 0)]), exposed=turns[:4], responses=turns[:2]),
             2: _side(plan, 2, dict(twitter=turns), exposed=turns, responses=turns[:3])}
    report = _report(plan, sides)
    row = _metric(report, 'exposure_rate')
    assert (row['left'], row['right'], row['delta'], row['delta_unit']) == (50, 60, 10, 'percentage_points')
    assert (row['left_numerator'], row['left_denominator']) == (2, 4)
    group = next(r for r in report['distributions'] if r['metric'] == 'exposure_rate')
    assert group['pooled_rate'] == pytest.approx(500 / 9)
    assert group['member_rate_mean'] == 55
    # Reverse the only first-round exposure for actor 1 and their response.
    journal = sides[1]['_journal']
    view, post = [e for e in journal if e['round'] == 1 and e['actor_id'] == 1 and e['kind'] in ('exposure', 'action')]
    i, j = view['seq'] - 1, post['seq'] - 1
    journal[i], journal[j] = post, view
    for index in (i, j):
        journal[index].update(seq=index + 1, platform_index=index)
    _seal(sides[1])
    assert _metric(_report(plan, sides), 'exposure_rate')['left_numerator'] == 1


def test_primary_distribution_missing_zero_and_same_seed_repeat():
    plan = _plan((11, 2, 1, 'completed'), (23, 2, 1, 'completed'), (37, 2, 1, 'completed'),
                 (41, 2, 1, 'cancelled'), (11, 2, 1, 'completed'))
    sides = {k: _side(plan, k, dict(twitter=[0] * n)) for k, n in ((1, 0), (2, 2), (3, 4), (5, 7))}
    report = _report(plan, sides, right=4)
    rows = [r for r in report['distributions'] if r['metric'] == 'logged_actions']
    primary, repeat = rows
    assert [v['value'] for v in primary['values']] == [0, 2, 4, None]
    assert (primary['observed'], primary['missing'], primary['mean'], primary['median']) == (3, 1, 2, 2)
    assert primary['population_sd'] == pytest.approx(sqrt(8 / 3), abs=1e-9)
    assert primary['missing_total'] is None and repeat['distinct_seeds'] == 1
    assert [v['value'] for v in repeat['values']] == [0, 7]
    zero = _metric(report, 'logged_actions')
    assert zero['left'] == 0 and zero['right_reason'] == 'cancelled' and zero['delta'] is None
    assert report['citations'][zero['left_citations'][0]]['stream'] == 'inventory'
    assert _metric(report, 'exposure_rate')['left_reason'] == 'no_eligible_exposures'


@pytest.mark.parametrize('effects', [(2, -1, 0), (2, -1, 1, None)])
def test_seed_blocks_ties_and_omission_bounds(effects):
    specs, counts = [], {}
    for seed, effect in enumerate(effects):
        specs.extend(((seed, 2, 1, 'completed'), (seed, 3, 1, 'completed' if effect is not None else 'failed')))
        counts[len(specs) - 1] = 1
        if effect is not None:
            counts[len(specs)] = 1 + effect
    plan = _plan(*specs, factor='population')
    sides = {k: _side(plan, k, dict(twitter=[0] * n)) for k, n in counts.items()}
    report = _report(plan, sides)
    group = next(r for r in report['pairs'] if r['metric'] == 'logged_actions')
    assert tuple(v['delta'] for v in group['values']) == effects
    if len(effects) == 3:
        assert group['mean'] == pytest.approx(1 / 3)
        assert group['median'] == 0 and group['increases'] == group['decreases'] == group['ties'] == 1
    else:
        assert group['positive_share'] == pytest.approx(2 / 3)
        assert (group['positive_share_min'], group['positive_share_max']) == (0.5, 0.75)
    assert _metric(_report(plan, sides, right=4), 'logged_actions')['delta_reason'] == 'unmatched_seeds'


def test_common_horizon_graph_gap_and_no_journal_or_platform():
    plan = _plan((11, 2, 2, 'completed'), (11, 2, 3, 'completed'), factor='horizon', platforms=('twitter', 'reddit'))
    sides = {1: _side(plan, 1, dict(twitter=[0], reddit=[]), no_journal=True),
             2: _side(plan, 2, dict(twitter=[0, (3, 1)]))}
    sides[2]['graph']['state'] = 'pending'
    report = _report(plan, sides)
    assert _metric(report, 'logged_actions')['delta'] == 0
    assert report['extensions'][0]['logged_actions'] == 1
    assert _metric(report, 'committed')['left_reason'] == 'journal_unavailable'
    assert _metric(report, 'committed')['right'] == 1 and _metric(report, 'graph_events')['right'] is None
    assert _metric(report, 'logged_actions', 'reddit')['right_reason'] == 'inapplicable'
    assert report['direction'] == 'unknown'


def test_unequal_clocks_keep_operands_and_block_pooled_results():
    plan = _plan((11, 2, 2, 'completed'), (23, 2, 2, 'completed'))
    sides = {k: _side(plan, k, dict(twitter=[0] * k)) for k in (1, 2)}
    for ordinal, side in sides.items():
        for e in side['_journal']:
            e['simulated_minutes'] = max(0, e['round'] - 1) * 30 * ordinal
        _seal(side)
    report = _report(plan, sides)
    row = _metric(report, 'logged_actions')
    assert (row['left'], row['right'], row['delta'], row['delta_reason']) == (1, 2, None, 'different_clocks')
    assert all(group['observed'] == 0 for group in report['distributions'])


def test_transfer_copy_is_separate_from_own_activity_and_exposure():
    plan = _plan((11, 2, 2, 'completed'), (23, 2, 2, 'completed'), platforms=('twitter', 'reddit'))
    sides = {k: _side(plan, k, dict(twitter=[0], reddit=[(2, 0)])) for k in (1, 2)}
    side = sides[1]
    source, arrival = [e for e in side['_journal'] if e['kind'] == 'action']
    link = dict(id='copy', source='twitter', source_round=1, source_trace_id=source['native_id'],
                source_object_id=source['data']['post_id'], destination='reddit', due_round=2, status='queued')
    lane = side['_lanes']['twitter']
    index = next(i for i, e in enumerate(lane) if e['kind'] == 'round_end' and e['round'] == 1)
    lane.insert(index, dict(platform='twitter', kind='propagation', actor_id=None, round=1,
                            success=None, record=dict(transfer=link), sha256=digest(link)))
    for i, e in enumerate(lane):
        e['index'] = i
    side['_events'] = lane + side['_lanes']['reddit']
    arrival['kind'] = 'transfer'
    arrival['data'].update(transfer_id='copy', source_platform='twitter', source_trace_id=source['native_id'])
    copied = next(e for e in side['_lanes']['reddit'] if e['round'] == 2 and e['kind'] == 'CREATE_POST')
    copied['record']['action_args']['propagation'] = dict(link, status='delivered')
    _seal(side)
    report = _report(plan, sides)
    assert _metric(report, 'logged_actions', 'reddit')['left'] == 0
    assert _metric(report, 'transfers', 'reddit')['left'] == 1
    assert report['transfers'][0]['status'] == 'delivered'
    assert report['transfers'][0]['exposure_count'] == 0
    assert len(report['transfers'][0]['occurrences']) == 3


@pytest.mark.parametrize('change', ('scope', 'log', 'journal', 'missing', 'sibling', 'swapped'))
def test_refuses_changed_or_unbound_evidence(change):
    plan = _plan((11, 2, 1, 'completed'), (23, 2, 1, 'completed'))
    sides = {k: _side(plan, k, dict(twitter=[0])) for k in (1, 2)}
    if change == 'scope':
        sides[1]['_scope']['graph_id'] = _id(444)
    elif change == 'log':
        sides[2]['_lanes']['twitter'][0]['kind'] = 'CREATE_POST'
    elif change == 'journal':
        sides[1]['_journal'][0]['actor_id'] = 1
    elif change == 'missing':
        del sides[1]
    elif change == 'sibling':
        sides[2]['parent_id'] = _id(3)
    else:
        sides[1], sides[2] = sides[2], sides[1]
    with pytest.raises(NativeObservationsError):
        _report(plan, sides)


def test_shared_actors_come_from_selected_pair_in_three_level_design():
    plan = _plan(*[(11, n, 1, 'completed') for n in (2, 3, 4)], factor='population')
    sides = {i: _side(plan, i, dict(twitter=events))
             for i, events in enumerate(([0], [0, 2], [0, 3]), 1)}
    report = _report(plan, sides, left=2, right=3)
    assert report['shared_actor_ids'] == [0, 1, 2]
    assert _metric(report, 'matched_actions')['delta'] == -1
    assert _metric(report, 'unmatched_actions')['delta'] == 1
