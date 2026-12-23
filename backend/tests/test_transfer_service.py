"""Exercise the transfer protocol with no sockets, store access or graph driver."""
from contextlib import nullcontext
import sys
from types import SimpleNamespace
from uuid import UUID

import pytest

from app.services import transfer_service as broker
from app.services.research_transfer import TransferError, service
from app.services.research_package import decode, encode, sha


OP = str(UUID(int=7))
KEY = "42" * 32
ENDPOINT = "bolt://127.0.0.1:19001"


def _settings(*, client, reader=False):
    return SimpleNamespace(
        principal="alice", display_graph_id="project",
        scope=dict(layer="source", project_id=OP, workspace_id=str(UUID(int=8)),
                   graph_id=str(UUID(int=9)), branch_id=None, run_id=None, schema_version=1),
        child_environment=dict(KNOWLEDGE_NEO4J_USER="nw_read" if client else "local",
                               KNOWLEDGE_NEO4J_PASSWORD="separate", KNOWLEDGE_NEO4J_URI="bolt://127.0.0.1:12345"),
        managed_connect=None if reader else object(),
    )


def _fixture(monkeypatch, *, reader=False):
    monkeypatch.setenv("NEXAWEAVE_TRANSFER_ENDPOINT", ENDPOINT)
    monkeypatch.setenv("NEXAWEAVE_TRANSFER_KEY", KEY)
    if reader:
        monkeypatch.setenv(broker._READER, "migration")
    else:
        monkeypatch.delenv(broker._READER, raising=False)
    state = SimpleNamespace(revision="a" * 64, calls=[], messages=[], archive=b"PK\x00\xff")
    server = _settings(client=False, reader=reader)
    state.client = _settings(client=True, reader=reader)

    class Local:
        connect = object()

        def catalog(self):
            state.calls.append("catalog")
            return {"revision": 1}

        def stage(self, raw, expected, after):
            state.calls.append(("restore", raw, expected, after))
            return {"operation_id": OP}

        def export(self, **params):
            state.calls.append(("export", params))
            return state.archive

        def operation(self, action, **params):
            state.calls.append((action, params))
            return state.archive if action in broker._BINARY else {"state": "completed"}

    def local(settings, *, recovery_read):
        assert settings is server and recovery_read is reader
        return nullcontext(Local())

    monkeypatch.setattr(broker, "service", local)
    monkeypatch.setattr(broker, "_grant", lambda settings, connect: state.revision)
    state.handle = broker._handler(server, reader=reader)
    state.binding = broker._binding(server, reader)

    def call(endpoint, role, key, op, payload, *, limit, timeout):
        assert (endpoint, role, key) == (ENDPOINT, "transfer", KEY)
        assert limit >= broker.MAX_SIZE + 1024 and timeout > 0
        state.messages.append((op, payload))
        return state.handle(role, op, payload)

    monkeypatch.setitem(sys.modules, "nexaweave_knowledge.graph_channel", SimpleNamespace(call=call))
    return state


def _frame(state, params, raw=b""):
    body = encode(params)
    return state.binding + len(body).to_bytes(4, "big") + body + raw


def test_proxy_preserves_binary_downloads_restore_pins_and_selection(monkeypatch):
    state = _fixture(monkeypatch)
    state.archive *= 1024 ** 2 + 1  # larger than the default graph channel
    expected = sha(state.archive)
    with service(state.client) as ops:
        assert ops.catalog() == {"revision": 1}
        assert ops.stage(state.archive, expected, OP) == {"operation_id": OP}
        assert state.calls[-1] == ("restore", state.archive, expected, OP)
        params = dict(revision=1, selection=[OP], expected=expected)
        assert ops.export(**params) == state.archive
        assert state.calls[-1] == ("export", params)
        assert ops.operation("original", operation_id=OP, source_revision=OP) == state.archive
    assert all(b"KNOWLEDGE_" not in data and b"separate" not in data for _, data in state.messages)


def test_reader_never_dispatches_mutations_even_on_direct_channel(monkeypatch):
    state = _fixture(monkeypatch, reader=True)
    with service(state.client, recovery_read=True) as ops:
        assert ops.operation("reexport", operation_id=OP) == state.archive
        with pytest.raises(TransferError, match="forbidden"):
            ops.operation("resume", operation_id=OP)
    for op in ("resume", "restore", "export", "cancel", "inspect", "query"):
        result = state.handle("transfer", op, _frame(state, {"operation_id": OP}))
        assert decode(result) == {"error": "forbidden"}
    assert len(state.calls) == len(state.messages) == 1
    with pytest.raises(TransferError, match="forbidden"):
        with service(state.client):
            pytest.fail("reader enrolled as writer")


def test_broker_rejects_foreign_identity_settings_and_malformed_frames(monkeypatch):
    state = _fixture(monkeypatch)
    for role, action, frame in (
        ("read", "catalog", _frame(state, {})),
        ("transfer", "query", _frame(state, {})),
        ("transfer", "catalog", _frame(state, {"scope": {}})),
        ("transfer", "catalog", _frame(state, {}) + b"tail"),
        ("transfer", "catalog", state.binding + b"\x00\x00\x00\x02{"),
        ("transfer", "resume", _frame(state, {"operation_id": OP, "target": OP})),
        ("transfer", "export", _frame(state, {"revision": True, "selection": None})),
        ("transfer", "restore", _frame(state, {"expected": None, "after": None}, b"zip")),
    ):
        assert decode(state.handle(role, action, frame))["error"] in {
            "invalid_request", "invalid_bundle", "forbidden"}
    state.client.principal = "bob"
    with service(state.client) as ops, pytest.raises(TransferError, match="forbidden"):
        ops.catalog()
    assert not state.calls


def test_permission_change_suppresses_download_without_retry(monkeypatch):
    state = _fixture(monkeypatch)
    revisions = iter([state.revision, "b" * 64])
    monkeypatch.setattr(broker, "_grant", lambda *args: next(revisions))
    with service(state.client) as ops, pytest.raises(TransferError, match="forbidden"):
        ops.operation("reexport", operation_id=OP)
    assert len(state.calls) == len(state.messages) == 1


def test_no_writer_fallback_or_reuse_of_graph_grant(monkeypatch):
    state = _fixture(monkeypatch)
    with pytest.raises(TransferError, match="unavailable"):
        broker._handler(_settings(client=False, reader=True), reader=False)
    for key in ("", "F" * 64, "a" * 63, KEY):
        monkeypatch.setenv("NEXAWEAVE_TRANSFER_KEY", key)
        state.client.child_environment["KNOWLEDGE_NEO4J_PASSWORD"] = KEY
        with pytest.raises(TransferError, match="unavailable"):
            with service(state.client):
                pytest.fail("invalid or shared key admitted")
    assert not state.messages
