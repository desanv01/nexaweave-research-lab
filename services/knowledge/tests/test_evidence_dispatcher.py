"""Strict dispatcher source with actual services and synthetic external read data."""
import io
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from nexaweave_knowledge.evidence_dispatcher import EvidenceCommandDispatcher, _encode
from nexaweave_knowledge.evidence_bootstrap import serve_once
from nexaweave_knowledge.evidence_dossier import EvidenceDossierService
from nexaweave_knowledge.research_contracts import TwoHopResult
from test_evidence_research import Harness


@pytest.fixture
def dispatcher():
    harness = Harness()
    harness.layer()
    first = harness.passage(1, 3)
    harness.edge(evidence=(first,))
    settings = SimpleNamespace(principal="owner", display_graph_id="source", scope=harness.scope)
    dossier = EvidenceDossierService("owner", lambda: None, harness.driver, trusted_scope=harness.scope)
    dossier._research = harness.service
    return EvidenceCommandDispatcher(settings, research=harness.service, dossier=dossier), harness


def envelope(dispatcher, method="research", **changes):
    request = {"version": 1, "request_id": str(uuid4()), "scope": dispatcher.settings.scope.model_dump(mode="json"),
        "method": method, "payload": {"display_graph_ids": ["source", "simulation"], "text": "Alice"}}
    if method == "dossier":
        request["payload"] = {"title": "Evidence", "display_graph_ids": ["source", "simulation"],
            "sections": [{"heading": "First", "query": "Alice"}, {"heading": "Second", "query": "猫"}]}
    request.update(changes)
    return json.dumps(request, ensure_ascii=False).encode()


@pytest.mark.asyncio
async def test_shared_employer_keeps_both_original_arrows_and_requires_citations(dispatcher):
    command, h = dispatcher
    # The harness requires a read guard for every fixture binding. A path
    # request owns only one graph, so create a single-source fixture.
    del h.records["simulation"]
    left, right, employer = (str(uuid4()) for _ in range(3))
    for person, predicate in [(left, "WORKS_FOR"), (right, "EMPLOYED_BY")]:
        h.edge(subject=person, target=employer, name=predicate, evidence=(h.passage(),))
    query = dict(schema_version=2, operation="two_hop", display_graph_id="source",
                 source_node_id=left, target_node_id=right, question="Do they share an employer?")

    async def lookup(**options):
        raw = envelope(command, "two_hop", payload={**query, **options})
        reply = json.loads(await command.dispatch(raw, principal="owner"))
        assert reply["ok"], reply.get("error")
        return reply["result"]

    assert (await lookup())["path_status"] == "no_path_in_scan"
    shared = await lookup(path_mode="shared_neighbor")
    assert shared["rank_basis"].startswith("shared_neighbor_")
    first, second = shared["path"]["hops"]
    assert first["source_node_id"] == left and second["source_node_id"] == right
    assert first["target_node_id"] == second["target_node_id"] == employer
    assert first["citations"] and second["citations"]
    for question in ("Does Lee hire Jo?", "林是否雇佣了王？", "Adakah Jo bekerja untuk Lee?"):
        direct = await lookup(path_mode="shared_neighbor", question=question)
        assert direct["path"] is None and direct["path_status"] == "no_path_in_scan"
    h.evidence.clear()
    assert (await lookup(path_mode="shared_neighbor"))["path_status"] == "selected_path_evidence_unavailable"
    good = TwoHopResult.model_validate_json(json.dumps(shared))
    a, b = good.path.hops
    foreign = b.citations[0].model_copy(update={"project_id": uuid4()})
    for patch in (dict(name="SUPPLIES"), dict(name=None), dict(citations=(foreign,))):
        # A provider can hand back model_copy data without running validators.
        path = good.path.model_copy(update={"hops": (a, b.model_copy(update=patch))})
        modified = good.model_copy(update={"path": path})
        with pytest.raises(ValueError):
            TwoHopResult.model_validate_json(modified.model_dump_json())

        async def forged(_request):
            return modified

        command.research = SimpleNamespace(two_hop=forged)
        raw = envelope(command, "two_hop", payload={**query, "path_mode": "shared_neighbor"})
        reply = json.loads(await command.dispatch(raw, principal="owner"))
        assert reply["error"] == {"code": "invalid_reply"}


@pytest.mark.asyncio
@pytest.mark.parametrize("question", [
    "Does {} employ both Mira Vale and Yan Lin?",
    "Do Mira Vale and Yan Lin work for {}?",
    "{} 是否雇用了 Mira Vale 和 Yan Lin？",
    "Mira Vale 和 Yan Lin 是否都受雇于 {}？",
    "Adakah {} menggaji Mira Vale dan Yan Lin?",
    "Adakah Mira Vale dan Yan Lin bekerja untuk {}?",
])
async def test_standalone_shared_employer_requires_the_named_organization(dispatcher, question):
    command, h = dispatcher
    h.text = "Mira Vale and Yan Lin work for Riverside Library."
    common = h.passage(0, len(h.text), revision=uuid4())
    company = str(uuid4())
    for person in ("Mira Vale", "Yan Lin"):
        h.edge(target=company, text=f"{person} works for Riverside Library.", evidence=(common,))
    for employer in ("Riverside Library", "Hilltop School", "Riverside"):
        payload = dict(display_graph_ids=["source", "simulation"], text=question.format(employer))
        reply = json.loads(await command.dispatch(envelope(command, payload=payload), principal="owner"))
        assert reply["ok"], reply.get("error")
        data = reply["result"]
        assert len(data["source_claims"]) == 3
        expected = [i for i, fact in enumerate(data["source_claims"]) if fact["target_node_id"] == company]
        assert len(expected) == 2
        assert data["matching_source_indices"] == (expected if employer == "Riverside Library" else [])


@pytest.mark.asyncio
async def test_standalone_and_dossier_retain_shared_employer_as_context(dispatcher):
    command, h = dispatcher
    h.text = "Mira Vale and Yan Lin work for Riverside Library."
    common = h.passage(0, len(h.text), revision=uuid4())
    company = str(uuid4())
    for person in ("Mira Vale", "Yan Lin"):
        h.edge(target=company, text=f"{person} works for Riverside Library.", evidence=(common,))
    question = "Does Mira Vale employ Yan Lin?"
    payload = dict(display_graph_ids=["source", "simulation"], text=question)
    reply = json.loads(await command.dispatch(envelope(command, payload=payload), principal="owner"))
    assert reply["ok"] and not reply["result"]["matching_source_indices"]
    assert len(reply["result"]["source_claims"]) == 3
    payload = dict(title="Staff", display_graph_ids=["source", "simulation"],
                   sections=[dict(heading="Employment", query=question)])
    raw = envelope(command, "dossier", payload=payload)
    reply = json.loads(await command.dispatch(raw, principal="owner"))
    assert reply["ok"], reply.get("error")
    result = reply["result"]
    assert "A shared employer alone cannot establish direct employment" in result["markdown"]
    assert "Context only." in result["markdown"] and "Direct employment wording matches" not in result["markdown"]
    assert sum(claim["target_node_id"] == company for claim in result["claims"]) == 2
    assert sum(ref["evidence_id"] == str(common) for ref in result["references"]) == 2
    h.text = "Yan Lin works for Mira Vale."
    direct = h.passage(0, len(h.text), revision=uuid4())
    h.edge(text="Mira Vale employs Yan Lin.", name="EMPLOYS", evidence=(direct,))
    reply = json.loads(await command.dispatch(raw, principal="owner"))
    assert reply["ok"] and reply["result"]["markdown"].count("Direct employment wording matches") == 1


@pytest.mark.asyncio
async def test_standalone_screen_preserves_retrieval_without_budget_support(dispatcher):
    command, h = dispatcher
    h.text = "Corrected East Evening capacity is 32 seats."
    h.edge(text=h.text, name="HAS_CAPACITY", evidence=(h.passage(0, len(h.text), revision=uuid4()),))

    async def lookup(text):
        raw = envelope(command, payload={"display_graph_ids": ["source", "simulation"], "text": text})
        reply = json.loads(await command.dispatch(raw, principal="owner"))
        assert reply["ok"], reply.get("error")
        data = reply["result"]
        assert data["query"] == text
        assert data["resolved_citations"] == 2 and len(data["source_claims"]) == 2
        return [data["source_claims"][i]["fact"] for i in data["matching_source_indices"]]

    assert await lookup("What is the approved renovation budget?") == []
    assert await lookup("Corrected East Evening 32 seats?") == [h.text]
    assert await lookup("How many seats are currently available in East Evening?") == [h.text]
    assert await lookup("Original East Evening 32 seats?") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["research", "dossier"])
async def test_actual_services_success_and_provenance(dispatcher, method):
    command, harness = dispatcher
    raw = envelope(command, method)
    reply = json.loads(await command.dispatch(raw, principal="owner"))
    assert reply["ok"] is True and reply["request_id"] == json.loads(raw)["request_id"]
    assert harness.closed and harness.active == set()
    if method == "research":
        assert reply["result"]["resolved_citations"] == 1
        assert reply["result"]["historical_semantics"] == "retained_edges_not_bitemporal_reconstruction"
    else:
        assert reply["result"]["model_generated"] is False
        assert reply["result"]["claim_support_status"] == "not_reviewed"
        assert len(reply["result"]["research_trace"]) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{"version": True}, {"method": "ingest"}, {"request_id": "private"},
    {"payload": {"text": "x", "display_graph_ids": ["simulation"]}},
    {"payload": {"text": "x", "display_graph_ids": ["source"], "principal": "foreign"}}])
async def test_bad_request_no_external_read(dispatcher, change):
    command, harness = dispatcher
    reply = json.loads(await command.dispatch(envelope(command, **change), principal="owner"))
    assert reply["error"] == {"code": "invalid_request"} and harness.events == []


@pytest.mark.asyncio
async def test_wrong_principal_scope_and_safe_service_failure(dispatcher):
    command, harness = dispatcher
    assert json.loads(await command.dispatch(envelope(command), principal="foreign"))["error"]["code"] == "invalid_request"
    wrong = command.settings.scope.model_copy(update={"graph_id": uuid4()}).model_dump(mode="json")
    assert json.loads(await command.dispatch(envelope(command, scope=wrong), principal="owner"))["ok"] is False
    assert harness.events == []
    harness.query_failure = RuntimeError("private password database")
    reply = await command.dispatch(envelope(command), principal="owner")
    assert json.loads(reply)["error"] == {"code": "research_unavailable"}
    assert b"private" not in reply and harness.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("frame", [b"", (40000).to_bytes(4, "big"), (2).to_bytes(4, "big") + b"{}x",
    (2).to_bytes(4, "big") + b"{", (9).to_bytes(4, "big") + b'{"x":NaN}'])
async def test_malformed_pipe_no_read(dispatcher, frame):
    command, harness = dispatcher
    output = io.BytesIO()
    await serve_once(command, principal="owner", input_stream=io.BytesIO(frame), output_stream=output)
    raw = output.getvalue()
    assert int.from_bytes(raw[:4], "big") == len(raw[4:])
    assert json.loads(raw[4:])["error"] == {"code": "invalid_request"}
    assert harness.events == []


def test_bounded_encoder_no_clipping():
    with pytest.raises(ValueError):
        _encode({"text": "猫" * 100}, 128)
    assert json.loads(_encode({"text": "猫"}, 100)) == {"text": "猫"}


@pytest.mark.asyncio
async def test_actual_result_cap_returns_error_not_partial_completion(dispatcher, monkeypatch):
    import nexaweave_knowledge.evidence_dispatcher as module
    command, harness = dispatcher
    monkeypatch.setitem(module.RESULT_LIMITS, "research", 128)
    reply = json.loads(await command.dispatch(envelope(command), principal="owner"))
    assert reply["ok"] is False and reply["error"] == {"code": "result_too_large"}
    assert "result" not in reply and harness.closed and harness.active == set()
