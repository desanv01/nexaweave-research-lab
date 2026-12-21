"""Protected original-file admissions and private child reply validation."""
import base64
import hashlib
import json
from uuid import uuid4

import pytest

from app.services.knowledge_source_client import (
    DOCX_MEDIA, TEXT_BYTES, declarations, document_blocks, encoded, original_result,
)
from test_source_library_api import host, scope


def _upload(raw, media="text/plain"):
    return {"schema_version": 2, "source_name": "Document title", "source_revision": str(uuid4()),
            "format": "docx" if media == DOCX_MEDIA else "text", "media_type": media,
            "content": base64.b64encode(raw).decode("ascii"),
            "input_sha256": hashlib.sha256(raw).hexdigest()}


def _reply(payload):
    raw = base64.b64decode(payload["content"])
    text = raw.decode("utf-8-sig")
    revision = payload["source_revision"]
    source = dict(project_id=scope()["project_id"], source_revision=revision,
        source_name=payload["source_name"], text_sha256=hashlib.sha256(text.encode()).hexdigest(),
        byte_length=len(text.encode()), codepoint_length=len(text), recorded_at="2026-12-21T00:00:00+00:00")
    binary = dict(contract_version=2, project_id=scope()["project_id"], source_revision=revision,
        media_type=payload["media_type"], byte_length=len(raw), sha256=payload["input_sha256"])
    passages = [dict(p, page=None, excerpt_sha256=hashlib.sha256(
        text[p["start"]:p["end"]].encode()).hexdigest()) for p in declarations(revision, text)]
    extraction = dict(format="text", input_hash_verified=True, input_sha256=payload["input_sha256"],
        input_digest_persisted=True, blocks_persisted=False, original_document_verified=True,
        binary_persistently_bound=True, ocr_performed=False, page_layout="unknown", semantic_quality="unknown")
    return dict(schema_version=2, binary_retained=True, graph_ingestion_executed=False, source=source,
        offset_unit="unicode_codepoint", text=text, extraction=extraction, binary=binary, passages=passages)


def test_protected_receipt_matches_whole_lines_and_legacy_cut_only():
    from app.services.knowledge_source_client import document_receipt, KnowledgeTransportFailure
    text = '猫' * 10920 + '\n' + 'A complete final record.'
    request = _upload(text.encode())
    reply = _reply(request)
    document_receipt(reply, scope(), request, private=True)
    old = reply["passages"]
    current = declarations(request["source_revision"], text, group_blocks=True)
    assert current[0]["end"] == text.index('\n') + 1 < old[0]["end"]
    reply["passages"] = [dict(p, page=None, excerpt_sha256=hashlib.sha256(
        text[p["start"]:p["end"]].encode()).hexdigest()) for p in current]
    document_receipt(reply, scope(), request, private=True)
    reply["passages"][1] = old[1]
    with pytest.raises(KnowledgeTransportFailure):
        document_receipt(reply, scope(), request, private=True)


@pytest.mark.parametrize("media", ["text/plain", "text/markdown"])
def test_original_upload_and_protected_read_preserve_bom_and_crlf(host, media):
    http, child, headers, _ = host
    raw = "\ufeff# 😀\r\n* 猫".encode()
    payload = _upload(raw, media)
    reply = _reply(payload)
    base = {key: reply[key] for key in ("schema_version", "binary_retained",
                                       "graph_ingestion_executed", "source", "binary")}
    previous = child.call

    def call(frame):
        request = json.loads(frame)
        method = request["method"]
        if method == "context":
            return previous(frame)
        child.calls.append(request)
        result = {"retain_document": reply, "binary_metadata": base,
                  "binary_read": dict(base, content_base64=payload["content"])}[method]
        return encoded(dict(version=1, request_id=request["request_id"], ok=True, result=result))

    child.call = call
    url = "/api/source/retain-original/display-1"
    assert http.post(url, json=payload).status_code == 401
    response = http.post(url, json=payload, headers=headers)
    assert response.status_code == 200
    assert [entry["method"] for entry in child.calls] == ["context", "retain_document"]
    data = response.json["data"]
    assert "text" not in data and data["binary"]["byte_length"] == len(raw)
    assert data["source"]["byte_length"] == len(raw) - 3
    assert data["binary"]["sha256"] != data["source"]["text_sha256"]
    for endpoint in ("original-metadata", "original"):
        path = f'/api/source/{endpoint}/display-1/{payload["source_revision"]}'
        read = http.get(path, headers=headers)
        assert read.status_code == 200 and read.headers["Cache-Control"] == "no-store"
        value = read.json["data"]
        if endpoint == "original":
            assert base64.b64decode(value.pop("content_base64")) == raw
        assert value == base
    reply["passages"][0]["excerpt_sha256"] = "0" * 64
    assert http.post(url, json=payload, headers=headers).json["error"]["code"] == "outcome_unknown"


def test_document_rejects_noncanonical_and_oversize_uploads_before_child(host):
    http, child, headers, _ = host
    valid = _upload(b"a")
    for payload in (_upload(b"\xff"), _upload(b"\xef\xbb\xbf"), _upload(b"one\0two"),
                    _upload(b"x" * (TEXT_BYTES + 1)), _upload(b"x" * (TEXT_BYTES * 2 + 1), DOCX_MEDIA),
                    dict(valid, media_type="text/html"), dict(valid, schema_version=1),
                    dict(valid, format="docx"), dict(valid, input_sha256="0" * 64),
                    dict(valid, content="YR=="), dict(valid, blocks=[])):
        response = http.post("/api/source/retain-original/display-1", json=payload, headers=headers)
        assert response.status_code == 400
    assert child.calls == []


def test_rollback_switch_closes_new_writes_but_keeps_existing_readers(monkeypatch):
    from flask import Flask
    from types import SimpleNamespace
    from app.source_library_api import register_source_routes
    from app.services.knowledge_reader import KnowledgeReadError

    calls = []

    class Facade:
        def execute(self, method, graph, payload):
            calls.append(method)
            raise KnowledgeReadError("not_found")

    monkeypatch.setenv("NEXAWEAVE_DOCUMENT_ORIGINALS_ENABLED", "0")
    app = Flask(__name__)
    register_source_routes(app, SimpleNamespace(display_graph_id="display-1"), source_facade=Facade())
    client = app.test_client()
    payload = _upload(b"hello")
    assert client.post("/api/source/retain-original/display-1", json=payload).status_code == 503
    assert client.get("/api/source/original/display-1/" + payload["source_revision"]).status_code == 404
    assert calls == ["binary_read"]


def test_docx_map_refuses_unexplained_gaps_and_wrong_coordinates():
    source = {"source_revision": str(uuid4()), "codepoint_length": 4}
    paragraph = dict(kind="paragraph", ordinal=0, start=0, end=1, table=None, row=None,
                     cell=None, grid_span=1, vertical_merge=None, empty=False)
    cell = dict(paragraph, kind="table_cell", ordinal=1, start=3, end=4, table=0, row=0, cell=0)
    assert len(document_blocks(source, [paragraph, cell], "A\n\n猫")) == 2
    for change in ({"start": 2}, {"cell": 1}, {"table": 1}, {"grid_span": False}, {"ordinal": True}):
        with pytest.raises(ValueError):
            document_blocks(source, [paragraph, dict(cell, **change)])
    with pytest.raises(ValueError):
        document_blocks(source, [paragraph, cell], "AXX猫")


def test_protected_docx_grouping_is_identical_with_or_without_private_text():
    text = "\n\n".join(["😀" * 62] * 1023 + ["字" * 64])
    source = {"source_revision": str(uuid4()), "codepoint_length": len(text)}
    blocks = [dict(kind="paragraph", ordinal=i, start=i * 64,
                   end=i * 64 + (62 if i < 1023 else 64), table=None, row=None,
                   cell=None, grid_span=1, vertical_merge=None, empty=False) for i in range(1024)]
    expected = document_blocks(source, blocks, text)
    assert len(expected) == 8 and expected == document_blocks(source, blocks)
    assert expected[0]["end"] == 8190 and expected[-1]["end"] == 65536
    with pytest.raises(ValueError):
        declarations(source["source_revision"], text, blocks)
    blocks[257]["ordinal"] = 258
    with pytest.raises(ValueError):
        document_blocks(source, blocks)


def test_read_rejects_changed_bytes_even_if_original_digest_was_replaced():
    payload = _upload(b"good")
    reply = _reply(payload)
    base = {key: reply[key] for key in ("schema_version", "binary_retained",
                                       "graph_ingestion_executed", "source", "binary")}
    base["content_base64"] = base64.b64encode(b"evil").decode()
    base["binary"]["sha256"] = hashlib.sha256(b"evil").hexdigest()
    with pytest.raises(ValueError):
        original_result("binary_read", base, scope(), {"source_revision": payload["source_revision"]})
