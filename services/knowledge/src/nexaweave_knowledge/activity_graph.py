"""Versioned, model-free simulation projections. No source entities are updated.

Entities are episode-local snapshots. Their native IDs identify the same account
or object within the run/platform. A later observation never mutates an earlier
snapshot, and equal IDs on different platforms are unrelated.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
from uuid import UUID, uuid5

from .contracts import KnowledgeScope, Layer
from .operations import CompletionReceipt


class GraphConflict(RuntimeError):
    """A partial, different or missing projection cannot be acknowledged."""


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def digest(value):
    return sha256(canonical(value).encode('utf-8')).hexdigest()


@dataclass(frozen=True)
class Origin:
    scope: KnowledgeScope
    project_revision: int
    request_sha256: str
    launch_sha256: str
    preparation_sha256: str
    artifact_sha256: str
    runtime_sha256: str
    source_run_id: str | None
    checkpoint_sha256: str | None

    def operation(self, platform, seq):
        # Changing a payload, attempt or timestamp must not mint a replacement.
        return uuid5(self.scope.run_id, 'nexaweave:activity:v1:' + canonical(
            [self.scope.group_id, self.project_revision, self.source_run_id, platform, seq]))

    def fingerprint(self, event, attempt, instance):
        return digest(['nexaweave:activity:v1', self.scope.group_id, self.project_revision,
                       self.request_sha256, self.launch_sha256, self.preparation_sha256,
                       self.artifact_sha256, self.runtime_sha256, self.source_run_id,
                       self.checkpoint_sha256, str(attempt), str(instance), event['event_id'],
                       event['seq'], event['platform_index'], event['recorded_at'], event['sha256']])

    def receipt(self, operation, fingerprint):
        return CompletionReceipt(self.scope.group_id, self.scope.episode_uuid(operation), fingerprint,
                                 (uuid5(operation, 'nexaweave:activity:evidence:v1'),))


@dataclass(frozen=True)
class Projection:
    nodes: list
    edges: list

    @property
    def checksum(self):
        return digest([self.nodes, self.edges])


def projection(origin, event, fingerprint, graph_attempt):
    """Project only confirmed effects. Read results stay ordered in the observation."""
    scope = origin.scope
    operation = UUID(event['event_id'])
    if (scope.layer != Layer.simulation or scope.run_id is None
            or operation != origin.operation(event['platform'], event['seq'])):
        raise GraphConflict()
    receipt = origin.receipt(operation, fingerprint)
    episode_id = str(receipt.episode_id)
    common = dict(group_id=scope.group_id, operation_id=str(operation), platform=event['platform'])
    data, action = event['data'], event['action']
    stamp = event['recorded_at']
    body = {k: v for k, v in event.items()
            if k not in ('seq', 'platform_index', 'event_id', 'graph_state', 'recorded_at', 'sha256')}
    if digest(body) != event['sha256']:
        raise GraphConflict()
    nodes, edges = [], []

    def node(labels, attrs):
        nodes.append(dict(labels=sorted(labels), props=attrs))
        return len(nodes) - 1

    episode = node(['Episodic'], dict(common, uuid=episode_id, created_at=stamp,
                                     name=action or event['kind'], content=canonical(body)))
    marker = dict(common, uuid=episode_id, episode_id=episode_id, attempt_id=str(graph_attempt),
                  fingerprint=fingerprint, sha256=event['sha256'], status='complete',
                  scope_json=canonical(scope.model_dump(mode='json')), seq=event['seq'],
                  platform_index=event['platform_index'],
                  project_revision=origin.project_revision, request_sha256=origin.request_sha256,
                  preparation_sha256=origin.preparation_sha256, artifact_sha256=origin.artifact_sha256,
                  launch_sha256=origin.launch_sha256, runtime_sha256=origin.runtime_sha256,
                  evidence_ids=[str(e) for e in receipt.evidence_ids])
    if origin.source_run_id:
        marker.update(source_run_id=origin.source_run_id, checkpoint_sha256=origin.checkpoint_sha256)
    node(['MiroFishIngest', 'NexaActivityReceipt'], marker)

    def entity(role, label, name, native_id=None, **props):
        item = dict(common, uuid=str(uuid5(operation, role)), name=name, created_at=stamp, **props)
        if native_id is not None:
            item['native_id'] = native_id
        idx = node(['Entity', label], item)
        edges.append(dict(start=episode, end=idx, kind='MENTIONS', props={}))
        return idx

    def relation(start, name, end):
        props = dict(common, uuid=str(uuid5(operation, name)), name=name, fact=name,
                     episodes=[episode_id], created_at=stamp)
        edges.append(dict(start=start, end=end, kind='RELATES_TO', props=props))

    actor = None
    if event['actor_id'] is not None:
        actor = entity('actor', 'NativeActor', data.get('actor_name') or str(event['actor_id']),
                       event['actor_id'])
    outcome, kind = event['outcome'], event['kind']
    if outcome != 'committed' or kind not in ('action', 'seed', 'transfer', 'initial_follow'):
        if kind == 'diagnostic' or outcome in ('failed', 'uncertain', 'rejected'):
            label = 'NativeDiagnostic'
        elif kind == 'selection' or outcome == 'abstained':
            label = 'NativeDecision'
        else:
            label = 'NativeObservation'
        observation = entity('observation', label, action or kind, outcome=outcome,
                             summary=canonical(data))
        if actor is not None:
            relation(actor, 'RECORDED_ACTIVITY', observation)
        return Projection(nodes, edges)

    def target(role, key, label='NativePost'):
        value = data.get(key)
        if type(value) is not int or value < 0:
            raise GraphConflict()
        return entity(role, label, label + ' ' + str(value), value)

    if action == 'CREATE_POST':
        post = target('post', 'post_id')
        nodes[post]['props']['summary'] = data['content']
        if data.get('inherited') is True:
            nodes[post]['props']['origin_run_id'] = data['origin_run_id']
            nodes[post]['props']['inherited'] = True
        elif actor is not None:
            relation(actor, {'seed': 'SEEDED', 'transfer': 'DELIVERED'}.get(kind, 'AUTHORED'), post)
        if kind == 'transfer':
            origin_ref = entity('origin', 'NativeTransferOrigin', 'Transfer origin', summary=canonical(data))
            nodes[origin_ref]['props'].update(platform=data['source_platform'],
                                              trace_id=data['source_trace_id'],
                                              native_id=data.get('source_object_id', data.get('source_post_id')))
            relation(post, 'TRANSFERRED_FROM', origin_ref)
    elif action in ('REPOST', 'QUOTE_POST'):
        post = target('post', 'new_post_id')
        if action == 'QUOTE_POST':
            nodes[post]['props']['summary'] = data['content']
        relation(actor, 'AUTHORED', post)
        relation(post, 'QUOTES' if action == 'QUOTE_POST' else 'REPOSTS',
                 target('original', 'original_post_id'))
    elif action in ('LIKE_POST', 'DISLIKE_POST'):
        relation(actor, 'LIKED' if action == 'LIKE_POST' else 'DISLIKED', target('post', 'post_id'))
    elif action in ('CREATE_COMMENT', 'LIKE_COMMENT', 'DISLIKE_COMMENT'):
        comment = target('comment', 'comment_id', 'NativeComment')
        if action == 'CREATE_COMMENT':
            nodes[comment]['props']['summary'] = data['content']
        relation(actor, {'CREATE_COMMENT': 'AUTHORED', 'LIKE_COMMENT': 'LIKED',
                         'DISLIKE_COMMENT': 'DISLIKED'}[action], comment)
        relation(comment, 'COMMENT_ON', target('parent', 'post_id'))
    elif action in ('FOLLOW', 'MUTE'):
        name = 'INITIAL_FOLLOW' if kind == 'initial_follow' else (
            'FOLLOWS' if action == 'FOLLOW' else 'MUTES')
        key = 'followee_id' if action == 'FOLLOW' else 'mutee_id'
        relation(actor, name, target('target', key, 'NativeActor'))
    else:
        raise GraphConflict()
    return Projection(nodes, edges)


# UUID collisions, stray operation members, extra incident relationships (including
# incoming or cross-scope ones) and detached relations are all conflicts. Node
# indices come from elementId so a marker cannot impersonate its episode.
_NODES = """
MATCH (n) WHERE n.operation_id=$operation OR n.uuid IN $ids
RETURN elementId(n) AS id, labels(n) AS labels, properties(n) AS props LIMIT $limit
"""
_EDGES = """
MATCH (a)-[r]->(b)
WHERE elementId(a) IN $node_ids OR elementId(b) IN $node_ids
   OR r.operation_id=$operation OR r.uuid IN $edge_ids
RETURN elementId(a) AS start, elementId(b) AS end, type(r) AS kind, properties(r) AS props
LIMIT $limit
"""
_CONSTRAINT = """
CREATE CONSTRAINT nexaweave_activity_receipt_v1 IF NOT EXISTS
FOR (m:NexaActivityReceipt) REQUIRE m.uuid IS UNIQUE
"""


def ensure_constraint(driver):
    # The independent graph fence also covers a late Neo4j commit after loss
    # of the PostgreSQL session holding the dispatch lock.
    with driver.session() as session:
        with session.begin_transaction(timeout=5) as tx:
            tx.run(_CONSTRAINT).consume()
            tx.commit()
        with session.begin_transaction(timeout=5) as tx:
            found = tx.run(
                "SHOW CONSTRAINTS YIELD type, entityType, labelsOrTypes, properties "
                "WHERE type IN ['UNIQUENESS','NODE_PROPERTY_UNIQUENESS'] AND entityType='NODE' "
                "AND labelsOrTypes=['NexaActivityReceipt'] AND properties=['uuid'] "
                "RETURN count(*) AS n").single(strict=True)
            if found['n'] != 1:
                raise GraphConflict()
            tx.commit()


def _matches(tx, expected):
    operation = expected.nodes[0]['props']['operation_id']
    ids = [n['props']['uuid'] for n in expected.nodes]
    edge_ids = [r['props']['uuid'] for r in expected.edges if 'uuid' in r['props']]
    nodes = list(tx.run(_NODES, operation=operation, ids=ids, limit=len(expected.nodes) + 1))
    mapping = {}
    lookup = {canonical(node): i for i, node in enumerate(expected.nodes)}
    for item in nodes:
        idx = lookup.get(canonical(dict(labels=sorted(item['labels']), props=item['props'])))
        if idx is None or idx in mapping.values():
            raise GraphConflict()
        mapping[item['id']] = idx
    edges = list(tx.run(_EDGES, operation=operation, node_ids=list(mapping), edge_ids=edge_ids,
                        limit=len(expected.edges) + 1))
    if not nodes and not edges:
        return False
    observed = [dict(start=mapping.get(r['start']), end=mapping.get(r['end']),
                     kind=r['kind'], props=r['props']) for r in edges]
    if (len(mapping) != len(expected.nodes)
            or sorted(map(canonical, observed)) != sorted(map(canonical, expected.edges))):
        raise GraphConflict()
    return True


def _create(tx, expected):
    # Only internal fixed labels and integer positions enter the query.
    # Native names, strings, IDs and evidence are always bound parameters.
    parts, params = [], {}
    for i, node in enumerate(expected.nodes):
        parts.append(f"CREATE (n{i}:{':'.join(node['labels'])}) SET n{i} = $n{i}")
        params[f'n{i}'] = node['props']
    for i, edge in enumerate(expected.edges):
        parts.append(f"CREATE (n{edge['start']})-[r{i}:{edge['kind']}]->(n{edge['end']}) SET r{i} = $r{i}")
        params[f'r{i}'] = edge['props']
    tx.run('\n'.join(parts), **params).consume()


def reconcile(driver, expected, *, write=False, authorize=None):
    """A read never repairs. An acknowledged write gets a separate causal read."""
    with driver.session(default_access_mode='WRITE' if write else 'READ') as session:
        with session.begin_transaction(timeout=5) as tx:
            if _matches(tx, expected):
                tx.commit()
                return
            if not write:
                raise GraphConflict()
            if authorize is not None:
                authorize()
            _create(tx, expected)
            tx.commit()
        with session.begin_transaction(timeout=5) as tx:
            if not _matches(tx, expected):
                raise GraphConflict()
            tx.commit()
