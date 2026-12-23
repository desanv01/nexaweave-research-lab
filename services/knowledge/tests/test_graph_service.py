"""Synthetic authority, socket and delivery tests. No model or store dependencies."""
import asyncio
from dataclasses import replace
import json
import socket
from threading import Event, Thread
from types import SimpleNamespace
from uuid import uuid4

import pytest
from nexaweave_knowledge import graph_service as service, graph_channel as channel
from nexaweave_knowledge.contracts import KnowledgeScope, Layer
from nexaweave_knowledge.read_runtime import ReadSettings, dispatcher

REV = "a" * 64
KEY = "b" * 64


@pytest.fixture
def graph(monkeypatch):
    scope = KnowledgeScope(workspace_id=uuid4(), project_id=uuid4(), graph_id=uuid4(), layer=Layer.source)
    settings = ReadSettings("owner", "graph", scope, "127.0.0.1", 15432, "local", "writer",
                            "fixture", "bolt://127.0.0.1:7687", "neo4j", "private")
    grant = dict(revision=REV)
    monkeypatch.setattr(service, "resolve", lambda *_: grant)
    return settings, grant, service.GraphService(settings, "research_local", REV)


def test_real_loopback_and_no_direct_fallback(graph, monkeypatch):
    settings, grant, handler = graph
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    endpoint = f"bolt://127.0.0.1:{port}"
    stop, ready = Event(), Event()
    received = []

    async def page(data, *, principal):
        received.append((data, principal))
        return b"verified"

    monkeypatch.setattr(service, "dispatcher", lambda _: SimpleNamespace(dispatch=page))
    worker = Thread(target=channel.serve, args=(port, {"read": KEY}, handler),
                    kwargs=dict(ready=ready, stop=stop, timeout=3))
    worker.start()
    try:
        assert ready.wait(3)
        client = replace(settings, neo4j_user="nw_read", neo4j_uri=endpoint, neo4j_password=KEY)
        raw = json.dumps(dict(scope=settings.scope.model_dump(mode="json"), method="page")).encode()
        assert asyncio.run(dispatcher(client).dispatch(raw, principal="owner")) == b"verified"
        with pytest.raises(ValueError):
            client.driver()
        with pytest.raises(ValueError):
            asyncio.run(dispatcher(client).dispatch(raw, principal="another"))
        for role, key, op, data in [
            ("read", REV, "page", raw), ("ingest", KEY, "execute", raw),
            ("read", KEY, "execute", raw), ("read", KEY, "page", b'{"scope":{}}'),
            ("read", KEY, "query", b'{}'), ("read", KEY, "page", b'{"x":0,"x":1}'),
        ]:
            with pytest.raises(channel.Unavailable):
                channel.call(endpoint, role, key, op, data, timeout=2)
        grant["revision"] = "d" * 64
        with pytest.raises(channel.Unavailable):
            channel.call(endpoint, "read", KEY, "page", raw)
        assert received == [(raw, "owner")]
    finally:
        stop.set()
        worker.join(5)
        assert not worker.is_alive()
    with pytest.raises(channel.Unavailable):
        channel.call(endpoint, "read", KEY, "page", raw)


def test_access_changed_before_delivery(graph, monkeypatch):
    settings, grant, handler = graph

    def revoke(*args):
        grant["revision"] = "d" * 64
        return b"withheld"

    monkeypatch.setattr(service, "_route", revoke)
    with pytest.raises(ValueError):
        handler("read", "page", b"{}")
    with pytest.raises(ValueError):
        service.GraphService(settings, "research_local", REV)


def test_readonly_and_invalid_grants(graph):
    settings, _, _ = graph
    handler = service.GraphService(settings, "graphiti_readonly", REV)
    for role, op in [("observe", "activity"), ("verify", "verify_graph"), ("ingest", "execute")]:
        with pytest.raises(ValueError):
            handler(role, op, b"{}")
    with pytest.raises(ValueError):
        channel.serve(20448, {"read": KEY, "observe": KEY}, handler)
    for uri in ("bolt://example.invalid:7687", "bolt://127.0.0.1:80", "bolt://127.0.0.1:7687/x"):
        with pytest.raises(ValueError):
            channel.endpoint_port(uri)
