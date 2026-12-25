"""OCR protocol, bounded raster and original-receipt controls. No trained data required."""
import base64
import hashlib
import json
from pathlib import Path
import time
from types import SimpleNamespace
from uuid import uuid4

import pymupdf
import pytest

from app.config import Config
from app.services.knowledge_reader import KnowledgeReadError
from app.services.knowledge_source_client import pdf_upload, validate_pdf_analysis
from app.services.knowledge_source_facade import KnowledgeSourceFacade
from app.utils import file_parser, parser_process
from app.utils.ocr_contract import check_analysis, check_recognition, validate_ocr_batch


def _payload(language="msa"):
    binary = b"%PDF-1.4\n%%EOF"
    return binary, {"source_name": "mixed.pdf", "schema_version": 2, "format": "pdf",
                    "ocr_language": language, "source_revision": str(uuid4()),
                    "input_sha256": hashlib.sha256(binary).hexdigest(),
                    "content": base64.b64encode(binary).decode()}


@pytest.mark.parametrize("language", ["eng", "chi_sim", "msa"])
def test_verified_language_profile_and_private_request_shape(language, tmp_path):
    binary, payload = _payload(language)
    assert pdf_upload(payload, version=2) == binary
    selected = json.loads(parser_process._request_bytes(
        tmp_path / "input.pdf", file_parser.ParseLimits(), version=4, ocr_language=language, page=2))
    assert selected.get("ocr_language", "eng") == language and selected["page"] == 2
    assert len(file_parser._SCANNED_OCR_ASSETS[language][1]) == 64
    with pytest.raises(ValueError):
        pdf_upload(dict(payload, schema_version=1))


@pytest.mark.parametrize("language", ["", None, "eng+msa", "fra", "../eng", [], 1])
def test_invalid_language_refused_before_worker(language, tmp_path):
    _, payload = _payload(language)
    with pytest.raises(ValueError):
        pdf_upload(payload, version=2)
    with pytest.raises(parser_process.ParserFailedError):
        parser_process.extract_scanned_pdf_pages_isolated(tmp_path / "input.pdf", ocr_language=language)


def test_owned_page_protocol_rechecks_location_hash_language_and_exact_text():
    _, upload = _payload()
    reading = {"page_count": 2, "page": 2, "language": "msa", "input_sha256": upload["input_sha256"],
               "regions": [{"box": [0, 200, 600, 500], "crop": [0, 0, 600, 300], "text": "Dibuka\n"}]}
    batch = {"schema_version": 2, "readings": [reading]}
    validate_ocr_batch(batch, upload)
    def decode(data):
        return parser_process._parse_response(json.dumps(dict(data, version=4)).encode(),
                                              file_parser.ParseLimits(), version=4)
    assert decode(reading) == reading
    for invalid in (dict(reading, page=True), dict(reading, language="eng+msa"), dict(reading, regions=[]),
                    dict(reading, regions=[dict(reading["regions"][0], text="é" * 16385)])):
        with pytest.raises(parser_process.ParserProtocolError):
            decode(invalid)
    analysis = {"ocr_profile": {"language": "msa", "dpi": 200, "engine": "PyMuPDF 1.26.7 / Tesseract",
                                "data_sha256": file_parser._SCANNED_OCR_ASSETS["msa"][1]},
                "page_analysis": [
                    {"page": 1, "kind": "blank", "layout": "ordinary", "rotation": 0, "regions": []},
                    {"page": 2, "kind": "mixed", "layout": "ordinary", "rotation": 0,
                     "regions": [{"box": [0, 200, 600, 500], "crop": [0, 0, 600, 300], "start": 2, "end": 9}]}]}
    extraction = dict(analysis, page_count=2, page_text=["", "名\nDibuka\n"],
                      ocr_performed=True, input_sha256=upload["input_sha256"])
    check_analysis(extraction, upload)
    check_recognition(extraction, batch)
    with pytest.raises(ValueError):
        validate_pdf_analysis(dict(analysis, ocr_profile=dict(analysis["ocr_profile"], data_sha256="0" * 64)))
    with pytest.raises(ValueError):
        check_recognition(dict(extraction, page_text=["", "名\nDitutu\n"]), batch)


def test_chinese_margin_crop_and_fragment_reconstruction():
    crop = [0, 0, 100, 100]
    data = bytearray(b"\xff" * 10000)
    data[5050] = 0
    samples, width, height = file_parser._crop_white_scan_margin(bytes(data), 100, 100, crop)
    assert crop == [30, 30, 71, 71] and (width, height) == (41, 41)
    assert samples[20 * 41 + 20] == 0
    page = SimpleNamespace(rect=SimpleNamespace(width=100, height=100),
                           get_text=lambda _: [(0, 3, 12, 15, "图", 0, 0, 0), (12, 3, 24, 15, "书", 0, 1, 0)])
    assert file_parser._scanned_chinese_lines(page, "图\n书\n") == "图书\n"
    assert file_parser._scanned_chinese_lines(page, "图\n雪\n") == "图\n雪\n"


def test_mixed_scan_recovers_only_one_unambiguous_gap():
    words = [(0, 2, 32, 16, "Book", 0, 0, 0), (34, 2, 60, 16, "desk", 0, 0, 1),
             (0, 83, 40, 96, "Buku", 1, 0, 0)]
    page = SimpleNamespace(rect=SimpleNamespace(width=100, height=100), get_text=lambda _: words)
    text = file_parser._scanned_chinese_lines(page, "Book desk\nBuku\n")
    assert text == "Book desk\nBuku\n"
    bands = [(0, 20), (40, 60), (80, 100)]
    data = bytearray(b"\xff" * 10000)
    for y in range(40, 60):
        data[y * 100 + 30] = 0

    def read(strip, width, height):
        assert (width, height) == (41, 60)
        assert strip.count(0) == 20
        return "还书处\n"

    args = (page, text, bytes(data), 100, 100, bands)
    assert file_parser._recover_scan_line(*args, read) == "Book desk\n还书处\nBuku\n"
    for invalid in ("", "A\nB"):
        with pytest.raises(file_parser.UnreadableScanError):
            file_parser._recover_scan_line(*args, lambda *_: invalid)
    words.pop()
    with pytest.raises(file_parser.UnreadableScanError):
        file_parser._recover_scan_line(*args, read)


def test_mixed_render_only_recognizes_uncovered_pixels(monkeypatch, tmp_path):
    with pymupdf.open() as doc:
        page = doc.new_page(width=216, height=216)
        page.insert_text((20, 35), "Heading")
        image = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 600, 300), False)
        image.clear_with(255)
        page.insert_image(pymupdf.Rect(0, 72, 216, 180), pixmap=image)
        binary = doc.tobytes(deflate=True)
    source = tmp_path / "mixed.pdf"
    source.write_bytes(binary)
    assert file_parser.FileParser.extract_text(source) == ""
    monkeypatch.setattr(file_parser, "_stage_scanned_ocr_data", lambda directory, language: None)
    def fake(samples, image, tessdata, language, *, crop):
        assert language == "msa" and len(samples) == 600 * 300
        return "Isnin\n"
    monkeypatch.setattr(file_parser, "_recognize_scanned_samples", fake)
    result = file_parser._recognize_pdf(binary, file_parser.ParseLimits(), "msa", page_number=1)
    assert result["regions"] == [{"box": [0, 200, 600, 500], "crop": [0, 0, 600, 300], "text": "Isnin\n"}]
    assert file_parser._recognize_pdf(binary, file_parser.ParseLimits(), "msa") == "Heading\n\nIsnin\n"


def test_failure_on_second_target_never_sends_first_result(monkeypatch):
    binary, payload = _payload()
    calls, workers = [], []
    def transport(method, body, deadline):
        calls.append(method)
        return {"kind": "ocr_required", "targets": [2, 4], "page_count": 4}
    def worker(path, **kwargs):
        workers.append(Path(path))
        assert kwargs["ocr_language"] == "msa" and 0 < kwargs["timeout_seconds"] <= 30
        assert path.read_bytes() == binary
        if kwargs["page"] == 4:
            raise parser_process.ParserTimeoutError()
        return {"regions": [{"text": "Page 2"}]}
    monkeypatch.setattr(Config, "SCANNED_PDF_OCR_ENABLED", True)
    monkeypatch.setattr(parser_process, "extract_pdf_regions_isolated", worker)
    with pytest.raises(KnowledgeReadError):
        KnowledgeSourceFacade._retain_original(SimpleNamespace(_call=transport),
                                               payload, binary, time.monotonic() + 60)
    assert calls == ["retain_pdf_binary_probe"] and len(workers) == 2
    assert all(not path.parent.exists() for path in workers)


@pytest.mark.parametrize("angle", [0, 90, 180, 270])
def test_mounted_image_turns_are_undone_before_ocr(angle, monkeypatch, tmp_path):
    with pymupdf.open() as doc:
        width, height = (108, 216) if angle in (90, 270) else (216, 108)
        page = doc.new_page(width=width, height=height)
        image = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 600, 300), False)
        image.clear_with(255)
        image.set_rect(pymupdf.IRect(20, 30, 80, 90), (0,))
        page.insert_image(page.rect, pixmap=image, rotate=angle)
        def recognize(samples, raster, directory, language, *, crop):
            assert raster.width == 600 and raster.height == 300
            assert samples[60 * 600 + 50] == 0 and samples[60 * 600 + 550] == 255
            return "Notice"
        monkeypatch.setattr(file_parser, "_recognize_scanned_samples", recognize)
        reading, = file_parser._recognize_page(page, "eng", tmp_path)
        assert reading["crop"] == reading["box"] == [0, 0, width * 25 // 9, height * 25 // 9]


def test_visible_heading_needs_a_white_underlying_band(monkeypatch, tmp_path):
    with pymupdf.open() as doc:
        for obscured in (False, True):
            page = doc.new_page(width=216, height=108)
            image = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 600, 300), False)
            image.clear_with(255)
            image.set_rect(pymupdf.IRect(50, 150, 200, 190), (0,))
            if obscured:
                image.set_rect(pymupdf.IRect(50, 35, 100, 50), (0,))
            page.insert_image(page.rect, stream=image.tobytes("png"))
            page.insert_text((14, 20), "Heading")
        def recognize(samples, raster, directory, language, *, crop):
            assert raster.height < 250 and min(samples) == 0
            return "Report"
        monkeypatch.setattr(file_parser, "_recognize_scanned_samples", recognize)
        reading, = file_parser._recognize_page(doc[0], "eng", tmp_path)
        assert reading["crop"][1] > 50
        with pytest.raises(file_parser.UnsupportedDocumentError):
            file_parser._recognize_page(doc[1], "eng", tmp_path)


def test_unsupported_scripts_and_fragmented_marks_do_not_make_evidence():
    assert not file_parser._readable_ocr("A\n.\nb\nQ\n/\nH\n|\nZ", "eng")
    assert not file_parser._readable_ocr("Hello Привет", "eng")
    assert not file_parser._readable_ocr("AB\u202eCD", "msa")
    assert file_parser._readable_ocr("图书馆 12", "chi_sim")
