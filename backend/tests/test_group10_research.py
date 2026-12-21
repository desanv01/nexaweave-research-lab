"""Two-pass research fixtures. No provider, private case or database required."""
from copy import deepcopy
from hashlib import sha256
import json
from uuid import uuid4

import pytest

from app.services import review_research as research


_EFFECTIVE = "2025-03-04T12:00:00Z"
_FIRST = "2025-03-04T13:00:00Z"
_SECOND = "2025-03-08T12:00:00Z"
_QUESTION = "Who manages the site and which shifts are confirmed?"
_TABLE = """Authoritative status table.
ROSTER required=3 table=4
A-1 confirmed
A-2 pending
A-3 declined
A-4 excluded
END ROSTER"""


def _id():
    return str(uuid4())


def _sign(data):
    data.pop("digest", None)
    data["digest"] = sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return data


def _view(project, earlier=False):
    known = _FIRST if earlier else _SECOND
    base = dict(operation_id=_id(), schema_version=4, operation="investigate",
                project_revision=3, display_graph_id="home")
    request = dict(**base, displays=["source"] if earlier else ["source", "game"],
                   valid_at=_EFFECTIVE, recorded_before=known, text=_QUESTION, method="lexical", top_k=10)
    citations, edges, events = [], [], []
    site, operator, council = _id(), _id(), _id()

    def add(text, name, start, end):
        key = _id()
        checksum = sha256(text.encode()).hexdigest()
        citations.append(dict(evidence_id=key, project_id=project, source_revision=_id(),
            source_sha256=checksum, source_name=name, source_codepoint_length=len(text),
            source_byte_length=len(text.encode()), start=0, end=len(text), offset_unit="unicode_codepoint",
            declared_page=4, source_recorded_at=known, excerpt=text, excerpt_sha256=checksum))
        edges.append(dict(provider_id=_id(), source_node_id=start, target_node_id=end,
            name=name, fact=text.splitlines()[0], evidence_ids=[key], episode_ids=[_id()],
            created_at=known, valid_at=_EFFECTIVE, invalid_at=None, expired_at=None,
            layer="source", display_graph_id="source"))
        return edges[-1]["provider_id"]

    routes = dict(status="not_requested", paths=[])
    if earlier:
        add("Mill was assigned.", "assignment", site, operator)
    else:
        first = add("A correction assigns Oak instead.", "assignment", site, operator)
        second = add("Oak reports to North.", "oversight", operator, council)
        add(_TABLE, "roster", site, _id())
        add("The notice claims all slots are confirmed.", "notice", site, _id())
        alt = add("Oak procures from North.", "purchasing", operator, council)
        routes = dict(status="alternatives", paths=[
            dict(edge_ids=[first, second], middle=operator, reason="both_hops_match"),
            dict(edge_ids=[first, alt], middle=operator, reason="single_hop_match")])
        request.update(source_node_id=site, target_node_id=council)
        events.append(dict(id=_id(), layer="simulation", display_graph_id="game", evidence=_id(),
            action="CREATE_POST", actor="Mei", actor_id=4, round=3, platform="reddit", run_id=_id(),
            branch_id=None, source_run_id=None, checkpoint_sha256=None, episode_id=_id(),
            recorded_at=_EFFECTIVE, completed_at=known, sha256="a" * 64, graph_sha256="b" * 64,
            kind="activity", outcome="committed", content="Ready.", native_id=7, seq=10))
    coverage = [dict(display_graph_id=name, layer="source" if name == "source" else "simulation",
                     pending=0, unknown=0, truncated=False) for name in request["displays"]]
    return _sign(dict(**base, project_id=project, effective=_EFFECTIVE, known=known, created_at=_SECOND,
                      request=request, status="evidence" if earlier else "competing", hits=[],
                      coverage=coverage, routes=routes, citations=citations, events=events, edges=edges, conflicts=[]))


@pytest.fixture
def views():
    project = _id()
    return [_view(project, True), _view(project)]


def _claim(section, category, text, *refs):
    return dict(section=section, category=category, text=text, refs=list(refs))


def _report():
    return dict(claims=[
        _claim("chronology", "fact", "Mill was named first.", "S1"),
        _claim("chronology", "fact", "The correction names Oak.", "S2"),
        _claim("relationships", "fact", "Oak reports to North.", "R2", "R3"),
        _claim("calculation", "interpretation", "The table contradicts the notice.", "S5", "C1"),
        _claim("calculation", "calculation", "One of three was confirmed.", "C1"),
        _claim("limits", "simulation", "The simulated actor Mei said Ready.", "E1"),
        _claim("limits", "unknown", "Actual attendance is unknown.")],
        limitations=["No sign-in record."])


def _generate(views, *, kind="report", parent=None, language="en", answer=None, focus="S5"):
    requests = []
    def complete(messages):
        system, user = messages
        assert system["role"] == "system" and user["role"] == "user"
        requests.append(json.loads(user["content"]))
        if len(requests) == 1:
            return json.dumps(dict(focus=focus, query="roster confirmed", draft="Check the notice."))
        assert len(requests) == 2
        sample = _report()
        if kind == "revision":
            sample["claims"] += [
                _claim("impact", "interpretation", "The simulation cannot verify attendance.", "E1", "S4"),
                _claim("reversal", "interpretation", "A corrected table would need three confirmations.", "S4"),
                _claim("lower_bound", "calculation", "With no conversions one is confirmed.", "C1"),
                _claim("upper_bound", "calculation", "At most two could be confirmed.", "C7")]
        return json.dumps(answer or sample)
    result = research.generate(kind, _QUESTION, language, views, parent, complete)
    assert len(requests) == 2
    return result, requests


def test_separate_atomic_findings_are_preserved_within_the_report_bound(views):
    answer = _report()
    for i in range(30):
        answer["claims"].append(_claim("limits", "unknown", f"Record {i} is unavailable."))
    with pytest.raises(ValueError):
        _generate(views, answer=answer)
    answer["claims"].pop()
    result, _ = _generate(views, answer=answer)
    assert len(result["claims"]) == 37  # 36 findings and one separately reviewable caveat
    assert result["claims"][-1]["text"] == answer["limitations"][0]
    assert result["claims"][-1]["refs"] == ["Q1"]
    assert result["evidence"][-1]["kind"] == "coverage"
    assert [r["digest"] for r in result["evidence"][-1]["selections"]] == [r["digest"] for r in views]
    assert all(row["text"] in result["markdown"] for row in answer["claims"])


@pytest.mark.parametrize("language", ["en", "zh", "ms"])
def test_cross_check_and_replay(views, language):
    result, (first, second) = _generate(views, language=language)
    assert not any(row["kind"] in ("event", "calculation") for row in first["evidence"])
    assert second["focus"] == "S5" and second["draft"] == "Check the notice."
    assert all(row["text"] in result["markdown"] for row in result["claims"])
    assert "Check the notice." not in json.dumps(result)
    tools = {row["name"]: row for row in result["tools"]}
    assert tools["targeted_passages"]["refs"][0] == "S5"
    assert "S4" in tools["targeted_passages"]["detail"]["matches"]
    assert tools["historical_comparison"]["detail"]["pairs"][0]["earlier"] == 1
    assert len(tools["directed_paths"]["detail"]["paths"]) == 2
    assert tools["recorded_native_events"]["refs"] == ["E1"]
    confirmed, unconfirmed, pending, declined, absent, total, conditional = result["calculations"]
    assert (conditional["measure"], conditional["result"]) == ("confirmed_if_all_pending", "66.7%")
    assert conditional["formula"] == "(1 + 1) / 3 × 100"
    assert (pending["result"], declined["result"], absent["result"], total["result"]) == (
        "33.3%", "33.3%", "0.0%", "100.0%")
    assert confirmed["result"] == "33.3%" and unconfirmed["result"] == "66.7%"
    assert confirmed["counts"]["excluded"] == 1 and confirmed["denominator"] == 3
    assert confirmed["rows"][0]["excerpt_line"] == 3 and confirmed["table"] == 4
    assert result["claims"][3]["refs"] == ["S5", "C1", "S4"]
    assert research.replay(views, _QUESTION, language, result)
    for field in ("evidence", "tools", "calculations"):
        tampered = deepcopy(result)
        tampered[field].reverse()
        with pytest.raises(ValueError):
            research.replay(views, _QUESTION, language, tampered)


def test_revision_distinguishes_new_views_from_repeated_tools(views):
    removed = _id()
    parent = {"claims": _report()["claims"],
              "investigation_ids": [views[0]["operation_id"], removed]}
    with pytest.raises(ValueError):
        _generate(views, kind="revision", parent=parent, answer=_report())
    result, prompts = _generate(views, kind="revision", parent=parent)
    assert result["claims"][0]["section"] == "Effect of new evidence"
    assert {"lower_bound", "upper_bound", "impact", "reversal"} <= prompts[-1]["sections"].keys()
    for request in prompts:
        assert request["selection_change"] == {
            "added_views": [2], "retained_views": [1], "removed_count": 1}
        assert removed not in json.dumps(request)
    parent["investigation_ids"] = [view["operation_id"] for view in views]
    _, prompts = _generate(views, kind="revision", parent=parent)
    assert prompts[1]["selection_change"]["added_views"] == []


def test_explicit_unknowns_do_not_require_a_duplicate_appendix(views):
    answer = _report()
    del answer["limitations"]
    record, _ = _generate(views, answer=answer)
    assert record["claims"][-1]["text"] == "Actual attendance is unknown."
    assert record["claims"][-1]["refs"] == ["Q1"]
    answer["claims"].pop()
    with pytest.raises(ValueError):
        _generate(views, answer=answer)


def test_parent_is_not_evidence_or_a_new_tool(views):
    parent = dict(selected_claim=dict(text="All shifts confirmed.", refs=["X0"]),
                  history=[{"rationale": "Private assessment."}])
    challenge = dict(claims=[
        _claim("challenge", "fact", "This is the notice's assertion.", "S5"),
        _claim("challenge", "calculation", "The table shows only 33.3%.", "C1"),
        _claim("challenge", "unknown", "Attendance remains unknown.")], limitations=["No sign-in sheet."])
    result, prompts = _generate(views, kind="challenge", parent=parent, answer=challenge)
    assert prompts[0]["previous_assertions"] == ["All shifts confirmed."]
    assert "Private assessment" not in json.dumps(prompts)
    revision, _ = _generate(views, kind="revision", parent=result)
    assert revision["previous_assertions_sha256"] != result["previous_assertions_sha256"]
    challenge["claims"][0]["refs"] = ["X0"]
    with pytest.raises(ValueError):
        _generate(views, kind="challenge", parent=parent, answer=challenge)


@pytest.mark.parametrize("reason", ["invalid", "tampered", "foreign", "future", "reversed", "pending"])
def test_fail_closed_before_completion(views, reason):
    row = views[1]
    if reason == "invalid":
        row["citations"][0]["excerpt"] = "Replacement text"
    elif reason == "foreign":
        row["project_id"] = _id()
    elif reason == "future":
        row["edges"][0]["valid_at"] = _SECOND
    elif reason == "reversed":
        row["edges"][1]["source_node_id"] = row["request"]["target_node_id"]
    elif reason == "pending":
        row["coverage"][0]["pending"] = 1
    else:
        row["digest"] = "0" * 64
    if reason != "tampered":
        _sign(row)
    with pytest.raises(ValueError):
        research.generate("report", _QUESTION, "en", views, None, lambda _: pytest.fail("dispatched"))


@pytest.mark.parametrize("old,new", [("required=3", "required=0"), ("required=3", "required=4"),
    ("required=3", ""), ("A-2", "a-1"), ("pending", "missing"), ("declined", "1+1"), ("END ROSTER", "")])
def test_no_calculation_for_ambiguous_inputs(old, new):
    assert list(research._ratios({"id": "S1", "text": _TABLE.replace(old, new)}, "en")) == []


@pytest.mark.parametrize("edit", [dict(text="<script>alert(1)</script>"), dict(refs=["S404"]),
                                  dict(category="calculation"), dict(refs=["E1"]), dict(tool="reported_search")])
def test_invalid_generated_claim_or_fabricated_tool(views, edit):
    answer = _report()
    answer["claims"][0].update(edit)
    with pytest.raises(ValueError):
        _generate(views, answer=answer)


def test_derived_value_cannot_be_promoted_to_source_fact(views):
    answer = _report()
    claim = answer["claims"][4]
    claim.update(category="fact", text="33.3% confirmed.")
    result, _ = _generate(views, answer=answer)
    assert result["claims"][4]["category"] == "calculation"
    assert result["claims"][4]["proposed_category"] == "fact"
    claim["text"] = "100% confirmed."
    with pytest.raises(ValueError):
        _generate(views, answer=answer)


def test_wrong_figure_with_valid_reference(views):
    answer = _report()
    answer["claims"][4]["text"] = "Exactly 90% of slots are confirmed."
    with pytest.raises(ValueError):
        _generate(views, answer=answer)


def test_challenge_rejects_ambiguous_citations_without_retry(views):
    prompts = []

    def complete(messages):
        prompts.append(messages[0]["content"])
        if len(prompts) == 1:
            return '{"focus":"S1","query":"operator","draft":"Check the operator."}'
        return '{"claims":[{"refs":"S1","refs":["S2"]}],"limitations":["No evidence."]}'

    with pytest.raises(ValueError):
        research.generate("challenge", _QUESTION, "en", views,
                          {"selected_claim": {"text": "Mill was named."}}, complete)
    assert len(prompts) == 2
    assert research._CHALLENGE in prompts[1] and research._FINAL not in prompts[1]


def test_no_unselected_passage_reaches_challenge(views):
    answer = dict(claims=[
        _claim("challenge", "fact", "Mill was named first.", "S1"),
        _claim("challenge", "unknown", "No confirmation record is selected."),
        _claim("challenge", "unknown", "Actual attendance is unknown.")], limitations=["Missing roster."])
    result, prompts = _generate(views[:1], kind="challenge", parent=dict(selected_claim={"text": "Check this."}),
                                answer=answer, focus="S1")
    assert "A-1 confirmed" not in json.dumps(prompts)
    assert not result["calculations"] and all(row["kind"] != "event" for row in result["evidence"])
    assert next(t for t in result["tools"] if t["name"] == "roster_ratios")["status"] == "empty"


def test_bound_report_keeps_replay_and_unambiguous_offsets(views):
    from app.services.review_artifacts import anchor, _spans
    result, _ = _generate(views)
    original = result["snapshot_sha256"]
    anchor(result, {"kind": "review"}, {}, "f"*64)
    assert result["binding_sha256"] != original == result["snapshot_sha256"]
    assert research.replay(views, _QUESTION, "en", result)
    text = "🌙 Count 5. [[source:first]] Count 5. [[source:second]]\n|猫|猫|\nUncited."
    claims = list(_spans(text, lambda ref: ref, "analysis"))
    doc = anchor(dict(markdown=text, claims=claims), {"kind": "report"}, {}, original)
    assert [c["refs"] for c in claims] == [["[[source:first]]"], ["[[source:second]]"], [], [], []]
    assert len({c["id"] for c in claims}) == 5
    assert all(text[c["start"]:c["end"]] == c["text"] for c in doc["claims"])
    with pytest.raises(ValueError):
        anchor(dict(markdown="changed", claims=[dict(text="missing")]), {}, {}, original)


def test_review_protected_boundary(monkeypatch):
    from app import create_app
    from app.services import report_reviews
    from test_knowledge_read_app import scope
    token = "a"*48
    values = dict(NEXAWEAVE_APP_MODE="research_local", FLASK_DEBUG="0", FLASK_HOST="127.0.0.1",
                  KNOWLEDGE_READ_TOKEN=token, KNOWLEDGE_PRINCIPAL="owner", KNOWLEDGE_DISPLAY_GRAPH_ID="display-1",
                  KNOWLEDGE_BOUND_SCOPE_JSON=json.dumps(scope()), NEXAWEAVE_ALLOWED_ORIGINS="http://localhost:3000")
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    from app.services.knowledge_read_facade import ReadHostSettings
    settings = ReadHostSettings("python", "read_bootstrap.py", token, "owner", "display-1", scope(), {})
    monkeypatch.setattr(ReadHostSettings, "from_config", classmethod(lambda cls, config: settings))
    captured = []

    class Stub:
        def __init__(self, settings, *unused):
            assert settings.principal == "owner"

        def execute(self, request):
            captured.append(request)
            return {"recent": [], "investigations": []}

    monkeypatch.setattr(report_reviews, "Reviews", Stub)
    client = create_app(evidence_facade=object()).test_client()
    path = "/api/graph/research/display-1"
    auth = {"Authorization": "Bearer " + token}
    request = dict(schema_version=4, display_graph_id="display-1", operation="review", review={"operation":"catalogue"})
    assert client.post(path, json=request).status_code == 401
    assert client.post(path, json=request, headers=dict(auth, Origin="https://denied.example")).status_code == 403
    assert client.post(path, json=dict(request, assessor="other"), headers=auth).status_code == 400
    assert client.post(path, json=dict(request, display_graph_id="foreign"), headers=auth).status_code == 400
    assert not captured
    response = client.post(path, json=request, headers=auth)
    assert response.status_code == 200 and "no-store" in response.headers["Cache-Control"]
    assert captured == [request["review"]]
