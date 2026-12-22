"""Version 3 descriptive comparisons over authorized, sealed, fresh native runs.

The host owns access, frozen profile matching and revision storage.  This reader
never opens files or makes decisions, and never treats checkpoint siblings as
independent draws. References are local to the returned report digest.
"""
from collections import Counter, defaultdict
from statistics import mean, median, pstdev
import re

from .native_observations_client import NativeObservationsError
from .preparation_client import digest, encoded, integer, sha, uuid_string


_PLATFORMS = ('twitter', 'reddit')
_FACTOR = dict(seed='seed', population='actors', horizon='rounds')
_RESPONSES = ('CREATE_COMMENT', 'QUOTE_POST', 'REPOST')
_UNITS = {
    'logged_actions': 'actions', 'matched_actions': 'actions', 'unmatched_actions': 'actions',
    'per_actor': 'actions_per_actor', 'logged_failures': 'actions',
    'attempted': 'attempts', 'rejected': 'attempts', 'abstained': 'attempts',
    'journal_failures': 'attempts', 'committed': 'effects', 'matched_committed': 'effects',
    'unmatched_committed': 'effects', 'transfers': 'deliveries', 'graph_events': 'events',
    'eligible': 'turns', 'selected_natural': 'turns', 'selected': 'turns',
    'eligible_actors': 'actors', 'selected_actors': 'actors', 'exposures': 'feeds',
    'exposed_turns': 'turns', 'responsive_turns': 'turns', 'exposed_actors': 'actors',
    'responsive_actors': 'actors', 'unlinked_publications': 'publications', 'exposure_rate': 'percent',
}
_SERIES = ('logged_actions', 'matched_actions', 'committed', 'exposure_rate')
_BLOCKERS = frozenset(('partial', 'unverified_totals', 'missing_boundary'))
_LIMIT = 2 * 1024 * 1024


def _require(condition, code='evidence_invalid'):
    if not condition:
        raise NativeObservationsError(code)


def _validate(plan, sides):
    """Re-bind the decoded streams, roster, context and project to the seal."""
    members = plan['members']
    _require(2 <= len(members) <= 16 and plan['factor'] in _FACTOR
             and len(set(plan['platforms'])) == len(plan['platforms'])
             and set(plan['platforms']) in ({'twitter'}, {'reddit'}, set(_PLATFORMS)))
    by_id = {integer(m['ordinal'], 1, len(members)): m for m in members}
    _require(len(by_id) == len(members) and all(type(k) is int for k in sides)
             and sides.keys() == {k for k, m in by_id.items() if m['state'] == 'completed'})
    launches, instances, settings = set(), set(), set()
    scope = None
    for k, m in sorted(by_id.items()):
        integer(m['actors'], 2, 8)
        integer(m['rounds'], 1, 24)
        integer(m['seed'], 0, 4294967295)
        _require(all(m[field] == members[0][field] for field in ('actors', 'rounds', 'model')
                     if field != _FACTOR[plan['factor']]))
        key = (m['seed'], m['actors'], m['rounds'], m['model'], integer(m.get('replicate', 1), 1, 16))
        _require(key not in settings)
        settings.add(key)
        if m.get('launch_id') is not None:
            _require(m['launch_id'] not in launches)
            launches.add(m['launch_id'])
        if k not in sides:
            continue
        side = sides[k]
        seal, source = side['manifest'], side['_scope']
        if scope is None:
            scope = source
        _require(source == scope and scope['project_id'] == plan['project_id']
                 and scope['layer'] == 'source' and scope['branch_id'] is scope['run_id'] is None
                 and side['parent_id'] is None and seal['parent_revision'] is None
                 and seal['mode'] == 'ordinary' and seal['project_revision'] == plan['project_revision']
                 and seal['launch_id'] == side['launch_id'] == uuid_string(m['launch_id'])
                 and seal['instance_id'] not in instances and side['revision'] == digest(seal)
                 and seal['event_sha256'] == digest(side['_events'])
                 and seal['journal_sha256'] == digest([
                     {key: value for key, value in e.items() if key != 'graph_state'}
                     for e in side['_journal']]))
        instances.add(seal['instance_id'])
        for field in ('launch_sha256', 'artifact_sha256'):
            if m.get(field) is not None:
                _require(m[field] == seal[field])
        if 'runtime_sha256' in plan:
            _require(plan['runtime_sha256'] == seal['runtime_sha256'])
        if m.get('recording_revision') is not None:
            _require(m['recording_revision'] == side['revision'])
        lanes = side['_lanes']
        _require(lanes.keys() == seal['inventory'].keys() and lanes.keys() <= set(plan['platforms'])
                 and len(side['_events']) == sum(map(len, lanes.values())))
        for platform, lane in lanes.items():
            _require(lane == [e for e in side['_events'] if e['platform'] == platform]
                     and all(e['index'] == i for i, e in enumerate(lane)))
        offsets = Counter()
        for seq, e in enumerate(side['_journal'], 1):
            p = e['platform']
            _require(e['seq'] == seq and p in lanes and e['platform_index'] == offsets[p]
                     and not e['data'].get('inherited'))
            offsets[p] += 1
        _require(len(side['_journal']) == seal['journal_count'] == side['graph']['total'])
    return dict(sorted(by_id.items())), scope


def _reference(ordinal, platform, stream, index):
    return f'{ordinal}{"T" if platform == "twitter" else "R"}{stream}{index}'


def _event_ref(ordinal, event):
    journal = 'seq' in event
    return _reference(ordinal, event['platform'], 'J' if journal else 'L',
                      event['platform_index' if journal else 'index'])


def _evidence(ordinal, side, citations, cap):
    """Index occurrences, never text. Missing examples still have a sealed stream and cursor."""
    inventory = side['manifest']['inventory']
    for p in sorted(inventory):
        anchor = _reference(ordinal, p, 'I', 0)
        citations[anchor] = dict(ordinal=ordinal, platform=p, stream='inventory', kind='inventory',
                                 index=None, round=None, actor_id=None, sha256=digest(inventory[p]))
        for name, events in (('recording', side['_lanes'][p]),
                             ('journal', [e for e in side['_journal'] if e['platform'] == p])):
            # Preserve a bounded sample per stream. All cursors refer to the
            # host's authenticated recording and journal page readers.
            if len(events) > cap:
                citations[anchor][name + '_omission'] = dict(
                    offset=cap if name == 'recording' else events[cap]['seq'] - 1,
                    count=len(events) - cap, sha256=digest([e['sha256'] for e in events[cap:]]))
            for i, e in enumerate(events[:cap]):
                item = dict(ordinal=ordinal, platform=p, stream=name, index=i,
                            actor_id=e['actor_id'], round=e['round'], sha256=sha(e['sha256']),
                            kind=e['kind'])
                if name == 'journal':
                    item.update({field: e.get(field) for field in (
                        'event_id', 'seq', 'native_id', 'action', 'outcome', 'recorded_at',
                        'simulated_minutes', 'graph_state')})
                    data = e['data']
                    item.update({key: data[key] for key in (
                        'post_id', 'comment_id', 'original_post_id', 'new_post_id', 'visibility_trace_id',
                        'source_platform', 'source_trace_id', 'source_object_id', 'transfer_id') if key in data})
                    if 'post_ids' in data:
                        item['post_ids_sha256'] = digest(data['post_ids'])
                else:
                    item['success'] = e['success']
                citations[_event_ref(ordinal, e)] = item


def _journal(rows, selected, seeds):
    """A response must follow a witnessed delivery of that same post in one actor-turn."""
    exposed, responded, unlinked = {}, {}, []
    seen = defaultdict(dict)
    feeds = []
    for e in rows:
        turn = (e['round'], e['actor_id'])
        data = e['data']
        if e['outcome'] == 'observed' and 'post_ids' in data and e['native_id'] is not None:
            feeds.append(e)
            if turn in selected:
                for post in seeds.intersection(data['post_ids']):
                    exposed.setdefault(turn, e)
                    seen[turn][post] = e
        if e['kind'] != 'action' or e['outcome'] != 'committed':
            continue
        target = data.get('original_post_id', data.get('post_id'))
        if e['action'] in _RESPONSES and target in seen[turn]:
            responded.setdefault(turn, (seen[turn][target], e))
        elif e['action'] == 'CREATE_POST' or (e['action'] in _RESPONSES and target not in seeds):
            unlinked.append(e)
    return feeds, exposed, responded, unlinked


def _window(member, side, platform, start, end, common, citations):
    """Return value, exclusion reason and both stream anchors for each measure."""
    ordinal = member['ordinal']
    anchor = _reference(ordinal, platform, 'I', 0)
    refs = [anchor] if anchor in citations else []
    values = {}

    def missing(reason):
        for metric in _UNITS:
            values.setdefault(metric, dict(value=None, reason=reason, citations=refs))
        return values

    def put(metric, events, *, number=None, reason=None):
        ids = list(dict.fromkeys(_event_ref(ordinal, e) for e in events))
        shown = [key for key in ids if key in citations][:24]
        values[metric] = dict(value=None if reason else len(events) if number is None else number,
                              reason=reason, citations=refs + shown)
        if len(ids) > len(shown):
            values[metric].update(omitted=len(ids) - len(shown), occurrence_sha256=digest(ids))

    if side is None:
        return missing(member['state'])
    if platform not in side['_lanes']:
        return missing('inapplicable')
    lane = side['_lanes'][platform]
    horizon = list(range(member['rounds'] + 1))
    if _BLOCKERS.intersection(side['coverage']) or any(
            [e['round'] for e in lane if e['kind'] == kind] != horizon
            for kind in ('round_start', 'round_end')):
        return missing('incomplete_window')

    def within(event):
        return event['round'] is not None and start <= event['round'] <= end

    activity = [e for e in lane if within(e) and e['success'] is not None
                and not {'propagation', 'seed_transfer'}.intersection(e['record']['action_args'])]
    put('logged_actions', activity)
    put('logged_failures', [e for e in activity if not e['success']])
    rows = [e for e in side['_journal'] if e['platform'] == platform]
    if not rows or any([e['round'] for e in rows if e['kind'] == kind] != horizon
                       for kind in ('round_start', 'round_end')):
        return missing('journal_unavailable')
    setup = [e for e in rows if e['round'] == 0]
    signups = [e for e in setup if e['kind'] == 'diagnostic' and e['data'].get('reason') == 'signup']
    actors = set(range(member['actors']))
    users = side['manifest']['inventory'][platform]['tables'].get('user', {}).get('rows')
    if users is None or not signups:
        return missing('membership_unavailable')
    _require(users == len(actors) == len(signups) and {e['actor_id'] for e in signups} == actors
             and all(e['actor_id'] == e['data']['user_id'] for e in signups)
             and all(e['actor_id'] in actors for e in activity))
    rows = [e for e in rows if within(e)]
    actions = [e for e in rows if e['kind'] == 'action']
    commits = [e for e in actions if e['outcome'] == 'committed']
    _require(all(e['actor_id'] in actors for e in actions)
             and all(type(e['native_id']) is int for e in commits)
             and len({e['native_id'] for e in commits}) == len(commits))
    for name, events in (('actions', activity), ('committed', commits)):
        put('matched_' + name, [e for e in events if e['actor_id'] in common])
        put('unmatched_' + name, [e for e in events if e['actor_id'] not in common])
    put('per_actor', activity, number=len(activity) / len(actors))
    put('attempted', actions)
    for name, outcome in (('committed', 'committed'), ('rejected', 'rejected'),
                          ('abstained', 'abstained'), ('journal_failures', 'failed')):
        put(name, [e for e in actions if e['outcome'] == outcome])
    deliveries = {}
    for e in rows:
        if e['kind'] == 'transfer' and e['outcome'] == 'committed':
            identity = e['data'].get('transfer_id', e['native_id'])
            prior = deliveries.setdefault(identity, e)
            _require(prior['native_id'] == e['native_id'])
    put('transfers', list(deliveries.values()))
    put('graph_events', rows, reason=None if side['graph']['state'] == 'verified' else 'graph_unverified')
    selections = [e for e in rows if e['kind'] == 'selection']
    if (len(selections) != (end - start + 1) * len(actors)
            or {(e['round'], e['actor_id']) for e in selections}
            != {(r, a) for r in range(start, end + 1) for a in actors}):
        return missing('selection_unavailable')
    eligible = [e for e in selections if e['outcome'] != 'ineligible']
    selected = [e for e in eligible if e['outcome'] == 'selected']
    for name, events in (('eligible', eligible), ('selected', selected)):
        put(name, events)
        put(name + '_actors', events, number=len({e['actor_id'] for e in events}))
    # Fresh launches cannot contain a withheld-turn intervention.
    put('selected_natural', selected)
    seeds = [e for e in setup if e['kind'] == 'seed' and e['outcome'] == 'committed'
             and e['action'] == 'CREATE_POST' and e['native_id'] is not None]
    targets = {e['data']['post_id'] for e in seeds}
    turns = {(e['round'], e['actor_id']) for e in selected}
    feeds, exposed, responded, unlinked = _journal(rows, turns, targets)
    put('exposures', feeds)
    if not seeds:
        return missing('no_seed_target')
    put('unlinked_publications', unlinked)
    shown = list(exposed.values())
    response_events = [e for pair in responded.values() for e in pair]
    for name, turns, events in (('exposed', exposed, shown), ('responsive', responded, response_events)):
        put(name + '_turns', seeds + events, number=len(turns))
        put(name + '_actors', seeds + events, number=len({actor for _, actor in turns}))
    put('exposure_rate', seeds + shown + response_events,
        number=100 * len(responded) / len(exposed) if exposed else None,
        reason=None if exposed else 'no_eligible_exposures')
    return values

def _statistics(observations):
    numbers = [n for n in observations if n is not None]
    return dict(observed=len(numbers), missing=len(observations) - len(numbers),
                min=min(numbers, default=None), max=max(numbers, default=None),
                mean=mean(numbers) if numbers else None, median=median(numbers) if numbers else None,
                population_sd=pstdev(numbers) if numbers else None)


def _effects(deltas):
    stats = _statistics(deltas)
    positives = sum(n is not None and n > 0 for n in deltas)
    return dict(stats, increases=positives, decreases=sum(n is not None and n < 0 for n in deltas),
                ties=deltas.count(0), positive_share=positives / stats['observed'] if stats['observed'] else None,
                positive_share_min=positives / len(deltas),
                positive_share_max=(positives + stats['missing']) / len(deltas))


def _difference(a, b):
    return None if a is None or b is None else b - a


def _distribution(platform, name, group, ids, windows, members):
    values = []
    for k in ids:
        row = windows[k]
        entry = dict(ordinal=k, seed=members[k]['seed'], **row[name])
        if name == 'exposure_rate':
            entry.update(numerator=row['responsive_turns']['value'], denominator=row['exposed_turns']['value'])
        values.append(entry)
    stats = _statistics([v['value'] for v in values])
    stats.update(distinct_seeds=len({v['seed'] for v in values if v['value'] is not None}),
                 planned=len(ids), missing_total=None if stats['missing'] else 0)
    if name == 'exposure_rate':
        total = sum(v['numerator'] for v in values if v['value'] is not None)
        denominator = sum(v['denominator'] for v in values if v['value'] is not None)
        known = sum(v['value'] for v in values if v['value'] is not None)
        stats.update(pooled_numerator=total, pooled_denominator=denominator,
                     pooled_rate=100 * total / denominator if denominator else None,
                     member_rate_mean=stats['mean'])
        # A zero-denominator rate is undefined, not a missing number in [0,100].
        if all(v['reason'] not in ('no_eligible_exposures', 'inapplicable') for v in values):
            stats.update(planned_mean_min=known / len(ids),
                         planned_mean_max=(known + 100 * stats['missing']) / len(ids))
    return dict(platform=platform, metric=name, group=group, values=values, **stats)


def _series(report, members, platform, windows):
    """Every primary setting contributes once. Replicates compare within a setting."""
    groups = defaultdict(list)
    by_seed = defaultdict(dict)
    repeats = defaultdict(list)
    factor = _FACTOR[report['factor']]
    for k, m in members.items():
        level = m[factor]
        repeats[m['seed'], m['actors'], m['rounds'], m['model']].append(k)
        if m.get('replicate', 1) != 1:
            continue
        group = 'primary' if factor == 'seed' else f'{factor}={level}'
        groups[group].append(k)
        by_seed[m['seed']][level] = k
    for setting, ids in repeats.items():
        if len(ids) > 1 or members[ids[0]].get('replicate', 1) != 1:
            groups[f'repeatability.{setting[0]}.{members[ids[0]][factor]}'] = ids
    a, b = (members[report[key]][factor] for key in ('left', 'right'))
    for name in _SERIES:
        for group, ids in groups.items():
            report['distributions'].append(_distribution(platform, name, group, ids, windows, members))
        if factor == 'seed' or a == b:
            continue
        values = []
        for seed, levels in sorted(by_seed.items()):
            if a not in levels and b not in levels:
                continue
            l, r = levels.get(a), levels.get(b)
            before, after = (windows[k][name] if k is not None
                             else dict(value=None, reason='no_planned_partner', citations=[]) for k in (l, r))
            values.append(dict(seed=seed, left=l, right=r, left_value=before['value'], right_value=after['value'],
                               left_reason=before['reason'], right_reason=after['reason'],
                               delta=_difference(before['value'], after['value'])))
        if values:
            report['pairs'].append(dict(platform=platform, metric=name, values=values, left_level=a, right_level=b,
                                        **_effects([v['delta'] for v in values])))


def _panel(report, members, sides, platform):
    a, b = report['left'], report['right']
    common = set(report['shared_actor_ids'])
    shared = min(members[a]['rounds'], members[b]['rounds'])
    reviewed = min(m['rounds'] for m in members.values())

    def clock(k, horizon):
        if k not in sides:
            return ()
        return tuple(e.get('simulated_minutes') for e in sides[k]['_journal']
                     if e['platform'] == platform and e['kind'] == 'round_start' and 1 <= e['round'] <= horizon)

    windows = {k: _window(m, sides.get(k), platform, 1, reviewed, common, report['citations'])
               for k, m in members.items()}
    clocks = {clock(k, reviewed) for k in members} - {()}
    if len(clocks) > 1:
        # Neither of two conflicting clocks can stand in for the design.
        # Retain separately labelled operands below, but do not pool them.
        excluded = {k: {key: (dict(v, value=None, reason='different_clocks') if v['value'] is not None else v)
                        for key, v in row.items()} for k, row in windows.items()}
        _series(report, members, platform, excluded)
    else:
        _series(report, members, platform, windows)
    selected = {}
    for k in (a, b):
        member = members[k]
        selected[k] = (windows[k] if shared == reviewed else _window(
            member, sides.get(k), platform, 1, shared, common, report['citations']))
        if member['rounds'] > shared:
            extra = _window(member, sides.get(k), platform, shared + 1, member['rounds'], common, report['citations'])
            report['extensions'].append(dict(
                platform=platform, ordinal=k, first_round=shared + 1, last_round=member['rounds'],
                logged_actions=extra['logged_actions']['value'], committed=extra['committed']['value'],
                reason=extra['logged_actions']['reason'], committed_reason=extra['committed']['reason'],
                citations=list(dict.fromkeys(extra['logged_actions']['citations'] + extra['committed']['citations']))))
    blocked = 'unmatched_seeds' if report['factor'] != 'seed' and members[a]['seed'] != members[b]['seed'] else None
    if len({clock(a, shared), clock(b, shared)} - {()}) > 1:
        blocked = 'different_clocks'
    for name, unit in _UNITS.items():
        left, right = selected[a][name], selected[b][name]
        delta = None if blocked else _difference(left['value'], right['value'])
        item = dict(metric=name, platform=platform, unit=unit, first_round=1, last_round=shared,
                    delta=delta, delta_unit='percentage_points' if unit == 'percent' else unit,
                    delta_reason=blocked or left['reason'] or right['reason'])
        for key, v in (('left', left), ('right', right)):
            item[key] = v['value']
            item.update({key + '_' + field: value for field, value in v.items() if field != 'value'})
        if name == 'exposure_rate':
            for key, k in (('left', a), ('right', b)):
                item[key + '_numerator'] = selected[k]['responsive_turns']['value']
                item[key + '_denominator'] = selected[k]['exposed_turns']['value']
        report['metrics'].append(item)


def _transfers(ordinal, side):
    """Distinguish source, recorded queue decision, copy and actual feed views."""
    journal = side['_journal']
    origins, arrivals, feeds = {}, {}, defaultdict(list)
    for e in journal:
        p, data = e['platform'], e['data']
        if e['native_id'] is not None:
            origins[p, e['native_id']] = e
        if e['kind'] == 'transfer' and e['outcome'] == 'committed' and 'transfer_id' in data:
            arrivals[data['transfer_id']] = e
        if e['outcome'] == 'observed':
            for post in set(data.get('post_ids', [])):
                feeds[p, post].append(e)
    for entry in side['_events']:
        if entry['kind'] != 'propagation':
            continue
        event = entry['record']['transfer']
        source = origins.get((event['source'], event['source_trace_id']))
        copy = arrivals.get(event['id'])
        status = event['status']
        seen = []
        if copy:
            data = copy['data']
            _require(status == 'queued' and copy['platform'] == event['destination']
                     and copy['round'] == event['due_round'] and data['source_trace_id'] == event['source_trace_id']
                     and data['source_platform'] == event['source'])
            status = 'delivered'
            seen = [e for e in feeds[copy['platform'], data['post_id']] if e['seq'] > copy['seq']]
        elif status == 'queued':
            status = 'pending' if event['due_round'] > max(
                (e['round'] for e in side['_lanes'].get(event['destination'], []) if e['kind'] == 'round_end'),
                default=0) else 'delivery_unverified'
        yield dict(ordinal=ordinal, transfer_id=event['id'], source=event['source'],
                   destination=event['destination'], source_round=event['source_round'],
                   source_trace_id=event['source_trace_id'], source_object_id=event['source_object_id'],
                   due_round=event['due_round'], queue_status=event['status'], status=status,
                   delivery_round=copy['round'] if copy else None,
                   post_id=copy['data']['post_id'] if copy else None,
                   exposure_count=len(seen) if copy else None,
                   occurrences=[_event_ref(ordinal, item) for item in (source, entry, copy, *seen) if item])


def _roster(report, members, sides):
    # Give the two selected runs more space while keeping the 16-member,
    # two-platform inventory inside the host envelope for ordinary rosters.
    others = max(1, len(sides) - 2)
    for k, m in members.items():
        side = sides.get(k)
        row = dict(m, selected=k in (report['left'], report['right']),
                   recording_revision=side['revision'] if side else None,
                   reason=None if side else m['state'])
        if side:
            _evidence(k, side, report['citations'], 96 if row['selected'] else min(72, 320 // others))
            seal = side['manifest']
            row.update(coverage=side['coverage'], graph=side['graph'], inventory=seal['inventory'],
                       ceiling_microusd=side['ceiling_microusd'], setup={})
            row.update({field: seal[field] for field in (
                'attempt_id', 'instance_id', 'launch_sha256', 'request_sha256', 'runtime_sha256',
                'artifact_sha256', 'native_sha256', 'event_sha256', 'journal_count', 'journal_sha256',
                'reconstructed_graph')})
            for p in sorted(side['_lanes']):
                setup = [e for e in side['_journal'] if e['platform'] == p and e['round'] == 0]
                row['setup'][p] = {kind: sum(e['outcome'] == 'committed' and e['kind'] == kind for e in setup)
                                   for kind in ('seed', 'initial_follow', 'transfer')} if setup else None
            if _BLOCKERS.intersection(side['coverage']):
                row['reason'] = 'incomplete_window'
            elif set(side['_lanes']) != set(report['platforms']):
                row['reason'] = 'partial_platforms'
            if row['selected']:
                for transfer in _transfers(k, side):
                    ids = transfer['occurrences']
                    shown = [ref for ref in ids if ref in report['citations']]
                    if len(shown) < len(ids):
                        transfer.update(occurrences=shown, omitted=len(ids) - len(shown),
                                        occurrence_sha256=digest(ids))
                    report['transfers'].append(transfer)
        report['roster'].append(row)
    report['counts'] = dict(planned=len(members), completed=len(sides),
                            states=dict(Counter(m['state'] for m in members.values())),
                            distinct_seeds=len({m['seed'] for m in members.values()}),
                            observed_seeds=len({members[k]['seed'] for k in sides}))
    for flag in ('admitted', 'started'):
        report['counts'][flag] = (sum(m[flag] for m in members.values())
                                  if all(type(m.get(flag)) is bool for m in members.values()) else None)


def _direction(rows):
    deltas = [m['delta'] for m in rows if m['metric'] == 'logged_actions']
    if None in deltas:
        return 'unknown'
    if min(deltas) < 0 < max(deltas):
        return 'mixed'
    if max(deltas) > 0:
        return 'increase'
    return 'decrease' if min(deltas) < 0 else 'tie'

_COPY = {
    'summary': ('How did recorded activity change?', '记录的活动有何变化？', 'Bagaimanakah aktiviti yang direkodkan berubah?'),
    'challenge': ('Does the comparison prove attendance will rise?', '比较能否证明到访人数会上升？',
                  'Adakah perbandingan ini membuktikan kehadiran akan meningkat?'),
    'followup': ('How much did the original actors and other actors contribute?', '原有角色和其他角色各贡献了多少？',
                 'Berapakah sumbangan pelaku asal dan pelaku lain?'),
    'causality': ('Simulated behavior cannot prove a causal effect or predict actual attendance.',
                  '模拟行为无法证明因果效应，也不能预测实际到访人数。',
                  'Tingkah laku simulasi tidak membuktikan sebab akibat atau meramalkan kehadiran sebenar.'),
    'design': ('Descriptive results only. Repeats, platforms and actors do not add independent trials.',
               '仅作描述。重复运行、平台和角色不增加独立试验次数。',
               'Hasil deskriptif sahaja. Ulangan, platform dan pelaku tidak menambah percubaan bebas.'),
    'definition': ('Logged activity excludes round zero and transfers. Commitments require a native effect receipt.',
                   '活动记录不含第零轮和跨平台传递。已提交操作须有原生结果回执。',
                   'Aktiviti log mengecualikan pusingan sifar dan pemindahan. Komitmen memerlukan resit kesan asli.'),
    'rate': ('Count one selected actor-turn per observed feed exposure to a round-zero seed post. A later committed comment, quote or repost on that post in the same turn qualifies once. Rates use percent and differences use percentage points.',
             '每个已选角色在一轮内看到第零轮种子帖只计一次。同一轮随后对该帖提交评论、引用或转发即计一次回应。比率以百分比计，差值以百分点计。',
             'Kira sekali setiap giliran pelaku terpilih yang melihat hantaran awal. Komen, petikan atau perkongsian semula yang disimpan kemudian pada hantaran itu dalam giliran sama dikira sekali. Kadar dalam peratus dan beza dalam mata peratusan.'),
    'scope': ('Source facts and historical graph views cannot be established from these simulation snapshots. Unlinked publications do not establish a topic.',
              '模拟快照不能证实来源事实或还原历史图谱视图。无链接的发布记录不能证实主题。',
              'Petikan simulasi tidak mengesahkan fakta sumber atau paparan graf terdahulu. Penerbitan tanpa pautan tidak mengesahkan topik.'),
    'cost': ('Amounts are ceilings in micro-USD. Actual charges and unbounded missing totals remain unknown.',
             '金额为微美元上限。实际费用及无上界的缺失总量仍未知。',
             'Jumlah ialah had dalam mikro-USD. Caj sebenar dan jumlah hilang tanpa had atas masih tidak diketahui.'),
    'files': ('A digest checks content against a retained copy. It cannot prove authorship or recall a downloaded file.',
              '摘要用于与保留副本核对内容，不能证明作者身份或撤回已下载的文件。',
              'Ringkasan cincang menyemak kandungan dengan salinan disimpan. Ia tidak membuktikan pengarang atau menarik balik fail yang dimuat turun.'),
    'total': ('logged actions', '记录操作', 'tindakan direkodkan'),
    'original': ('shared actors', '共同角色', 'pelaku bersama'),
    'other': ('other actors', '其他角色', 'pelaku lain'),
    'unknown': ('unknown', '未知', 'tidak diketahui'),
    'mixed': ('The platforms moved in opposite directions.', '两个平台的变化方向相反。', 'Platform berubah dalam arah bertentangan.'),
    'roster': ('Planned members', '计划成员', 'Ahli dirancang'),
    'metrics': ('Shared rounds', '共同轮次', 'Pusingan bersama'),
    'extra': ('Additional rounds', '额外轮次', 'Pusingan tambahan'),
    'evidence': ('Evidence', '证据', 'Bukti'),
    'limits': ('Limits', '局限', 'Batasan'),
    'groups': ('Distributions and matched seeds', '分布和配对种子', 'Taburan dan benih sepadan'),
    'header': ('Platform | Measure | Unit | Left | Right | Right − left | References',
               '平台 | 指标 | 单位 | 左 | 右 | 右减左 | 引用',
               'Platform | Ukuran | Unit | Kiri | Kanan | Kanan − kiri | Rujukan'),
    'omitted': ('Some references are sampled. The JSON inventory carries omission counts, cursors and hashes.',
                '部分引用为抽样。JSON 清单列出省略数量、游标和摘要。',
                'Sebahagian rujukan disampel. Inventori JSON mengandungi bilangan yang ditinggalkan, kursor dan cincang.'),
}


def _num(n, reason=None, signed=False):
    if n is None:
        return reason or '—'
    return ('+' if signed and n > 0 else '') + str(n)


def _safe(value):
    # No model text, source excerpt or user-provided Markdown enters a report.
    return str(value) if re.fullmatch(r'[A-Za-z0-9_.=+-]{1,160}', str(value)) else '—'


def _answer(report, t):
    parts = []
    if report['question'] == 'challenge':
        parts.append(t('causality'))
    if report['direction'] == 'mixed':
        parts.append(t('mixed'))
    for p in report['platforms']:
        metrics = {r['metric']: r for r in report['metrics'] if r['platform'] == p}
        facts, refs = [], []
        for name, label in (('logged_actions', 'total'), ('matched_actions', 'original'), ('unmatched_actions', 'other')):
            m = metrics[name]
            delta = _num(m['delta'], t('unknown'), True)
            facts.append(f"{t(label)} {_num(m['left'])} → {_num(m['right'])} ({delta})")
            refs.extend(m['left_citations'] + m['right_citations'])
        sentence = p + ' · ' + ' · '.join(facts)
        if report['question'] == 'followup':
            change, shared, others = (metrics[name]['delta'] for name in (
                'logged_actions', 'matched_actions', 'unmatched_actions'))
            if None not in (change, shared, others):
                _require(change == shared + others)
                sentence += f' · Δ {change:+d} = ({shared:+d}) + ({others:+d})'
        report['claims'].append(dict(platform=p, text=sentence, citations=list(dict.fromkeys(refs)),
                                     metrics=['logged_actions', 'matched_actions', 'unmatched_actions']))
        parts.append(sentence)
    return '\n'.join(parts)


def _markdown(report, t):
    a, b = report['left'], report['right']
    lines = ['# ' + t(report['question']), '', report['experiment_id'] + ' · ' + report['plan_revision'],
             f"{report['factor']} · #{a} → #{b} · {report['language']}", '']
    if report['parent_revision']:
        lines.extend(['parent_revision ' + report['parent_revision'], ''])
    lines.extend([report['answer'], '', '## ' + t('roster'), ''])
    for member in report['roster']:
        lines.append('- #' + str(member['ordinal']) + ' · ' + ' · '.join(
            f'{key} {_safe(member[key])}' for key in ('seed', 'replicate', 'actors', 'rounds', 'model', 'state',
                'charge', 'ceiling_microusd', 'launch_id', 'recording_revision', 'reason') if member.get(key) is not None))
    rows = report['metrics']
    lines.extend(['', f"## {t('metrics')} 1–{rows[0]['last_round']}", '', '| ' + t('header') + ' |',
                  '|---|---|---|---:|---:|---:|---|'])
    for m in rows:
        refs = ', '.join(m['left_citations'] + m['right_citations'])
        cells = [m['platform'], m['metric'], m['unit'], _num(m['left'], m['left_reason']),
                 _num(m['right'], m['right_reason']), _num(m['delta'], m['delta_reason'], True), refs]
        lines.append('| ' + ' | '.join(cells) + ' |')
    for ext in report['extensions']:
        lines.extend(['', f"{t('extra')} #{ext['ordinal']} · {ext['platform']} · "
                      f"{ext['first_round']}–{ext['last_round']} · {t('total')} "
                      + _num(ext['logged_actions'], ext['reason'])])
    lines.extend(['', f"## {t('groups')} · 1–{report['series_last_round']}", ''])
    for group in report['distributions'] + report['pairs']:
        paired = 'group' not in group
        if paired:
            values = [f"#{v['left']} → #{v['right']} " + _num(v['delta'], v['left_reason'] or v['right_reason'], True)
                      for v in group['values']]
        else:
            values = [f"#{v['ordinal']} " + _num(v['value'], v['reason']) for v in group['values']]
        stats = ('observed', 'missing', 'distinct_seeds', 'min', 'max', 'mean', 'median', 'population_sd',
                 'pooled_rate', 'planned_mean_min', 'planned_mean_max', 'increases', 'decreases', 'ties',
                 'positive_share', 'positive_share_min', 'positive_share_max')
        lines.append('- ' + ' · '.join([group['platform'], group['metric'], _safe(group.get('group', 'paired')),
                                        ', '.join(values), *(f'{k} {_num(group[k])}' for k in stats if k in group)]))
    for transfer in report['transfers']:
        lines.append(f"- #{transfer['ordinal']} · {transfer['source']} → {transfer['destination']} · "
                     f"{transfer['source_round']} → {transfer['due_round']} · {_safe(transfer['status'])} · "
                     f"exposures {_num(transfer['exposure_count'])} · {', '.join(transfer['occurrences'])}")
        if transfer.get('omitted'):
            lines.append(f"{t('omitted')} {transfer['omitted']} · {transfer['occurrence_sha256']}")
    lines.extend(['', '## ' + t('limits'), '', *['- ' + line for line in report['limits']],
                  '', '## ' + t('evidence'), ''])
    for key, e in report['citations'].items():
        lines.append(f"- {key} · #{e['ordinal']} · {e['platform']} · {_safe(e.get('action') or e['kind'])} · "
                     f"{e['stream']} {_num(e['index'])} · round {_num(e['round'])} · actor {_num(e['actor_id'])} · "
                     f"trace {_num(e.get('native_id'))} · {e['sha256']}")
    return '\n'.join(lines) + '\n'


def _render(base, question, parent_revision):
    def t(name):
        return _COPY[name][('en', 'zh', 'ms').index(base['language'])]

    report = dict(base, question=question, parent_revision=parent_revision, claims=[])
    report['limits'] = [t(key) for key in ('causality', 'design', 'definition', 'rate', 'scope', 'cost', 'files')]
    if (any(any(field.endswith('_omission') for field in c) for c in report['citations'].values())
            or any('left_omitted' in m or 'right_omitted' in m for m in report['metrics'])):
        report['limits'].append(t('omitted'))
    report['answer'] = _answer(report, t)
    report['markdown'] = _markdown(report, t)
    report['digest'] = digest(report)
    _require(len(encoded(report)) <= _LIMIT, 'result_too_large')
    return report


def build_report(plan, sides, *, left, right, language, question=None, parent_revision=None):
    """Pure derivation over the public plan snapshot and completed _load results."""
    question = 'summary' if question is None else question
    _require(language in ('en', 'zh', 'ms') and question in ('summary', 'challenge', 'followup')
             and (parent_revision is None) == (question == 'summary')
             and type(left) is type(right) is int and left != right, 'invalid_request')
    try:
        members, scope = _validate(plan, sides)
        _require(left in members and right in members, 'invalid_request')
        report = dict(version=3, experiment_id=uuid_string(plan['experiment_id']), title=plan['title'],
                      project_id=plan['project_id'], project_revision=plan['project_revision'], factor=plan['factor'],
                      plan_revision=sha(plan['revision']), platforms=plan['platforms'], language=language,
                      left=left, right=right, source_sha256=plan.get('source_sha256'),
                      scope_sha256=plan.get('scope_sha256', digest(scope)), ceiling_microusd=plan.get('ceiling_microusd'),
                      shared_actor_ids=list(range(min(members[left]['actors'], members[right]['actors']))),
                      series_last_round=min(m['rounds'] for m in members.values()),
                      roster=[], citations={}, metrics=[], extensions=[], distributions=[], pairs=[], transfers=[])
        _roster(report, members, sides)
        for platform in plan['platforms']:
            _panel(report, members, sides, platform)
        report['direction'] = _direction(report['metrics'])
        summary = _render(report, 'summary', None)
        if question == 'summary':
            return summary
        _require(parent_revision == summary['digest'], 'conflict')
        return _render(report, question, parent_revision)
    except (KeyError, TypeError, ValueError, IndexError, OverflowError, RecursionError):
        raise NativeObservationsError('evidence_invalid') from None
