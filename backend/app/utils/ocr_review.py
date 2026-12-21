"""Noncommitting PDF inspection. Native imports belong to the isolated child only."""
import hashlib
from pathlib import Path
import re
import tempfile
import time


def request_bytes(payload):
    from ..services.knowledge_source_client import pdf_upload
    if type(payload) is not dict:
        raise ValueError
    upload = payload.copy()
    if "retry_page" in upload or "review_sha256" in upload:
        page = upload.pop("retry_page", None)
        digest = upload.pop("review_sha256", None)
        if (type(page) is not int or not 1 <= page <= 100
                or type(digest) is not str or digest != upload.get("input_sha256")):
            raise ValueError
    return pdf_upload(upload, version=2)


def _text_bytes(value):
    if (type(value) is not str or any((ord(c) < 32 and c not in "\t\r\n") or ord(c) == 127
                                      for c in value)):
        raise ValueError
    return len(value.encode())


def _comparison(native, pixels):
    # Preserve case, punctuation, sign, number, and word boundaries.
    def tokens(value):
        return re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", value).split()
    source, reading = tokens(native), tokens(pixels)
    if source == reading:
        return "mixed"
    if reading and len(source) % len(reading) == 0 and source == reading * (len(source) // len(reading)):
        return "duplicate_layer"
    return "conflicting_layer"


def _entry_bytes(entry, enabled):
    if (type(entry) is not dict or set(entry) != {"page", "kind", "native_text", "ocr_text"}
            or type(entry["page"]) is not int or not 1 <= entry["page"] <= 100):
        raise ValueError
    kind = entry["kind"]
    native, pixels = entry["native_text"], entry["ocr_text"]
    size = _text_bytes(native) + _text_bytes(pixels)
    if size > 32768 or (pixels and (not enabled or not pixels.strip() or "\ufffd" in pixels)):
        raise ValueError
    if kind in ("refused", "unreadable"):
        if pixels:
            raise ValueError
    elif "\ufffd" in native:
        raise ValueError
    elif not pixels:
        if kind != ("text" if native.strip() else "blank"):
            raise ValueError
    elif not native.strip():
        if kind != "image_only":
            raise ValueError
    elif kind not in ("mixed", _comparison(native, pixels)):
        raise ValueError
    return size


def validate_worker_reply(result, enabled):
    if (type(result) is not dict or set(result) != {"page_count", "input_sha256", "ocr_language", "entry"}
            or type(result["page_count"]) is not int or not 1 <= result["page_count"] <= 100
            or type(result["input_sha256"]) is not str or not re.fullmatch("[a-f0-9]{64}", result["input_sha256"])
            or result["ocr_language"] not in ("eng", "chi_sim", "msa")):
        raise ValueError
    _entry_bytes(result["entry"], enabled)
    if result["entry"]["page"] > result["page_count"]:
        raise ValueError


def validate_result(data, payload, enabled):
    if (type(data) is not dict or set(data) != {"schema_version", "source_revision", "input_sha256",
            "ocr_language", "page_count", "retained", "graph_ingestion_executed", "pages"}
            or type(data["schema_version"]) is not int or data["schema_version"] != 1
            or data["source_revision"] != payload["source_revision"]
            or data["input_sha256"] != payload["input_sha256"]
            or data["ocr_language"] != payload.get("ocr_language", "eng")
            or data["retained"] is not False or data["graph_ingestion_executed"] is not False
            or type(data["page_count"]) is not int or not 1 <= data["page_count"] <= 100
            or type(data["pages"]) is not list):
        raise ValueError
    count = data["page_count"]
    expected = [payload["retry_page"]] if "retry_page" in payload else range(1, count + 1)
    size = 0
    for entry, page in zip(data["pages"], expected, strict=True):
        size += _entry_bytes(entry, enabled)
        if entry["page"] != page or page > count or size > 1024 * 1024:
            raise ValueError
    return data


def review_file(path, upload, enabled, deadline):
    from .parser_process import review_page_isolated, ParserProtocolError, ParserTimeoutError
    from .file_parser import ParseLimitError

    digest = upload["input_sha256"]
    language = upload.get("ocr_language", "eng")
    page = upload.get("retry_page", 1)
    count, size = None, 0
    entries = []
    stop = min(deadline, time.monotonic() + 30)
    while count is None or page <= count:
        remaining = stop - time.monotonic()
        if remaining <= 0:
            raise ParserTimeoutError()
        reply = review_page_isolated(path, page=page, input_sha256=digest, ocr_language=language,
                                     enabled=enabled, timeout_seconds=remaining)
        if count is not None and count != reply["page_count"]:
            raise ParserProtocolError()
        count = reply["page_count"]
        size += _entry_bytes(reply["entry"], enabled)
        if size > 1024 * 1024:
            raise ParseLimitError()
        entries.append(reply["entry"])
        if "retry_page" in upload:
            break
        page += 1
    result = {"schema_version": 1, "source_revision": upload["source_revision"], "input_sha256": digest,
              "ocr_language": language, "page_count": count, "retained": False,
              "graph_ingestion_executed": False, "pages": entries}
    return validate_result(result, upload, enabled)


def _inspect(parser, page, entry, language, enabled):
    native = page.get_text()
    if _text_bytes(native) > 32768:
        return
    entry["native_text"] = native
    if "\ufffd" in native:
        entry["kind"] = "unreadable"
        return
    images = page.get_image_info()
    if not images:
        if ((not native.strip() and page.get_drawings())
                or (native.strip() and any(kind == "ignore-text" for kind, _ in page.get_bboxlog()))):
            return
        entry["kind"] = "text" if native.strip() else "blank"
        return
    if not enabled or len(images) > 8:
        return

    overlays = any(kind == "ignore-text" for kind, _ in page.get_bboxlog())
    with tempfile.TemporaryDirectory(prefix="ocr-review-", dir=Path.cwd()) as directory:
        tessdata = Path(directory)
        parser._stage_scanned_ocr_data(tessdata, language)
        try:
            readings = parser._recognize_page(page, language, tessdata, review=True)
        except parser.UnreadableScanError:
            entry["kind"] = "unreadable"
            return
    recognized = "\n".join(region["text"] for region in readings)
    if _text_bytes(native) + _text_bytes(recognized) > 32768:
        return
    entry["ocr_text"] = recognized
    entry["kind"] = (_comparison(native, recognized) if overlays
                     else "mixed" if native.strip() else "image_only")


def review_page(parser, data, number, language, enabled):
    """Only the fixed parser worker calls this native entry point in production."""
    import pymupdf
    if (pymupdf.VersionBind != "1.26.7" or language not in parser._SCANNED_OCR_ASSETS
            or not 0 < len(data) <= 2 * 1024 * 1024 or b"%PDF-" not in data[:1024]
            or not data.rstrip().endswith(b"%%EOF")):
        raise parser.UnsupportedDocumentError()
    with pymupdf.open(stream=data, filetype="pdf") as document:
        if document.needs_pass or document.is_encrypted or document.is_repaired:
            raise parser.MalformedDocumentError()
        count = len(document)
        if not 1 <= count <= 100:
            raise parser.ParseLimitError()
        if not 1 <= number <= count:
            raise parser.InvalidSourceError()
        entry = {"page": number, "kind": "refused", "native_text": "", "ocr_text": ""}
        try:
            _inspect(parser, document[number - 1], entry, language, enabled)
        except (ValueError, RuntimeError, OSError):
            # Never pass native diagnostics, asset paths or a partial reading.
            entry.update(kind="refused", ocr_text="")
        if document.is_repaired:
            raise parser.MalformedDocumentError()
        return {"input_sha256": hashlib.sha256(data).hexdigest(), "page_count": count,
                "ocr_language": language, "entry": entry}
