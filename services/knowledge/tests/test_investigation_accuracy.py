"""Offline investigation decisions over synthetic authorized observations."""
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from nexaweave_knowledge import investigation as service, investigation_history as history
from nexaweave_knowledge.contracts import KnowledgeScope, Layer
from nexaweave_knowledge.investigation_contract import Investigation
from nexaweave_knowledge.investigation_rank import paths


NOW = datetime(2026, 6, 1, tzinfo=UTC)
SOURCE = SimpleNamespace(display_graph_id="archive")
PROJECT = SimpleNamespace(project_id=uuid4(), revision=1)


def claim(key, text, target="north", **extra):
    return dict(dict(provider_id=key, source_node_id="station", target_node_id=target,
                     display_graph_id="archive", layer="source", name="HAS_BRANCH", fact=text,
                     created_at=NOW.isoformat(), valid_at=NOW.isoformat(), invalid_at=None, expired_at=None,
                     evidence_ids=[key], episode_ids=[key]), **extra)


def investigate(text, *edges, originals=None, method="lexical", unknown=0):
    req = Investigation(schema_version=4, operation="investigate", display_graph_id="archive",
                        displays=("archive",), operation_id=uuid4(), project_revision=1,
                        recorded_before=NOW, text=text, method=method)
    citations = {e["provider_id"]: dict(evidence_id=e["provider_id"], excerpt=e["fact"]) for e in edges}
    snapshot = (edges, [dict(unknown=unknown, pending=0, truncated=False)], [], citations)
    return service._result(SOURCE, PROJECT, req, NOW, NOW, NOW, snapshot, 0, lambda: None, originals=originals)


@pytest.mark.parametrize("method", ["lexical", "graph", "embedding", "hybrid", "reranked"])
def test_missing_quantity_never_inherits_whole_graph_conflicts_or_semantic_padding(method, monkeypatch):
    monkeypatch.setattr(service, "LocalModels", lambda _: SimpleNamespace(
        config={"EMBEDDING": ("", "offline"), "RERANKER": ("", "offline")},
        embed=pytest.fail, rerank=pytest.fail, usage={}))
    result = investigate("What is the approved renovation budget?",
                         claim("a", "The approved North capacity is 52 seats."),
                         claim("b", "The approved North capacity is 66 seats."), method=method)
    assert result["status"] == "insufficient_evidence"
    assert not any(result[k] for k in ("hits", "citations", "edges", "history", "conflicts"))


def test_conflicts_require_relevance_and_like_for_like_values():
    north = claim("a", "North capacity is 52 seats.")
    south = claim("b", "South capacity is 66 seats.", "south")
    other = claim("c", "North capacity is 66 seats.")
    result = investigate("How many seats?", north, south)
    assert result["status"] == "evidence" and not result["conflicts"]
    assert {h["evidence_id"] for h in result["hits"]} == {"a", "b"}
    assert investigate("South seats", north, south, other)["status"] == "evidence"
    conflict = investigate("North capacity", north, south, other)
    assert conflict["status"] == "competing" and conflict["conflicts"] == [["a", "c"]]
    for change in (dict(target_node_id="other"), dict(valid_at=None), dict(display_graph_id="other"),
                   dict(fact="North capacity is 66 tables."), dict(fact="North capacity is 52.0 seats."),
                   dict(fact="North capacity is about 66 seats.")):
        assert not service._conflicts([north, dict(other, **change)])
    assert investigate("North capacity", north, other, unknown=1)["status"] == "incomplete_scan"


def test_table_row_beats_a_heading_without_creating_a_budget_amount():
    rows = {"title": dict(evidence_id="title", excerpt="North Evening capacity"),
            "row": dict(evidence_id="row", excerpt="North | Evening | 52")}
    result = investigate("What was the North Evening capacity?", originals=rows)
    assert result["source_history"] == [rows["row"]]
    assert not investigate("What was the North Evening budget?", originals=rows)["source_history"]


def test_shared_target_needs_two_cited_comparable_relations_and_preserves_direction():
    left = claim("a", "Lee works for Union.", "union", source_node_id="lee", name="WORKS_FOR")
    right = claim("b", "Jo is employed by Union.", "union", source_node_id="jo", name="EMPLOYED_BY")

    def route(*edges):
        return paths("Do Lee and Jo share an employer?", edges, "lee", "jo", check=lambda: None)

    result = route(left, right)
    assert result["status"] == "candidate"
    path, = result["paths"]
    assert path["reason"] == "shared_neighbor" and path["middle"] == "union"
    assert path["edge_ids"] == ["a", "b"] and right["source_node_id"] == "jo"
    for change in (dict(evidence_ids=[]), dict(display_graph_id="other"), dict(episode_ids=[]),
                   dict(name="PURCHASES_FROM"), dict(layer="analysis"), dict(unavailable_evidence_ids=["b"])):
        assert not route(left, dict(right, **change))["paths"]
    assert not route(left)["paths"] and not route(right)["paths"]


@pytest.mark.asyncio
async def test_source_clock_cannot_create_a_graph_fact_or_include_a_future_or_denied_revision(monkeypatch):
    scope = KnowledgeScope(workspace_id=uuid4(), project_id=PROJECT.project_id, graph_id=uuid4(), layer=Layer.source)
    operation, old, later, denied = [uuid4() for _ in range(4)]
    db = SimpleNamespace(execute=lambda *_: SimpleNamespace(fetchall=lambda: [(operation,)]))
    monkeypatch.setattr(history, "_transaction", lambda _: nullcontext(db))

    async def markers(*args):
        # Indexing happened after the original was recorded.
        return {str(scope.episode_uuid(operation)): (NOW + timedelta(days=2), (old, later, denied), "digest")}

    monkeypatch.setattr(history, "_read_markers", markers)
    seen = []

    def resolve(eid):
        seen.append(eid)
        return SimpleNamespace(evidence_id=eid, project_id=scope.project_id, source_sha256="digest",
                               source_recorded_at=NOW if eid == old else NOW + timedelta(days=1),
                               model_dump=lambda **_: dict(evidence_id=str(eid), excerpt="North capacity 52 seats."))

    source = await history.source_passages(object(), None, scope, NOW, {str(old), str(later)},
                                           resolve, lambda: None, {"unknown": 0})
    assert seen == [old, later] and list(source) == [str(old)]
    result = investigate("North seats", originals=source)
    assert result["source_history"] == [source[str(old)]]
    assert result["status"] == "insufficient_evidence"
    assert not any(result[k] for k in ("hits", "edges", "conflicts", "history", "citations"))
    assert not investigate("Approved renovation budget?", originals=source)["source_history"]
