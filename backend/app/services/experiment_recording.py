"""Sealed observations. This module has no runtime launcher, model or graph writer."""
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
import os
import sqlite3
from time import monotonic

from .native_observation_reader import parse_log
from .native_observations_client import (
    NativeObservationsError, LOG_BYTES, OUTPUT_BYTES, RECORDS, RESULT_BYTES,
    encoded, integer, launch_reference, output_names, sha, uuid_string,
)
from .preparation_client import digest
from .run_activity import _authorized


def _require(condition, code='evidence_invalid'):
    if not condition:
        raise NativeObservationsError(code)


def validate_request(operation, value):
    def identity(obj, extra=()):
        _require(type(obj) is dict and set(obj) == {'schema_version', 'launch_id', 'launch_sha256', *extra},
                 'invalid_request')
        integer(obj['schema_version'], 1, 5)
        uuid_string(obj['launch_id'])
        sha(obj['launch_sha256'])

    try:
        if operation == 'recording':
            if 'stream' in value:
                _require(value['stream'] == 'journal', 'invalid_request')
                identity(value, ('offset', 'limit', 'stream'))
            else:
                identity(value, ('offset', 'limit'))
            integer(value['offset'], 0, RECORDS * 2)
            integer(value['limit'], 1, 5 if 'stream' in value else 20)
        elif operation == 'experiment_report':
            _require(type(value) is dict and set(value) == {
                'control', 'fork', 'digest', 'question', 'language', 'parent_revision'}, 'invalid_request')
            validate_request('compare', {k: value[k] for k in ('control', 'fork')})
            sha(value['digest'])
            _require(value['language'] in ('en', 'zh', 'ms')
                     and value['question'] in ('summary', 'challenge', 'followup'), 'invalid_request')
            if value['question'] == 'summary':
                _require(value['parent_revision'] is None, 'invalid_request')
            else:
                sha(value['parent_revision'])
        elif operation == 'compare':
            _require(type(value) is dict and set(value) == {'control', 'fork'}, 'invalid_request')
            for ref in value.values():
                identity(ref)
            _require(value['control']['launch_id'] != value['fork']['launch_id'], 'invalid_request')
        else:
            raise ValueError
        return value
    except (ValueError, TypeError, OverflowError, KeyError):
        raise NativeObservationsError('invalid_request') from None


def _event(platform, index, raw_hash, item):
    kind = item.get('event_type')
    if 'event_type' in item:
        _require(kind in ('simulation_start', 'simulation_end', 'round_start', 'round_end',
                          'propagation', 'propagation_feed', 'bridge_feed')
                 and 'action_type' not in item)
    else:
        _require(type(item.get('action_type')) is str and item['action_type']
                 and type(item.get('agent_id')) is int and item['agent_id'] >= 0
                 and type(item.get('action_args')) is dict and type(item.get('success')) is bool)
        kind = item['action_type']
    number = item.get('round')
    _require((number is None and kind in ('simulation_start', 'simulation_end'))
             or (type(number) is int and number >= 0))
    _require(item.get('platform', platform) == platform)
    return dict(platform=platform, index=index, sha256=raw_hash, round=number,
                actor_id=item.get('agent_id'), kind=kind, success=item.get('success'), record=item)


def _log(platform, blob, coverage, *, boundary):
    result, active, previous, count = [], None, None, 0
    records = parse_log(blob, 0, RECORDS)['records']
    _require(records)
    for row in records:
        item = json.loads(row['raw_json'])
        event = _event(platform, row['index'], row['record_sha256'], item)
        number, kind = event['round'], item.get('event_type')
        if kind == 'simulation_start':
            _require(not result)
        elif kind == 'simulation_end':
            _require(row['index'] == len(records) - 1 and active is None)
        elif kind == 'round_start':
            _require(active is None and (previous is None or number == previous + 1))
            active, count = number, 0
        elif kind == 'round_end':
            _require(active is not None and number == active)
            # Empty, unsuccessful and initial-network rows have distinct native totals.
            if item.get('actions_count') != count:
                coverage.add('unverified_totals')
            previous, active = active, None
        else:
            _require(active is not None and active == number)
            if kind is None:
                count += 1
        result.append(event)
    _require(active is None)
    if result[0]['kind'] != 'simulation_start' or result[-1]['kind'] != boundary:
        coverage.add('missing_boundary')
    return result


def _reddit(blob, row, capture):
    from .native_reddit_observation_reader import _trace_page
    seed = row.request.seed if row.request.intervention is None else row.request.intervention.actor_id
    records = _trace_page(blob, 0, 10, seed, capture=capture)['records']
    return [dict(platform='reddit', index=i, sha256=digest(item),
                 round=int(item['action'] == 'create_comment'), actor_id=item['actor_id'],
                 kind=item['action'].upper(), success=True if item['action'] != 'sign_up' else None,
                 record=item) for i, item in enumerate(records)]


def _rows(blob, trace):
    """Read typed logical rows from a verified in-memory image, never a live SQLite path."""
    _require(blob[:16] == b'SQLite format 3\0' and len(blob) <= OUTPUT_BYTES)
    deadline = monotonic() + 5
    with closing(sqlite3.connect(':memory:')) as db:
        db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 8 * 1024 * 1024)
        db.execute('PRAGMA temp_store=MEMORY')
        db.deserialize(blob)
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA query_only=ON')
        db.set_progress_handler(lambda: int(monotonic() > deadline), 2000)
        tables = {name for name, in db.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND rootpage>0")}
        _require('trace' in tables)
        for index, (cursor, actor, action) in enumerate(db.execute(
                'SELECT rowid,user_id,action FROM trace ORDER BY rowid LIMIT 200001'), 1):
            _require(index <= 200000 and cursor == index and type(action) is str)
            trace[cursor] = (actor, action.upper())
        result = {}
        for name in ('trace', 'post', 'comment', 'follow', 'like', 'dislike', 'mute', 'user'):
            if name not in tables:
                continue
            stream = sha256()
            count = 0
            for values in db.execute(f'SELECT rowid,* FROM "{name}" ORDER BY rowid'):
                count += 1
                _require(count <= 200000, 'result_too_large')
                data = encoded([['blob', len(v), sha256(v).hexdigest()] if isinstance(v, bytes)
                                else [type(v).__name__, v] for v in values])
                stream.update(len(data).to_bytes(8, 'big'))
                stream.update(data)
            result[name] = dict(rows=count, sha256=stream.hexdigest())
        return result


def _no_sidecars(path):
    _require(all(not os.path.lexists(str(path) + ext) for ext in ('-wal', '-shm', '-journal')))


def _sources(launch, row, prep, native, identity):
    """Revalidate the exact host-signed membership before decoding any native content."""
    from .checkpoint_history import _boundary, _verified_input
    from .native_recordings import _root, MAX_JSON
    from .native_twitter_restore import _read_lineage_input
    root = _root(launch.preparation.root)
    request, key = row.request, row.run_id.hex
    prepared = _root(root / request.simulation_id)
    version = identity['schema_version']
    mode = identity.get('checkpoint', {}).get('mode', 'ordinary')
    receipt = row.receipt['evidence_sha256']
    deadline = monotonic() + 14
    cut = None
    blobs, logs = {}, {}
    if mode == 'capture':
        cut = _boundary(launch, row, prep)['completed_round']
        if version == 5:
            from .native_paired_checkpoint_bundle import load_paired_checkpoint, paired_anchors
            scope = dict(principal=launch.principal, project_id=str(row.project_id),
                         project_revision=row.project_revision, knowledge_scope=launch.scope_dto,
                         producer_run_id=str(row.run_id), producer_pid=native.child.process_id)
            anchors = paired_anchors(prepared, launch.display_graph_id, request.simulation_id,
                                     request.seed, request.max_rounds, request.runtime_sha256, scope,
                                     bridge_policy=prep.frozen['public']['options'].get('dynamic_bridge'))
            folder = _root(root / ('native_paired_checkpoint_' + key))
            for p in request.platforms:
                _no_sidecars(folder / (p + '.sqlite3'))
            actual, _, members = load_paired_checkpoint(folder, expected_digest=receipt,
                                                       expected_anchors=anchors, deadline=deadline)
            _require(actual == cut)
            for p in request.platforms:
                blobs[p], logs[p] = members[p + '.sqlite3'], members[p + '.jsonl']
        elif version == 4:
            folder = _root(root / ('native_reddit_checkpoint_' + key))
            manifest = json.loads(_verified_input(folder / 'reddit-checkpoint.json', receipt, 7200, deadline))
            _no_sidecars(folder / 'native.sqlite3')
            blobs['reddit'] = _verified_input(folder / 'native.sqlite3', manifest['database']['sha256'],
                                              4 * 1024 * 1024, deadline)
        else:
            from nexaweave_execution.native_twitter_checkpoint_binding import _read_lineage
            data = _read_lineage(_root(root / ('native_lineage_' + key)))
            _require(sha256(data).hexdigest() == receipt)
            folder = _root(root / ('native_checkpoint_' + key))
            info = json.loads(_verified_input(folder / 'manifest.json', json.loads(data)['manifest_sha256'],
                                              MAX_JSON, deadline))
            _no_sidecars(folder / 'native.sqlite3')
            blobs['twitter'] = _verified_input(folder / 'native.sqlite3', info['database_sha256'], OUTPUT_BYTES, deadline)
            logs['twitter'] = _verified_input(folder / 'actions.jsonl', info['log_sha256'], LOG_BYTES, deadline)
            _verified_input(folder / 'native-memory.bin', info['memory']['sha256'], MAX_JSON, deadline)
            _verified_input(folder / 'native-runner.bin', info['runner_state']['sha256'], 2564, deadline)
    elif version == 4:
        folder = _root(root / ('native_reddit_run_' + key))
        _no_sidecars(folder / 'native.sqlite3')
        from .native_observation_reader import read_owned_blob
        with read_owned_blob(folder, 'native.sqlite3', 4 * 1024 * 1024, receipt) as snapshot:
            blobs['reddit'] = snapshot
    else:
        restored = version in (2, 3)
        folder = (_root(root / ('native_child_' + key)) if restored else
                  _root(root / ('native_paired_run_' + key)) if version == 5 else prepared)
        files = []
        for name in output_names(list(request.platforms), restored=restored):
            path = folder / name
            _root(path.parent)
            is_log = name.endswith('.jsonl')
            if not is_log:
                _no_sidecars(path)
            raw, checksum, _ = _read_lineage_input(path, LOG_BYTES if is_log else OUTPUT_BYTES, deadline)
            files.append(dict(name=name, size=len(raw), sha256=checksum))
            platform = 'twitter' if restored else name.split('/')[0].split('_')[0]
            (logs if is_log else blobs)[platform] = raw
        _require(digest(dict(schema_version=1, files=files)) == receipt)
    return cut, blobs, logs


def _counts(events):
    actions = [e for e in events if e['success'] is not None]
    return dict(actions=len(actions), successes=sum(e['success'] for e in actions),
                failures=sum(not e['success'] for e in actions),
                actors=len({e['actor_id'] for e in actions if e['actor_id'] is not None}))


def _ordered(lanes, paired):
    if not paired:
        return [row for stream in lanes.values() for row in stream]
    # Only the coordinated profile asserts a common logical clock.
    def order(event):
        r = event['round']
        if r is None:
            r = -1 if event['kind'] == 'simulation_start' else 2**53
        return r, int(event['platform'] == 'reddit'), event['index']
    return sorted((e for lane in lanes.values() for e in lane), key=order)


def _journal(launch, row, native, coverage, verify):
    from nexaweave_execution import activity_journal as journal
    request = row.request
    events, projections, models = [], [], []
    offsets = Counter()
    with journal._transaction(launch.connect, snapshot=True) as conn:
        origin = journal._authority(conn, request, launch.scope_dto)
        terminal, current = journal._terminal(conn, request)
        _require(terminal == row and current == native, 'conflict')
        prefix = journal._prefix(conn, request, origin, launch.scope_dto, launch.preparation.root)
        rows = conn.execute(f'SELECT {journal._COLUMNS_EVENT} FROM mf_activity.events e '
                            'WHERE run_id=%s ORDER BY seq LIMIT 20001', (row.run_id,))
        for index, stored in enumerate(rows, 1):
            event = journal._unpack(request, origin, stored)
            p = event['platform']
            _require(index <= 20000 and event['seq'] == index and event['platform_index'] == offsets[p]
                     and stored[7:9] == (native.attempt_id, native.child.instance_id))
            offsets[p] += 1
            if prefix:
                prefix.check(event, producer=False)
            models.append((event, stored[9], stored[10]))
            if stored[4] == 'verified':
                projection = journal.graph.projection(origin, event, stored[9], stored[10])
                _require(projection.checksum == stored[11])
                projections.append(projection.checksum)
            events.append(event)
    status = 'unavailable'
    driver = None
    census = None
    if not events:
        coverage.add('journal_unavailable')
    elif len(events) != len(projections):
        status = 'blocked' if any(e['graph_state'] == 'blocked' for e in events) else 'pending'
        coverage.add('graph_pending')
    else:
        service = getattr(launch, 'activity', None)
        if verify and getattr(service, 'observe', None) is not None:
            census = _remote_census(service.observe, row, len(events))
            status = 'verified'
        elif verify and getattr(service, 'driver', None) is not None:
            driver = service.driver
            observed = journal.ActivityJournal(launch.connect, root=launch.preparation.root)
            _require(observed.verify_complete(request, launch.scope_dto, driver) == len(events))
            status = 'verified'
        else:
            coverage.add('graph_unavailable')
    graph = dict(state=status, verified=len(projections), total=len(events),
                 projection_sha256=digest(projections))
    from .experiment_projection import reconstruct
    logical = reconstruct(origin, models, driver=driver) if events else None
    if census is not None:
        _require(census == (logical['nodes'], logical['edges']))
    return events, graph, logical


def _remote_census(observe, row, count):
    from nexaweave_knowledge.graph_channel import Unavailable, call
    from .run_activity import _activity_identity
    from .preparation_client import canonical
    command = _activity_identity(row)
    try:
        raw = call(observe[0], 'observe', observe[1], 'activity_census',
                   canonical(command), limit=4096, timeout=110)
    except Unavailable:
        # No authenticated census means no verification. Do not compare a
        # reconstructed graph alone or try to repair the outbox on a read.
        raise NativeObservationsError('observations_unavailable') from None
    try:
        value = json.loads(raw)
        nodes, edges = value['nodes'], value['edges']
        _require(all(type(k) is int and k >= 0 for k in (nodes, edges)))
        _require(canonical(dict(command, result=count, nodes=nodes, edges=edges)) == raw)
        return nodes, edges
    except (KeyError, TypeError, ValueError, RecursionError):
        raise NativeObservationsError('invalid_reply') from None


def _application(request, events, coverage):
    if request.intervention is None:
        return 'none', None
    declared = request.intervention.to_wire()
    records = [e for e in events if e['kind'] == 'diagnostic' and 'intervention' in e['data']]
    if not records and request.schema_version == 3:
        coverage.add('intervention_unknown')
        return 'unknown', None
    _require(len(records) == 1)
    event = records[0]
    receipt = event['data']
    _require(receipt['intervention'] == declared and event['outcome'] == 'observed')
    before, after = receipt['natural_selection'], receipt['effective_selection']
    if request.schema_version == 5:
        actor = declared['actor_id']
        _require(event['platform'] == declared['platform'] and event['round'] == declared['round']
                 and event['actor_id'] == actor and after == [i for i in before if i != actor])
        _require(not any(e['actor_id'] == actor and e['platform'] == event['platform']
                         and e['round'] == event['round'] and e['kind'] in ('action', 'exposure')
                         for e in events))
    else:
        actor = event['actor_id']
        _require(after == [actor] and len(before) == 1 and before != after
                 and (actor == 1 - before[0] if request.schema_version == 3 else actor == declared['actor_id']))
        _require(any(e['kind'] == 'action' and e['outcome'] == 'committed' and e['actor_id'] == actor
                     and e['round'] == event['round'] and e['platform'] == event['platform'] for e in events))
    _require(receipt['status'] == ('applied' if before != after else 'not_applied'))
    return receipt['status'], event


def _ref(row):
    return dict(schema_version=row.frozen['identity']['schema_version'],
                launch_id=str(row.run_id), launch_sha256=row.launch_sha256)


def _pin(launch, row, manifest, persist):
    from nexaweave_execution.activity_journal import _transaction, _authority, _terminal
    from psycopg.types.json import Jsonb
    revision = digest(manifest)
    with _transaction(launch.connect) as conn:
        _authority(conn, row.request, launch.scope_dto, lock=True)
        _require(_terminal(conn, row.request)[0] == row, 'conflict')
        if persist and os.getenv('NEXAWEAVE_DISABLE_SEALS') != '1':
            conn.execute('INSERT INTO mf_activity.recordings(run_id,revision,manifest) '
                         'VALUES (%s,%s,%s) ON CONFLICT (run_id) DO NOTHING',
                         (row.run_id, revision, Jsonb(manifest)))
        found = conn.execute('SELECT revision,manifest FROM mf_activity.recordings WHERE run_id=%s',
                             (row.run_id,)).fetchone()
        _require(found is not None, 'observations_unavailable')
        _require(found == (revision, manifest))
    return revision


def _reconcile(platform, lane, trace, journal, *, prefix, final, reddit):
    """Check the raw stream against two separately recorded native witnesses."""
    boundaries = [e['round'] for e in lane if e['kind'] == 'round_end']
    if not reddit and boundaries != list(range(final + 1)):
        return False
    # Sign-up and automatic refresh are native housekeeping. Explicit refresh
    # decisions remain visible in the journal even when no post was produced.
    # A search with zero hits still has a native trace. Count it only when
    # its occurrence, empty result and query also match the activity journal.
    empty = Counter()
    durable = [(key, value) for key, value in trace.items() if value[1] not in ('SIGN_UP', 'REFRESH')]
    logged = []
    for index, event in enumerate(lane):
        kind = event['kind']
        if (event['success'] is False and kind in ('SEARCH_USER', 'SEARCH_POSTS')
                and event['record'].get('result') == 'empty'):
            args = event['record']['action_args']
            ids = ('user_ids',) if kind == 'SEARCH_USER' else ('post_ids', 'comment_ids')
            if type(args.get('query')) is not str or any(args.get(k) != [] for k in ids):
                return False
            if len(logged) >= len(durable):
                return False
            if index >= prefix:
                empty[durable[len(logged)][0], event['round'], event['actor_id'], kind, args['query']] += 1
        elif event['success'] is not True or kind == 'REFRESH':
            continue
        logged.append((event['actor_id'], kind))
    if logged != [value for _, value in durable]:
        return False
    observed = [e for e in journal if e['platform'] == platform and not e['data'].get('inherited')]
    if not observed:
        return not empty  # Independently marked journal unavailable by the caller.
    projected = Counter()
    for e in observed:
        key = e['native_id']
        if key is None or e['kind'] not in ('action', 'initial_follow', 'transfer', 'seed'):
            continue
        if trace.get(key) != (e['actor_id'], e['action']):
            return False
        if e['outcome'] == 'empty' and e['action'] in ('SEARCH_USER', 'SEARCH_POSTS'):
            ids = ('user_ids',) if e['action'] == 'SEARCH_USER' else ('post_ids', 'comment_ids')
            if type(e['data'].get('query')) is not str or any(e['data'].get(k) != [] for k in ids):
                return False
            empty[key, e['round'], e['actor_id'], e['action'], e['data']['query']] -= 1
        if e['outcome'] == 'committed':
            projected[e['round'], e['actor_id'], e['action']] += 1
    occurrences = Counter((e['round'], e['actor_id'], e['kind']) for e in lane[prefix:]
                          if e['success'] is True)
    return not any(empty.values()) and not (projected - occurrences)


_INCOMPLETE = {'unverified_totals', 'partial', 'missing_boundary'}


def _load(launch, row, *, verify=True, parent=None, persist=True):
    identity = row.frozen['identity']
    request = row.request
    ref = _ref(row)
    _require(_authorized(launch, ref) == row, 'conflict')
    prep, _ = launch._current(row)
    native = launch.native.get(launch.principal, row.run_id)
    _require(row.state == 'completed' and row.dispatch_claimed and not row.cancel_requested
             and native.request == request and native.receipt is not None
             and native.receipt.to_wire() == row.receipt and native.lease_until is None
             and native.child is not None and native.receipt.instance_id == native.child.instance_id
             and native.receipt.attempt_id == native.attempt_id and not native.cancel_requested
             and native.state.value == 'completed', 'conflict')
    prepared = launch.preparation.root / request.simulation_id
    _require(launch.preparation._artifacts(prep, prepared) == prep.receipt)
    mode = identity.get('checkpoint', {}).get('mode', 'ordinary')
    version = identity['schema_version']
    if request.source_run_id:
        producer = launch.store.get(launch.principal, request.source_run_id)
        _require(producer.frozen['identity'].get('checkpoint') == {'mode': 'capture'}
                 and producer.receipt['evidence_sha256'] == request.checkpoint_sha256
                 and producer.preparation_id == row.preparation_id)
        if parent is None:
            parent = _load(launch, producer, verify=False)
        _require(parent['launch_id'] == str(producer.run_id))
    try:
        cut, blobs, logs = _sources(launch, row, prep, native, identity)
    except OSError:
        raise NativeObservationsError('observations_unavailable') from None
    except (ValueError, KeyError, TypeError, RecursionError):
        raise NativeObservationsError('evidence_invalid') from None
    coverage = {'historical_views_unavailable', 'snapshot_only'}
    if len(request.platforms) > 1 and version != 5:
        coverage.add('display_order')
    lanes, inventory, counts, prefix, traces = {}, {}, {}, {}, {}
    for p in request.platforms:
        raw = blobs[p]
        inventory[p] = dict(database_sha256=sha256(raw).hexdigest(), tables=_rows(raw, traces.setdefault(p, {})))
        if version == 4:
            lane = _reddit(raw, row, mode == 'capture')
        else:
            inventory[p]['log_sha256'] = sha256(logs[p]).hexdigest()
            end = 'round_end' if mode == 'capture' or version in (2, 3) else 'simulation_end'
            lane = _log(p, logs[p], coverage, boundary=end)
        if parent:
            cut = parent['cut']
            previous = parent['_lanes'][p]
            _require(len(lane) >= len(previous) and lane[:len(previous)] == previous)
            prefix[p] = len(previous)
        else:
            prefix[p] = len(lane) if mode == 'capture' else 0
        lanes[p], counts[p] = lane, _counts(lane)
    events = _ordered(lanes, version == 5)
    observations, graph, logical = _journal(launch, row, native, coverage, verify)
    final = cut if mode == 'capture' else (2 if version in (2, 3) else request.max_rounds)
    for platform, lane in lanes.items():
        if not _reconcile(platform, lane, traces[platform], observations, final=final,
                          prefix=prefix[platform] if parent else 0, reddit=version == 4):
            coverage.add('partial')
    if parent and _INCOMPLETE.intersection(parent['coverage']):
        coverage.add('partial')
    application, receipt = _application(request, observations, coverage)
    # Delivery state may advance after sealing. Include immutable event fields only.
    journal_hash = digest([{k: v for k, v in item.items() if k != 'graph_state'} for item in observations])
    manifest = dict(version=1, **ref, mode=mode, request_sha256=request.fingerprint,
                    reconstructed_graph=logical,
                    artifact_sha256=request.artifact_sha256, runtime_sha256=request.runtime_sha256,
                    native_sha256=row.receipt['evidence_sha256'], attempt_id=str(native.attempt_id),
                    instance_id=str(native.child.instance_id), project_revision=request.project_revision,
                    parent_revision=parent['revision'] if parent else None,
                    event_sha256=digest(events), journal_sha256=journal_hash, journal_count=len(observations),
                    counts=counts, inventory=inventory, prefix_records=prefix, cut=cut)
    _require(_authorized(launch, ref) == row and launch.preparation._artifacts(prep, prepared) == prep.receipt,
             'conflict')
    revision = _pin(launch, row, manifest, persist)
    return dict(version=1, launch_id=str(row.run_id), mode=mode, revision=revision,
                parent_id=str(request.source_run_id) if request.source_run_id else None,
                checkpoint_sha256=request.checkpoint_sha256 or (manifest['native_sha256'] if mode == 'capture' else None),
                cut=cut, intervention=request.intervention.to_wire() if request.intervention else None,
                application=application, receipt=receipt, coverage=sorted(coverage), graph=graph,
                total=len(events), counts=counts, journal_count=len(observations),
                ceiling_microusd=identity['ceiling_microusd'], manifest=manifest,
                _events=events, _lanes=lanes, _journal=observations, _scope=identity['scope'])


def seal_completed(launch, row):
    """Completion hook. Prior receipts can be opened without creating a second seal."""
    if os.getenv('NEXAWEAVE_DISABLE_SEALS') == '1':
        return
    with launch.connect() as conn:
        if conn.execute('SELECT 1 FROM mf_activity.recordings WHERE run_id=%s', (row.run_id,)).fetchone():
            return
    _load(launch, row, verify=False)


def validate_selection(launch_host, producer_row, selected_event):
    # Captures use a V1 native request. The protected launch identity names
    # the checkpoint profile independently of the native request version.
    if producer_row.frozen['identity']['schema_version'] == 2 and launch_host.activity is None:
        # Pre-journal Twitter deployments still authenticate the complete capture.
        preparation, _ = launch_host._current(producer_row)
        native = launch_host.native.get(launch_host.principal, producer_row.run_id)
        cut, blobs, logs = _sources(launch_host, producer_row, preparation, native, producer_row.frozen['identity'])
        coverage, trace = set(), {}
        _rows(blobs['twitter'], trace)
        lane = _log('twitter', logs['twitter'], coverage, boundary='round_end')
        _require(not coverage and selected_event is None and _reconcile(
            'twitter', lane, trace, [], prefix=0, final=cut, reddit=False), 'conflict')
        return
    data = _load(launch_host, producer_row, verify=False, persist=False)
    _require(not _INCOMPLETE.intersection(data['coverage']), 'conflict')
    if selected_event is None:
        return
    stream = data['_lanes'].get(selected_event['platform'], [])
    index = selected_event['index']
    _require(type(index) is int and 0 <= index < len(stream)
             and stream[index]['sha256'] == selected_event['sha256'], 'conflict')


def recording(launch, payload):
    validate_request('recording', payload)
    row = _authorized(launch, launch_reference(payload))
    data = _load(launch, row, verify='stream' not in payload)
    if payload.get('stream') == 'journal':
        start = payload['offset']
        _require(start <= data['journal_count'], 'invalid_request')
        end = min(start + payload['limit'], data['journal_count'])
        return dict(version=1, launch_id=data['launch_id'], revision=data['revision'],
                    total=data['journal_count'], events=data['_journal'][start:end],
                    next=end if end < data['journal_count'] else None)
    events = data.pop('_events')
    del data['_scope']
    del data['_journal'], data['_lanes']
    start, end = payload['offset'], min(len(events), payload['offset'] + payload['limit'])
    _require(start <= len(events), 'invalid_request')
    return dict(data, events=events[start:end], next=end if end < len(events) else None)


def _metrics(side, platform, start):
    rows = side['_lanes'][platform][start:]
    journal = [e for e in side['_journal'] if e['platform'] == platform and not e['data'].get('inherited')]
    values = _counts(rows)
    selections = [e for e in journal if e['kind'] == 'selection']
    for name, outcome in [('attempted', None), ('rejected', 'rejected'), ('abstained', 'abstained'),
                          ('committed', 'committed'), ('journal_failures', 'failed')]:
        values[name] = sum(e['kind'] == 'action' and (outcome is None or e['outcome'] == outcome)
                           for e in journal) if journal else None
    if selections:
        values.update(eligible=sum(e['outcome'] != 'ineligible' for e in selections),
                      selected=sum(e['outcome'] == 'selected' for e in selections))
        values['selected_natural'] = values['selected']
        change = side['receipt']
        if change and change['platform'] == platform and change['data']['reason'] == 'turn_withheld':
            values['selected'] -= 1
    values.update(exposures=sum(e['kind'] == 'exposure' for e in journal) if selections else None,
                  transfers=sum(e['kind'] == 'transfer' and e['outcome'] == 'committed'
                                for e in journal) if journal else None,
                  graph_events=len(journal) if side['graph']['state'] == 'verified' else None,
                  charged_microusd=None)
    return dict.fromkeys(values) if _INCOMPLETE.intersection(side['coverage']) else values


def _decision(control, fork):
    override = fork['receipt']
    if override is None:
        return None
    natural = override['data']['natural_selection']
    # The control may itself have diverged. Cite the actual matching decision,
    # never attribute the fork's natural draw to its sibling.
    prior = next((e for e in control['_journal']
                  if e['platform'] == override['platform'] and e['round'] == override['round']
                  and e['kind'] in ('selection', 'action')
                  and e['actor_id'] == (override['actor_id'] if e['kind'] == 'selection' else (natural[0] if natural else None))), None)
    return dict(control=prior, fork=override)


def _difference(control, fork, prefix):
    # Compare semantic event payloads. Both exact original timestamps and digests
    # remain available in the evidence, separate from wall-clock dispatch jitter.
    def observation(event):
        if event is None:
            return None
        return {k: v for k, v in event['record'].items() if k not in ('timestamp', 'recorded_at_utc')}

    candidates = []
    for platform, offset in prefix.items():
        a, b = control['_lanes'][platform], fork['_lanes'][platform]
        for index in range(offset, max(len(a), len(b))):
            left, right = a[index] if index < len(a) else None, b[index] if index < len(b) else None
            if observation(left) != observation(right):
                candidates.append(dict(platform=platform, index=index, control=left, fork=right))
                break
    return min(candidates, key=lambda v: ((v['control'] or v['fork'])['round'] or 0,
                                         v['platform'] == 'reddit', v['index']), default=None)


def _comparison(parent, control, fork):
    prefix = parent['manifest']['prefix_records']
    metrics = []
    for p, start in prefix.items():
        before, after = (_metrics(side, p, start) for side in (control, fork))
        for name in sorted(before.keys() | after.keys()):
            a, b = before.get(name), after.get(name)
            metrics.append(dict(platform=p, metric=name, control=a, fork=b,
                                delta=b - a if a is not None and b is not None else None))
    result = dict(version=1, parent_id=parent['launch_id'], control_id=control['launch_id'],
                  fork_id=fork['launch_id'], checkpoint_sha256=parent['checkpoint_sha256'],
                  prefix_records=prefix, cut=parent['cut'], intervention=fork['intervention'],
                  receipt=fork['receipt'], application=fork['application'], metrics=metrics,
                  coverage=sorted(set().union(*(s['coverage'] for s in (parent, control, fork)))),
                  first_difference=_difference(control, fork, prefix), first_decision=_decision(control, fork),
                  sources=[{k: s[k] for k in ('launch_id', 'revision', 'manifest', 'graph', 'ceiling_microusd')}
                           for s in (parent, control, fork)])
    lines = ['# Simulated outcomes', '',
             f"Parent {result['parent_id']} · saved after round {result['cut']}",
             f"Control {result['control_id']} · fork {result['fork_id']}",
             f"Intervention {fork['intervention']['kind']} · {fork['application']}",
             'Measured differences in these runs only. No general causal conclusion follows.',
             'Shared history is counted once. Costs without a settlement receipt remain unknown.',
             '', '| Platform | Metric | Control | Fork | Fork − control |', '|---|---|---:|---:|---:|']
    for row in metrics:
        values = [row[key] for key in ('platform', 'metric', 'control', 'fork', 'delta')]
        lines.append('| ' + ' | '.join('Unknown' if v is None else str(v) for v in values) + ' |')
    lines.extend(['', '## Evidence', *[f"- {s['launch_id']} · {s['revision']}" for s in result['sources']],
                  '', '## Limits', *['- ' + item for item in result['coverage']]])
    diff = result['first_difference']
    if diff:
        for label in ('control', 'fork'):
            e = diff[label]
            if e:
                lines.append(f"- {label} · {diff['platform']} · offset {e['index']} · {e['sha256']}")
    result['markdown'] = '\n'.join(lines) + '\n'
    result['digest'] = digest(result)
    return result


def _compare(launch, payload):
    from nexaweave_execution.activity_journal import _transaction, _authority, _terminal
    from psycopg.types.json import Jsonb
    validate_request('compare', payload)
    control, fork = (_authorized(launch, payload[k]) for k in ('control', 'fork'))
    c, f = control.request, fork.request
    _require(c.source_run_id is not None and c.source_run_id == f.source_run_id
             and c.intervention is None and f.intervention is not None
             and c.checkpoint_sha256 == f.checkpoint_sha256 and c.platforms == f.platforms
             and control.preparation_id == fork.preparation_id
             and control.frozen['configuration'] == fork.frozen['configuration']
             and all(control.frozen['identity'][k] == fork.frozen['identity'][k]
                     for k in ('limits', 'ceiling_microusd', 'model_label', 'preparation'))
             and control.frozen['identity']['checkpoint']['mode'] == 'continue'
             and fork.frozen['identity']['checkpoint']['mode'] == 'fork', 'conflict')
    producer = launch.store.get(launch.principal, c.source_run_id)
    parent = _load(launch, producer)
    left, right = (_load(launch, arm, parent=parent) for arm in (control, fork))
    _require(left['manifest']['instance_id'] != right['manifest']['instance_id'])
    result = _comparison(parent, left, right)
    _require(len(encoded(result)) <= RESULT_BYTES, 'result_too_large')
    with _transaction(launch.connect) as conn:
        for source in (producer, control, fork):
            _authority(conn, source.request, launch.scope_dto, lock=True)
            _require(_terminal(conn, source.request)[0] == source, 'conflict')
        if os.getenv('NEXAWEAVE_DISABLE_COMPARISONS') != '1':
            conn.execute('INSERT INTO mf_activity.comparisons(digest,control_revision,fork_revision,result) '
                         'VALUES (%s,%s,%s,%s) ON CONFLICT (digest) DO NOTHING',
                         (result['digest'], left['revision'], right['revision'], Jsonb(result)))
        saved = conn.execute('SELECT result FROM mf_activity.comparisons WHERE digest=%s',
                             (result['digest'],)).fetchone()
        _require(saved == (result,), 'conflict')
    return result, left, right


def compare(launch, payload):
    return _compare(launch, payload)[0]


def experiment_report(launch, payload):
    from .experiment_report import build_report
    validate_request('experiment_report', payload)
    refs = {key: payload[key] for key in ('control', 'fork')}
    result, left, right = _compare(launch, refs)
    _require(result['digest'] == payload['digest'] and not _INCOMPLETE.intersection(result['coverage'])
             and all(s['graph']['state'] == 'verified' for s in result['sources']), 'conflict')
    language = payload['language']
    summary = build_report(result, left, right, language=language, question='summary')
    if payload['question'] == 'summary':
        return summary
    _require(summary['revision'] == payload['parent_revision'], 'conflict')
    return build_report(result, left, right, language=language, question=payload['question'],
                        parent_revision=summary['revision'])
