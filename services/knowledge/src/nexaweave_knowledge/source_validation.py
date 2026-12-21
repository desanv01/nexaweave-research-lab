"""Validate retained source input before loading PDF runtime dependencies."""
import base64
import hashlib
import re
from unicodedata import category
from uuid import UUID

TEXT_BYTES = 1024 * 1024

def uuid_value(value):
    if type(value) is not str or str(UUID(value)) != value:
        raise ValueError
    return UUID(value)


def text_value(value, *, name=False):
    if (type(value) is not str or not value.strip() or (name and len(value) > 256)
            or any((ord(c) < 32 and (name or c not in "\t\n\r")) or ord(c) == 127
                   or (name and category(c) == "Cc") for c in value)
            or len(value.encode()) > (1024 if name else TEXT_BYTES)):
        raise ValueError


def document_input(payload):
    from nexaweave_storage.document import DOCX, MEDIA

    if (type(payload) is not dict or set(payload) != {"schema_version", "source_revision",
            "source_name", "format", "content", "input_sha256", "media_type"}
            or type(payload["media_type"]) is not str or payload["media_type"] not in MEDIA
            or type(payload["schema_version"]) is not int or payload["schema_version"] != 2):
        raise ValueError
    uuid_value(payload["source_revision"])
    text_value(payload["source_name"], name=True)
    docx = payload["media_type"] == DOCX
    limit = TEXT_BYTES * (2 if docx else 1)
    content = payload["content"]
    if (payload["format"] != ("docx" if docx else "text")
            or type(content) is not str or not content.isascii()
            or not 0 < len(content) <= 4 * ((limit + 2) // 3)):
        raise ValueError
    binary = base64.b64decode(content, validate=True)
    if (not 0 < len(binary) <= limit or base64.b64encode(binary).decode("ascii") != content
            or hashlib.sha256(binary).hexdigest() != payload["input_sha256"]):
        raise ValueError
    return binary


def pdf_input(payload, *, version=1):
    """Validate decoded input and digest before importing any PDF runtime."""
    fields = {"schema_version", "source_revision", "source_name", "format", "content", "input_sha256"}
    if version == 2 and type(payload) is dict and "ocr_language" in payload:
        fields.add("ocr_language")
        if payload["ocr_language"] not in ("eng", "chi_sim", "msa"):
            raise ValueError
    if (type(payload) is not dict or set(payload) != fields
            or type(payload["schema_version"]) is not int or payload["schema_version"] != version
            or type(payload["format"]) is not str or payload["format"] != "pdf"):
        raise ValueError
    uuid_value(payload["source_revision"])
    text_value(payload["source_name"], name=True)
    content = payload["content"]
    if (type(content) is not str or not content.isascii()
            or not 0 < len(content) <= 4 * ((2 * TEXT_BYTES + 2) // 3)
            or type(payload["input_sha256"]) is not str
            or not re.fullmatch(r"[0-9a-f]{64}", payload["input_sha256"])):
        raise ValueError
    binary = base64.b64decode(content, validate=True)
    if (not 0 < len(binary) <= 2 * TEXT_BYTES
            or base64.b64encode(binary).decode("ascii") != content
            or hashlib.sha256(binary).hexdigest() != payload["input_sha256"]
            or b"%PDF-" not in binary[:1024] or not binary.rstrip().endswith(b"%%EOF")):
        raise ValueError
    return binary


def ocr_page_text(value, upload=None):
    """Validate the private OCR envelope before native parsing."""
    if type(value) is dict and value.get("schema_version") == 2 and upload is not None:
        from nexaweave_storage.pdf_ocr import validate_ocr_batch
        return validate_ocr_batch(value, upload)
    if upload is not None and "ocr_language" in upload:
        raise ValueError
    if (type(value) is not dict or set(value) != {"schema_version", "page_count", "page_text", "text_sha256"}
            or type(value["schema_version"]) is not int or value["schema_version"] != 1
            or type(value["page_count"]) is not int or value["page_count"] != 1
            or type(value["page_text"]) is not list or len(value["page_text"]) != 1):
        raise ValueError
    text, = value["page_text"]
    text_value(text)
    raw = text.encode("utf-8")
    if len(raw) > 32768 or value["text_sha256"] != hashlib.sha256(raw).hexdigest():
        raise ValueError
    return text
