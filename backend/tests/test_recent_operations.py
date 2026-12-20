"""The history is a projection, never an execution or spending command."""
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app import create_app
from app.services.knowledge_read_facade import ReadHostSettings
from app.services import recent_operations as ops


@pytest.fixture
def settings(monkeypatch):
    monkeypatch.setenv("NEXAWEAVE_APP_MODE", "research_local")
    monkeypatch.delenv("FLASK_HOST", raising=False)
    monkeypatch.delenv("NEXAWEAVE_ALLOWED_ORIGINS", raising=False)
    scope = dict(schema_version=1, workspace_id=str(uuid4()), project_id=str(uuid4()),
                 graph_id=str(uuid4()), layer="source", run_id=None, branch_id=None)
    bound = ReadHostSettings("python", "read_bootstrap.py", "0123456789abcdef" * 4, "owner", "display", scope, {})
    monkeypatch.setattr(ReadHostSettings, "from_config", classmethod(lambda *_: bound))
    return bound


def test_protected_history_fails_closed(settings, monkeypatch):
    client = create_app().test_client()
    route = "/api/operations/display/recent"
    headers = {"Authorization": "Bearer " + settings.token}
    called = []

    def disconnected(_):
        called.append(True)
        raise RuntimeError("private password and provider response")

    monkeypatch.setattr(ops, "_connect", disconnected)
    assert client.post(route, json={}).status_code == 401
    assert client.post(route, json={}, headers={**headers, "Origin": "https://other.invalid"}).status_code == 403
    assert client.post(route.replace("display", "other"), json={}, headers=headers).status_code == 404
    for raw in ('{"limit":2,"limit":20}', '{"filter":false}', '{"limit":true}', '{"limit":51}',
                '{"cursor":"Z.x"}', '{"operation_id":"invalid"}', '{"action":"start"}', '[]'):
        response = client.post(route, data=raw, content_type="application/json", headers=headers)
        assert response.status_code == 400 and response.headers["Cache-Control"] == "no-store"
    assert not called
    response = client.post(route, json={}, headers=headers)
    assert response.status_code == 503 and b"private" not in response.data and len(called) == 1
    monkeypatch.setenv("NEXAWEAVE_APP_MODE", "graphiti_readonly")
    assert create_app().test_client().post(route, json={}, headers=headers).status_code == 404


def test_cursor_bound_to_graph_owner_and_filter(settings):
    row = dict(operation_id=str(uuid4()), updated_at=datetime.now(timezone.utc).isoformat(), kind="source")
    cursor = ops._cursor(settings, row, "running", None)
    body = {"cursor": cursor, "filter": "running"}
    assert str(ops.options(settings, body)[-1][-1]) == row["operation_id"]
    for other, payload in ((replace(settings, principal="new-owner"), body),
                           (replace(settings, display_graph_id="new-graph"), body),
                           (settings, dict(body, filter="completed")),
                           (settings, dict(body, cursor=cursor + "1"))):
        with pytest.raises(ops.RecoveryError, match="invalid_request"):
            ops.options(other, payload)


def test_report_work_and_charge_survive_independent_cleanup():
    op, account, attempt = uuid4(), uuid4(), uuid4()
    fingerprint = "c" * 64
    key = ops.hashlib.sha256(("connected_report_budget_v1:" + fingerprint).encode()).hexdigest()
    charges = {op: [(account, attempt, key, "uncertain")]}
    cleanup = dict(known=True, pending=True, owner_thread_alive=False)
    record = ("report", op, fingerprint, datetime.now(timezone.utc), "completed", True,
              True, False, cleanup, attempt, None, 1, True, str(account))
    row = ops._row(record, charges, {"report": object()})
    assert (row["work"], row["charge"], row["cleanup"]) == ("completed", "held", "pending")
    assert row["actions"] == ["check", "open"]
    cleanup["pending"] = False
    assert ops._row(record, charges, {"report": object()}) == dict(row, cleanup="closed")
    assert ops._row(record, {op: [(account, uuid4(), key, "settled")]}, {})["charge"] == "unknown"


def test_retry_only_targets_original_transport(settings, monkeypatch):
    from contextlib import nullcontext

    op, attempt = uuid4(), uuid4()
    record = ("preparation", op, "1" * 64, datetime.now(timezone.utc), "failed", False,
              False, False, None, None, attempt, 1, True, None)
    called = []
    host = SimpleNamespace(principal=settings.principal, scope_dto=settings.scope,
                           display_graph_id=settings.display_graph_id,
                           cleanup_state=lambda key: "pending" if key == attempt and not called else "unknown",
                           retry_cleanup=lambda attempt_id: called.append(attempt_id) is None)
    facades = {"preparation": SimpleNamespace(host=host)}
    monkeypatch.setattr(ops, "_authority", lambda *_: {})
    monkeypatch.setattr(ops, "_records", lambda *_, **kwargs: ([record], {}))
    def retry(digest):
        return ops.recent(settings, facades, {"operation_id": str(op), "fingerprint": digest},
                          cleanup=True, connect=lambda: nullcontext(SimpleNamespace(execute=lambda *_: None)))
    with pytest.raises(ops.RecoveryError, match="conflict"):
        retry("0" * 64)
    assert not called
    assert retry(record[2])["items"][0]["work"] == "failed"
    with pytest.raises(ops.RecoveryError, match="conflict"):
        retry(record[2])
    assert called == [attempt]
