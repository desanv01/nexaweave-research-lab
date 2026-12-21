"""Durable admission, cursor snapshots and fenced dispatch of native activity."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC
from hashlib import sha256
from importlib.resources import files
import json
import re
from uuid import NAMESPACE_URL, UUID, uuid5

import psycopg
from psycopg.types.json import Jsonb

from nexaweave_knowledge import activity_graph as graph
from nexaweave_knowledge.bindings import ScopeBindingStore
from nexaweave_knowledge.contracts import KnowledgeScope, Layer
from nexaweave_knowledge.operations import Ledger, LedgerError, OperationState, _read_lock_key
from nexaweave_storage.transaction_settings import apply_runtime_settings

from .native_launch_contracts import LaunchAuthorityError
from .native_launch_store import _COLUMNS, _record
from .native_run_contracts import NativeRunError, NativeRunRequest, principal_id
from .native_run_store import _catalog_v3_receipt, _SELECT as _RUN_COLUMNS, _row as _run


class ActivityError(RuntimeError):
    def __init__(self, code='activity_conflict'):
        self.code = code
        super().__init__(code)


def _require(value, code='activity_conflict'):
    if not value:
        raise ActivityError(code)


def _definitions(conn):
    queries = (
        """SELECT c.relname,a.attnum,a.attname,format_type(a.atttypid,a.atttypmod),
                  a.attnotnull,pg_get_expr(d.adbin,d.adrelid)
           FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
           LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
           WHERE c.relnamespace='mf_activity'::regnamespace AND c.relkind='r'
             AND a.attnum>0 AND NOT a.attisdropped ORDER BY c.relname,a.attnum""",
        """SELECT conrelid::regclass::text,conname,contype,pg_get_constraintdef(oid,true),
                  condeferrable,condeferred FROM pg_constraint
           WHERE connamespace='mf_activity'::regnamespace ORDER BY 1,2""",
        """SELECT i.indexrelid::regclass::text,pg_get_indexdef(i.indexrelid)
           FROM pg_index i JOIN pg_class c ON i.indrelid=c.oid
           WHERE c.relnamespace='mf_activity'::regnamespace ORDER BY 1""",
    )
    return graph.digest([conn.execute(q).fetchall() for q in queries])


def migrate(connection):
    """Install independently of historical schemas and refuse catalog drift."""
    try:
        sql = files('nexaweave_execution').joinpath('migrations/activity_0001.sql').read_text('utf-8')
        checksum = sha256(sql.encode()).hexdigest()
        with connection.transaction():
            connection.execute("SET LOCAL statement_timeout='10s'")
            connection.execute("SET LOCAL lock_timeout='5s'")
            connection.execute("SET LOCAL search_path=pg_catalog")
            connection.execute("SELECT pg_advisory_xact_lock(720105,12)")
            exists = connection.execute("SELECT to_regnamespace('mf_activity') IS NOT NULL").fetchone()[0]
            if not exists:
                connection.execute(sql)
            catalog = _catalog_v3_receipt(connection, 'mf_activity', [], _definitions)
            if not exists:
                connection.execute('INSERT INTO mf_activity.schema_migrations VALUES(1,%s,%s)',
                                   (checksum, catalog))
            rows = connection.execute('SELECT * FROM mf_activity.schema_migrations ORDER BY version').fetchall()
            upgrade = files('nexaweave_execution').joinpath('migrations/activity_0002.sql').read_text('utf-8')
            upgrade_digest = sha256(upgrade.encode()).hexdigest()
            if len(rows) == 1:
                _require(rows == [(1, checksum, catalog)], 'activity_migration_mismatch')
                connection.execute(upgrade)
                catalog = _catalog_v3_receipt(connection, 'mf_activity', rows, _definitions)
                connection.execute('INSERT INTO mf_activity.schema_migrations VALUES(2,%s,%s)',
                                   (upgrade_digest, catalog))
            else:
                _require(len(rows) == 2 and rows[0][:2] == (1, checksum)
                         and rows[1] == (2, upgrade_digest, _catalog_v3_receipt(
                             connection, 'mf_activity', rows[:1], _definitions)),
                         'activity_migration_mismatch')
    except (OSError, psycopg.Error):
        raise ActivityError('activity_migration_mismatch') from None


@contextmanager
def _transaction(connect, *, snapshot=False):
    try:
        with connect() as conn, conn.transaction():
            if snapshot:
                conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            apply_runtime_settings(conn, (
                "SET LOCAL statement_timeout='5s'",
                "SET LOCAL lock_timeout='2s'",
                "SET LOCAL idle_in_transaction_session_timeout='10s'",
                "SET LOCAL search_path=pg_catalog",
            ))
            yield conn
    except psycopg.IntegrityError:
        raise ActivityError() from None
    except psycopg.Error:
        raise ActivityError('activity_unavailable') from None
    except (LedgerError, LaunchAuthorityError, NativeRunError):
        raise ActivityError('activity_denied') from None


_ACTIONS = {
    'twitter': {'CREATE_POST', 'LIKE_POST', 'REPOST', 'FOLLOW', 'DO_NOTHING', 'QUOTE_POST'},
    'reddit': {'CREATE_POST', 'LIKE_POST', 'DISLIKE_POST', 'CREATE_COMMENT', 'LIKE_COMMENT',
               'DISLIKE_COMMENT', 'SEARCH_POSTS', 'SEARCH_USER', 'TREND', 'REFRESH',
               'DO_NOTHING', 'FOLLOW', 'MUTE'},
}
_OUTCOMES = ('committed', 'abstained', 'empty', 'failed', 'rejected', 'uncertain',
             'selected', 'ineligible', 'unselected', 'observed', 'started', 'completed')
_FIELDS = {'platform', 'round', 'actor_id', 'kind', 'action', 'outcome', 'native_id',
           'simulated_minutes', 'data'}
_KINDS = ('round_start', 'round_end', 'selection', 'exposure', 'action', 'transfer', 'seed',
          'initial_follow', 'diagnostic')
_PRIVATE = re.compile(r'(?:^|_)(?:prompt|messages|token|authorization|cookie|password|api_key|'
                      r'secret|credentials?|path|chain_of_thought|reasoning)(?:_|$)', re.I)
_MAX = 2**53 - 1


def _integer(value, low=0, high=_MAX):
    return type(value) is int and low <= value <= high


def _safe_data(value, depth=0):
    _require(depth <= 12, 'invalid_activity')
    if type(value) is dict:
        for key, child in value.items():
            _require(type(key) is str and 1 <= len(key) <= 128 and '\x00' not in key
                     and not _PRIVATE.search(key), 'invalid_activity')
            _safe_data(child, depth + 1)
    elif type(value) is list:
        for child in value:
            _safe_data(child, depth + 1)
    else:
        _require(value is None or type(value) is bool or _integer(value, -_MAX)
                 or (type(value) is str and '\x00' not in value), 'invalid_activity')


def _validate(request, event):
    _require(type(event) is dict and set(event) == _FIELDS, 'invalid_activity')
    platform, kind, action = event['platform'], event['kind'], event['action']
    outcome, data = event['outcome'], event['data']
    _require(all(type(x) is str for x in (platform, kind, action, outcome))
             and platform in request.platforms and kind in _KINDS and outcome in _OUTCOMES
             and _integer(event['round']) and type(data) is dict
             and all(event[k] is None or _integer(event[k])
                     for k in ('native_id', 'actor_id', 'simulated_minutes')), 'invalid_activity')
    _require(not action or action in _ACTIONS[platform]
             or (kind == 'exposure' and action == 'REFRESH'), 'invalid_activity')
    if kind == 'action':
        _require(action and event['actor_id'] is not None, 'invalid_activity')
    if outcome == 'committed':
        _require(kind in ('action', 'seed', 'initial_follow', 'transfer')
                 and (kind == 'action' or action == ('FOLLOW' if kind == 'initial_follow' else 'CREATE_POST'))
                 and (event['actor_id'] is not None or kind in ('seed', 'transfer'))
                 and action not in ('REFRESH', 'TREND', 'SEARCH_POSTS', 'SEARCH_USER', 'DO_NOTHING'),
                 'invalid_activity')
        targets = {
            'CREATE_POST': ('post_id',), 'FOLLOW': ('followee_id',), 'MUTE': ('mutee_id',),
            'LIKE_POST': ('post_id',), 'DISLIKE_POST': ('post_id',),
            'REPOST': ('new_post_id', 'original_post_id'),
            'QUOTE_POST': ('new_post_id', 'original_post_id'),
        }.get(action, ('post_id', 'comment_id'))
        _require(all(_integer(data.get(key)) for key in targets), 'invalid_activity')
        if action in ('CREATE_POST', 'CREATE_COMMENT', 'QUOTE_POST'):
            _require(type(data.get('content')) is str, 'invalid_activity')
        if kind == 'transfer':
            _require(data.get('source_platform') in request.platforms
                     and data['source_platform'] != platform
                     and _integer(data.get('source_trace_id'))
                     and _integer(data.get('source_object_id', data.get('source_post_id'))),
                     'invalid_activity')
    if 'inherited' in data:
        _require(data['inherited'] is True and kind == 'seed' and action == 'CREATE_POST'
                 and request.source_run_id is not None and data.get('origin_run_id') == str(request.source_run_id),
                 'invalid_activity')
    if 'actor_name' in data:
        _require(type(data['actor_name']) is str, 'invalid_activity')
    _safe_data(data)
    try:
        _require(len(graph.canonical(event).encode('utf-8')) <= 32768, 'invalid_activity')
    except (UnicodeError, ValueError, RecursionError):
        raise ActivityError('invalid_activity') from None


def _authority(conn, request, scope=None, *, lock=False):
    """Resolve from the frozen launch, never from caller-supplied graph IDs alone."""
    _require(type(request) is NativeRunRequest and NativeRunRequest.from_wire(request) == request,
             'invalid_activity')
    row = _record(conn.execute(
        f'SELECT {_COLUMNS} FROM mf_native_launch.plans WHERE run_id=%s AND principal=%s',
        (request.run_id, request.principal)).fetchone())
    identity = row.frozen['identity']
    source = KnowledgeScope.model_validate_json(json.dumps(identity['scope']))
    _require(row.request == request and row.dispatch_claimed and
             (scope is None or (type(scope) is dict and graph.canonical(scope) == graph.canonical(identity['scope']))),
             'activity_denied')
    if lock:
        ScopeBindingStore(lambda: conn).resolve_for_write(
            conn, request.principal, identity['display_graph_id'], source)
    else:
        _require(conn.execute(
            'SELECT s.canonical_scope FROM mf_knowledge.scope_bindings b '
            'JOIN mf_knowledge.scopes s USING(group_id) WHERE b.principal=%s '
            'AND b.display_graph_id=%s AND b.group_id=%s AND NOT s.tombstoned',
            (request.principal, identity['display_graph_id'], source.group_id)).fetchone()
            == (identity['scope'],), 'activity_denied')
    project = conn.execute('SELECT workspace_id,current_revision FROM mf_app.projects '
                           'WHERE principal=%s AND project_id=%s' + (' FOR SHARE' if lock else ''),
                           (request.principal, request.project_id)).fetchone()
    _require(project == (source.workspace_id, request.project_revision), 'activity_denied')
    prepared = conn.execute(
        "SELECT plan_sha256,receipt->>'artifact_sha256',receipt->>'simulation_id',"
        "display_graph_id,frozen #> '{public,scope}' FROM mf_preparation.plans "
        "WHERE operation_id=%s AND principal=%s AND project_id=%s AND project_revision=%s AND state='ready'"
        + (' FOR SHARE' if lock else ''),
        (row.preparation_id, request.principal, request.project_id, request.project_revision)).fetchone()
    _require(prepared == (identity['preparation']['plan_sha256'], request.artifact_sha256,
                          request.simulation_id, identity['display_graph_id'], identity['scope']),
             'activity_denied')
    branch = None
    if 'checkpoint' in identity:
        producer = request.source_run_id or request.run_id
        branch = uuid5(NAMESPACE_URL, 'mirofish:native-checkpoint:v1:' + str(producer))
    simulation = source.model_copy(update=dict(layer=Layer.simulation, run_id=request.run_id, branch_id=branch))
    if not lock:
        state = conn.execute('SELECT canonical_scope,tombstoned FROM mf_knowledge.scopes WHERE group_id=%s',
                             (simulation.group_id,)).fetchone()
        _require(state is None or state == (simulation.model_dump(mode='json'), False), 'activity_denied')
    return graph.Origin(simulation, request.project_revision, request.fingerprint, row.launch_sha256,
                        identity['preparation']['plan_sha256'], request.artifact_sha256,
                        request.runtime_sha256, str(request.source_run_id) if request.source_run_id else None,
                        request.checkpoint_sha256)


def _iso(when):
    _require(when.utcoffset() is not None)
    return when.astimezone(UTC).isoformat(timespec='microseconds')


def _event(origin, payload, seq, recorded_at, platform_index, state='pending'):
    return dict(payload, event_id=str(origin.operation(payload['platform'], seq)), seq=seq,
                recorded_at=_iso(recorded_at), platform_index=platform_index, graph_state=state, sha256=graph.digest(payload))


_COLUMNS_EVENT = """e.seq,e.event_id,e.payload,e.recorded_at,e.graph_state,e.sha256,e.group_id,
    e.attempt_id,e.instance_id,e.fingerprint,e.graph_attempt,e.graph_sha256,e.completed_at,e.platform_index"""


def _unpack(request, origin, row):
    _require(row is not None, 'activity_not_found')
    seq, op, payload, stamp, state, checksum, group, attempt, child, fingerprint = row[:10]
    _validate(request, payload)
    event = _event(origin, payload, seq, stamp, row[13], state)
    _require(group == origin.scope.group_id and str(op) == event['event_id']
             and checksum == event['sha256'] and fingerprint == origin.fingerprint(event, attempt, child))
    return event


def _shared_scope(conn, scope):
    # Keep terminal/revoked scopes fenced. A slow graph driver must not hold
    # an exclusive row lock against the native producer's next admission.
    row = conn.execute("SELECT canonical_scope FROM mf_knowledge.scopes "
                       "WHERE group_id=%s AND NOT tombstoned FOR SHARE",
                       (scope.group_id,)).fetchone()
    _require(row == (scope.model_dump(mode='json'),), 'activity_denied')


def _lock_group(conn, scope):
    _require(conn.execute("SELECT pg_try_advisory_xact_lock(%s)",
                          (_read_lock_key(scope.group_id),)).fetchone() == (True,), 'activity_busy')
    _shared_scope(conn, scope)


def _authorize(callback):
    if callback is not None:
        _require(callable(callback) and callback() is not False, 'activity_denied')


def _terminal(conn, request):
    launch = _record(conn.execute(
        f"SELECT {_COLUMNS} FROM mf_native_launch.plans "
        "WHERE principal=%s AND run_id=%s AND state='completed'",
        (request.principal, request.run_id)).fetchone())
    row = conn.execute(
        f"SELECT {_RUN_COLUMNS} FROM mf_native_execution.runs "
        "WHERE principal=%s AND run_id=%s AND state='completed'",
        (request.principal, request.run_id)).fetchone()
    _require(row is not None, 'activity_not_verified')
    native = _run(row)
    _require(launch.request == native.request == request and launch.receipt == native.receipt.to_wire()
             and launch.dispatch_claimed and native.child is not None
             and native.lease_until is None and not native.cancel_requested and not launch.cancel_requested,
             'activity_not_verified')
    return launch, native


@dataclass(frozen=True)
class _Prefix:
    request: NativeRunRequest
    origin: graph.Origin
    completed: int
    cursors: dict

    def check(self, event, *, producer):
        position = event['native_id']
        cursor = self.cursors[event['platform']]
        if producer:
            _require(event['round'] <= self.completed and (position is None or position <= cursor),
                     'activity_outside_checkpoint')
            _require(event['outcome'] != 'committed' or position is not None, 'activity_outside_checkpoint')
        elif event['data'].get('inherited'):
            _require(event['kind'] == 'seed' and event['round'] == 0
                     and event['data']['origin_run_id'] == str(self.request.run_id)
                     and position is not None and position <= cursor, 'activity_outside_checkpoint')
        else:
            last = 2 if self.request.platforms == ('twitter',) else self.request.max_rounds
            _require(self.completed < event['round'] <= last and (position is None or position > cursor),
                     'activity_outside_checkpoint')


def _prefix(conn, request, origin, scope, root):
    if request.source_run_id is None:
        return None
    producer = replace(request, schema_version=1, run_id=request.source_run_id,
                       source_run_id=None, checkpoint_sha256=None, intervention=None)
    capture_origin = _authority(conn, producer, scope)
    capture, native = _terminal(conn, producer)
    continuation, suffix = _terminal(conn, request)
    source = capture.frozen['identity']
    target = continuation.frozen['identity']
    _require(capture_origin.scope.branch_id == origin.scope.branch_id
             and native.receipt.evidence_sha256 == request.checkpoint_sha256
             and native.child.instance_id != suffix.child.instance_id
             and source['schema_version'] == (2 if request.schema_version == 3 else request.schema_version)
             and source.get('checkpoint') == {'mode': 'capture'}
             and source['preparation'] == target['preparation']
             and source['display_graph_id'] == target['display_graph_id']
             and target['schema_version'] == request.schema_version
             and target['checkpoint']['source_run_id'] == str(producer.run_id)
             and target['checkpoint']['checkpoint_sha256'] == request.checkpoint_sha256,
             'activity_lineage_conflict')
    if request.schema_version in (3, 4, 5):
        _require(capture.frozen['configuration'] == continuation.frozen['configuration']
                 and all(source[k] == target[k] for k in ('limits', 'ceiling_microusd', 'model_label'))
                 and (request.schema_version == 3 or
                      (capture.workflow is not None and continuation.workflow is not None)),
                 'activity_lineage_conflict')
    try:
        cut, cursors = _checkpoint(root, request, native, source)
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError):
        raise ActivityError('activity_lineage_conflict') from None
    _require(set(cursors) == set(request.platforms) and all(_integer(v, 1) for v in cursors.values()),
             'activity_lineage_conflict')
    return _Prefix(producer, capture_origin, cut, cursors)


def _checkpoint(root, request, native, source):
    """Read only names fixed by the protected owner and authenticated producer."""
    from time import monotonic
    from app.services.native_twitter_restore import _read_lineage_input
    from .native_twitter_checkpoint_binding import _directory, _read_lineage
    from .native_owned_binding import _regular_bound_file

    _require(root is not None, 'activity_lineage_missing')
    base = _directory(root)
    producer = native.request
    key = producer.run_id.hex
    display = source['display_graph_id']
    digest = request.checkpoint_sha256

    def read(folder, name, maximum, expected):
        directory = _directory(base / (folder + key))
        raw, actual, _ = _read_lineage_input(directory / name, maximum, monotonic() + 5)
        _require(actual == expected, 'activity_lineage_conflict')
        return json.loads(raw)

    if request.schema_version == 5:
        from app.services.native_paired_checkpoint_bundle import (
            load_paired_checkpoint, paired_anchors, paired_bridge_policy, paired_checkpoint_plan,
        )
        prepared = _directory(base / request.simulation_id)
        config = json.loads(_regular_bound_file(prepared, 'simulation_config.json', 2 * 1024 * 1024))
        bound, _ = paired_checkpoint_plan(config, request.max_rounds)
        policy = paired_bridge_policy(config, request.max_rounds)
        binding = dict(principal=request.principal, project_id=str(request.project_id),
                       project_revision=request.project_revision, knowledge_scope=source['scope'],
                       producer_run_id=str(producer.run_id), producer_pid=native.child.process_id)
        anchors = paired_anchors(prepared, display, request.simulation_id, request.seed,
                                 request.max_rounds, request.runtime_sha256, binding, bridge_policy=policy)
        _require(anchors['prepared_sha256'] == request.artifact_sha256, 'activity_lineage_conflict')
        completed, state, _ = load_paired_checkpoint(
            base / ('native_paired_checkpoint_' + key), expected_digest=digest,
            expected_anchors=anchors, deadline=monotonic() + 5)
        _require(_integer(completed, 1, bound), 'activity_lineage_conflict')
        return completed, {p: v['cursor'] for p, v in state['platforms'].items()}

    if request.schema_version == 4:
        manifest = read('native_reddit_checkpoint_', 'reddit-checkpoint.json', 7200, digest)
        expected = dict(graph_id=display, request=producer.to_wire(), request_fingerprint=producer.fingerprint)
        _require(manifest['platform'] == 'reddit' and manifest['version'] == 1
                 and manifest['producer_pid'] == native.child.process_id
                 and graph.canonical(manifest['owner']) == graph.canonical(expected)
                 and _integer(manifest['trace_cursor'], 3, 9), 'activity_lineage_conflict')
        return 0, {'reddit': manifest['trace_cursor']}

    raw = _read_lineage(_directory(base / ('native_lineage_' + key)))
    _require(sha256(raw).hexdigest() == digest, 'activity_lineage_conflict')
    lineage = json.loads(raw)
    manifest = read('native_checkpoint_', 'manifest.json', 7200, lineage['manifest_sha256'])
    anchors = dict(graph_id=display, simulation_id=request.simulation_id, run_id=str(producer.run_id),
                   project_id=str(request.project_id), project_revision=request.project_revision,
                   branch_id=str(uuid5(NAMESPACE_URL, 'mirofish:native-checkpoint:v1:' + str(producer.run_id))))
    _require(lineage['producer_pid'] == native.child.process_id
             and lineage['prepared']['artifact_sha256'] == request.artifact_sha256
             and graph.canonical(lineage['anchors']) == graph.canonical(manifest['anchors']) == graph.canonical(anchors)
             and manifest['platform'] == 'twitter' and manifest['round'] == 1
             and (request.intervention is None or (
                 request.intervention.manifest_sha256 == lineage['manifest_sha256']
                 and request.intervention.runner_state_sha256 == manifest['runner_state']['sha256'])),
             'activity_lineage_conflict')
    return 1, {'twitter': manifest['cursor']}


def _object(event):
    action = event['action']
    if action == 'CREATE_COMMENT':
        return 'comment', event['data']['comment_id']
    if action in ('REPOST', 'QUOTE_POST'):
        return 'post', event['data']['new_post_id']
    if action == 'CREATE_POST':
        return 'post', event['data']['post_id']
    return None


def _dependencies(event, lookup):
    """Return actual origin events in stable order. A copied seed is only a reference."""
    if event['outcome'] != 'committed':
        return []
    data, action, platform = event['data'], event['action'], event['platform']
    result = []
    if data.get('inherited'):
        parent = lookup(platform, 'post', data['post_id'])
        _require(parent['kind'] == 'seed' and parent['native_id'] == event['native_id']
                 and parent['actor_id'] == event['actor_id']
                 and parent['data']['content'] == data['content'], 'activity_lineage_conflict')
        result.append(parent)
    if event['kind'] == 'transfer':
        parent = lookup(data['source_platform'], 'trace', data['source_trace_id'])
        source = _object(parent)
        _require(source is not None and parent['action'] == data.get('source_action', 'CREATE_POST')
                 and source[1] == data.get('source_object_id', data.get('source_post_id'))
                 and ('source_round' not in data or data['source_round'] == parent['round']),
                 'activity_dependency_missing')
        result.append(parent)
    if action in ('CREATE_COMMENT', 'LIKE_COMMENT', 'DISLIKE_COMMENT', 'LIKE_POST',
                  'DISLIKE_POST', 'REPOST', 'QUOTE_POST'):
        key = 'original_post_id' if action in ('REPOST', 'QUOTE_POST') else 'post_id'
        result.append(lookup(platform, 'post', data[key]))
    if action in ('LIKE_COMMENT', 'DISLIKE_COMMENT'):
        comment = lookup(platform, 'comment', data['comment_id'])
        _require(comment['data']['post_id'] == data['post_id'], 'activity_dependency_missing')
        result.append(comment)
    return result


def _verify_batch(tx, models):
    """Two bounded reads cover the full node and relationship sets for this page."""
    operations = [m.nodes[0]['props']['operation_id'] for m in models]
    nodes, edges = [], []
    for model in models:
        base = len(nodes)
        nodes.extend(model.nodes)
        edges.extend(dict(edge, start=base + edge['start'], end=base + edge['end']) for edge in model.edges)
    lookup = {graph.canonical(n): i for i, n in enumerate(nodes)}
    observed = {}
    for n in tx.run("MATCH (n) WHERE n.operation_id IN $ops OR n.uuid IN $ids "
                    "RETURN elementId(n) AS id,labels(n) AS labels,properties(n) AS props LIMIT $limit",
                    ops=operations, ids=[n['props']['uuid'] for n in nodes], limit=len(nodes) + 1):
        key = graph.canonical(dict(labels=sorted(n['labels']), props=n['props']))
        _require(key in lookup, 'activity_graph_conflict')
        observed[n['id']] = lookup.pop(key)
    _require(not lookup and len(observed) == len(nodes), 'activity_graph_conflict')
    rows = tx.run("MATCH (a)-[r]->(b) WHERE elementId(a) IN $nodes OR elementId(b) IN $nodes "
                  "OR r.operation_id IN $ops OR r.uuid IN $ids RETURN elementId(a) AS start,"
                  "elementId(b) AS end,type(r) AS kind,properties(r) AS props LIMIT $limit",
                  ops=operations, nodes=list(observed), limit=len(edges) + 1,
                  ids=[r['props']['uuid'] for r in edges if 'uuid' in r['props']])
    actual = [dict(start=observed.get(r['start']), end=observed.get(r['end']),
                   kind=r['kind'], props=r['props']) for r in rows]
    _require(sorted(map(graph.canonical, actual)) == sorted(map(graph.canonical, edges)),
             'activity_graph_conflict')


class ActivityJournal:
    def __init__(self, connect, *, root=None):
        _require(callable(connect), 'invalid_activity')
        self.connect = connect
        self.root = root
        self.ledger = Ledger(connect)

    def migrate(self):
        with self.connect() as conn:
            migrate(conn)

    def append(self, request, attempt_id, instance_id, seq, event):
        return self.append_many(request, attempt_id, instance_id, seq, [event])[0]

    def append_many(self, request, attempt_id, instance_id, seq, events):
        _require(type(attempt_id) is UUID and type(instance_id) is UUID
                 and type(events) in (tuple, list) and 1 <= len(events) <= 50
                 and _integer(seq, 1, 2**31 - len(events)), 'invalid_activity')
        saved = []
        with _transaction(self.connect) as conn:
            origin = _authority(conn, request, lock=True)
            for payload in events:
                _validate(request, payload)
            run = conn.execute(
                "SELECT attempt_id,child_instance_id FROM mf_native_execution.runs "
                "WHERE principal=%s AND run_id=%s AND request_fingerprint=%s "
                "AND state='running' AND lease_until>clock_timestamp() FOR UPDATE",
                (request.principal, request.run_id, request.fingerprint)).fetchone()
            _require(run == (attempt_id, instance_id), 'activity_denied')
            latest = conn.execute('SELECT coalesce(max(seq),0) FROM mf_activity.events WHERE run_id=%s',
                                  (request.run_id,)).fetchone()[0]
            _require(seq <= latest + 1)
            # Simulation scope registration and the pending work share this commit.
            if latest:
                _shared_scope(conn, origin.scope)
            else:
                Ledger._scope(conn, origin.scope, create=True)
            group = origin.scope.group_id
            offsets = dict(conn.execute(
                'SELECT platform,count(*) FROM mf_activity.events WHERE run_id=%s GROUP BY platform',
                (request.run_id,)).fetchall())
            for position, payload in enumerate(events, seq):
                if position <= latest:
                    existing = conn.execute(f'SELECT {_COLUMNS_EVENT} FROM mf_activity.events e '
                                            'WHERE run_id=%s AND seq=%s', (request.run_id, position)).fetchone()
                    item = _unpack(request, origin, existing)
                    _require(existing[7:9] == run and graph.digest(payload) == item['sha256'])
                    saved.append(item)
                    continue
                stamp = conn.execute('SELECT clock_timestamp()').fetchone()[0]
                platform = payload['platform']
                index = offsets.get(platform, 0)
                item = _event(origin, payload, position, stamp, index)
                offsets[platform] = index + 1
                fingerprint = origin.fingerprint(item, attempt_id, instance_id)
                conn.execute("INSERT INTO mf_knowledge.operations(group_id,operation_id,fingerprint,state) "
                             "VALUES(%s,%s,%s,'pending')", (group, item['event_id'], fingerprint))
                conn.execute(
                    'INSERT INTO mf_activity.events(run_id,seq,event_id,group_id,attempt_id,instance_id,'
                    'platform,platform_index,native_id,payload,sha256,recorded_at,fingerprint) '
                    'VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                    (request.run_id, position, item['event_id'], group, attempt_id, instance_id,
                     platform, index, payload['native_id'], Jsonb(payload), item['sha256'], stamp, fingerprint))
                saved.append(item)
            _require(conn.execute("SELECT lease_until>clock_timestamp() FROM mf_native_execution.runs "
                                  "WHERE run_id=%s", (request.run_id,)).fetchone() == (True,), 'activity_denied')
        return saved

    def pending_runs(self, principal, limit=8, *, scope=None):
        _require(_integer(limit, 1, 50), 'invalid_activity')
        _require(scope is None or type(scope) is dict, 'invalid_activity')
        with _transaction(self.connect, snapshot=True) as conn:
            rows = conn.execute(
                "SELECT e.run_id FROM mf_activity.events e JOIN mf_native_execution.runs r USING(run_id) "
                "JOIN mf_native_launch.plans p USING(run_id) "
                "JOIN mf_app.projects a ON a.project_id=r.project_id "
                "AND a.principal=r.principal AND a.current_revision=r.project_revision "
                "JOIN mf_knowledge.scopes s ON s.group_id=e.group_id AND NOT s.tombstoned "
                "JOIN mf_knowledge.scope_bindings b ON b.principal=r.principal "
                "AND b.display_graph_id=p.frozen #>> '{identity,display_graph_id}' "
                "JOIN mf_knowledge.scopes src ON src.group_id=b.group_id AND NOT src.tombstoned "
                "AND src.canonical_scope=p.frozen #> '{identity,scope}' "
                "WHERE r.principal=%s AND p.principal=r.principal AND e.graph_state='pending' "
                "AND (%s OR src.canonical_scope=%s) "
                "AND NOT EXISTS (SELECT 1 FROM mf_activity.events x "
                "WHERE x.run_id=e.run_id AND x.graph_state='blocked') "
                "GROUP BY e.run_id ORDER BY min(e.recorded_at),e.run_id LIMIT %s",
                (principal_id(principal), scope is None, Jsonb(scope), limit)).fetchall()
            return [row[0] for row in rows]

    def page(self, request, after, limit):
        _require(_integer(after, 0, 2**31-1) and _integer(limit, 1, 50), 'invalid_activity')
        with _transaction(self.connect, snapshot=True) as conn:
            origin = _authority(conn, request)
            counts = {platform: dict.fromkeys(_OUTCOMES, 0) for platform in _ACTIONS}
            coverage = dict(eligible=0, verified=0, pending=0, blocked=0, excluded=0)
            oldest = gap = None
            latest = 0
            rows = conn.execute(
                "SELECT platform,payload->>'outcome',graph_state,count(*),min(seq),max(seq),min(recorded_at),"
                "bool_and(coalesce(e.group_id=%s AND e.fingerprint=o.fingerprint AND "
                "e.graph_attempt IS NOT DISTINCT FROM o.current_attempt AND "
                "CASE WHEN graph_state='verified' THEN o.state='completed' AND a.outcome='completed' "
                "AND o.error_code IS NULL AND a.error_code IS NULL AND o.receipt->>'fingerprint'=e.fingerprint "
                "WHEN graph_state='blocked' THEN o.state='uncertain' ELSE o.state IN ('pending','running') END,false)) "
                "FROM mf_activity.events e JOIN mf_knowledge.operations o "
                "ON o.group_id=e.group_id AND o.operation_id=e.event_id "
                "LEFT JOIN mf_knowledge.attempts a ON a.group_id=e.group_id "
                "AND a.operation_id=e.event_id AND a.attempt_id=e.graph_attempt "
                "WHERE run_id=%s GROUP BY 1,2,3",
                (origin.scope.group_id, request.run_id)).fetchall()
            for platform, outcome, state, size, first, last, stamp, bound in rows:
                _require(bound and platform in request.platforms and outcome in _OUTCOMES)
                counts[platform][outcome] += size
                coverage[state] += size
                coverage['eligible'] += size
                latest = max(latest, last)
                if state == 'pending' and (oldest is None or stamp < oldest):
                    oldest = stamp
                if state in ('pending', 'blocked') and (gap is None or first < gap):
                    gap = first
            _require(latest == coverage['eligible'] and after <= latest)
            coverage.update(through=gap - 1 if gap else latest,
                            oldest_pending_at=_iso(oldest) if oldest else None)
            # Completion is receipt metadata. Keep it outside the immutable event digest.
            events = [_unpack(request, origin, row) |
                      (dict(graph_completed_at=_iso(row[12])) if row[12] is not None else {})
                      for row in conn.execute(
                f'SELECT {_COLUMNS_EVENT} FROM mf_activity.events e '
                'WHERE run_id=%s AND seq>%s ORDER BY seq LIMIT %s', (request.run_id, after, limit))]
            return dict(events=events, latest=latest, next=events[-1]['seq'] if events else after,
                        counts=counts, coverage=coverage)

    def position(self, request, seq):
        _require(_integer(seq, 1, 2**31-1), 'invalid_activity')
        with _transaction(self.connect, snapshot=True) as conn:
            origin = _authority(conn, request)
            pos = conn.execute('SELECT platform_index FROM mf_activity.events '
                               'WHERE run_id=%s AND seq=%s AND group_id=%s',
                               (request.run_id, seq, origin.scope.group_id)).fetchone()
            _require(pos is not None, 'activity_not_found')
            totals = dict.fromkeys(_ACTIONS, 0)
            totals.update(conn.execute('SELECT platform,count(*) FROM mf_activity.events '
                                       'WHERE run_id=%s GROUP BY platform', (request.run_id,)).fetchall())
            return pos[0], totals

    def progress(self, request):
        """Per-platform positions are one-based counts, including round markers."""
        with _transaction(self.connect, snapshot=True) as conn:
            origin = _authority(conn, request)
            result = {}
            for platform in _ACTIONS:
                latest, through, verified, pending, blocked, oldest, last_round = conn.execute(
                    """WITH activity AS (
                           SELECT platform_index AS idx,graph_state AS state,recorded_at,
                                  (payload->>'round')::bigint AS round
                           FROM mf_activity.events WHERE run_id=%s AND group_id=%s AND platform=%s),
                       progress AS (
                           SELECT coalesce(min(idx) FILTER (WHERE state<>'verified'),count(*)) AS n
                           FROM activity)
                       SELECT count(*),(SELECT n FROM progress),count(*) FILTER (WHERE state='verified'),
                              count(*) FILTER (WHERE state='pending'),count(*) FILTER (WHERE state='blocked'),
                              min(recorded_at) FILTER (WHERE state='pending'),
                              max(round) FILTER (WHERE idx < (SELECT n FROM progress))
                       FROM activity""", (request.run_id, origin.scope.group_id, platform)).fetchone()
                result[platform] = dict(latest=latest, through=through, verified=verified, pending=pending,
                                        blocked=blocked, oldest_pending_at=_iso(oldest) if oldest else None,
                                        last_verified_round=last_round)
            return result

    def _claim(self, request, scope):
        # Persist the attempt before leaving PostgreSQL. A restarted dispatcher
        # resumes that exact admission, including a crash before the first send.
        with _transaction(self.connect) as conn:
            origin = _authority(conn, request, scope, lock=True)
            row = conn.execute(
                f"SELECT {_COLUMNS_EVENT} FROM mf_activity.events e WHERE run_id=%s "
                "AND graph_state<>'verified' ORDER BY seq LIMIT 1", (request.run_id,)).fetchone()
            if row is None:
                return None
            _require(row[4] == 'pending', 'activity_blocked')
            _unpack(request, origin, row)
            _lock_group(conn, origin.scope)
            operation = self.ledger._operation(conn, origin.scope, row[1])
            _require(operation.fingerprint == row[9] and operation.receipt is None
                     and operation.error_code is None, 'activity_busy')
            if operation.state == OperationState.pending:
                _require(row[10] is None and operation.current_attempt is None
                         and self.ledger._admission(conn, origin.scope) is None, 'activity_busy')
                claim = self.ledger._start_attempt(conn, origin.scope, row[1])
                conn.execute("UPDATE mf_activity.events SET graph_attempt=%s WHERE event_id=%s",
                             (claim.attempt_id, row[1]))
                return row[1], claim.attempt_id
            _require(operation.state == OperationState.running and row[10] is not None)
            self.ledger._matching_attempt(conn, origin.scope, operation, row[10])
            return row[1], row[10]

    def _dispatch(self, request, scope, driver, claim, authorize):
        operation_id, attempt = claim
        with _transaction(self.connect) as conn:
            origin = _authority(conn, request, scope, lock=True)
            simulation = origin.scope
            _lock_group(conn, simulation)
            operation = self.ledger._operation(conn, simulation, operation_id)
            self.ledger._matching_attempt(conn, simulation, operation, attempt)
            row = conn.execute(
                f'SELECT {_COLUMNS_EVENT} FROM mf_activity.events e '
                'WHERE run_id=%s AND event_id=%s FOR UPDATE',
                (request.run_id, operation_id)).fetchone()
            event = _unpack(request, origin, row)
            _require(event['graph_state'] == 'pending' and row[10] == attempt
                     and operation.state == OperationState.running and operation.fingerprint == row[9]
                     and operation.receipt is None and operation.error_code is None)
            keys = simulation.group_id, operation_id, attempt
            _require(conn.execute('SELECT outcome,error_code FROM mf_knowledge.attempts '
                                  'WHERE group_id=%s AND operation_id=%s AND attempt_id=%s FOR UPDATE',
                                  keys).fetchone() == (None, None))
            expected = graph.projection(origin, event, operation.fingerprint, attempt)
            try:
                graph.reconcile(driver, expected, write=True, authorize=lambda: _authorize(authorize))
            except graph.GraphConflict:
                # Never clear a scope admission after a partial or incompatible
                # effect. Transport failures instead roll back to pending and
                # retry a read of the same attempt before any further write.
                conn.execute("UPDATE mf_knowledge.attempts SET outcome='uncertain',"
                             "error_code='activity_graph_conflict',finished_at=clock_timestamp() "
                             "WHERE group_id=%s AND operation_id=%s AND attempt_id=%s", keys)
                conn.execute("UPDATE mf_knowledge.operations SET state='uncertain',"
                             "error_code='activity_graph_conflict',updated_at=clock_timestamp() "
                             "WHERE group_id=%s AND operation_id=%s AND current_attempt=%s", keys)
                conn.execute("UPDATE mf_activity.events SET graph_state='blocked' WHERE event_id=%s",
                             (operation_id,))
                return False
            _authorize(authorize)
            receipt = origin.receipt(operation_id, operation.fingerprint)
            self.ledger._finish_completion(conn, simulation, operation_id, attempt, receipt)
            conn.execute("UPDATE mf_activity.events SET graph_state='verified',graph_sha256=%s,"
                         "completed_at=clock_timestamp() WHERE event_id=%s", (expected.checksum, operation_id))
            return True

    def project(self, request, scope, driver, *, limit=50, authorize=None):
        """Drain at most limit operations. Every event has a separately durable receipt."""
        _require(type(scope) is dict and _integer(limit, 1, 50), 'invalid_activity')
        _authorize(authorize)
        count = 0
        for _ in range(limit):
            claim = self._claim(request, scope)
            if claim is None:
                break
            if count == 0:
                graph.ensure_constraint(driver)
            if not self._dispatch(request, scope, driver, claim, authorize):
                raise ActivityError('activity_blocked')
            count += 1
        return count

    def _read_verified(self, conn, request, origin, driver, seq):
        row = conn.execute(
            f"SELECT {_COLUMNS_EVENT} FROM mf_activity.events e JOIN mf_native_execution.runs r "
            "ON r.run_id=e.run_id AND r.attempt_id=e.attempt_id AND r.child_instance_id=e.instance_id "
            "WHERE e.run_id=%s AND e.seq=%s AND r.request_fingerprint=%s",
            (request.run_id, seq, request.fingerprint)).fetchone()
        event = _unpack(request, origin, row)
        _require(event['graph_state'] == 'verified', 'activity_not_verified')
        receipt = origin.receipt(row[1], row[9])
        authority = conn.execute(
            "SELECT s.canonical_scope,o.receipt FROM mf_knowledge.operations o "
            "JOIN mf_knowledge.scopes s USING(group_id) "
            "JOIN mf_knowledge.attempts a ON (a.group_id,a.operation_id,a.attempt_id)="
            "(o.group_id,o.operation_id,o.current_attempt) "
            "WHERE NOT s.tombstoned AND o.group_id=%s AND o.operation_id=%s AND o.current_attempt=%s "
            "AND o.fingerprint=%s AND o.error_code IS NULL AND o.state='completed' "
            "AND a.outcome='completed' AND a.error_code IS NULL AND a.finished_at IS NOT NULL",
            (row[6], row[1], row[10], row[9])).fetchone()
        _require(authority == (origin.scope.model_dump(mode='json'), receipt.json_value()))
        expected = graph.projection(origin, event, row[9], row[10])
        _require(expected.checksum == row[11])
        try:
            graph.reconcile(driver, expected)
        except graph.GraphConflict:
            raise ActivityError('activity_graph_conflict') from None
        return dict(event=event, **receipt.json_value(), graph_sha256=row[11], completed_at=_iso(row[12]))

    def verified(self, request, scope, driver, seq):
        return self.proof(request, scope, driver, seq)['event']

    def proof(self, request, scope, driver, seq):
        """Read the selected event and the actual creators, including before a cut."""
        _require(type(scope) is dict and _integer(seq, 1, 2**31-1), 'invalid_activity')
        with _transaction(self.connect, snapshot=True) as conn:
            origin = _authority(conn, request, scope)
            prefix = _prefix(conn, request, origin, scope, self.root)
            result = self._read_verified(conn, request, origin, driver, seq)
            event = result['event']
            owners = {request.run_id: (request, origin)}
            if prefix:
                prefix.check(event, producer=False)
                owners[prefix.request.run_id] = (prefix.request, prefix.origin)

            def lookup(platform, kind, key):
                # Look in both histories even on a local hit. Native object IDs
                # cannot be reused after the cut. The V4 inherited observation
                # identifies a copy and is never itself a second creator.
                rows = conn.execute(
                    """SELECT run_id,seq,payload->'data' ? 'inherited' AS copied
                       FROM mf_activity.events WHERE run_id=ANY(%s) AND platform=%s
                       AND payload->>'outcome'='committed' AND CASE %s::text
                           WHEN 'trace' THEN native_id::text
                           WHEN 'comment' THEN CASE WHEN payload->>'action'='CREATE_COMMENT'
                               THEN payload #>> '{data,comment_id}' END
                           WHEN 'post' THEN CASE payload->>'action'
                               WHEN 'CREATE_POST' THEN payload #>> '{data,post_id}'
                               WHEN 'QUOTE_POST' THEN payload #>> '{data,new_post_id}'
                               WHEN 'REPOST' THEN payload #>> '{data,new_post_id}' END
                       END=%s LIMIT 3""", (list(owners), platform, kind, str(key))).fetchall()
                matches = [row for row in rows if not row[2]]
                _require(len(matches) == 1 and len(rows) <= 2, 'activity_dependency_missing')
                run, index, _ = matches[0]
                from_capture = run != request.run_id
                _require(from_capture or index < seq, 'activity_dependency_missing')
                parent = self._read_verified(conn, *owners[run], driver, index)['event']
                if prefix:
                    prefix.check(parent, producer=from_capture)
                if len(rows) == 2:
                    copy_run, copy_index, _ = next(row for row in rows if row[2])
                    _require(from_capture and copy_run == request.run_id and copy_index <= seq,
                             'activity_lineage_conflict')
                    copied = self._read_verified(conn, request, origin, driver, copy_index)['event']
                    prefix.check(copied, producer=False)
                    _dependencies(copied, lambda *_: parent)
                return dict(parent, origin_run_id=str(run)) if from_capture else parent

            dependencies = _dependencies(event, lookup)
        self._recheck(request, scope, origin, prefix)
        return dict(result, dependencies=dependencies)

    def _recheck(self, request, scope, origin, prefix):
        with _transaction(self.connect, snapshot=True) as conn:
            _require(_authority(conn, request, scope) == origin, 'activity_denied')
            if prefix:
                _require(_authority(conn, prefix.request, scope) == prefix.origin, 'activity_denied')
                _terminal(conn, request)
                _terminal(conn, prefix.request)

    def verify_complete(self, request, scope, driver):
        """Recheck a completed report boundary without invoking the dispatcher.

        Use bounded result pages and a compact native-ID index. Prefix events
        are verified in their own scope and never counted again in the suffix.
        """
        _require(type(scope) is dict and driver is not None, 'invalid_activity')
        with _transaction(self.connect, snapshot=True) as conn:
            origin = _authority(conn, request, scope)
            prefix = _prefix(conn, request, origin, scope, self.root)
            history = {}
            with driver.session(default_access_mode='READ') as session:
                if prefix:
                    self._verify_run(conn, session, prefix.request, prefix.origin, prefix, history)
                count = self._verify_run(conn, session, request, origin, prefix, history)
        self._recheck(request, scope, origin, prefix)
        return count

    @staticmethod
    def _verify_run(conn, session, request, origin, prefix, history):
        _, native = _terminal(conn, request)
        producer = prefix is not None and request == prefix.request
        group = origin.scope.group_id
        _require(Ledger._admission(conn, origin.scope) is None, 'activity_not_verified')
        total = conn.execute('SELECT count(*) FROM mf_activity.events WHERE run_id=%s',
                             (request.run_id,)).fetchone()[0]
        _require(0 < total <= 20000, 'activity_not_verified')
        offsets = dict.fromkeys(request.platforms, 0)

        def lookup(platform, kind, key):
            parent = history.get((platform, kind, key))
            _require(parent is not None, 'activity_dependency_missing')
            return parent

        for after in range(0, total, 50):
            rows = conn.execute(
                f"""SELECT {_COLUMNS_EVENT},o.receipt
                    FROM mf_activity.events e
                    JOIN mf_knowledge.operations o ON o.group_id=e.group_id AND o.operation_id=e.event_id
                    JOIN mf_knowledge.attempts a ON (a.group_id,a.operation_id,a.attempt_id)=
                        (o.group_id,o.operation_id,o.current_attempt)
                    WHERE e.run_id=%s AND e.seq>%s AND e.graph_state='verified'
                    AND o.fingerprint=e.fingerprint AND o.current_attempt=e.graph_attempt
                    AND o.state='completed' AND o.error_code IS NULL AND a.outcome='completed'
                    AND a.error_code IS NULL AND a.finished_at IS NOT NULL
                    ORDER BY e.seq LIMIT 50""", (request.run_id, after)).fetchall()
            _require(len(rows) == min(50, total - after), 'activity_not_verified')
            models = []
            for seq, row in enumerate(rows, after + 1):
                event = _unpack(request, origin, row)
                platform = event['platform']
                _require(event['seq'] == seq and event['platform_index'] == offsets[platform]
                         and row[7:9] == (native.attempt_id, native.child.instance_id)
                         and event['outcome'] != 'uncertain'
                         and row[14] == origin.receipt(row[1], row[9]).json_value(),
                         'activity_not_verified')
                offsets[platform] += 1
                if prefix:
                    prefix.check(event, producer=producer)
                _dependencies(event, lookup)
                if event['outcome'] == 'committed' and not event['data'].get('inherited'):
                    obj = _object(event)
                    if obj:
                        # Retain the target identity, not each post's entire text.
                        keep = {'post_id', 'comment_id', 'new_post_id'}
                        if event['kind'] == 'seed':
                            keep.add('content')
                        compact = dict(event, data={k: v for k, v in event['data'].items() if k in keep})
                        keys = [(platform, *obj)]
                        if event['native_id'] is not None:
                            keys.append((platform, 'trace', event['native_id']))
                        for key in keys:
                            _require(key not in history, 'activity_lineage_conflict')
                            history[key] = compact
                model = graph.projection(origin, event, row[9], row[10])
                _require(model.checksum == row[11], 'activity_graph_conflict')
                models.append(model)
            with session.begin_transaction(timeout=5) as tx:
                if after == 0:
                    markers = tx.run("MATCH (m:NexaActivityReceipt {group_id:$group}) RETURN count(m) AS n",
                                     group=group).single(strict=True)
                    _require(markers['n'] == total, 'activity_graph_conflict')
                _verify_batch(tx, models)
                tx.commit()
        _require(all(offsets.values()), 'activity_not_verified')
        return total
