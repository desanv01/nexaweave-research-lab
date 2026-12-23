"""Role separation at the private graph client boundary, without any service."""
import json
import sys
from types import SimpleNamespace
from uuid import UUID

import pytest

from app.services.graph_authority import (
    PASSWORD, URI, USER, ingestion_grant, restricted_graph, same_graph_authority,
)
from app.services.knowledge_ingestion_client import KnowledgeIngestionProcessClient
from app.services.knowledge_source_client import CHILD_KEYS
from app.services.knowledge_transport import KnowledgeProcessClient
from app.services.run_activity import NativeObservationsError, _project_activity


READ = {URI: "bolt://127.0.0.1:17687", USER: "nw_read", PASSWORD: "a" * 64}
OBSERVE = {**READ, USER: "nw_observe", PASSWORD: "b" * 64}


@pytest.fixture(autouse=True)
def grants(monkeypatch):
    monkeypatch.setenv("NEXAWEAVE_MANAGED_PG_OWNER", "migration")
    monkeypatch.setenv("NEXAWEAVE_GRAPH_INGEST_KEY", "c" * 64)
    monkeypatch.setenv("NEXAWEAVE_GRAPH_VERIFY_KEY", "d" * 64)
    monkeypatch.setenv("NEXAWEAVE_OBSERVATION_NEO4J_PASSWORD", OBSERVE[PASSWORD])


def test_legacy_exact_match_only_without_managed_owner(monkeypatch):
    direct = {URI: "bolt://[::1]", USER: "neo4j", PASSWORD: "local"}
    with pytest.raises(ValueError):
        restricted_graph(direct)
    monkeypatch.delenv("NEXAWEAVE_MANAGED_PG_OWNER")
    assert not restricted_graph(direct)
    assert same_graph_authority(direct, dict(direct))
    assert not same_graph_authority(direct, {**direct, PASSWORD: "changed"})


@pytest.mark.parametrize("change", [
    {URI: "bolt://localhost:17687"}, {URI: "bolt://127.0.0.1:65536"},
    {URI: "bolt://127.0.0.1:01234"}, {URI: "bolt://127.0.0.1:1023"},
    {USER: "nw_verify"}, {PASSWORD: "A" * 64}, {PASSWORD: "a" * 63},
])
def test_bad_read_grant_never_selects_direct_driver(change):
    with pytest.raises(ValueError):
        restricted_graph({**READ, **change})


def test_observation_requires_distinct_key_on_same_endpoint():
    assert same_graph_authority(READ, OBSERVE)
    for change in ({URI: "bolt://127.0.0.1:17688"}, {USER: "nw_read"},
                   {PASSWORD: READ[PASSWORD]}, {PASSWORD: ""}):
        assert not same_graph_authority(READ, {**OBSERVE, **change})


@pytest.mark.parametrize("method,role,expected", [
    ("execute", "nw_ingest", "c" * 64), ("verify_graph", "nw_verify", "d" * 64),
    ("plan", None, None), ("status", None, None),
])
def test_private_child_receives_only_selected_capability(monkeypatch, tmp_path, method, role, expected):
    def capture(self, python, script, *, timeout_seconds, child_environment):
        self.child = child_environment

    monkeypatch.setattr(KnowledgeProcessClient, "__init__", capture)
    script = tmp_path / "site-packages" / "nexaweave_knowledge" / "read_bootstrap.py"
    child = {**dict.fromkeys(CHILD_KEYS, "bound"), **READ}
    settings = SimpleNamespace(scope={}, python="python", bootstrap=str(script), child_environment=child)
    supplied = {URI: "bolt://invalid", USER: "admin", PASSWORD: "other",
                "KNOWLEDGE_INGESTION_ENABLED": "true", "KNOWLEDGE_MODEL_CALLS_AUTHORIZED": "true",
                "KNOWLEDGE_LLM_API_KEY": "provider", "NEXAWEAVE_GRAPH_VERIFY_KEY": "wrong"}
    env = KnowledgeIngestionProcessClient(settings, method, supplied).child
    assert not any(k.startswith("NEXAWEAVE_") for k in env)
    assert env.get(USER) == role and env.get(PASSWORD) == expected
    assert env.get(URI) == (READ[URI] if role else None)
    assert ("KNOWLEDGE_MODEL_CALLS_AUTHORIZED" in env) == (method == "execute")
    assert ("KNOWLEDGE_LLM_API_KEY" in env) == (method == "execute")
    assert child[PASSWORD] == READ[PASSWORD]


@pytest.mark.parametrize("bad", ["", "A" * 64, READ[PASSWORD], OBSERVE[PASSWORD], "d" * 64])
def test_ingestion_grant_cannot_reuse_other_roles(monkeypatch, bad):
    monkeypatch.setenv("NEXAWEAVE_GRAPH_INGEST_KEY", bad)
    with pytest.raises(ValueError):
        ingestion_grant(READ, "execute")


def test_activity_sends_only_owned_identifiers_and_requires_exact_ascii_count(monkeypatch):
    row = SimpleNamespace(run_id=UUID(int=7), launch_sha256="e" * 64,
                          request=SimpleNamespace(runtime_sha256="f" * 64))

    def call(endpoint, role, token, operation, raw, *, timeout):
        assert (endpoint, role, token, operation) == (READ[URI], "observe", OBSERVE[PASSWORD], "activity")
        assert json.loads(raw) == dict(run_id=str(row.run_id), launch_sha256=row.launch_sha256,
                                       runtime_sha256=row.request.runtime_sha256)
        assert 0 < timeout < 20
        return reply

    monkeypatch.setitem(sys.modules, "nexaweave_knowledge.graph_channel", SimpleNamespace(call=call))
    grant = (OBSERVE[URI], OBSERVE[PASSWORD])
    for reply in (b"0", b"1", b"16"):
        assert _project_activity(grant, row) == int(reply)
    for reply in (b"", b"00", b"1\n", b"17", b"-1", b"+1", b"\xff", True):
        with pytest.raises(NativeObservationsError, match="invalid_reply"):
            _project_activity(grant, row)
