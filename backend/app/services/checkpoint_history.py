"""Read owned launch records independently of an operator's browser session.

History never constructs a new plan, spends a budget, or starts Temporal. Only the
explicit request-cut operation signals a running paired capture.
"""
import hashlib
import json
import os
from time import monotonic
from uuid import UUID, uuid4

from .native_launch_client import NativeLaunchError, validate_payload
from .preparation_client import PreparationError, integer, sha, uuid_string

METHODS = frozenset(('history', 'reopen', 'request-cut', 'checkpoint-profile'))
MAX_BYTES = 409600
PAGE = 10


def request_for(method, data):
    try:
        if type(data) is not dict or method not in METHODS:
            raise ValueError
        if method == 'history':
            if set(data) != {'schema_version', 'offset'}:
                raise ValueError
            integer(data['schema_version'], 1, 1)
            integer(data['offset'], 0, 1000000)
        elif method == 'checkpoint-profile':
            if set(data) != {'schema_version', 'operation_id', 'plan_sha256'}:
                raise ValueError
            integer(data['schema_version'], 1, 1)
            uuid_string(data['operation_id'])
            sha(data['plan_sha256'])
        else:
            data = validate_payload('status', data)
            if data['schema_version'] not in ((5,) if method == 'request-cut' else (2, 4, 5)):
                raise ValueError
        return data.copy()
    except (ValueError, TypeError, KeyError, OverflowError):
        raise NativeLaunchError('invalid_request') from None


def _validated_open(value, graph, scope, principal, ref):
    from .native_launch_client import validate_result
    from .preparation_client import validate_result as validate_ready

    fields = {'schema_version', 'preparation', 'capture', 'continuation', 'checkpoint_info'}
    if set(value) not in (fields, fields | {'fork'}) or ('fork' in value and type(value['fork']) is not dict):
        raise ValueError
    integer(value['schema_version'], 1, 1)
    parent = validate_result(value['capture'], graph, scope, ref, 'status')
    req, origin = parent['request'], parent['preparation']
    if req['principal'] != principal or parent['checkpoint'] != {'mode': 'capture'}:
        raise ValueError
    ready = validate_ready(value['preparation'], graph, scope, origin, 'status')
    if (ready['state'] != 'ready' or ready['receipt']['artifact_sha256'] != origin['artifact_sha256']
            or ready['options']['platforms'] != req['platforms']):
        raise ValueError
    info, control, fork = value['checkpoint_info'], value['continuation'], value.get('fork')
    if parent['state'] != 'completed' or parent['cancel_requested']:
        if control is not None or fork is not None or info is not None:
            raise ValueError
        return
    digest = parent['receipt']['evidence_sha256']
    version = ref['schema_version']
    if (type(info) is not dict or set(info) != {'completed_round', 'prefix_records', 'source_run_id', 'checkpoint_sha256'}
            or info['source_run_id'] != req['run_id'] or info['checkpoint_sha256'] != digest
            or type(info['prefix_records']) is not dict or set(info['prefix_records']) != set(req['platforms'])):
        raise ValueError
    for count in info['prefix_records'].values():
        integer(count, 1, 9007199254740991)
    if version == 5:
        integer(info['completed_round'], 1, min(req['max_rounds'] - 1, ready['options'].get('paired_checkpoint_round', 1)))
    else:
        cut = 0 if version == 4 else 1
        integer(info['completed_round'], cut, cut)
    seen = {req['run_id']}
    for mode, child in (('continue', control), ('fork', fork)):
        if child is None:
            continue
        child_version = 3 if version == 2 and mode == 'fork' else version
        child_ref = dict(schema_version=child_version, launch_id=child['request']['run_id'],
                         launch_sha256=child['launch_sha256'])
        child = validate_result(child, graph, scope, child_ref, 'status')
        sub = child['request']
        if (child['checkpoint']['mode'] != mode or child['preparation'] != origin
                or sub['source_run_id'] != req['run_id'] or sub['run_id'] in seen
                or sub['checkpoint_sha256'] != digest
                or any(sub[key] != req[key] for key in req if key not in ('run_id', 'schema_version'))):
            raise ValueError
        seen.add(sub['run_id'])
        if mode == 'fork' and version in (4, 5):
            change = sub['intervention']
            actors = len(ready['actors'])
            if (not 2 <= actors <= 8 or change['actor_id'] >= actors
                    or (version == 4 and change['actor_id'] == req['seed'] % actors)
                    or (version == 5 and change['round'] != info['completed_round'] + 1)):
                raise ValueError


def reply_for(method, value, settings, ref):
    """Validate the complete public envelope even when an injected host returns it."""
    from datetime import datetime
    from .native_launch_client import STATES, encoded

    try:
        if type(value) is not dict:
            raise ValueError
        if method == 'reopen':
            _validated_open(value, settings.display_graph_id, settings.scope, settings.principal, ref)
        else:
            if encoded({key: value[key] for key in ref}) != encoded(ref):
                raise ValueError
            if method == 'history':
                rows = value['items']
                if (set(value) != set(ref) | {'items', 'next_offset'} or type(rows) is not list or len(rows) > PAGE):
                    raise ValueError
                if value['next_offset'] is not None:
                    expected = ref['offset'] + PAGE
                    integer(value['next_offset'], expected, expected)
                seen = set()
                for row in rows:
                    if (type(row) is not dict or set(row) != {'schema_version', 'launch_id', 'launch_sha256',
                            'state', 'updated_at', 'compatible', 'actors', 'rounds', 'project_revision'}
                            or row['state'] not in STATES or type(row['compatible']) is not bool
                            or row['launch_id'] in seen or len(row['updated_at']) > 40
                            or datetime.fromisoformat(row['updated_at']).tzinfo is None):
                        raise ValueError
                    request_for('reopen', {key: row[key] for key in ('schema_version', 'launch_id', 'launch_sha256')})
                    seen.add(row['launch_id'])
                    integer(row['actors'], 2, 8)
                    integer(row['project_revision'], 1, 9007199254740991)
                    paired = row['schema_version'] == 5
                    integer(row['rounds'], 2 if paired else 1, 24 if paired else 1)
            elif method == 'request-cut':
                if set(value) != set(ref) | {'requested'} or value['requested'] is not True:
                    raise ValueError
            elif method == 'checkpoint-profile':
                if (set(value) != set(ref) | {'version', 'eligible', 'reason', 'completed_round', 'horizon'}
                        or integer(value['version'], 2, 5) not in (2, 4, 5)
                        or value['reason'] not in (None, 'preparation', 'actors', 'model', 'clock', 'configuration', 'seed')
                        or value['eligible'] is not (value['reason'] is None)):
                    raise ValueError
                integer(value['horizon'], 1, 24)
                integer(value['completed_round'], 0, 23)
            else:
                raise ValueError
        return json.loads(encoded(value))
    except (PreparationError, NativeLaunchError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        raise NativeLaunchError('invalid_reply') from None


def _ref(row):
    return dict(schema_version=row.frozen['identity']['schema_version'],
                launch_id=str(row.run_id), launch_sha256=row.launch_sha256)


def _capture(host, ref):
    row = host._row(ref)
    if (row.frozen['identity'].get('checkpoint') != {'mode': 'capture'}
            or row.source_run_id is not None or row.intervention is not None):
        raise NativeLaunchError('not_found')
    prep, descriptor = host._current(row)
    return row, prep, descriptor


def _history(host, offset):
    from nexaweave_execution.native_launch_store import transaction

    # Do not return paths, graph contents, credentials, private inputs or model output.
    # Restrict the SQL page itself, then check retained source ownership on every row.
    with transaction(host.connect) as conn:
        page = conn.execute(
            """SELECT run_id,updated_at FROM mf_native_launch.plans
               WHERE principal=%s AND project_id=%s AND source_run_id IS NULL
               AND intervention IS NULL AND frozen #>> '{identity,display_graph_id}'=%s
               AND frozen #> '{identity,scope}'=%s::jsonb
               AND frozen #>> '{identity,schema_version}' IN ('2','4','5')
               AND frozen #>> '{identity,checkpoint,mode}'='capture'
               ORDER BY updated_at DESC,run_id DESC LIMIT %s OFFSET %s""",
            (host.principal, UUID(host.scope_dto['project_id']), host.display_graph_id,
             json.dumps(host.scope_dto), PAGE + 1, offset)).fetchall()
        rows = [(host.store._get(conn, host.principal, run_id), when)
                for run_id, when in page[:PAGE]]
    results = []
    for row, when in rows:
        compatible = True
        try:
            current, prep, _ = _capture(host, _ref(row))
        except (NativeLaunchError, PreparationError) as exc:
            if exc.code in ('not_found', 'tombstoned', 'source_denied'):
                continue
            if exc.code != 'conflict':
                raise
            # Reauthorize historical visibility independently of permission
            # to execute against the current revision. Never expose a revoked source.
            try:
                current = host._row(_ref(row))
                origin = current.frozen['identity']['preparation']
                descriptor = dict(schema_version=1, operation_id=origin['operation_id'],
                                  plan_sha256=origin['plan_sha256'])
                prep = host.preparation._row(descriptor)
                host.preparation._owned_row(prep)
                if (prep.project_id != row.project_id or prep.project_revision != row.project_revision
                        or prep.receipt is None or prep.receipt['artifact_sha256'] != row.request.artifact_sha256):
                    continue
            except (NativeLaunchError, PreparationError):
                continue
            compatible = False
        if current != row:
            raise NativeLaunchError('conflict')
        results.append(dict(**_ref(row), state=row.state, updated_at=when.isoformat(),
                            compatible=compatible and host.runtime_sha256 == row.request.runtime_sha256,
                            actors=len(prep.frozen['public']['actors']),
                            rounds=row.request.max_rounds, project_revision=row.project_revision))
    return dict(schema_version=1, offset=offset, items=results,
                next_offset=offset + PAGE if len(page) > PAGE else None)


def _child(host, parent, *, fork=False):
    from dataclasses import replace
    from nexaweave_execution.native_launch_store import transaction
    # A claimed child always wins over an abandoned review. A planned child
    # may be reopened for review, never auto-started by a read.
    with transaction(host.connect) as conn:
        selected = conn.execute(
            """SELECT run_id FROM mf_native_launch.plans
               WHERE principal=%s AND source_run_id=%s AND (intervention IS NOT NULL)=%s
                 AND (intervention IS NOT NULL OR dispatch_claimed OR state='planned')
               ORDER BY dispatch_claimed DESC,updated_at DESC,run_id DESC LIMIT 1""",
            (host.principal, parent.run_id, fork)).fetchone()
        if selected is None:
            return None
        row = host.store._get(conn, host.principal, selected[0])
    identity = row.frozen['identity']
    source = parent.frozen['identity']
    version = 3 if fork and source['schema_version'] == 2 else source['schema_version']
    original = replace(row.request, schema_version=1, run_id=parent.run_id,
                       source_run_id=None, checkpoint_sha256=None, intervention=None)
    if (row.source_run_id != parent.run_id or parent.state != 'completed'
            or identity['schema_version'] != version or original != parent.request
            or identity['checkpoint']['mode'] != ('fork' if fork else 'continue')
            or row.request.checkpoint_sha256 != parent.receipt['evidence_sha256']
            or any(identity[key] != source[key] for key in ('scope', 'display_graph_id', 'preparation'))):
        raise NativeLaunchError('conflict')
    return row


def _verified_input(path, expected, limit, deadline):
    from .native_twitter_restore import _read_lineage_input
    data, digest, _ = _read_lineage_input(path, limit, deadline)
    if digest != expected:
        raise NativeLaunchError('conflict')
    return data


def _boundary(host, capture, prep):
    """Read only authenticated cut material. Never infer a cut from a producer log."""
    from .native_recordings import MAX_JSON
    from .native_recordings import _root
    native = host.native.get(host.principal, capture.run_id)
    if (not capture.dispatch_claimed or capture.cancel_requested or not capture.workflow
            or native.request != capture.request or native.receipt is None
            or native.state.value != 'completed' or native.cancel_requested
            or native.child is None or native.receipt.instance_id != native.child.instance_id
            or native.receipt.to_wire() != capture.receipt or native.lease_until is not None):
        raise NativeLaunchError('conflict')
    digest = capture.receipt['evidence_sha256']
    root = _root(host.preparation.root)
    prepared = root / capture.request.simulation_id
    if host.preparation._artifacts(prep, prepared) != prep.receipt:
        raise NativeLaunchError('conflict')
    deadline = monotonic() + 12
    suffix = capture.run_id.hex
    version = capture.frozen['identity']['schema_version']
    if version == 5:
        from .native_paired_checkpoint_bundle import load_paired_checkpoint, paired_anchors
        scope = dict(principal=host.principal, project_id=str(capture.project_id),
                     project_revision=capture.project_revision, knowledge_scope=host.scope_dto,
                     producer_run_id=str(capture.run_id), producer_pid=native.child.process_id)
        opts = prep.frozen['public']['options']
        request = capture.request
        anchors = paired_anchors(prepared, host.display_graph_id, request.simulation_id,
                                 request.seed, request.max_rounds, request.runtime_sha256,
                                 scope, bridge_policy=opts.get('dynamic_bridge'))
        cut, state, members = load_paired_checkpoint(
            root / ('native_paired_checkpoint_' + suffix),
            expected_digest=digest, expected_anchors=anchors, deadline=deadline)
        if not 1 <= cut <= opts.get('paired_checkpoint_round', 1) < request.max_rounds:
            raise NativeLaunchError('conflict')
        counts = {platform: len(members[platform + '.jsonl'].splitlines())
                  for platform in request.platforms}
    elif version == 4:
        from .native_reddit_checkpoint import _MANIFEST_LIMIT, _DATABASE_LIMIT
        folder = _root(root / ('native_reddit_checkpoint_' + suffix))
        manifest = json.loads(_verified_input(folder / 'reddit-checkpoint.json', digest,
                                              _MANIFEST_LIMIT, deadline))
        _verified_input(folder / 'native.sqlite3', manifest['database']['sha256'],
                        _DATABASE_LIMIT, deadline)
        if manifest['owner']['request'] != capture.request.to_wire():
            raise NativeLaunchError('conflict')
        cut, counts = 0, {'reddit': manifest['trace_cursor']}
    else:
        from nexaweave_execution.native_twitter_checkpoint_binding import _read_lineage
        lineage = _read_lineage(_root(root / ('native_lineage_' + suffix)))
        if hashlib.sha256(lineage).hexdigest() != digest:
            raise NativeLaunchError('conflict')
        folder = _root(root / ('native_checkpoint_' + suffix))
        manifest = json.loads(_verified_input(folder / 'manifest.json',
                                              json.loads(lineage)['manifest_sha256'], MAX_JSON, deadline))
        log = _verified_input(folder / 'actions.jsonl', manifest['log_sha256'], 8 * 1024 * 1024, deadline)
        cut, counts = 1, {'twitter': len(log.splitlines())}
    return dict(completed_round=cut, prefix_records=counts,
                source_run_id=str(capture.run_id), checkpoint_sha256=digest)

def _open(host, ref):
    row, prep, descriptor = _capture(host, ref)
    parent = host.status(ref)
    row, prep, descriptor = _capture(host, ref)
    if row.workflow is None and parent['state'] == 'uncertain':
        raise NativeLaunchError('native_launch_uncertain')
    if row.state != parent['state'] or row.receipt != parent['receipt']:
        raise NativeLaunchError('conflict')
    ready = host.preparation.status(descriptor)
    child, fork, info = None, None, None
    if row.state == 'completed' and not row.cancel_requested:
        if row.workflow is None:
            raise NativeLaunchError('native_launch_uncertain')
        info = _boundary(host, row, prep)
        linked = _child(host, row)
        if linked is not None:
            child = host.status(_ref(linked))
        alternate = _child(host, row, fork=True)
        if alternate is not None:
            fork = host.status(_ref(alternate))
    if _capture(host, ref)[0] != row:
        raise NativeLaunchError('conflict')
    result = dict(schema_version=1, preparation=ready, capture=parent, continuation=child,
                  checkpoint_info=info)
    if fork is not None:
        result['fork'] = fork
    return result


def retire_stop(host, row):
    """Remove only a matching terminal request, never the captured bundle."""
    from .native_recordings import _identity, _round_file_stat, _root, RecordingError
    from .native_twitter_restore import _read_lineage_input
    try:
        root = _root(host.preparation.root)
        path = root / ('native_paired_stop_' + row.run_id.hex)
        if not os.path.lexists(path):
            return
        data, _, identity = _read_lineage_input(path, 64, monotonic() + 2)
        if (data == row.request.fingerprint.encode('ascii')
                and _identity(_round_file_stat(path)) == identity):
            path.unlink()
    except (RecordingError, OSError, ValueError, TimeoutError):
        # Never undo settlement on an uncertain cleanup. The next status retries.
        return


def _active_cut(host, row, root):
    from nexaweave_execution.native_run_contracts import NativeRunDenied
    try:
        native = host.native.get(host.principal, row.run_id)
    except NativeRunDenied:
        raise NativeLaunchError('conflict') from None
    if (native.request != row.request or native.receipt is not None or native.cancel_requested
            or native.state.value not in ('starting', 'running') or native.lease_until is None
            or os.path.lexists(root / ('native_paired_checkpoint_' + row.run_id.hex))):
        raise NativeLaunchError('conflict')


def _request_cut(host, ref):
    """Signal only an already-claimed V5 capture. The receipt determines the actual cut."""
    from .native_recordings import _root
    from .native_twitter_restore import _read_lineage_input
    from tempfile import NamedTemporaryFile
    from pathlib import Path

    row, prep, _ = _capture(host, ref)
    if (not row.dispatch_claimed or row.cancel_requested or row.state not in ('queued', 'starting', 'running')
            or row.request.runtime_sha256 != host.runtime_sha256
            or prep.frozen['public']['options'].get('paired_checkpoint_round', 1) <= 1):
        raise NativeLaunchError('conflict')
    root = _root(host.preparation.root)
    file = root / ('native_paired_stop_' + row.run_id.hex)
    _active_cut(host, row, root)
    signal = row.request.fingerprint.encode('ascii')
    if os.path.lexists(file):
        current = _read_lineage_input(file, 64, monotonic() + 2)[0]
        if current != signal:
            raise NativeLaunchError('conflict')
    else:
        pending = None
        try:
            with NamedTemporaryFile(dir=root, prefix='.capture-', delete=False) as f:
                pending = Path(f.name)
                f.write(signal)
                f.flush()
                os.fsync(f.fileno())
            fresh, _, _ = _capture(host, ref)
            if (fresh.cancel_requested or fresh.state not in ('queued', 'starting', 'running')
                    or fresh.request != row.request or _root(host.preparation.root) != root):
                raise NativeLaunchError('conflict')
            _active_cut(host, fresh, root)
            os.replace(pending, file)
            pending = None
        finally:
            if pending is not None:
                pending.unlink(missing_ok=True)
    return dict(**ref, requested=True)


def _profile(host, payload):
    prep, _ = host._preparation(payload)
    public = prep.frozen['public']
    opts = public['options']
    paired = opts['platforms'] == ['twitter', 'reddit']
    reddit = opts['platforms'] == ['reddit']
    version = 5 if paired else 4 if reddit else 2
    boundary = opts.get('paired_checkpoint_round', 1) if paired else (0 if reddit else 1)
    reason = None
    if not prep.model_calls_started:
        reason = 'preparation'
    elif any(k in opts for k in ('twitter_to_reddit_seed_index', 'information_bridge')):
        reason = 'seed'
    elif (not reddit and not paired and len(public['actors']) != 2
          or paired and not 2 <= len(public['actors']) <= 8):
        reason = 'actors'
    elif (paired and not 1 <= boundary < opts['max_rounds'] <= 24
          or not paired and opts['max_rounds'] != 1 or reddit and 'reddit_checkpoint' not in opts):
        reason = 'clock'
    else:
        # Use the same server-side preflight as Plan, with no plan insertion or spending.
        try:
            checkpoint = {'mode': 'capture'}
            req = host._checkpoint_request(prep, str(uuid4()), checkpoint, reddit=reddit, paired=paired)
            host._checkpoint_factory(prep, payload, req, checkpoint, preflight=True)
        except NativeLaunchError as e:
            if e.code not in ('model_calls_disabled', 'conflict'):
                raise
            reason = 'model' if e.code == 'model_calls_disabled' else 'configuration'
    return dict(**payload, version=version, eligible=reason is None, reason=reason,
                completed_round=boundary, horizon=opts['max_rounds'])


def execute(host, method, payload):
    from .native_recordings import RecordingError
    data = request_for(method, payload)
    try:
        if method == 'history':
            return _history(host, data['offset'])
        if method == 'checkpoint-profile':
            return _profile(host, data)
        if method == 'request-cut':
            return _request_cut(host, data)
        return _open(host, data)
    except PreparationError as e:
        code = 'unauthorized' if e.code in ('unauthorized', 'source_denied') else 'conflict'
        raise NativeLaunchError(code) from None
    except (ValueError, KeyError, TypeError, OSError, RecordingError, TimeoutError, RecursionError):
        raise NativeLaunchError('conflict') from None
