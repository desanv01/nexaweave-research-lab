"""Graphiti request boundaries. Local scripted HTTP or intercepted transports only."""
import asyncio
import json
from uuid import UUID, uuid4

import httpx
import pytest
from openai import APIConnectionError

from nexaweave_execution.budget import BudgetDenied, migrate
from nexaweave_execution.metering import RequestMeter
from nexaweave_execution.spending import SpendingLedger
from nexaweave_knowledge.contracts import SearchQuery
from nexaweave_knowledge.provider import Endpoint, GraphitiKnowledgeProvider
from nexaweave_knowledge.provider_metering import (
    MeteredTransport, QueryAdmission, check_ingestion, metered_requests, query_requests,
)
from test_local_provider_http import Answer, captured_graph, local_config, messages, model_server
from test_source_bridge_postgres import FakeProvider, factory
from test_source_ingestion_host import configured
from test_source_ingestion_host_postgres import reply, setup as ingestion_fixture


class Recorder:
    def __init__(self, *, refuse=False):
        self.calls, self.successes, self.failures = [], {}, []
        self.refuse = refuse

    def begin(self, raw, *, policy, output_tokens, items):
        if self.refuse:
            raise BudgetDenied()
        assert json.loads(raw)["model"] == policy.model
        assert b"explicit-local-dummy" not in raw
        self.calls.append((policy.role, output_tokens, items, policy.free))
        return len(self.calls)

    def success(self, auth, evidence):
        assert set(evidence) <= {"model", "usage", "id"}
        self.successes[auth] = evidence

    def failure(self, auth):
        self.failures.append(auth)


async def test_actual_graphiti_clients_meter_each_wire_request(captured_graph):
    _, plan, _ = configured()
    meter = Recorder()
    with model_server() as (server, records, _):
        provider = GraphitiKnowledgeProvider(local_config(server.server_port))
        try:
            await provider.initialize()
            clients = provider.graphiti.clients
            with metered_requests(meter, plan.scope, fingerprint=plan.request_fingerprint):
                await clients.llm_client.generate_response(messages(), Answer, max_tokens=16384)
                await clients.embedder.create_batch(["one", "two"])
                await clients.cross_encoder.rank("question", ["one", "two"])
            assert len(records) == 4
            assert records[0]["body"]["max_tokens"] == provider.config.max_tokens
            assert meter.calls == [
                ("generation", provider.config.max_tokens, 1, True),
                ("embedding", 0, 2, True),
                ("reranking", 1, 1, True), ("reranking", 1, 1, True),
            ]
            assert set(meter.successes) == {1, 2, 3, 4}
            assert all("id" not in item for item in meter.successes.values())
            assert not meter.failures
        finally:
            await provider.close()


async def test_denied_or_late_task_never_reaches_local_sdk_peer(captured_graph):
    _, plan, _ = configured()
    meter = Recorder(refuse=True)
    with model_server() as (server, records, _):
        provider = GraphitiKnowledgeProvider(local_config(server.server_port))
        try:
            await provider.initialize()
            client = provider.graphiti.clients.embedder
            with pytest.raises(APIConnectionError):
                with metered_requests(meter, plan.scope, fingerprint=plan.request_fingerprint):
                    await client.create("denied")
            meter.refuse = False
            with metered_requests(meter, plan.scope, fingerprint=plan.request_fingerprint):
                with pytest.raises(BudgetDenied):
                    check_ingestion(plan.scope, "0" * 64)
                late = asyncio.create_task(client.create("late"))
            with pytest.raises(APIConnectionError):
                await late
            assert not meter.calls and not records
        finally:
            await provider.close()


async def test_hybrid_search_needs_admission_and_rrf_has_no_hosted_rerank(monkeypatch):
    import nexaweave_knowledge.provider as module

    class Graph:
        def __init__(self, **kwargs):
            self.reranker = kwargs["cross_encoder"]
        async def build_indices_and_constraints(self):
            pass
        async def search_(self, *args, **kwargs):
            pytest.fail("unbound hybrid search entered Graphiti")
        async def close(self):
            pass

    async def forbidden(self, request):
        pytest.fail("unbound retrieval reached the network")

    monkeypatch.setattr(module, "CommunityGraphiti", Graph)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", forbidden)
    settings, plan, _ = configured()
    provider = GraphitiKnowledgeProvider(module.ProviderConfig.from_mapping(settings.provider_environment))
    try:
        await provider.initialize()
        with pytest.raises(BudgetDenied):
            await provider.search(plan.scope, SearchQuery(text="question"))
        with pytest.raises(APIConnectionError):
            with metered_requests(Recorder(), plan.scope, fingerprint=plan.request_fingerprint):
                await provider.graphiti.reranker.rank("question", ["passage"])
    finally:
        await provider.close()


def retrieval(monkeypatch):
    # These are test tariffs on an intercepted, reserved .invalid origin.
    monkeypatch.setenv("NEXAWEAVE_HOSTED_ALLOWED", "1")
    monkeypatch.setenv("NEXAWEAVE_HOSTED_EXPIRES_UTC", "4102444800")
    monkeypatch.setenv("NEXAWEAVE_PRICE_EMBEDDING", json.dumps(dict(
        model="vector", provider="search.invalid", revision="test-v1",
        input_per_million=0, output_per_million=0, per_item=2,
    )))
    endpoint = Endpoint(base_url="https://search.invalid/v1", model="vector", api_key="dummy")
    return MeteredTransport("embedding", endpoint, local=False, max_tokens=0)


def batch():
    return httpx.Request("POST", "https://search.invalid/v1/embeddings",
                         json={"model": "vector", "input": ["first", "second"]})


@pytest.mark.parametrize("reason", ["unbound", "no_price", "expired", "model", "unapproved", "wrong_host"])
async def test_retrieval_refuses_before_network(monkeypatch, reason):
    transport, meter = retrieval(monkeypatch), Recorder()
    async def forbidden(request):
        pytest.fail("unapproved request reached transport")
    monkeypatch.setattr(transport.transport, "handle_async_request", forbidden)
    _, plan, _ = configured()
    request = batch()
    if reason == "no_price":
        monkeypatch.delenv("NEXAWEAVE_PRICE_EMBEDDING")
    elif reason == "expired":
        monkeypatch.setenv("NEXAWEAVE_HOSTED_EXPIRES_UTC", "1000000000")
    elif reason == "model":
        request = httpx.Request("POST", str(request.url), json={"model": "other", "input": "x"})
    elif reason == "unapproved":
        monkeypatch.delenv("NEXAWEAVE_HOSTED_ALLOWED")
    elif reason == "wrong_host":
        request = httpx.Request("POST", "https://other.invalid/v1/embeddings", content=request.content)
    try:
        with pytest.raises(BudgetDenied):
            if reason == "unbound":
                await transport.handle_async_request(request)
            else:
                with metered_requests(meter, plan.scope, fingerprint=plan.request_fingerprint):
                    await transport.handle_async_request(request)
        assert not meter.calls
    finally:
        await transport.aclose()


async def test_cancel_marks_possible_send_once_and_fences_siblings(monkeypatch):
    transport, meter = retrieval(monkeypatch), Recorder()
    _, plan, _ = configured()
    async def interrupt(request):
        assert meter.calls == [("embedding", 0, 2, False)]
        raise asyncio.CancelledError
    monkeypatch.setattr(transport.transport, "handle_async_request", interrupt)
    try:
        with pytest.raises(BudgetDenied):
            with metered_requests(meter, plan.scope, fingerprint=plan.request_fingerprint):
                with pytest.raises(asyncio.CancelledError):
                    await transport.handle_async_request(batch())
                await transport.handle_async_request(batch())
        assert meter.failures == [1] and not meter.successes
    finally:
        await transport.aclose()


@pytest.mark.postgres
@pytest.mark.parametrize("outcome", ["success", "lost", "overrun"])
def test_ingestion_owns_physical_attempt_and_replay_never_resends(factory, monkeypatch, outcome):
    with factory() as conn:
        migrate(conn)
    observed = []

    class Provider(FakeProvider):
        async def ingest(self, scope, source, ontology):
            transport = retrieval(monkeypatch)
            async def send(request):
                with factory() as conn:
                    row = conn.execute(
                        "SELECT c.state,c.items,c.maximum,o.attempt_id,r.attempt_id "
                        "FROM mf_spending.calls c JOIN mf_spending.operations o USING(account_id,operation_id) "
                        "JOIN mf_execution.reservations r USING(account_id,operation_id) "
                        "WHERE c.account_id=%s AND c.operation_id=%s",
                        (host.settings.account_id, source.operation_id),
                    ).fetchone()
                observed.append(row)
                if outcome == "lost":
                    raise httpx.ReadTimeout("synthetic timeout")
                return httpx.Response(200, json={"model": "vector", "usage": {"prompt_tokens": 3}})
            monkeypatch.setattr(transport.transport, "handle_async_request", send)
            try:
                await transport.handle_async_request(batch())
                if outcome == "overrun":
                    await transport.handle_async_request(batch())
                return await super().ingest(scope, source, ontology)
            finally:
                await transport.aclose()

    host, payload, *_ = ingestion_fixture(factory, provider=Provider(), cap=4)
    initial = reply(host, "execute", payload)
    repeated = reply(host, "execute", payload)
    assert len(observed) == 1
    assert observed[0][:3] == ("possible", 2, 4)
    assert observed[0][3] == observed[0][4]
    result = SpendingLedger(factory).summary("owner", host.settings.source.scope.project_id,
                                             operation_id=UUID(payload["operation_id"]))
    assert result["available"] == "0"
    requests = result["operations"][0]["requests"]
    assert len(requests) == 1 and requests[0]["role"] == "embedding"
    # A successful drain closes the request inventory but does not prove
    # the provider invoice. The failed second admission leaves it open.
    assert requests[0]["state"] == ("sent" if outcome == "overrun" else "uncertain")
    assert requests[0]["confirmed"] is None and result["uncertain"] == "4"
    with factory() as conn:
        closed, response = conn.execute(
            "SELECT o.closed_at IS NOT NULL,c.response FROM mf_spending.calls c "
            "JOIN mf_spending.operations o USING(account_id,operation_id) WHERE c.call_id=%s",
            (UUID(requests[0]["call_id"]),)).fetchone()
    assert closed is (outcome == "success")
    assert (response is not None) == (outcome != "lost")
    if outcome == "success":
        assert initial["ok"] and repeated["result"] == initial["result"]
    else:
        assert initial["error"]["code"] == repeated["error"]["code"] == "uncertain"


@pytest.mark.postgres
async def test_query_grant_binds_scope_query_and_single_use_limit(factory, monkeypatch):
    with factory() as conn:
        migrate(conn)
    host, payload, *_ = ingestion_fixture(factory, cap=10)
    account, scope = host.settings.account_id, host.settings.source.scope
    operation = UUID(payload["operation_id"])
    parent = host.budget.reserve("owner", account, scope, operation, "a" * 64, 10, ())
    host.budget.start("owner", account, operation, parent.attempt_id)
    meter = RequestMeter(factory, "owner", account, operation, parent.attempt_id,
                         domain="query", allowed=lambda: True)
    transport = retrieval(monkeypatch)
    config = local_config(18080).model_copy(update={
        "operating_profile": "hybrid",
        "embedding": Endpoint(base_url=transport.base, model="vector", api_key="dummy"),
    })
    query = SearchQuery(text="question")
    grant = QueryAdmission(scope, query, config, meter, 1)
    sent = []
    async def send(request):
        sent.append(True)
        return httpx.Response(200, json={"model": "vector"})
    monkeypatch.setattr(transport.transport, "handle_async_request", send)
    try:
        foreign = scope.model_copy(update={"project_id": uuid4()})
        for target, selected in ((foreign, query), (scope, SearchQuery(text="other"))):
            with pytest.raises(BudgetDenied):
                async with query_requests(grant, target, selected, config):
                    pytest.fail("wrong query was admitted")
        with pytest.raises(BudgetDenied):
            async with query_requests(grant, scope, query, config):
                await transport.handle_async_request(batch())
                await transport.handle_async_request(batch())
        with pytest.raises(BudgetDenied):
            async with query_requests(grant, scope, query, config):
                pytest.fail("reused grant")
        assert sent == [True]
    finally:
        await transport.aclose()
        host.budget.mark_uncertain("owner", account, operation, parent.attempt_id, "dispatch_uncertain")
