"""Offline investigation decisions over synthetic authorized observations."""
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from nexaweave_knowledge import investigation as service, investigation_history as history
from nexaweave_knowledge.contracts import KnowledgeScope, Layer
from nexaweave_knowledge.investigation_contract import Investigation
from nexaweave_knowledge.investigation_rank import cited_relevance, paths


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


def test_partial_graph_link_cannot_send_retained_edition_to_ranker(monkeypatch):
    old = claim("original", "East Evening capacity 40 seats.", unavailable_evidence_ids=["other"])
    corrected = claim("revision", "East Evening capacity 32 seats.")
    recorded = []

    def embed(texts):
        recorded.append(texts)
        return [[1, 0] for _ in texts]

    monkeypatch.setattr(service, "LocalModels", lambda _: SimpleNamespace(
        config={"EMBEDDING": ("", "offline")}, embed=embed, rerank=pytest.fail, usage={}))
    question = "East Evening"
    result = investigate(question, old, corrected, method="embedding")
    assert recorded == [[question, corrected["fact"]]]
    assert [row["evidence_id"] for row in result["hits"]] == ["revision"]


def test_mixed_edition_link_cannot_restore_superseded_id_after_ranking():
    req = Investigation(schema_version=4, operation="investigate", display_graph_id="archive",
                        displays=("archive",), operation_id=uuid4(), project_revision=1,
                        recorded_before=NOW, text="East Evening capacity", method="lexical")
    edge = claim("fresh", "East Evening capacity 32 seats.", evidence_ids=["a", "b"])
    citations = {key: dict(evidence_id=key, excerpt=f"East Evening capacity {number} seats.")
                 for key, number in (("a", 40), ("b", 32))}
    snapshot = ([edge], [dict(unknown=0, pending=0, truncated=False)], [], citations)
    result = service._result(SOURCE, PROJECT, req, NOW, NOW, NOW, snapshot, 0, lambda: None,
                             obsolete={("fresh", "a")})
    assert result["edges"][0]["evidence_ids"] == result["history"][0]["evidence_ids"] == ["b"]
    assert [row["evidence_id"] for row in result["citations"]] == ["b"]
    assert edge["evidence_ids"] == ["a", "b"]


def test_only_admitted_edition_reaches_embedding_but_retained_text_stays_readable(monkeypatch):
    old = claim("original", "East Evening capacity 40 seats.")
    corrected = claim("revision", "East Evening capacity 32 seats.")
    originals = {e["provider_id"]: dict(evidence_id=e["provider_id"], excerpt=e["fact"])
                 for e in (old, corrected)}
    inputs = []

    def embed(texts):
        inputs.append(texts)
        return [[1, 0] if "32" not in text else [0, 1] for text in texts]

    monkeypatch.setattr(service, "LocalModels", lambda _: SimpleNamespace(
        config={"EMBEDDING": ("", "offline")}, embed=embed, rerank=pytest.fail, usage={}))
    question = "East Evening capacity"
    for eligible, other in ((corrected, old), (old, corrected)):
        result = investigate(question, eligible, method="embedding", originals=originals)
        assert inputs[-1] == [question, eligible["fact"]]
        assert result["status"] == "evidence"
        assert result["hits"][0]["evidence_id"] == eligible["provider_id"]
        assert result["source_history"] == [originals[other["provider_id"]]]


@pytest.mark.parametrize("query, expected", [
    ("Corrected East Evening 32 seats effective 10 June", True),
    ("Corrected East Evening 32 seats effective 12 June", False),
    ("Original East Evening 32 seats", False),
    ("Corrected East Evening 40 seats", False),
    ("Corrected East Evening 32 tables", False),
    ("Corrected West Evening 32 seats", False),
    ("Corrected East Evening 25 seats", False),
    ("Renovation budget", False),
])
def test_values_require_the_same_site_unit_edition_and_date(query, expected):
    item = claim("edition", "Corrected East Evening 32 seats effective 10 June. "
                 "Document recorded 12 June. Corrected West Evening 25 seats.")
    result = investigate(query, item)
    assert bool(result["hits"]) is expected
    assert (result["status"] == "evidence") is expected


@pytest.mark.parametrize("text", ["East capacity 32 tables.", "East capacity recorded 10 June.",
                                   "East capacity is unknown.", "East capacity not 32 seats."])
def test_capacity_questions_reject_other_units_dates_and_negation(text):
    assert investigate("East seats", claim("edition", text))["status"] == "insufficient_evidence"


@pytest.mark.parametrize("count", [
    "20–32 seats", "20 to 32 seats", "20 - 32 seats", "20 seats through 32",
    "at most 32 seats", "minimum 32 seats", "≤ 32 seats", "32 seats or more",
    "20 hingga 32 tempat duduk", "20至32个座位",
])
def test_capacity_range_or_bound_cannot_support_an_exact_endpoint(count):
    paired = cited_relevance("East seats")
    bounded = f"East {count}."
    assert not paired("East 32 seats.", bounded)
    assert not paired(bounded, "East 32 seats.")
    assert not investigate("East 32 seats", claim("range", bounded))["hits"]
    assert paired("East 32 seats.", "East 32 seats effective 2026-06-10.")


def test_capacity_table_inference_never_borrows_another_numeric_column():
    paired = cited_relevance("East capacity")
    assert paired("East capacity 32.", "East | capacity | 32")
    assert paired("East capacity 32.", "East | capacity | 32 seats | price | 12")
    for text in ("East | capacity | 32 | price | 12", "East | 32 | 12", "East | price | 12"):
        assert not paired("East capacity 12.", text)
        rows = {"row": dict(evidence_id="row", excerpt=text)}
        assert not investigate("East capacity", originals=rows)["source_history"]


def test_temporal_quantity_requires_eligible_clocks_and_preserves_disagreement():
    question = "What is the current Orchard capacity?"
    left = claim("a", "Orchard capacity is 73 seats.")
    right = claim("b", "Orchard capacity is 81 seats.")
    result = investigate(question, left, right)
    assert result["status"] == "competing" and result["conflicts"] == [["a", "b"]]
    for field in ("valid_at", "created_at"):
        assert not investigate(question, dict(left, **{field: None}))["hits"]
    assert not investigate("Original Orchard capacity", left)["hits"]
    assert not investigate("Revised Orchard capacity", left)["hits"]
    assert not investigate("Orchard capacity recorded 20 May", left)["hits"]


def test_dated_proposals_and_old_measurements_cannot_answer_current_questions():
    current = cited_relevance("What is the current approved Orchard budget?")
    approved = "The approved Orchard budget is USD 17."
    assert current(approved, approved, dated=True)
    for prefix in ("Proposed", "Original approved", "Unapproved", "Pending", "Rejected", "Draft approved", ""):
        text = f"{prefix} Orchard budget is USD 17."
        assert not current(text, approved, dated=True)
        assert not current(approved, text, dated=True)
    for prefix in ("Original", "Previously", "Former", "Proposed", "Superseded"):
        text = f"{prefix} Orchard capacity is 73 seats."
        assert not cited_relevance("What is the current Orchard capacity?")(text, text, dated=True)
    original = "Original Orchard capacity is 73 seats."
    assert cited_relevance("Original Orchard capacity")(original, original, dated=True)


def test_flattened_capacity_uses_the_complete_location_name():
    table = "Matinee seats by location\nLocation\nMatinee\nBay\n73\nNorth Bay\n81"
    for label, value, wrong in (("Bay", 73, 81), ("North Bay", 81, 73)):
        paired = cited_relevance(f"{label} Matinee seats")
        assert paired(f"{label} Matinee capacity is {value} seats.", table)
        assert not paired(f"{label} Matinee capacity is {wrong} seats.", table)
    assert not cited_relevance("Bay Matinee seats")(
        "Bay Matinee capacity is 81 seats.", table.replace("Bay\n73\n", ""))


def test_flattened_capacity_requires_a_complete_header_and_matching_row_in_one_excerpt():
    title = "Revised Matinee seats by location"
    cells = "\n\nLocation\nMatinee\n\nBay\n73\n\nPark\n81\n"
    table = title + cells
    fact = "Corrected Bay Matinee capacity is 73 seats."
    for query in ("How many Bay Matinee seats are in the correction?",
                  "What is the revised Matinee capacity at Bay?"):
        paired = cited_relevance(query)
        assert paired(fact, table)
        assert not paired(fact.replace("73", "81"), table)
        assert not paired(fact, title) and not paired(fact, cells)
        assert not paired(fact, table.replace("Revised ", ""))
        assert not paired(fact, table.replace("Location", "Budget"))
        assert not paired(fact, table.replace("Park", "Bay"))
        assert not paired(fact, table + "99\n")
    bare = table.replace("seats", "capacity")
    assert cited_relevance("Bay Matinee capacity")(fact, bare)
    assert not cited_relevance("Bay Matinee seats")(fact, bare)
    assert not cited_relevance("Bay Matinee budget")(fact, table)
    assert not cited_relevance("How big is the revised space in the Bay wing?")(fact, table)


def test_corrected_table_is_screened_before_embedding_without_altering_scores(monkeypatch):
    question = "How many Matinee seats are currently available at Bay?"
    table = "Matinee seats by location\nLocation\nMatinee\nBay\n73\nPark\n81"
    older = "Bay Matinee 81 seats."
    edge = claim("fresh", "Bay Matinee capacity is 73 seats.", evidence_ids=["a", "b"])
    citations = {key: dict(evidence_id=key, excerpt=text, page=page)
                 for key, text, page in (("a", older, 1), ("b", table, 2))}
    req = Investigation(schema_version=4, operation="investigate", display_graph_id="archive",
                        displays=("archive",), operation_id=uuid4(), project_revision=1,
                        text=question, method="embedding")
    inputs = []

    def embed(texts):
        inputs.append(texts)
        return [[1, 0] if text != table else [0, 1] for text in texts]

    monkeypatch.setattr(service, "LocalModels", lambda _: SimpleNamespace(
        config={"EMBEDDING": ("", "offline")}, embed=embed, rerank=pytest.fail, usage={}))
    coverage = [dict(unknown=0, pending=0, truncated=False)]
    result = service._result(SOURCE, PROJECT, req, NOW, NOW, NOW, ([edge], coverage, [], citations),
                             0, lambda: None)
    assert inputs == [[question, table]]
    hit, = result["hits"]
    assert hit["citation"] == citations["b"] and hit["score"] == 0
    restricted = ([dict(edge, evidence_ids=["a"])], coverage, [], {"a": citations["a"]})
    excluded = service._result(SOURCE, PROJECT, req, NOW, NOW, NOW, restricted, 0, lambda: None)
    assert excluded["status"] == "insufficient_evidence" and not excluded["hits"]
    assert len(inputs) == 1


@pytest.mark.parametrize("amount", [
    "USD 12 million", "USD 12m", "USD 12 billion", "USD 12 juta", "USD 12万",
    "USD 12–15", "USD 12-USD 15", "USD 12 to USD 15", "10 to USD 12",
    "USD 12 per month", "USD 12%", "up to USD 12",
])
def test_money_never_discards_scale_range_or_rate(amount):
    plain = "East budget USD 12."
    qualified = f"East budget {amount}."
    paired = cited_relevance("East budget")
    assert paired(plain, plain)
    assert not paired(plain, qualified)
    assert not paired(qualified, plain)
    assert not investigate(plain, claim("q", qualified))["hits"]
    assert not investigate(qualified, claim("p", plain))["hits"]


def test_only_the_cited_value_receives_each_graph_vote_but_display_keeps_all_links():
    low = claim("a", "North capacity 52 seats.", evidence_ids=["a", "b"])
    high = claim("b", "North capacity 66 seats.", name="HAS_CAPACITY", evidence_ids=["a", "b"])
    result = investigate("North capacity", low, high, method="graph")
    assert [(row["evidence_id"], row["score"]) for row in result["hits"]] == [("b", 4), ("a", 2)]
    assert result["edges"] == [low, high]
    assert [item["evidence_ids"] for item in result["history"]] == [["a", "b"], ["a", "b"]]


def test_one_clause_keeps_clocks_separate_and_does_not_count_dates_as_money():
    item = claim("revision", "East Evening 32 seats effective 10 June recorded 12 June.")
    assert investigate("East seats effective 10 June", item)["hits"]
    assert not investigate("East seats effective 12 June", item)["hits"]
    assert not investigate("East seats recorded 10 June", item)["hits"]
    assert investigate("East seats recorded 12 June", item)["hits"]
    note = claim("note", "Renovation budget recorded 12 June.")
    assert not investigate("Renovation budget", note)["hits"]
    funded = claim("plan", "East renovation budget USD 12000.")
    assert investigate("East renovation budget USD 12000", funded)["hits"]
    assert not investigate("East renovation budget MYR 12000", funded)["hits"]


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


@pytest.mark.parametrize("question", [
    "Does Mira Vale employ Yan Lin?", "Does Yan Lin hire Mira Vale?",
    "Is Yan Lin employed by Mira Vale?", "Does Yan Lin work for Mira Vale?",
    "Is Yan Lin Mira Vale's employer?", "Is there a direct connection between the two?",
    "米拉是否雇佣了小林？", "小林直接聘用了米拉吗？", "小林受雇于米拉吗？",
    "Adakah Mira Vale menggaji Yan Lin?", "Adakah Yan Lin bekerja untuk Mira Vale?",
    "Adakah Mira Vale diupah oleh Yan Lin?",
])
def test_direct_question_never_inherits_a_shared_or_transitive_route(question):
    left = claim("a", "Mira Vale works for Riverside.", "org", source_node_id="mira", name="WORKS_FOR")
    right = claim("b", "Yan Lin works for Riverside.", "org", source_node_id="yan", name="EMPLOYED_BY")
    chain = dict(right, provider_id="c", source_node_id="org", target_node_id="yan", name="EMPLOYS")
    for start, end in (("mira", "yan"), ("yan", "mira")):
        result = paths(question, [left, right, chain], start, end, check=lambda: None)
        assert result == dict(status="no_route", paths=[])


@pytest.mark.parametrize("question, correct, reverse, colleague", [
    ("Is Yan Lin Mira Vale’s employer?", "Yan Lin employs Mira Vale.",
     "Mira Vale employs Yan Lin.", "Yan Lin does not employ Mira Vale."),
    ("Does Lin employ Noor?", "Noor works for Lin.", "Lin works for Noor.", "Lin and Noor work for Union."),
    ("Is Noor hired by Lin?", "Lin employs Noor.", "Noor employs Lin.", "Lin employs Alex."),
    ("林是王的雇主吗？", "王受雇于林。", "林受雇于王。", "王和林都受雇于公司。"),
    ("王为林工作吗？", "林聘用了王。", "王雇用林。", "林聘用了张。"),
    ("Adakah Lin menggaji Noor?", "Noor bekerja untuk Lin.", "Lin bekerja untuk Noor.", "Lin menggaji Alex."),
    ("Adakah Noor digaji oleh Lin?", "Lin mengupah Noor.", "Noor mengupah Lin.", "Noor digaji oleh Alex."),
])
def test_direction_must_match_both_fact_and_original(question, correct, reverse, colleague):
    matches = cited_relevance(question)
    assert matches(correct, correct)
    for other in (reverse, colleague):
        assert not matches(correct, other)
        assert not matches(other, correct)
    edge = claim("e", correct, "lin", source_node_id="noor", name="WORKS_FOR")
    assert investigate(question, edge, method="graph")["status"] == "evidence"
    for change in (dict(fact=reverse), dict(fact=colleague), dict(unavailable_evidence_ids=["e"]),
                   dict(episode_ids=[])):
        result = investigate(question, dict(edge, **change))
        assert result["status"] == "insufficient_evidence"
        assert not result["edges"] and not result["hits"] and not result["citations"]


@pytest.mark.parametrize("question", ["Who employs both Mira Vale and Yan Lin?",
                                      "Who directly employs both Mira Vale and Yan Lin?",
                                      "Do Mira Vale and Yan Lin share an employer?"])
def test_named_common_employer_needs_both_people_even_without_selected_endpoints(question):
    left = claim("m", "Mira Vale works for Union.", "org", source_node_id="mira", name="WORKS_FOR")
    right = claim("y", "Yan Lin is employed by Union.", "org", source_node_id="yan", name="HIRED_BY")
    assert investigate(question, left, right)["status"] == "evidence"
    assert paths(question, [left, right], "mira", "yan", check=lambda: None)["status"] == "candidate"
    for other in ([], [dict(right, fact="Yan is employed by Union.")],
                  [dict(right, fact="Yan Lin is not employed by Union.")],
                  [dict(right, fact="Union is employed by Yan Lin.")],
                  [dict(right, target_node_id="other")], [dict(right, source_node_id="mira")],
                  [dict(right, display_graph_id="other")], [dict(right, evidence_ids=[])]):
        result = investigate(question, left, *other)
        assert result["status"] == "insufficient_evidence"
        assert not result["hits"] and not result["edges"]


@pytest.mark.parametrize("question", [
    "Does {} employ both Mira Vale and Yan Lin?",
    "Do Mira Vale and Yan Lin work for {}?",
    "{} 是否雇用了 Mira Vale 和 Yan Lin？",
    "Mira Vale 和 Yan Lin 是否都在 {} 工作？",
    "Adakah {} menggaji Mira Vale dan Yan Lin?",
    "Adakah Mira Vale dan Yan Lin bekerja untuk {}?",
])
@pytest.mark.parametrize("with_endpoints", [False, True])
def test_named_employer_must_match_both_cited_workers(question, with_endpoints):
    left, right, org = (uuid4() for _ in range(3))
    edges = [claim(key, person + " works for Riverside Library.", str(org),
                   source_node_id=str(node), name="WORKS_FOR", evidence_ids=["bulletin"])
             for key, person, node in (("m", "Mira Vale", left), ("y", "Yan Lin", right))]
    bulletin = dict(evidence_id="bulletin", excerpt="Mira Vale and Yan Lin work for Riverside Library.")
    snapshot = (edges, [dict(unknown=0, pending=0, truncated=False)], [], {"bulletin": bulletin})
    endpoints = dict(source_node_id=left, target_node_id=right) if with_endpoints else {}

    def ask(employer):
        req = Investigation(schema_version=4, operation="investigate", display_graph_id="archive",
                            displays=("archive",), operation_id=uuid4(), project_revision=1,
                            text=question.format(employer), method="graph", **endpoints)
        return service._result(SOURCE, PROJECT, req, NOW, NOW, NOW, snapshot, 0, lambda: None)

    found = ask("Riverside Library")
    assert found["status"] == "evidence" and found["citations"] == [bulletin]
    assert found["edges"] == edges and found["hits"][0]["citation"] == bulletin
    if with_endpoints:
        assert found["routes"]["paths"][0]["reason"] == "shared_neighbor"
    for wrong in ("Hilltop School", "Riverside"):
        missing = ask(wrong)
        assert missing["status"] == "insufficient_evidence"
        assert not missing["routes"]["paths"] and not missing["hits"]
        assert not missing["citations"] and not missing["edges"]


@pytest.mark.parametrize("method", ["lexical", "graph"])
def test_shared_bulletin_supports_only_the_common_organization(method):
    left, right, employer = (uuid4() for _ in range(3))
    edges = [claim(key, name + " works for Riverside Library.", str(employer),
                   source_node_id=str(person), name=predicate, evidence_ids=["bulletin"])
             for key, name, person, predicate in (("m", "Mira Vale", left, "WORKS_FOR"),
                                                  ("y", "Yan Lin", right, "EMPLOYED_BY"))]
    bulletin = dict(evidence_id="bulletin", excerpt="Mira Vale and Yan Lin work for Riverside Library.")

    def ask(question, *, selected=edges, authorized=True):
        req = Investigation(schema_version=4, operation="investigate", display_graph_id="archive",
                            displays=("archive",), operation_id=uuid4(), project_revision=1,
                            source_node_id=left, target_node_id=right, text=question, method=method)
        snapshot = (selected, [dict(unknown=0, pending=0, truncated=False)], [],
                    {"bulletin": bulletin} if authorized else {})
        return service._result(SOURCE, PROJECT, req, NOW, NOW, NOW, snapshot, 0, lambda: None)

    for question in ("Which organization connects Mira Vale and Yan Lin?",
                     "Who directly employs both Mira Vale and Yan Lin?",
                     "Mira Vale 和 Yan Lin 有共同的雇主吗？",
                     "Adakah Mira Vale dan Yan Lin berkongsi majikan yang sama?"):
        result = ask(question)
        assert result["status"] == "evidence" and result["routes"]["status"] == "candidate"
        route, = result["routes"]["paths"]
        assert route["reason"] == "shared_neighbor" and route["middle"] == str(employer)
        assert route["edge_ids"] == ["m", "y"] and result["edges"] == edges
        assert result["citations"] == [bulletin]
        for missing in (ask(question, selected=edges[:1]), ask(question, selected=edges[1:]),
                        ask(question, authorized=False)):
            assert missing["status"] == "insufficient_evidence" and not missing["routes"]["paths"]
    for question in ("Does Mira Vale employ Yan Lin?", "Does Yan Lin employ Mira Vale?",
                     "What is the approved renovation budget?"):
        result = ask(question)
        assert result["status"] == "insufficient_evidence"
        assert result["routes"] == dict(status="no_route", paths=[])
        assert not result["hits"] and not result["citations"] and not result["history"]

    # Endpoints still request two hops. A directly cited fact remains a hit
    # without creating a route or converting one edge into two.
    direct = dict(edges[0], source_node_id=str(right), target_node_id=str(left),
                  fact="Yan Lin works for Mira Vale.")
    bulletin["excerpt"] = "Mira Vale employs Yan Lin."
    result = ask("Does Mira Vale employ Yan Lin?", selected=[direct])
    assert result["routes"] == dict(status="no_route", paths=[])
    assert result["status"] == "insufficient_evidence"
    assert result["edges"] == [direct] and result["hits"][0]["citation"] == bulletin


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
