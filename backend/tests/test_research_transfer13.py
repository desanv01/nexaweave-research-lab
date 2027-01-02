"""Offline container and request boundaries. No store, driver or application runtime."""
import hashlib
import io
import json
import stat
import struct
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import pytest
from flask import Flask

from app import transfer_api
from app.services import research_package as package


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _container(*, extra=None, mode=stat.S_IFREG | 0o600, codec=ZIP_STORED,
               documents=b"[]", change=None):
    """Write the transport independently of pack. Components are placeholders here."""
    entries = {"documents.json": documents, "graphs.json": b"[]", "history.json": b"{}",
               "legacy.json": b"[]", "project.json": b'{"omissions":[],"scope":"full"}'}
    entries.update(extra or {})
    inventory = [dict(name=name, sha256=_sha(value), size=len(value), version=1)
                 for name, value in sorted(entries.items())]
    manifest = dict(kind="nexaweave_project", version=1, minimum_reader=1,
                    entries=inventory, inventory_sha256=_sha(_canonical(inventory)))
    if change:
        change(manifest)
    output = io.BytesIO()
    with ZipFile(output, "w") as archive:
        for name, value in [("manifest.json", _canonical(manifest)), *sorted(entries.items())]:
            item = ZipInfo(name)
            item.create_system = 3
            item.external_attr = mode << 16
            archive.writestr(item, value, compress_type=codec)
    return output.getvalue()


@pytest.fixture
def components(monkeypatch):
    # The backend-only unit lane has no installed knowledge package. This spy
    # checks that invalid containers are rejected before component dispatch.
    calls = []
    monkeypatch.setattr(package, "validate", lambda data, blobs: calls.append((data, blobs)))
    return calls


def test_transport_preserves_unicode_and_checks_external_pin(components):
    raw = _container(documents=_canonical(["图书馆 😀"]))
    with pytest.raises(ValueError):
        package.unpack(raw, "0" * 64)
    assert not components
    data, blobs, summary = package.unpack(raw, _sha(raw))
    assert components == [(data, blobs)]
    assert data["documents"] == ["图书馆 😀"] and not blobs
    assert summary["sha256"] == _sha(raw) and summary["bytes"] == len(raw)


@pytest.mark.parametrize("options", [
    {"extra": {"../project.json": b"x"}},
    {"extra": {"/originals/a": b"x"}},
    {"extra": {"originals/x:stream": b"x"}},
    {"extra": {"originals/..\\x": b"x"}},
    {"extra": {"originals/a": b"x", "originals/A": b"x"}},
    {"extra": {"history/a.zip": b"x"}},
    {"extra": {"worker.json": b"{}"}},
    {"mode": stat.S_IFLNK | 0o600},
    {"codec": ZIP_DEFLATED},
    {"documents": b'[{"id":1,"id":2}]'},
    {"documents": b"[NaN]"},
    {"documents": b"[ ]"},
    {"change": lambda m: m.update(minimum_reader=2)},
    {"change": lambda m: m.update(version=True)},
    {"change": lambda m: m.update(inventory_sha256="0" * 64)},
    {"change": lambda m: m.update(extra="unrecognized")},
])
def test_reject_unsafe_outer_format_even_with_matching_pin(components, options):
    raw = _container(**options)
    with pytest.raises(ValueError):
        package.unpack(raw, _sha(raw))
    assert not components


@pytest.mark.parametrize("change", [
    lambda spec: spec.update(size=3), lambda spec: spec.update(sha256="0" * 64),
    lambda spec: spec.update(version=2), lambda spec: spec.update(name="documents2.json"),
])
def test_check_actual_member_against_recomputed_inventory(components, change):
    def replace(manifest):
        change(manifest["entries"][0])
        manifest["inventory_sha256"] = _sha(_canonical(manifest["entries"]))

    raw = _container(change=replace)
    with pytest.raises(ValueError):
        package.unpack(raw, _sha(raw))
    assert not components


def test_refuse_header_disagreement_encryption_aliasing_and_truncation(components):
    raw = _container()
    central = struct.unpack_from("<I", raw, len(raw) - 6)[0]
    encrypted = bytearray(raw)
    encrypted[6] |= 1
    encrypted[central + 8] |= 1
    for changed in (raw[:-1], raw + b"tail", b"stub" + raw, bytes(encrypted),
                    raw.replace(b"manifest.json", b"Manifest.json", 1),
                    raw.replace(b"graphs.json", b"legacy.json")):
        with pytest.raises(ValueError):
            package.unpack(changed, _sha(changed))
    assert not components


@pytest.mark.parametrize("limit", ["MAX_COUNT", "MAX_SIZE", "MAX_MANIFEST", "MAX_ENTRY"])
def test_reject_before_dispatch_when_any_bound_exceeded(components, monkeypatch, limit):
    raw = _container()
    monkeypatch.setattr(package, limit, 1)
    with pytest.raises(ValueError):
        package.unpack(raw)
    assert not components


@pytest.mark.parametrize("value", [
    {"api-key": "example"}, {"access_token": "example"}, {"LLM_API_KEY": "example"},
    {"nested": [{"notes": "Bearer example-token-1234"}]},
    {"notes": "postgresql://person:example@localhost/database"},
    {"notes": "-----BEGIN PRIVATE KEY-----"},
])
def test_secret_refusal_has_no_input_echo(value):
    with pytest.raises(ValueError, match="^invalid_bundle$"):
        package.safe(value)


def test_recovery_reader_rejects_writes_before_service_dispatch(monkeypatch):
    app = Flask(__name__)
    transfer_api.register_transfer_routes(app, SimpleNamespace(display_graph_id="owned"))
    monkeypatch.setenv("NEXAWEAVE_RECOVERY_READER_OWNER", "migration")
    monkeypatch.setattr(transfer_api, "service", lambda *a, **k: pytest.fail("unexpected dispatch"))
    client = app.test_client()
    for action in ("resume", "cancel", "export", "unknown"):
        res = client.post("/api/transfer/" + action + "/owned", json={"operation_id": "owned"})
        assert res.status_code == 403 and res.json["error"]["code"] == "forbidden"
    res = client.post("/api/transfer/restore/owned/" + "f"*64, data=b"bytes", content_type="application/zip")
    assert res.status_code == 403
    assert client.post("/api/transfer/open/other", json={}).status_code == 404


def test_wrong_anchor_bad_pins_and_forged_actions_never_dispatch(monkeypatch):
    app = Flask(__name__)
    transfer_api.register_transfer_routes(app, SimpleNamespace(display_graph_id="owned"))
    calls = []

    def unexpected(*args, **kwargs):
        calls.append(True)
        pytest.fail("an invalid request reached an operator")

    monkeypatch.setattr(transfer_api, "unpack", unexpected)
    # Unsupported operations may acquire the service context, but must never
    # reach an execution method.
    from contextlib import nullcontext
    ops = SimpleNamespace(operation=unexpected, stage=unexpected, export=unexpected, catalog=unexpected)
    monkeypatch.setattr(transfer_api, "service", lambda settings: nullcontext(ops))
    client = app.test_client()
    prefix = "/api/transfer/"
    for path in ("catalog/other", "catalog/owned?path=file", "launch/owned", "start/owned",
                 "resume/owned", "open/owned", "reexport/owned", "export/owned"):
        response = client.post(prefix + path, json={"operation_id": "foreign", "path": "/private"})
        assert response.status_code in (400, 404) and b"/private" not in response.data
    for expected in (None, False, "x" * 64, "a" * 63, "0" * 65):
        response = client.post(prefix + "export/owned", json={"revision": 1, "selection": None, "expected": expected})
        assert response.status_code == 400
    for path in ("restore/owned", "restore/owned/wrong", "inspect/other"):
        response = client.post(prefix + path, data=b"zip", content_type="application/zip")
        assert response.status_code in (400, 404)
    assert not calls


def test_inspection_not_confused_with_corruption_or_restore(monkeypatch):
    app = Flask(__name__)
    transfer_api.register_transfer_routes(app, SimpleNamespace(display_graph_id="owned"))
    monkeypatch.setattr(transfer_api, "service", lambda *a, **k: pytest.fail("unexpected store"))
    client = app.test_client()

    def inspect():
        return client.post("/api/transfer/inspect/owned", data=b"zip", content_type="application/zip")

    assert inspect().json["error"]["code"] == "invalid_bundle"
    def unavailable(raw):
        raise OSError("private path")

    monkeypatch.setattr(transfer_api, "unpack", unavailable)
    result = inspect()
    assert result.status_code == 503
    assert result.json == {"success": False, "error": {"code": "inspection_unavailable"}}


def test_inspection_projects_only_abbreviated_history_exclusions_without_store(components, monkeypatch):
    # V1 bytes are unchanged. This transport fixture isolates the response
    # contract from the history recomputation exercised in test_portable_history.
    omitted = [
        dict(table="mf_report.plans", owner_id="12345678-1234-1234-1234-12345678abcd",
             state="failed", reason="no_completed_output"),
        dict(table="mf_native_execution.runs", owner_id="23456789-1234-1234-1234-12345678bcde",
             state="completed", reason="no_recording_seal"),
        dict(table="mf_report.plans", owner_id="12345678-4321-1234-1234-12345678abcd",
             state="failed", reason="no_completed_output"),
    ]
    raw = _container(extra={
        "project.json": _canonical({"scope": "full", "omissions": ["incomplete_history"]}),
        "history.json": _canonical({"omissions": omitted}),
    })
    app = Flask(__name__)
    transfer_api.register_transfer_routes(app, SimpleNamespace(display_graph_id="owned"))
    monkeypatch.setattr(transfer_api, "service", lambda *a, **k: pytest.fail("unexpected store"))
    response = app.test_client().post("/api/transfer/inspect/owned", data=raw, content_type="application/zip")
    assert response.status_code == 200
    result = response.json["data"]
    assert result["sha256"] == _sha(raw) and result["version"] == 1
    assert result["omission_groups"] == [
        dict(table="mf_report.plans", state="failed", reason="no_completed_output",
             short_ids=["12345678abcd", "12345678abcd"]),
        dict(table="mf_native_execution.runs", state="completed", reason="no_recording_seal",
             short_ids=["23456789bcde"]),
    ]
    assert all(row["owner_id"].encode() not in response.data for row in omitted)
    assert components[0][0]["history"]["omissions"] == omitted
    assert "omission_groups" not in package.unpack(_container())[2]
    measured = _container(extra={"history.json": _canonical({"omissions": [], "origin": [{}]})})
    assert package.unpack(measured)[2]["omission_groups"] == []
    broader = _container(extra={
        "project.json": _canonical({"scope": "full", "omissions": ["incomplete_history"]}),
        "history.json": _canonical({"omissions": [], "origin": [{}]}),
    })
    assert "omission_groups" not in package.unpack(broader)[2]
