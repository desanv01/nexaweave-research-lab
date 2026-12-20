"""Real disposable PG, deterministic fake provider; no model/semantic qualification."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier, Event
from types import ModuleType
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import pytest
from psycopg.conninfo import conninfo_to_dict

from nexaweave_execution.budget import BudgetLedger, BudgetUnavailable, migrate
from nexaweave_knowledge.operations import Ledger, NotFound as OperationNotFound
from nexaweave_knowledge.reviewed_ontology import ReviewedOntologyHost
from nexaweave_knowledge.source_library import SourceSettings, encoded
from nexaweave_knowledge.source_ingestion_host import (
    ENVELOPE_OVERHEAD, MAX_BYTES, SourceIngestionHost, IngestionSettings,
)
from nexaweave_storage import ProjectStore
from test_source_bridge_postgres import FakeProvider, factory, ontology, owned_fixture
from test_source_ingestion_host import configured

pytestmark = pytest.mark.postgres


@pytest.fixture(autouse=True)
def migrated(factory):
    with factory() as conn:
        migrate(conn)


def setup(factory, *, provider=None, cap=10):
    display, scope, retained = owned_fixture(factory)
    account = uuid4()
    BudgetLedger(factory).create_account("owner", scope.project_id, account, cap)
    env = configured()[0].provider_environment
    settings = IngestionSettings(SourceSettings("owner", display, scope, {}), True, True, account, 4, env)
    constructed = []
    provider = provider or FakeProvider()
    def build():
        constructed.append(True)
        return provider
    host = SourceIngestionHost(settings, connection_factory=factory, provider_factory=build)
    spec = ontology()
    payload = {"schema_version": 1, "source_revision": str(retained.source_revision),
               "operation_id": str(uuid4()), "ontology": spec.model_dump(mode="json")}
    return host, payload, provider, constructed, retained


def reply(host, method, payload):
    request_id = str(uuid4())
    response = json.loads(host.dispatch(encoded({"version": 1, "request_id": request_id, "method": method,
        "scope": host.settings.source.scope.model_dump(mode="json"), "payload": payload})))
    assert response["request_id"] == request_id and response["version"] == 1
    return response


def test_owned_plan_execute_status_duplicate_changed_plan(factory):
    host, payload, provider, constructed, retained = setup(factory)
    planned = reply(host, "plan", payload)
    assert planned["ok"] and not constructed
    budget = host.budget.status("owner", host.settings.account_id)
    assert budget.remaining_microusd == 10 and budget.reserved_microusd == 0
    result = reply(host, "execute", payload)
    assert result["ok"] and provider.calls == 1 and len(constructed) == 1
    assert result["result"]["receipt"]["evidence_ids"] == [str(p.evidence_id) for p in retained.passages]
    # New host simulates a restart; settled duplicates must not construct a provider.
    fresh = SourceIngestionHost(host.settings, connection_factory=factory,
        provider_factory=lambda: pytest.fail("settled operation redispatched"))
    duplicate = reply(fresh, "execute", payload)
    assert duplicate["ok"] and duplicate["result"] == result["result"]
    status = reply(fresh, "status", {"operation_id": payload["operation_id"]})
    assert status["result"]["budget_state"] == "settled"
    assert status["result"]["actual_usage_microusd"] is None
    assert fresh.budget.status("owner", fresh.settings.account_id).accounted_ceiling_microusd == 4
    changed = {**payload, "ontology": ontology().model_dump(mode="json")}
    assert reply(fresh, "execute", changed)["error"]["code"] == "conflict"


def test_authority_account_cap_denials_construct_nothing(factory):
    host, payload, _, constructed, _ = setup(factory, cap=3)
    assert reply(host, "execute", payload)["error"]["code"] == "budget_denied"
    assert not constructed
    wrong = replace(host.settings, account_id=uuid4())
    missing = SourceIngestionHost(wrong, connection_factory=factory,
        provider_factory=lambda: pytest.fail("missing account constructed provider"))
    assert reply(missing, "execute", payload)["error"]["code"] == "budget_denied"
    other = replace(host.settings, source=replace(host.settings.source, principal="other"))
    denied = SourceIngestionHost(other, connection_factory=factory,
        provider_factory=lambda: pytest.fail("other owner constructed provider"))
    assert reply(denied, "plan", payload)["error"]["code"] == "not_found"
    Ledger(factory).tombstone_scope(host.settings.source.scope)
    assert reply(host, "status", {"operation_id": payload["operation_id"]})["error"]["code"] == "tombstoned"


def test_provider_uncertainty_holds_ceiling_and_no_retry(factory):
    host, payload, provider, constructed, _ = setup(factory, provider=FakeProvider(fail=True))
    assert reply(host, "execute", payload)["error"]["code"] == "uncertain"
    status = reply(host, "status", {"operation_id": payload["operation_id"]})["result"]
    assert status["state"] == "uncertain" and status["budget_state"] == "uncertain"
    assert status["graph_ingestion_executed"] is False and status["receipt"] is None
    assert host.budget.status("owner", host.settings.account_id).uncertain_microusd == 4
    assert reply(host, "execute", payload)["error"]["code"] == "uncertain"
    assert provider.calls == 1 and len(constructed) == 1


@pytest.mark.parametrize("version", [1, 2, 4])
def test_crashed_graph_attempt_recovers_once_from_exact_evidence(factory, monkeypatch, version):
    from nexaweave_knowledge import ingestion_recovery
    from nexaweave_knowledge.source_ingestion_host import validate_payload

    if version == 2:
        evidence = [uuid4(), uuid4()]
        text = "a" * 20000 + "b" * 15000
        display, scope, retained = owned_fixture(factory, text=text, passages=[
            {"evidence_id": str(evidence[0]), "start": 0, "end": 20000},
            {"evidence_id": str(evidence[1]), "start": 20000, "end": len(text)},
        ])
        account = uuid4()
        BudgetLedger(factory).create_account("owner", scope.project_id, account, 10)
        settings = IngestionSettings(SourceSettings("owner", display, scope, {}), True, False, account)
        host = SourceIngestionHost(settings, connection_factory=factory)
        payload = {"schema_version": 2, "evidence_id": str(evidence[1]),
                   "source_revision": str(retained.source_revision), "ontology": ontology().model_dump(mode="json")}
    else:
        host, payload, _, _, retained = setup(factory)
        scope, account = host.settings.source.scope, host.settings.account_id
        display = host.settings.source.display_graph_id
        if version == 4:
            review = ReviewedOntologyHost(principal="owner", display_graph_id=display,
                                          scope=scope, connection_factory=factory)
            saved = review.save(
                expected_revision=ProjectStore(factory).get("owner", scope.project_id).revision,
                ontology={"entity_types": [{"name": "Speaker", "description": "Speaker",
                    "attributes": [{"name": "role", "type": "text", "description": "Public role"}]}],
                    "edge_types": []})
            payload = {"schema_version": 4, "operation_id": payload["operation_id"],
                       "source_revision": payload["source_revision"], "project_revision": saved.revision}
    draft = reply(host, "plan", payload)["result"]
    operation = UUID(draft["operation_id"])
    fingerprint = draft.get("execution_fingerprint", draft["fingerprint"])
    selector = {"operation_id": str(operation), "fingerprint": fingerprint}
    if version == 4:
        from nexaweave_execution.budgeted_ingestion import BudgetedIngestion
        from nexaweave_knowledge.ingestion import KnowledgeIngestionCoordinator
        plan, _, authorize = host._plan_saved_ontology(scope, operation, retained.source_revision, saved.revision, 4)
        coordinator = KnowledgeIngestionCoordinator(host.ledger, FakeProvider(), timeout_seconds=10)
        reservation = BudgetedIngestion(host.bridge, host.budget, coordinator)._admit_saved(
            "owner", account, 4, plan, authorize)
    else:
        _, revision, spec, *window = validate_payload("execute", payload)
        plan = host.bridge.plan("owner", display, revision, operation, spec,
                                evidence_id=window[0] if window else None)
        reservation = host.budget.reserve("owner", account, scope, operation, fingerprint, 4, plan.source.evidence_ids)
        host.budget.start("owner", account, operation, reservation.attempt_id)
        host.ledger.admit(scope, operation, fingerprint)
    assert plan.request_fingerprint == fingerprint
    claim = host.ledger.claim(scope, operation)
    # Simulate loss of the writer at the marker boundary. A cold host has
    # neither the original request nor authorization to call a model.
    cold = SourceIngestionHost(replace(host.settings, model_calls_authorized=False, ceiling_microusd=None),
        connection_factory=factory, provider_factory=lambda: pytest.fail("recovery constructed a provider"))
    row = dict(episode_group=scope.group_id, marker_group=scope.group_id, content=plan.source.content,
               episode_sha256=plan.source.source_sha256, marker_sha256=plan.source.source_sha256,
               fingerprint=fingerprint, status="pending", evidence_ids=draft["evidence_ids"])
    reads = []
    barrier = Barrier(2)

    async def read(settings, episode_id):
        assert episode_id == scope.episode_uuid(operation)
        reads.append(episode_id)
        if row["status"] == "complete":
            barrier.wait(timeout=10)
        return [row]

    monkeypatch.setattr(ingestion_recovery, "_read_rows", read)
    wrong = dict(selector, fingerprint=draft["fingerprint"] if version == 4 else "0" * 64)
    assert reply(cold, "verify_graph", wrong)["error"]["code"] == "conflict"
    assert not reads
    assert reply(cold, "verify_graph", selector)["error"]["code"] == "uncertain"
    assert cold.ledger.get(scope, operation) == claim.operation
    with factory() as conn:
        assert cold.ledger._admission(conn, scope) == (operation, claim.attempt_id)
    row["status"] = "complete"
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(reply, cold, "verify_graph", selector) for _ in range(2)]
        first, second = [future.result(timeout=20) for future in futures]
    assert first["ok"] and second["ok"] and first["request_id"] != second["request_id"]
    assert first["result"] == second["result"]
    assert first["result"]["state"] == "completed" and first["result"]["budget_state"] == "started"
    assert first["result"]["receipt"]["evidence_ids"] == draft["evidence_ids"]
    reopened = reply(cold, "verify_graph", selector)
    assert reopened["ok"] and reopened["result"] == first["result"] and len(reads) == 3
    assert reopened["request_id"] not in {first["request_id"], second["request_id"]}
    assert cold._reservation(scope, operation).attempt_id == reservation.attempt_id
    assert cold.budget.status("owner", account).reserved_microusd == 4
    with factory() as conn:
        assert cold.ledger._admission(conn, scope) is None
        assert conn.execute("SELECT attempt_id,outcome FROM mf_knowledge.attempts "
                            "WHERE group_id=%s AND operation_id=%s", (scope.group_id, operation)).fetchall() == [
                                (claim.attempt_id, "completed")]


def test_graph_proof_cannot_complete_an_attempt_replaced_during_read(factory, monkeypatch):
    from nexaweave_knowledge import ingestion_recovery

    host, payload, provider, constructed, source = setup(factory)
    scope, account = host.settings.source.scope, host.settings.account_id
    draft = reply(host, "plan", payload)["result"]
    operation, fingerprint = UUID(draft["operation_id"]), draft["fingerprint"]
    reservation = host.budget.reserve("owner", account, scope, operation, fingerprint, 4,
                                      tuple(item.evidence_id for item in source.passages))
    host.budget.start("owner", account, operation, reservation.attempt_id)
    host.ledger.admit(scope, operation, fingerprint)
    original = host.ledger.claim(scope, operation)
    replacements = []

    async def interleave(settings, episode_id):
        host.ledger.fail_no_effect(scope, operation, original.attempt_id, "fixture_no_effect")
        replacements.append(host.ledger.claim(scope, operation))
        return [dict(episode_group=scope.group_id, marker_group=scope.group_id, content=source.text,
                     episode_sha256=source.text_sha256, marker_sha256=source.text_sha256,
                     fingerprint=fingerprint, status="complete", evidence_ids=draft["evidence_ids"])]

    monkeypatch.setattr(ingestion_recovery, "_read_rows", interleave)
    selector = {"operation_id": str(operation), "fingerprint": fingerprint}
    assert reply(host, "verify_graph", selector)["error"]["code"] == "uncertain"
    assert reply(host, "verify_graph", selector)["error"]["code"] == "uncertain"
    assert len(replacements) == 1 and host.ledger.get(scope, operation) == replacements[0].operation
    assert not constructed and provider.calls == 0
    assert host.budget.status("owner", account).reserved_microusd == 4


@pytest.mark.neo4j
@pytest.mark.skipif(os.getenv("KNOWLEDGE_INTEGRATION") != "1", reason="disposable Neo4j integration disabled")
def test_installed_verify_graph_after_lost_postgres_ack(factory, tmp_path, monkeypatch):
    """Real Graphiti marker and installed protected recovery, with canned extraction."""
    from test_integration_neo4j import (
        CommunityGraphiti, FixtureEmbedder, FixtureLLM, FixtureReranker, GraphitiKnowledgeProvider,
    )
    from test_source_ingestion_http_integration import _exchange, host, model_server, neo_scope, seed

    display, scope, _, account, payload = seed(factory)
    settings = IngestionSettings(SourceSettings("owner", display, scope, {}), True, True, account, 4,
                                 configured()[0].provider_environment)
    writes = []

    class CountedProvider(GraphitiKnowledgeProvider):
        async def ingest(self, *args):
            writes.append(True)
            return await super().ingest(*args)

    def provider():
        return CountedProvider(graphiti=CommunityGraphiti(
            uri="bolt://127.0.0.1:17687", user="neo4j", password=os.environ["KNOWLEDGE_TEST_PASSWORD"],
            llm_client=FixtureLLM(), embedder=FixtureEmbedder(), cross_encoder=FixtureReranker(),
            max_coroutines=1))

    writer = SourceIngestionHost(settings, connection_factory=factory, provider_factory=provider)
    lost = []

    def lose_ack(scope, operation, attempt, receipt):
        lost.append((attempt, receipt))
        raise BudgetUnavailable()

    monkeypatch.setattr(writer.ledger, "complete", lose_ack)
    operation = UUID(payload["operation_id"])
    with neo_scope(scope) as driver, model_server() as (port, calls, errors, _):
        assert reply(writer, "execute", payload)["error"]["code"] == "uncertain"
        assert len(lost) == len(writes) == 1
        attempt, receipt = lost[0]
        selector = {"operation_id": str(operation), "fingerprint": receipt.fingerprint}
        held = writer._reservation(scope, operation)
        assert held.state.value == "uncertain"

        def graph_counts():
            rows, _, _ = driver.execute_query(
                "MATCH (n {group_id:$group}) OPTIONAL MATCH (n)-[r]->() "
                "RETURN count(DISTINCT n) AS nodes, count(r) AS edges, "
                "count(DISTINCT CASE WHEN n:Episodic THEN n END) AS episodes, "
                "count(DISTINCT CASE WHEN n:MiroFishIngest THEN n END) AS markers",
                group=scope.group_id, routing_="r")
            return dict(rows[0])

        before = graph_counts()
        assert before["episodes"] == before["markers"] == 1 and before["edges"] > 0
        route = f"/api/source/ingestion/verify-graph/{display}"
        with host(tmp_path / "reopen", scope, display, account, port) as (http, token, _):
            status, _, body = _exchange(http, "POST", route, selector, token=token)
            assert status == 200 and body["data"]["receipt"] == receipt.json_value()
            assert body["data"]["budget_state"] == "uncertain"
            assert _exchange(http, "POST", route, selector, token=token)[2] == body
        assert writer.ledger.get(scope, operation).current_attempt == attempt
        assert writer._reservation(scope, operation) == held
        assert graph_counts() == before and len(writes) == 1 and calls == errors == []


def test_settle_failure_retains_proven_graph_completion_and_held_money(factory, monkeypatch):
    host, payload, provider, constructed, _ = setup(factory)
    monkeypatch.setattr(host.budget, "settle", lambda *args: (_ for _ in ()).throw(BudgetUnavailable()))
    assert reply(host, "execute", payload)["error"]["code"] == "uncertain"
    status = reply(host, "status", {"operation_id": payload["operation_id"]})["result"]
    assert status["state"] == "completed" and status["budget_state"] == "uncertain"
    assert status["receipt"] is not None and status["graph_ingestion_executed"] is True
    assert host.budget.status("owner", host.settings.account_id).reserved_microusd == 4
    assert reply(host, "execute", payload)["error"]["code"] == "uncertain"
    assert provider.calls == 1


def test_concurrent_operation_constructs_only_winner(factory):
    entered, release = Event(), Event()
    class WaitingProvider(FakeProvider):
        async def ingest(self, *args):
            import asyncio
            entered.set()
            await asyncio.to_thread(release.wait, 10)
            return await super().ingest(*args)
    host, payload, provider, constructed, _ = setup(factory, provider=WaitingProvider())
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            running = pool.submit(reply, host, "execute", payload)
            assert entered.wait(10)
            other = SourceIngestionHost(host.settings, connection_factory=factory,
                provider_factory=lambda: pytest.fail("concurrent loser constructed provider"))
            assert reply(other, "execute", payload)["error"]["code"] == "busy"
            release.set()
            assert running.result(20)["ok"]
    finally:
        release.set()
    assert provider.calls == 1 and len(constructed) == 1


def test_started_without_response_is_held_without_redispatch(factory):
    host, payload, provider, constructed, _ = setup(factory)
    from uuid import UUID
    from nexaweave_knowledge.source_ingestion_host import validate_payload
    operation, revision, spec = validate_payload("execute", payload)
    plan = host.bridge.plan("owner", host.settings.source.display_graph_id, revision, operation, spec)
    row = host.budget.reserve("owner", host.settings.account_id, plan.scope, operation,
                             plan.request_fingerprint, 4, plan.source.evidence_ids)
    host.budget.start("owner", host.settings.account_id, operation, row.attempt_id)
    # Simulates a process lost after durable start, before any provable graph ack.
    result = reply(host, "status", {"operation_id": str(operation)})["result"]
    assert result["state"] == "not_admitted" and result["budget_state"] == "started"
    assert result["receipt"] is None and result["actual_usage_microusd"] is None
    assert host.budget.status("owner", host.settings.account_id).reserved_microusd == 4
    assert reply(host, "execute", payload)["error"]["code"] == "busy"
    assert not constructed and provider.calls == 0


def test_start_response_failure_keeps_ceiling_without_provider(factory, monkeypatch):
    host, payload, provider, constructed, _ = setup(factory)
    start = host.budget.start
    def lose_response(*args):
        start(*args)
        raise BudgetUnavailable()
    monkeypatch.setattr(host.budget, "start", lose_response)
    assert reply(host, "execute", payload)["error"]["code"] == "source_unavailable"
    status = reply(host, "status", {"operation_id": payload["operation_id"]})["result"]
    assert status["budget_state"] == "started" and status["receipt"] is None
    assert host.budget.status("owner", host.settings.account_id).reserved_microusd == 4
    assert not constructed and provider.calls == 0


@pytest.mark.parametrize("fail_initialization", [False, True])
def test_production_lifecycle_after_durable_admission(factory, monkeypatch, fail_initialization):
    host, payload, _, constructed, _ = setup(factory)
    host.provider_factory = None  # Exercise the real construction branch.
    events, adapters = [], []
    config = object()
    class Config:
        @classmethod
        def from_env(cls):
            events.append("config")
            return config
    class Adapter(FakeProvider):
        def __init__(self, supplied):
            assert supplied is config
            super().__init__()
            self.initialized, self.closed, self.resources = False, False, []
            events.append("construct")
            adapters.append(self)
        async def initialize(self):
            from uuid import UUID
            assert not self.closed and not self.initialized
            # Actual durable PostgreSQL rows, without model/graph calls.
            state = host.status(UUID(payload["operation_id"]))
            assert state["budget_state"] == "started" and state["state"] == "running"
            assert state["receipt"] is None
            assert host.budget.status("owner", host.settings.account_id).reserved_microusd == 4
            events.append("initialize")
            self.resources.append(object())
            if fail_initialization:
                raise RuntimeError("private SDK initialization failure")
            self.initialized = True
        async def ingest(self, *args):
            assert self.initialized and not self.closed
            events.append("ingest")
            return await super().ingest(*args)
        async def completion_proof(self, *args):
            assert self.initialized and not self.closed
            events.append("proof")
            return await super().completion_proof(*args)
        async def close(self):
            assert not self.closed
            events.append("close")
            self.closed = True
            self.resources.clear()
    module = ModuleType("nexaweave_knowledge.provider")
    module.ProviderConfig, module.GraphitiKnowledgeProvider = Config, Adapter
    monkeypatch.setitem(sys.modules, "nexaweave_knowledge.provider", module)
    assert reply(host, "plan", payload)["ok"] and not events
    outcome = reply(host, "execute", payload)
    assert not constructed  # Explicit factory seam was never selected.
    assert len(adapters) == 1 and adapters[0].closed and not adapters[0].resources
    if fail_initialization:
        assert outcome["error"]["code"] == "uncertain"
        assert events == ["config", "construct", "initialize", "close"]
        assert adapters[0].calls == 0
        status = reply(host, "status", {"operation_id": payload["operation_id"]})["result"]
        assert status["state"] == "uncertain" and status["budget_state"] == "uncertain"
        assert status["receipt"] is None
        assert host.budget.status("owner", host.settings.account_id).uncertain_microusd == 4
        assert reply(host, "execute", payload)["error"]["code"] == "uncertain"
    else:
        assert outcome["ok"] and adapters[0].calls == 1
        assert events == ["config", "construct", "initialize", "ingest", "proof", "close"]
        duplicate = reply(host, "execute", payload)
        assert duplicate["ok"] and duplicate["result"] == outcome["result"]
    assert len(adapters) == 1


_SAVED_PLAN_CHILD = r"""
import importlib.abc
import importlib.util
from pathlib import Path
import runpy
import sys

denied = ("nexaweave_knowledge.provider", "graphiti_core", "neo4j", "openai")
attempts = []

class NoProvider(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == name or fullname.startswith(name + ".") for name in denied):
            attempts.append(fullname)
            raise AssertionError("saved ontology plan attempted provider import")

sys.meta_path.insert(0, NoProvider())
module = "nexaweave_knowledge.source_ingestion_bootstrap"
origin = Path(importlib.util.find_spec(module).origin).resolve(strict=True)
assert origin.is_relative_to(Path(sys.prefix).resolve()) and "site-packages" in origin.parts
try:
    runpy.run_module(module, run_name="__main__", alter_sys=True)
finally:
    assert not attempts
"""


def test_installed_saved_ontology_dry_plan_revision_and_repeat(factory, tmp_path, monkeypatch):
    from nexaweave_execution.budgeted_ingestion import BudgetedIngestion
    display, scope, retained = owned_fixture(factory)
    projects = ProjectStore(factory)
    original = projects.get("owner", scope.project_id)
    account = uuid4()
    ledger = BudgetLedger(factory)
    ledger.create_account("owner", scope.project_id, account, 10)
    review = ReviewedOntologyHost(principal="owner", display_graph_id=display, scope=scope, connection_factory=factory)
    reviewed = {
        "entity_types": [{
            "name": "Speaker", "description": "Public speaker",
            "attributes": [{"name": "role", "type": "text", "description": "Public role"}],
        }],
        "edge_types": [],
    }
    saved = review.save(expected_revision=original.revision, ontology=reviewed)
    assert saved.revision == original.revision + 1

    pg = conninfo_to_dict(os.environ["PROJECT_STORE_POSTGRES_TEST_DSN"])
    if (pg.get("host") != "127.0.0.1" or pg.get("port") != "15432"
            or pg.get("dbname") != "mirofish_operations_test" or pg.get("user") != "mirofish_fixture"
            or not pg.get("password")):
        pytest.fail("approved disposable PostgreSQL fixture required", pytrace=False)
    runtime = {"SYSTEMROOT", "WINDIR", "PATH", "HOME", "USERPROFILE", "TMPDIR", "TMP", "TEMP", "LANG"}
    env = {key: value for key, value in os.environ.items() if key.upper() in runtime}
    scope_wire = scope.model_dump(mode="json")
    env.update(
        KNOWLEDGE_PRINCIPAL="owner", KNOWLEDGE_DISPLAY_GRAPH_ID=display,
        KNOWLEDGE_BOUND_SCOPE_JSON=encoded(scope_wire).decode("utf-8"),
        KNOWLEDGE_PG_HOST=pg["host"], KNOWLEDGE_PG_PORT=pg["port"],
        KNOWLEDGE_PG_DATABASE=pg["dbname"], KNOWLEDGE_PG_USER=pg["user"],
        KNOWLEDGE_PG_PASSWORD=pg["password"],
        KNOWLEDGE_INGESTION_ENABLED="true", KNOWLEDGE_MODEL_CALLS_AUTHORIZED="true",
        KNOWLEDGE_INGESTION_ACCOUNT_ID=str(account), KNOWLEDGE_INGESTION_CEILING_MICROUSD="4",
    )

    def framed(method, payload):
        request_id = str(uuid4())
        body = encoded({"version": 1, "request_id": request_id, "scope": scope_wire,
                        "method": method, "payload": payload})
        reply = subprocess.run(
            [sys.executable, "-I", "-u", "-c", _SAVED_PLAN_CHILD],
            input=len(body).to_bytes(4, "big") + body, cwd=tmp_path, env=env,
            capture_output=True, timeout=30, check=False,
        )
        assert reply.returncode == 0 and not reply.stderr, "installed framed ingestion child failed"
        raw = reply.stdout
        assert 4 < len(raw) <= 4 + MAX_BYTES + ENVELOPE_OVERHEAD
        assert int.from_bytes(raw[:4], "big") == len(raw) - 4
        value = json.loads(raw[4:])
        assert value.pop("version") == 1 and value.pop("request_id") == request_id
        return value

    operation = uuid4()
    payload = {"schema_version": 3, "source_revision": str(retained.source_revision),
               "operation_id": str(operation), "project_revision": saved.revision}
    planned = framed("plan", payload)
    result = planned["result"]
    assert set(planned) == {"ok", "result"} and planned["ok"] is True
    assert set(result) == {"schema_version", "scope", "operation_id", "episode_id", "fingerprint",
                           "evidence_ids", "source_revision", "source_sha256", "source_byte_length",
                           "source_codepoint_length", "ontology_revision", "eligibility_codepoint_limit",
                           "spending_authorized", "graph_ingestion_executed", "model_calls_made",
                           "actual_usage_microusd", "project_revision"}
    assert result["schema_version"] == 3 and result["project_revision"] == saved.revision
    assert result["scope"] == scope_wire and result["operation_id"] == str(operation)
    assert result["episode_id"] == str(scope.episode_uuid(operation))
    assert result["source_revision"] == str(retained.source_revision)
    assert result["source_sha256"] == retained.text_sha256
    assert result["source_byte_length"] == retained.byte_length
    assert result["source_codepoint_length"] == retained.codepoint_length
    assert result["evidence_ids"] == [str(p.evidence_id) for p in retained.passages]
    assert "window" not in result and "ontology" not in result
    assert result["spending_authorized"] is result["graph_ingestion_executed"] is result["model_calls_made"] is False
    assert result["actual_usage_microusd"] is None
    assert framed("plan", payload) == planned
    inline = {"schema_version": 1, "source_revision": payload["source_revision"],
              "operation_id": payload["operation_id"],
              "ontology": {"schema_version": 1, "revision": result["ontology_revision"], **reviewed}}
    legacy = framed("plan", inline)
    assert legacy["ok"] is True and legacy["result"]["schema_version"] == 1
    saved_identity = json.dumps(
        {"scope": scope_wire, "project_revision": saved.revision, "ontology": saved.snapshot["ontology"]},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    expected_fingerprint = hashlib.sha256(b"\0".join((
        b"mirofish:source-ingestion:saved-ontology-plan:v3",
        saved_identity,
        legacy["result"]["fingerprint"].encode("ascii"),
    ))).hexdigest()
    assert result["ontology_revision"] == str(uuid5(
        NAMESPACE_URL, "mirofish:saved-ontology:v3:" + saved_identity.decode("utf-8")))
    assert result["fingerprint"] == expected_fingerprint
    assert framed("execute", payload) == {"ok": False, "error": {"code": "invalid_request"}}
    v4_payload = dict(payload, schema_version=4)
    v4 = framed("plan", v4_payload)["result"]
    assert v4["schema_version"] == 4 and v4["project_revision"] == saved.revision
    assert v4["ontology_revision"] == str(uuid5(
        NAMESPACE_URL, "mirofish:saved-ontology:v4:" + saved_identity.decode("utf-8")))
    inline_v4 = {**inline, "ontology": {**inline["ontology"], "revision": v4["ontology_revision"]}}
    untagged_v4 = framed("plan", inline_v4)["result"]["fingerprint"]
    assert v4["fingerprint"] == hashlib.sha256(b"\0".join((
        b"mirofish:source-ingestion:saved-ontology-plan:v4", saved_identity, untagged_v4.encode("ascii"),
    ))).hexdigest()
    assert len(v4["execution_fingerprint"]) == 64
    assert len({v4["execution_fingerprint"], v4["fingerprint"], expected_fingerprint, untagged_v4}) == 4
    execution = dict(v4_payload, fingerprint=v4["fingerprint"], execution_fingerprint=v4["execution_fingerprint"])
    assert framed("execute", dict(execution, schema_version=3)) == {
        "ok": False, "error": {"code": "invalid_request"},
    }

    advanced = review.save(expected_revision=saved.revision, ontology=reviewed)
    assert advanced.revision == saved.revision + 1 and advanced.snapshot == saved.snapshot
    conflict = {"ok": False, "error": {"code": "conflict"}}
    assert framed("plan", payload) == conflict
    assert framed("execute", execution) == conflict
    newer = framed("plan", dict(payload, project_revision=advanced.revision))
    updated = newer["result"]
    assert newer["ok"] is True
    assert updated["fingerprint"] != result["fingerprint"]
    assert updated["ontology_revision"] != result["ontology_revision"]
    assert updated == dict(result, project_revision=advanced.revision,
                           fingerprint=updated["fingerprint"], ontology_revision=updated["ontology_revision"])

    with_examples = dict(reviewed, entity_types=[dict(reviewed["entity_types"][0], examples=["Example"])])
    current = review.save(expected_revision=advanced.revision, ontology=with_examples)
    assert framed("plan", dict(payload, project_revision=current.revision)) == conflict
    current_payload = dict(v4_payload, project_revision=current.revision)
    current_plan = framed("plan", current_payload)["result"]
    assert current_plan["project_revision"] == current.revision
    assert current_plan["execution_fingerprint"] != v4["execution_fingerprint"]

    # Change the persisted revision after the draft is rechecked and immediately
    # before the spending transaction. The installed child above covers framing.
    admitted = BudgetedIngestion._admit_saved
    advanced_at_admission = []
    outside = dict(reviewed, entity_types=[dict(reviewed["entity_types"][0], attributes=[
        dict(reviewed["entity_types"][0]["attributes"][0], description="a" * 501),
    ])])
    def advance_before_admission(self, *args):
        advanced_at_admission.append(review.save(expected_revision=current.revision, ontology=outside))
        return admitted(self, *args)
    monkeypatch.setattr(BudgetedIngestion, "_admit_saved", advance_before_admission)
    settings = IngestionSettings(SourceSettings("owner", display, scope, {}), True, True, account, 4,
                                configured()[0].provider_environment)
    constructed = []
    host = SourceIngestionHost(settings, connection_factory=factory,
                               provider_factory=lambda: constructed.append(True))
    attempted = reply(host, "execute", dict(current_payload, fingerprint=current_plan["fingerprint"],
                                          execution_fingerprint=current_plan["execution_fingerprint"]))
    assert attempted["error"] == conflict["error"] and attempted["ok"] is False
    assert len(advanced_at_admission) == 1 and constructed == []
    outside_payload = dict(v4_payload, project_revision=advanced_at_admission[0].revision)
    assert framed("plan", outside_payload) == {"ok": False, "error": {"code": "ontology_ineligible"}}
    assert framed("execute", dict(execution, project_revision=outside_payload["project_revision"])) == {
        "ok": False, "error": {"code": "ontology_ineligible"},
    }
    assert projects.history("owner", scope.project_id) == [original, saved, advanced, current, *advanced_at_admission]
    with pytest.raises(OperationNotFound):
        Ledger(factory).get(scope, operation)
    with factory() as conn:
        assert ledger._row(conn, account, operation) is None
    status = ledger.status("owner", account)
    assert status.remaining_microusd == 10 and status.accounted_ceiling_microusd == 0
    assert status.reserved_microusd == status.uncertain_microusd == 0
