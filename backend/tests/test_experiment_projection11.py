"""Offline, independently permuted Neo4j read results for the playback projection."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from uuid import UUID

import pytest

from app.services.experiment_projection import reconstruct
from app.services.native_observations_client import NativeObservationsError
from nexaweave_execution.activity_journal import _event
from nexaweave_knowledge import activity_graph as graph
from nexaweave_knowledge.contracts import KnowledgeScope, Layer


def _fixture():
    scope = KnowledgeScope(workspace_id=UUID(int=1), project_id=UUID(int=2), graph_id=UUID(int=3),
                           run_id=UUID(int=4), branch_id=UUID(int=5), layer=Layer.simulation)
    origin = graph.Origin(scope, 3, "a"*64, "b"*64, "c"*64, "d"*64, "e"*64, str(UUID(int=6)), "f"*64)
    stamp = datetime(2026, 12, 21, 12, 1, 2, 345678, tzinfo=timezone.utc)
    seed = dict(platform="twitter", round=0, actor_id=0, simulated_minutes=0, native_id=3,
                kind="seed", action="CREATE_POST", outcome="committed", data=dict(post_id=1, content="五"))
    transfer = dict(seed, platform="reddit", round=1, kind="transfer", simulated_minutes=1,
                    data=dict(seed["data"], source_platform="twitter", source_trace_id=3, source_object_id=1))
    read = dict(transfer, action="REFRESH", kind="action", outcome="observed",
                native_id=None, data=dict(post_ids=[1, 2]))
    rows = []
    for seq, payload in enumerate((seed, transfer, read, read), 1):
        event = _event(origin, payload, seq, stamp, max(0, seq - 2), "verified")
        fingerprint = origin.fingerprint(event, UUID(int=7), UUID(int=8))
        rows.append((event, fingerprint, UUID(int=seq+8)))
    return origin, rows


class _Reader:
    """Only accepts read sessions, returns physical IDs unrelated to model indices."""

    def __init__(self, origin, rows):
        self.group = origin.scope.group_id
        self.nodes, self.edges, self.queries = [], [], []
        for event, fingerprint, attempt in rows:
            model = graph.projection(origin, event, fingerprint, attempt)
            ids = []
            for node in model.nodes:
                ids.append(f"database:{1000 - len(self.nodes)}")
                self.nodes.append(dict(id=ids[-1], labels=node["labels"][::-1], props=node["props"]))
            for edge in model.edges:
                self.edges.append(dict(edge, start=ids[edge["start"]], end=ids[edge["end"]]))

    @contextmanager
    def session(self, *, default_access_mode, fetch_size):
        assert default_access_mode == "READ" and 0 < fetch_size <= 256
        yield self

    @contextmanager
    def begin_transaction(self, *, timeout):
        assert 0 < timeout <= 30
        yield self

    def run(self, query, *, group, limit):
        assert group == self.group and query.strip().startswith("MATCH")
        assert "$group" in query and "LIMIT $limit" in query
        assert not {"CREATE", "SET", "MERGE", "DELETE", "CALL"}.intersection(query.split())
        self.queries.append(query)
        rows = self.edges if "type(r)" in query else self.nodes
        return iter(rows[::-1][:limit])


def test_logical_seal_is_stable_before_dispatch_and_after_verified_readback():
    origin, rows = _fixture()
    reader = _Reader(origin, rows)
    original = deepcopy(rows)
    pending = [(dict(event, graph_state="pending"), fingerprint, None) for event, fingerprint, _ in rows]
    seal = reconstruct(origin, pending)
    assert seal == reconstruct(origin, rows, reader) == reconstruct(origin, rows)
    # Seed, cross-platform transfer and two separate observations at equal timestamps.
    assert (seal["nodes"], seal["edges"]) == (4 + 5 + 4 + 4, 3 + 5 + 3 + 3)
    assert len(reader.queries) == 2 and rows == original
    assert reconstruct(origin, rows[:-1])["sha256"] != seal["sha256"]
    event, fingerprint, attempt = rows[0]
    changed = dict(event, recorded_at="2026-12-21T12:01:02.345679+00:00")
    assert reconstruct(origin, [(changed, fingerprint, attempt), *rows[1:]])["sha256"] != seal["sha256"]
    assert reconstruct(origin, [(event, "0"*64, attempt), *rows[1:]])["sha256"] != seal["sha256"]


@pytest.mark.parametrize("distort", [
    lambda r: r.nodes.pop(),
    lambda r: r.nodes.append(r.nodes[0]),
    lambda r: r.nodes[2]["props"].update(native_id=False),
    lambda r: r.nodes[0]["props"].update(created_at="2026-12-21T12:01:02.345679+00:00"),
    lambda r: r.nodes[0]["props"].update(group_id="sibling"),
    lambda r: r.nodes[1]["props"].update(attempt_id=str(UUID(int=999))),
    lambda r: r.nodes[1].update(id=r.nodes[0]["id"]),
    lambda r: r.edges.pop(),
    lambda r: r.edges.append(r.edges[0]),
    lambda r: r.edges[1].update(r.edges[0]),
    lambda r: r.edges[0].update(start=r.nodes[1]["id"]),
    lambda r: r.edges[0].update(end="outside-scope"),
    lambda r: r.edges[0].update(start=r.edges[0]["end"], end=r.edges[0]["start"]),
    lambda r: r.edges[0]["props"].update(extra=True),
])
def test_readback_rejects_conflicting_nodes_and_directed_edge_multisets(distort):
    origin, rows = _fixture()
    reader = _Reader(origin, rows)
    distort(reader)
    with pytest.raises(NativeObservationsError, match="evidence_invalid"):
        reconstruct(origin, rows, reader)


def test_journal_gaps_and_corruption_fail_before_readback():
    origin, rows = _fixture()
    reader = _Reader(origin, rows)
    event, fingerprint, attempt = rows[0]
    for broken in (rows[1:], rows[:2] + rows[3:], [rows[0]] * 2,
                   [(dict(event, platform_index=False), fingerprint, attempt)],
                   [(dict(event, data=dict(post_id=1, content="changed")), fingerprint, attempt)]):
        with pytest.raises(NativeObservationsError, match="evidence_invalid"):
            reconstruct(origin, broken, reader)
    assert not reader.queries
