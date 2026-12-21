"""Read-only PDF inspection, isolated review protocol and exact-byte page retry."""
import base64
import hashlib
import json
from uuid import uuid4

import pymupdf
import pytest

from app import create_app
from app.config import Config
from app.services.knowledge_read_facade import ReadHostSettings
from app.services.knowledge_reader import KnowledgeReadError
from app.services.knowledge_source_facade import KnowledgeSourceFacade
from app.utils import file_parser, ocr_review, parser_process


def _pdf():
    with pymupdf.open() as raster:
        page = raster.new_page(width=216, height=108)
        page.insert_text((16, 52), "10 AM", fontsize=21)
        image = page.get_pixmap(dpi=200, colorspace=pymupdf.csGRAY)
    with pymupdf.open() as doc:
        doc.new_page()
        doc.new_page().insert_text((32, 60), "Native heading")
        for hidden in ("10 AM", "11 AM", ""):
            page = doc.new_page(width=216, height=108)
            page.insert_image(page.rect, pixmap=image)
            if hidden:
                page.insert_text((16, 52), hidden, fontsize=21, render_mode=3)
        return doc.tobytes(deflate=True)


def _upload():
    binary = _pdf()
    return {"schema_version": 2, "format": "pdf", "source_name": "opening.pdf",
            "source_revision": str(uuid4()), "ocr_language": "eng",
            "content": base64.b64encode(binary).decode(), "input_sha256": hashlib.sha256(binary).hexdigest()}


def test_hidden_layer_independent_pixels_and_refused_or_unreadable(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    binary = _pdf()
    samples_seen = []
    monkeypatch.setattr(file_parser, "_stage_scanned_ocr_data", lambda *_: None)
    def recognize(samples, image, directory, language, *, crop):
        assert image.width == 600 and image.height == 300 and language == "eng"
        assert min(samples) == 0 and max(samples) == 255
        samples_seen.append(hashlib.sha256(samples).digest())
        return "10 AM\n"
    monkeypatch.setattr(file_parser, "_recognize_scanned_samples", recognize)
    entries = [ocr_review.review_page(file_parser, binary, i, "eng", True)["entry"] for i in range(1, 6)]
    assert [row["kind"] for row in entries] == [
        "blank", "text", "mixed", "conflicting_layer", "image_only"]
    assert entries[3]["native_text"].strip() == "11 AM" and entries[3]["ocr_text"] == "10 AM\n"
    assert len(samples_seen) == 3 and len(set(samples_seen)) == 1
    assert ocr_review.review_page(file_parser, binary, 3, "eng", False)["entry"]["kind"] == "refused"
    assert len(samples_seen) == 3
    monkeypatch.setattr(file_parser, "_recognize_scanned_samples", lambda *_, **kwargs: "")
    assert ocr_review.review_page(file_parser, binary, 4, "eng", True)["entry"]["kind"] == "unreadable"
    assert not list(tmp_path.iterdir())


def test_review_worker_rejects_unbound_and_contradictory_replies():
    assert ocr_review._comparison("A 25\nNo B\n" * 2, "A 25\nNo B\n") == "duplicate_layer"
    assert ocr_review._comparison("A 25\nNo B\n" * 2, "A 52\nNo B\n") == "conflicting_layer"
    row = {"page": 1, "kind": "conflicting_layer", "native_text": "10", "ocr_text": "11"}
    result = {"version": 5, "page_count": 1, "input_sha256": "a" * 64, "ocr_language": "eng", "entry": row}
    def decode(value):
        return parser_process._parse_response(json.dumps(value).encode(), file_parser.ParseLimits(),
                                              version=value["version"])
    assert decode(result)["entry"] == row
    for invalid in (dict(result, page_count=True), dict(result, version=6), dict(result, path="private"),
                    dict(result, entry=dict(row, kind="duplicate_layer")), dict(result, input_sha256="a"),
                    dict(result, entry=dict(row, page=2)), dict(result, entry=dict(row, ocr_text="é" * 16384))):
        with pytest.raises(parser_process.ParserProtocolError):
            decode(invalid)


def test_disabled_ocr_worker_still_reviews_native_pages(tmp_path):
    path = tmp_path / "opening.pdf"
    binary = _pdf()
    path.write_bytes(binary)
    def review(page, digest):
        return parser_process.review_page_isolated(path, page=page, input_sha256=digest,
                                                   ocr_language="eng", enabled=False, timeout_seconds=15)
    assert review(2, hashlib.sha256(binary).hexdigest())["entry"]["kind"] == "text"
    with pytest.raises(parser_process.ParserProtocolError):
        review(2, "0" * 64)


def test_protected_review_and_retry_never_invoke_a_mutation(monkeypatch):
    monkeypatch.setenv("NEXAWEAVE_APP_MODE", "research_local")
    monkeypatch.delenv("FLASK_HOST", raising=False)
    monkeypatch.delenv("NEXAWEAVE_ALLOWED_ORIGINS", raising=False)
    monkeypatch.setattr(Config, "SCANNED_PDF_OCR_ENABLED", False)
    scope = {"schema_version": 1, "workspace_id": str(uuid4()), "project_id": str(uuid4()),
             "graph_id": str(uuid4()), "run_id": None, "branch_id": None, "layer": "source"}
    settings = ReadHostSettings("python", "read_bootstrap.py", "0123456789abcdef" * 4,
                                "owner", "display-1", scope, {})
    monkeypatch.setattr(ReadHostSettings, "from_config", classmethod(lambda cls, config: settings))
    facade = KnowledgeSourceFacade(settings)
    calls, workers = [], []
    def context(method, body, deadline):
        assert method == "context" and body == {}
        calls.append(method)
    def review(path, *, page, enabled, input_sha256, ocr_language, timeout_seconds):
        assert not enabled and 0 < timeout_seconds <= 30
        data = path.read_bytes()
        assert hashlib.sha256(data).hexdigest() == input_sha256
        workers.append((page, path))
        return ocr_review.review_page(file_parser, data, page, ocr_language, enabled)
    monkeypatch.setattr(facade, "_call", context)
    monkeypatch.setattr(parser_process, "review_page_isolated", review)
    client = create_app(source_facade=facade).test_client()
    endpoint = "/api/source/review-pdf/display-1"
    headers = {"Authorization": "Bearer " + settings.token}
    upload = _upload()
    assert client.post(endpoint, json=upload).status_code == 401
    assert client.post(endpoint, json=upload, headers={**headers, "Origin": "https://denied.example"}).status_code == 403
    assert client.post(endpoint + "-other", json=upload, headers=headers).status_code == 404
    retry = dict(upload, retry_page=4, review_sha256=upload["input_sha256"])
    for invalid in [dict(upload, retry_page=4), dict(retry, retry_page=True), dict(retry, retry_page=101),
                    dict(retry, review_sha256="0" * 64), dict(retry, content=base64.b64encode(b"%PDF-1.4\n%%EOF").decode())]:
        assert client.post(endpoint, json=invalid, headers=headers).status_code == 400
    assert calls == [] and workers == []
    response = client.post(endpoint, json=upload, headers=headers)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    result = response.json["data"]
    assert result["retained"] is False and result["graph_ingestion_executed"] is False
    assert [p["kind"] for p in result["pages"]] == ["blank", "text", "refused", "refused", "refused"]
    retried = client.post(endpoint, json=retry, headers=headers)
    assert retried.json["data"] == dict(result, pages=[result["pages"][3]])
    assert calls == ["context"] * 4 and [n for n, _ in workers] == [1, 2, 3, 4, 5, 4]
    assert all(not path.parent.exists() for _, path in workers)
    with monkeypatch.context() as injected:
        injected.setattr(facade, "review_pdf", lambda *_: dict(result, retained=True))
        denied = client.post(endpoint, json=upload, headers=headers)
        assert denied.status_code == 503 and "data" not in denied.json
    def revoked(method, body, deadline):
        context(method, body, deadline)
        if len(calls) == 6:
            raise KnowledgeReadError("source_denied")
    monkeypatch.setattr(facade, "_call", revoked)
    response = client.post(endpoint, json=retry, headers=headers)
    assert response.status_code == 403 and "data" not in response.json
    assert not workers[-1][1].parent.exists()
    monkeypatch.setenv("NEXAWEAVE_APP_MODE", "graphiti_readonly")
    assert create_app().test_client().post(endpoint, json=upload, headers=headers).status_code == 404
