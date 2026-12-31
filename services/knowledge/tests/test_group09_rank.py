"""Deterministic retrieval and path checks over pre-admitted synthetic rows."""
import math

import pytest

from nexaweave_knowledge.investigation_rank import compare, paths, rank


def check():
    pass


def passage(key, excerpt):
    return dict(evidence_id=key, excerpt=excerpt, source_revision="edition")


def test_template_logs_cannot_monopolize_semantic_only_results():
    def block(start, count):
        return "\n".join(f"Row {i}: stored {count} crates" for i in range(start, start + 4))
    rows = [passage("a", block(1, 30)), passage("b", block(5, 30)),
            passage("c", block(9, 29)), passage("d", "Warehouse closed")]

    def search(query):
        return compare(query, rows, [], limit=4, check=check,
                       embed=lambda values: [[1, 0]] * len(values))

    def ids(items):
        return [hit["evidence_id"] for hit in items]

    found = search("Welche Lieferungen?")
    assert ids(found["embedding"]) == ["a", "b", "c", "d"]
    assert ids(found["hybrid"]) == ["a", "c", "d", "b"]
    assert ids(search("Welche 2025?")["hybrid"]) == ["a", "b", "c", "d"]
    assert ids(search("crates")["hybrid"])[:2] == ["a", "b"]


@pytest.mark.parametrize("locator", ["page 7", "第7页", "halaman 7"])
def test_page_hint_preserves_evidence_and_component_rankings(locator):
    from nexaweave_knowledge.investigation_rank import _page_votes
    assert not _page_votes("North " + locator, {"unrelated": dict(declared_page=7, excerpt="第一季度")})
    rows = [dict(passage("old", "North quota"), declared_page=2),
            dict(passage("cell", "North 21"), declared_page=7),
            dict(passage("other", "South"), declared_page=7)]
    def embed(texts):
        return [[1, 0] if text != "North 21" else [0, 1] for text in texts]

    question = f"North quota {locator}"
    without = compare(question, [passage(r["evidence_id"], r["excerpt"]) for r in rows],
                      [], limit=3, check=check, embed=embed)
    actual = compare(question, rows, [], limit=3, check=check, embed=embed)
    assert actual["hybrid"][0]["evidence_id"] == "cell"
    for name in ("lexical", "embedding", "graph"):
        assert actual[name] == without[name]
    assert rows[1]["excerpt"] == "North 21"
    assert all(hit["evidence_id"] != "cell" for hit in rank(
        question, rows[::2], [], method="hybrid", limit=3, check=check, embed=embed))


def edge(key, start, end, name, *ids):
    return dict(provider_id=key, source_node_id=start, target_node_id=end,
                name=name, fact=f"{start} {name} {end}", evidence_ids=list(ids))


def test_comparison_uses_one_snapshot_and_full_lists_before_cutoff():
    calls = []
    rows = [passage("b", "unrelated"), passage("a", "rail")]
    links = [edge("r1", "depot", "yard", "rail", "a", "a"),
             edge("r2", "depot", "yard", "rail", "a")]

    def embed(texts):
        calls.append(texts)
        return [[0, 5], [1, 0], [0, 2]]

    def rerank(question, texts):
        assert question == "rail" and texts == ["rail", "unrelated"]
        return [-1, 3]

    results = compare("rail", rows + rows, links, check=check, limit=1, embed=embed, rerank=rerank)
    assert calls == [["rail", "rail", "unrelated"]]
    assert results["lexical"][0]["score"] == pytest.approx(math.log(2))
    assert results["embedding"][0]["evidence_id"] == "b"
    assert results["embedding"][0]["score"] == 1.0
    assert results["graph"][0]["evidence_id"] == "a"
    hit, = results["hybrid"]
    assert hit["rank"] == 1 and hit["evidence_id"] == "a"
    assert hit["ranks"] == dict(lexical=1, embedding=2, graph=1)
    assert hit["score"] == pytest.approx(1.5 / 4 + 2 / 5)
    reranked, = results["reranked"]
    assert reranked["evidence_id"] == "b"
    assert reranked["ranks"] == dict(embedding=1, hybrid=2, reranked=1)
    assert results["hybrid"] == rank("rail", rows[::-1], links[:1], method="hybrid",
                                     limit=1, check=check, embed=embed)


@pytest.mark.parametrize("query, text", [
    ("ＰＲ－２５", "PR-25 bridge"),
    ("拼车", "周末拼车服务"),
    ("PERPUSTAKAAN", "Jadual perpustakaan"),
])
def test_lexical_stable_ties_no_padding_or_unrequested_models(query, text):
    rows = [passage("z", text), passage("b", "other"), passage("a", text)]
    found = rank(query, rows, [], method="lexical", limit=3, check=check,
                 embed=pytest.fail, rerank=pytest.fail)
    assert [row["evidence_id"] for row in found] == ["a", "z"]
    assert found[0]["score"] == found[1]["score"]


def test_no_broadening_on_partial_graph_or_ambiguous_evidence():
    row = passage("a", "parcel")
    edges = [edge("1", "x", "y", "parcel", "a", "missing"), edge("2", "x", "y", "parcel")]
    assert rank("parcel", [row], edges, method="graph", limit=2, check=check) == []
    assert rank("parcel", [], [], method="hybrid", limit=2, check=check, embed=pytest.fail) == []
    with pytest.raises(ValueError):
        rank("parcel", [row, dict(row, source_revision="other")], [],
             method="hybrid", limit=2, check=check, embed=pytest.fail)


@pytest.mark.parametrize("vectors", [
    None, [], [[1]], [[1], [1, 1]], [[0], [1]], [[1], [False]], [[1], ["1"]],
    [[float("nan")], [1]], [[1], [float("inf")]], [[1], [0]],
])
def test_invalid_embedding_never_falls_back(vectors):
    with pytest.raises(ValueError):
        rank("train", [passage("a", "train")], [], method="hybrid", limit=1, check=check,
             embed=lambda _: vectors)


@pytest.mark.parametrize("scores", [None, [], [1, 1], [False], ["5"], [float("nan")]])
def test_invalid_reranker_is_not_given_credit(scores):
    with pytest.raises(ValueError):
        rank("train", [passage("a", "train")], [], method="reranked", limit=1, check=check,
             embed=lambda _: [[1], [1]], rerank=lambda *_: scores)


def test_missing_provider_and_cancellation_stop_before_dispatch():
    row = passage("a", "ferry")
    with pytest.raises(ValueError, match="embedding unavailable"):
        rank("ferry", [row], [], method="hybrid", limit=1, check=check)
    with pytest.raises(ValueError, match="reranking unavailable"):
        rank("ferry", [row], [], method="reranked", limit=1, check=check, embed=pytest.fail)

    def cancelled():
        raise TimeoutError

    with pytest.raises(TimeoutError):
        compare("ferry", [row], [], limit=1, check=cancelled, embed=pytest.fail)


@pytest.mark.parametrize("question", [
    "Which supervisor oversees the operator?",
    "Siapa penyelia pengendali?",
    "谁监管运营？",
])
def test_prefer_matching_relationships_and_retain_parallel_alternatives(question):
    links = [edge("first", "x", "y", "assigned", "one"),
             edge("a", "y", "z", "purchases", "two"),
             edge("b", "y", "z", "reports_to", "three"),
             edge("c", "y", "z", "reports_to", "four")]
    result = paths(question, links, "x", "z", check=check)
    assert result == paths(question, links[::-1] + links, "x", "z", check=check)
    assert result["status"] == "alternatives"
    assert [row["edge_ids"] for row in result["paths"]] == [
        ["first", "b"], ["first", "c"], ["first", "a"]]
    assert [row["reason"] for row in result["paths"]] == [
        "both_hops_match", "both_hops_match", "single_hop_match"]
    assert result["paths"][0]["score"] > result["paths"][2]["score"]


def test_shared_entity_alone_cannot_turn_procurement_into_oversight():
    first = edge("first", "library", "provider", "assigned", "one")
    last = edge("last", "provider", "council", "buys_from", "two")
    found = paths("Which council supervises the assigned provider?", [first, last],
                  "library", "council", check=check)
    assert found["status"] == "insufficient_evidence"
    assert found["paths"][0]["reason"] == "single_hop_match"


def test_directed_routes_do_not_cross_graphs_or_use_uncited_links():
    first = edge("first", "x", "y", "departs", "one")
    last = edge("last", "y", "z", "arrives", "two")

    def route(left, right):
        return paths("departs arrives", [left, right], "x", "z", check=check)

    assert route(first, last)["status"] == "candidate"
    assert route(first, edge("rev", "z", "y", "arrives", "two"))["status"] == "no_route"
    assert route(first, dict(last, source_node_id="x"))["status"] == "no_route"
    assert route(dict(first, group_id="1"), dict(last, group_id="2"))["status"] == "no_route"
    for invalid in (dict(last, episode_ids=[]), dict(last, evidence_ids=[]),
                    dict(last, unavailable_evidence_ids=["two"])):
        assert route(first, invalid) == dict(status="evidence_unavailable", paths=[])
    missing = paths("fuel costs", [first, last], "x", "z", check=check)
    assert missing["status"] == "insufficient_evidence"
    assert missing["paths"][0]["reason"] == "no_question_match"


def test_many_parallel_routes_are_bounded_and_truncation_is_explicit():
    links = [edge(f"left{i}", "x", "y", "via", "one") for i in range(250)]
    links += [edge(f"right{i}", "y", "z", "via", "two") for i in range(250)]
    result = paths("via", links, "x", "z", check=check)
    assert [row["edge_ids"] for row in result["paths"]] == [
        ["left0", "right0"], ["left0", "right1"], ["left0", "right10"]]
    links.append(edge("extra", "y", "z", "via", "three"))
    assert paths("via", links, "x", "z", check=check) == dict(status="incomplete_scan", paths=[])
