"""Typed activity projections and exact readback, without a model or server."""
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from nexaweave_execution.activity_journal import ActivityError, _event, _validate
from nexaweave_knowledge import activity_graph as graph
from nexaweave_knowledge.contracts import KnowledgeScope, Layer


def origin():
    scope = KnowledgeScope(workspace_id=uuid4(), project_id=uuid4(), graph_id=uuid4(),
                           run_id=uuid4(), layer=Layer.simulation)
    return graph.Origin(scope, 1, 'a' * 64, 'b' * 64, 'c' * 64, 'd' * 64, 'e' * 64, None, None)


def raw(**fields):
    record = dict(platform='twitter', round=1, actor_id=0, kind='action', action='CREATE_POST',
                  outcome='committed', native_id=0, simulated_minutes=0,
                  data=dict(post_id=11, content="Public library 本館 ' $tag"))
    return dict(record, **fields)


def build(source, payload, seq=1, *, recorded_at=None):
    _validate(SimpleNamespace(platforms=(payload['platform'],), source_run_id=source.source_run_id), payload)
    event = _event(source, payload, seq, recorded_at or datetime.now(UTC), 0)
    fingerprint = source.fingerprint(event, uuid4(), uuid4())
    return graph.projection(source, event, fingerprint, uuid4())


@pytest.mark.parametrize('platform,action,expected', [
    ('twitter', 'CREATE_POST', ['AUTHORED']), ('twitter', 'LIKE_POST', ['LIKED']),
    ('twitter', 'REPOST', ['AUTHORED', 'REPOSTS']), ('twitter', 'FOLLOW', ['FOLLOWS']),
    ('twitter', 'DO_NOTHING', ['RECORDED_ACTIVITY']), ('twitter', 'QUOTE_POST', ['AUTHORED', 'QUOTES']),
    ('reddit', 'LIKE_POST', ['LIKED']), ('reddit', 'DISLIKE_POST', ['DISLIKED']),
    ('reddit', 'CREATE_POST', ['AUTHORED']), ('reddit', 'CREATE_COMMENT', ['AUTHORED', 'COMMENT_ON']),
    ('reddit', 'LIKE_COMMENT', ['LIKED', 'COMMENT_ON']),
    ('reddit', 'DISLIKE_COMMENT', ['DISLIKED', 'COMMENT_ON']),
    ('reddit', 'SEARCH_POSTS', ['RECORDED_ACTIVITY']), ('reddit', 'SEARCH_USER', ['RECORDED_ACTIVITY']),
    ('reddit', 'TREND', ['RECORDED_ACTIVITY']), ('reddit', 'REFRESH', ['RECORDED_ACTIVITY']),
    ('reddit', 'DO_NOTHING', ['RECORDED_ACTIVITY']), ('reddit', 'FOLLOW', ['FOLLOWS']),
    ('reddit', 'MUTE', ['MUTES']),
])
def test_catalog(platform, action, expected):
    outcome = ('abstained' if action == 'DO_NOTHING' else
               'observed' if action in ('SEARCH_POSTS', 'SEARCH_USER', 'TREND', 'REFRESH') else 'committed')
    data = dict(post_id=11, comment_id=8, original_post_id=10, new_post_id=12,
                content='Library', followee_id=1, mutee_id=1, post_ids=[4, 3])
    payload = raw(platform=platform, action=action, outcome=outcome, data=data)
    source = origin()
    model = build(source, payload)
    assert [edge['props']['name'] for edge in model.edges if edge['kind'] == 'RELATES_TO'] == expected
    assert model.nodes[2]['props']['native_id'] == 0
    assert model.nodes[0]['props']['content'] == graph.canonical(payload)
    assert all(node['props']['group_id'] == source.scope.group_id for node in model.nodes)
    assert model.nodes[1]['props']['sha256'] == graph.digest(payload)


def test_identity_separates_attempt_digest_platform_fork_and_revision():
    source = origin()
    # Two delivery attempts share the journal's original observation time.
    # Independently reading the wall clock can produce two different events.
    stamp = datetime(2026, 12, 21, 12, 0, 0, 123456, tzinfo=UTC)
    a = build(source, raw(), recorded_at=stamp)
    b = build(source, raw(), recorded_at=stamp)
    assert a.nodes[0] == b.nodes[0] and a.checksum != b.checksum
    assert a.nodes[0]['props']['created_at'] == stamp.isoformat()
    later = build(source, raw(), recorded_at=stamp.replace(microsecond=123457))
    assert later.nodes[0]['props']['created_at'] != a.nodes[0]['props']['created_at']
    same = source.operation('twitter', 1)
    assert same != source.operation('reddit', 1) != source.operation('reddit', 2)
    assert same != replace(source, project_revision=2).operation('twitter', 1)
    fork = replace(source, scope=source.scope.model_copy(update=dict(branch_id=uuid4())))
    assert same != fork.operation('twitter', 1)
    with pytest.raises(graph.GraphConflict):
        build(replace(source, scope=source.scope.model_copy(update=dict(layer=Layer.source))), raw())
    with pytest.raises(graph.GraphConflict):
        event = _event(source, raw(), 1, datetime.now(UTC), 0)
        event['data']['content'] = 'changed'
        graph.projection(source, event, 'a' * 64, uuid4())


@pytest.mark.parametrize('changes', [
    {'platform': 'reddit'}, {'round': True}, {'actor_id': False}, {'native_id': -1},
    {'simulated_minutes': 0.5}, {'extra': 1}, {'kind': 'diagnostic'},
    {'action': 'SEARCH_USER'}, {'action': 'DO_NOTHING'}, {'data': {'content': 'missing post'}},
    {'data': {'content': 'x', 'post_id': 1, 'payload': [{'api_key': 'hidden'}]}},
    {'data': {'content': 'x', 'post_id': 1, 'prompt': 'hidden'}},
    {'data': {'content': 'x', 'post_id': 1, 'value': 1.25}},
    {'data': {'content': '猫' * 12000, 'post_id': 1}},
])
def test_refuse_invalid_event(changes):
    with pytest.raises(ActivityError):
        _validate(SimpleNamespace(platforms=('twitter',)), raw(**changes))


def test_inherited_seed_has_no_second_actor_effect_and_diagnostic_has_no_post():
    parent = str(uuid4())
    record = raw(kind='seed', round=0, data=dict(raw()['data'], inherited=True, origin_run_id=parent))
    model = build(replace(origin(), source_run_id=parent, checkpoint_sha256='b' * 64), record)
    assert model.nodes[-1]['props']['origin_run_id'] == parent
    assert all(edge['kind'] == 'MENTIONS' for edge in model.edges)
    for outcome in ('failed', 'rejected', 'uncertain'):
        failed = build(origin(), raw(outcome=outcome))
        assert 'NativeDiagnostic' in failed.nodes[-1]['labels']
        assert not any('NativePost' in node['labels'] for node in failed.nodes)


def test_transfer_keeps_destination_post_and_origin_identity_distinct():
    payload = raw(kind='transfer', data=dict(raw()['data'], source_platform='reddit',
                                           source_trace_id=4, source_object_id=8, hop=1))
    source = origin()
    request = SimpleNamespace(platforms=('twitter', 'reddit'))
    _validate(request, payload)
    item = _event(source, payload, 2, datetime.now(UTC), 0)
    model = graph.projection(source, item, source.fingerprint(item, uuid4(), uuid4()), uuid4())
    edge = model.edges[-1]
    assert edge['props']['name'] == 'TRANSFERRED_FROM'
    post, original = [model.nodes[edge[key]]['props'] for key in ('start', 'end')]
    assert (post['platform'], post['native_id']) == ('twitter', 11)
    assert (original['platform'], original['native_id'], original['trace_id']) == ('reddit', 8, 4)
    with pytest.raises(ActivityError):
        _validate(request, dict(payload, platform='reddit'))


class Snapshot:
    def __init__(self, expected):
        self.nodes = [dict(id=i, **deepcopy(node)) for i, node in enumerate(expected.nodes)]
        self.edges = deepcopy(expected.edges)

    def run(self, query, **values):
        assert query in (graph._NODES, graph._EDGES)
        return self.nodes if query == graph._NODES else self.edges


def test_compare_labels_targets_duplicate_edges_and_strays():
    expected = build(origin(), raw())
    original = Snapshot(expected)
    original.nodes.reverse()
    original.edges.reverse()
    assert graph._matches(original, expected)
    for mutate in (
        lambda actual: actual.nodes.pop(),
        lambda actual: actual.nodes[0]['labels'].append('Other'),
        lambda actual: actual.nodes[2]['props'].update(native_id=False),
        lambda actual: actual.nodes[1]['props'].update(sha256='a' * 64),
        lambda actual: actual.edges[0].update(start=1),
        lambda actual: actual.edges[-1].update(end=22),
        lambda actual: actual.edges.append(actual.edges[0]),
        lambda actual: actual.edges.pop(),
        lambda actual: actual.nodes.clear(),
    ):
        actual = Snapshot(expected)
        mutate(actual)
        with pytest.raises(graph.GraphConflict):
            graph._matches(actual, expected)
    original.nodes.clear()
    original.edges.clear()
    assert not graph._matches(original, expected)
