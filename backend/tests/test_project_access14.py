"""Synthetic authorization checks across the registered research surfaces."""
from types import SimpleNamespace
from uuid import UUID

import pytest

from app.config import Config
from app.knowledge_read_app import create_read_app
from app.services.knowledge_read_facade import ReadHostSettings

TOKEN = "0123456789abcdef" * 4
AUTH = {"Authorization": "Bearer " + TOKEN}
MARKER = "restricted-quotation-14"


@pytest.fixture(params=["graphiti_readonly", "research_local"])
def service(request, monkeypatch):
    monkeypatch.delenv("FLASK_HOST", raising=False)
    state = SimpleNamespace(reads=0, valid=True, rotate=False, revoke=False, writes=0)
    scope = dict(project_id=str(UUID(int=1)))
    current = dict(mode=request.param, project_id=scope["project_id"],
                   graph_id="display", revision="a" * 64, can_initialize=False)

    def reader(settings, mode, initialize=None):
        assert mode == request.param
        if not state.valid:
            return "source_denied"
        if initialize:
            assert current["revision"] == initialize
            state.writes += int(current["can_initialize"])
            current["can_initialize"] = False
        return current.copy()

    def graph_data(graph):
        state.reads += 1
        if state.rotate:
            current["revision"] = "b" * 64
        if state.revoke:
            state.valid = False
        return {"label": MARKER}

    host = ReadHostSettings("python", "read_bootstrap.py", TOKEN, "owner", "display", scope, {}, reader)
    monkeypatch.setattr(ReadHostSettings, "from_config", classmethod(lambda cls, cfg: host))
    app = create_read_app(Config, mode=request.param, facade=SimpleNamespace(graph_data=graph_data))
    return app, state, current


@pytest.mark.parametrize("outcome,status", [
    ("success", 200), ("denied", 403), ("busy", 503), ("changed", 403),
])
def test_inspect_rechecks_a_locked_grant_without_retrying_the_operation(outcome, status):
    from flask import Flask
    from app.services.project_access import register_project_access

    class Busy(Exception):
        sqlstate = "55P03"

    calls = []
    def lookup(*args):
        calls.append("read")
        if calls.count("read") == 1 or outcome == "busy":
            raise Busy()
        if outcome == "denied":
            return "source_denied"
        revision = "b" if outcome == "changed" and "inspect" in calls else "a"
        return dict(revision=revision, mode="research_local", can_initialize=False)

    app = Flask(__name__)
    register_project_access(app, SimpleNamespace(access_reader=lookup), "research_local",
                            lambda code, status: (code, status))

    @app.post("/api/transfer/<action>", endpoint="research_transfer")
    def transfer(action):
        calls.append(action)
        return MARKER

    client = app.test_client()
    for action in ("restore", "inspect"):
        calls.clear()
        response = client.post("/api/transfer/" + action, headers={"X-Project-Revision": "a"})
        if action == "restore":
            assert response.status_code == 503 and calls == ["read"]
            continue
        assert response.status_code == status
        assert (MARKER.encode() in response.data) == (status == 200)
        assert calls == ["read", "read"] + (["inspect", "read"] if outcome in ("success", "changed") else [])


def test_binding_and_revalidation(service):
    app, state, current = service
    client = app.test_client()
    path = "/api/projects/binding"
    assert client.get(path).status_code == 401
    assert client.get(path, headers={**AUTH, "Origin": "https://unrelated.invalid"}).status_code == 403
    assert client.get(path, headers=AUTH).json == {"success": True, "data": current}
    assert client.get(path + "?owner=other", headers=AUTH).status_code == 400
    assert client.get("/api/graph/data/other", headers=AUTH).status_code == 404
    endpoint = "/api/graph/data/display"
    assert client.get(endpoint, headers={**AUTH, "X-Project-Revision": "f" * 64}).status_code == 403
    assert state.reads == 0
    assert client.get(endpoint, headers=AUTH).json["data"]["label"] == MARKER
    state.rotate = True
    changed = client.get(endpoint, headers=AUTH)
    assert changed.status_code == 403 and MARKER.encode() not in changed.data
    state.revoke = True
    revoked = client.get(endpoint, headers=AUTH)
    assert revoked.status_code == 403 and revoked.headers["Cache-Control"] == "no-store"
    assert MARKER.encode() not in revoked.data and "X-Project-Revision" not in revoked.headers
    assert client.get(path, headers=AUTH).status_code == 403


def test_reject_before_dispatch_on_every_registered_rule(service):
    app, state, current = service
    state.valid = False
    client = app.test_client()
    seen = set()
    for rule in app.url_map.iter_rules():
        if not rule.rule.startswith("/api/"):
            continue
        path = rule.rule
        for name in rule.arguments:
            path = path.replace("<" + name + ">", "display" if name in {"graph", "graph_id"} else "read")
        assert "<" not in path
        for method in rule.methods - {"OPTIONS"}:
            assert client.open(path, method=method).status_code == 401
            response = client.open(path, method=method, headers=AUTH)
            assert response.status_code == 403, (method, path)
            assert all(key not in response.headers for key in
                       ("Content-Disposition", "Location", "X-Project-Revision", "X-Archive-SHA256"))
            assert response.data == b"" if method == "HEAD" else response.json["error"]["code"] == "source_denied"
            seen.add((path, method))
    assert ("/api/graph/data/display", "HEAD") in seen
    assert state.reads == state.writes == 0


def test_delivery_boundary_on_each_api_rule(service, monkeypatch):
    """Exercise the real middleware independently of each handler's payload schema."""
    from flask import Response

    app, state, current = service
    client = app.test_client()
    headers = {**AUTH, "X-Project-Revision": current["revision"]}
    sent = []
    closed = []

    def synthetic_delivery(**params):
        sent.append(params)
        response = Response(MARKER, headers={
            "Content-Disposition": "attachment; filename=private.txt",
            "X-Archive-SHA256": "c" * 64,
            "Location": "/private",
        })
        response.call_on_close(lambda: closed.append(params))
        if state.revoke:
            state.valid = False
        return response

    for rule in app.url_map.iter_rules():
        if not rule.rule.startswith("/api/"):
            continue
        monkeypatch.setitem(app.view_functions, rule.endpoint, synthetic_delivery)
        path = rule.rule
        for name in rule.arguments:
            path = path.replace("<" + name + ">", "inspect" if name == "action" else "display")
        for method in rule.methods - {"OPTIONS"}:
            state.valid, state.revoke = True, False
            count = len(sent)
            for invalid in ({"X-Project-Revision": "b" * 64}, {"Origin": "https://unrelated.invalid"}):
                denied = client.open(path, method=method, headers={**headers, **invalid})
                assert denied.status_code == 403
                assert len(sent) == count
            with client.open(path, method=method, headers=headers) as permitted:
                assert permitted.status_code == 200 and len(sent) == count + 1
                assert permitted.data == (b"" if method == "HEAD" else MARKER.encode())
                assert permitted.headers["X-Project-Revision"] == current["revision"]
            released = len(closed)
            state.revoke = True
            response = client.open(path, method=method, headers=headers)
            assert len(sent) == count + 2 and len(closed) == released + 1
            assert response.status_code == 403 and response.headers["Cache-Control"] == "no-store"
            assert not {"Location", "X-Project-Revision", "Content-Disposition", "X-Archive-SHA256"}.intersection(
                response.headers.keys())
            assert response.data == b"" if method == "HEAD" else response.json["error"]["code"] == "source_denied"


def test_initialization_cannot_replace_a_project_or_choose_a_scope(service):
    app, state, current = service
    client = app.test_client()
    path = "/api/projects/initialize"
    payload = {"revision": current["revision"]}
    if current["mode"] != "research_local":
        assert client.post(path, json=payload, headers=AUTH).status_code == 404
        return
    current["can_initialize"] = True
    assert client.get("/api/graph/data/display", headers=AUTH).status_code == 403
    assert client.post(path, json=dict(payload, owner="other"), headers=AUTH).status_code == 400
    assert client.post(path, json={"revision": "b" * 64}, headers=AUTH).status_code == 409
    assert client.post(path, data='{"revision":"a","revision":"b"}',
                       content_type="application/json", headers=AUTH).status_code == 400
    assert state.writes == 0
    for _ in range(2):
        response = client.post(path, json=payload, headers=AUTH)
        assert response.status_code == 200 and not response.json["data"]["can_initialize"]
    assert state.writes == 1
