"""Bounded transient textual PDF extraction; native import only on explicit use.

This module does not retain original documents, render pages or perform OCR.
The caller must run extraction in the fixed owned source child after admission.
"""
from dataclasses import dataclass
import hashlib
import json
from uuid import UUID, uuid5

from .pdf_layout import layout_text
from .pdf_ocr import classify, merge_regions, profile, validate_ocr_batch

MAX_INPUT_BYTES = 2 * 1024 * 1024
MAX_TEXT_BYTES = 1024 * 1024
MAX_PAGE_BYTES = 32768
MAX_PAGES = 100


class PdfError(ValueError):
    def __init__(self, code="invalid_request"):
        self.code = code
        super().__init__(code)


class PdfAllBlank(PdfError):
    """An intact PDF whose ordinary extraction found no nonblank page."""

    def __init__(self, page_count):
        super().__init__()
        self.page_count = page_count


class PdfNeedsOCR(PdfError):
    """A complete physical inventory found unresolved image regions."""

    def __init__(self, count, targets, legacy):
        super().__init__()
        self.page_count, self.targets, self.legacy = count, targets, legacy


@dataclass(frozen=True)
class PdfExtraction:
    text: str
    pages: tuple[dict, ...]
    page_count: int
    empty_page_count: int
    layout_applied: bool = False
    analysis: dict | None = None

    def declarations(self, revision):
        namespace = UUID(revision)
        if str(namespace) != revision:
            raise ValueError
        result = []
        for page in self.pages:
            if page["empty"]:
                continue
            identity = "pdf-page-text-v1:" + json.dumps(page, sort_keys=True,
                ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            result.append({"evidence_id": str(uuid5(namespace, identity)),
                "start": page["start"], "end": page["end"], "page": page["page"]})
        return result


def extract_pdf(binary, *, ordered=False, inspect_pages=False, ocr=None, language="eng"):
    """Extract bounded page text in page order, keeping supported columns and table rows.

    Empty and whitespace-only pages keep their positions in the joined text,
    but have no passage. A page must fit the existing single-passage quota.
    The legacy raw reader still signals PdfAllBlank for entirely textless
    scans. It cannot return a partial text layer as complete evidence.
    Byte quotas bound retained output, not native allocator memory.
    """
    if (type(binary) is not bytes or not 0 < len(binary) <= MAX_INPUT_BYTES
            or b"%PDF-" not in binary[:1024] or not binary.rstrip().endswith(b"%%EOF")):
        raise PdfError()
    try:
        import pymupdf
    except ImportError:
        raise PdfError("source_unavailable") from None
    document = None
    try:
        inspect_pages = inspect_pages or ordered or ocr is not None
        readings = {}
        if ocr is not None:
            validate_ocr_batch(ocr, {"input_sha256": hashlib.sha256(binary).hexdigest(),
                                     "ocr_language": language})
            readings = {r["page"]: r for r in ocr["readings"]}
        document = pymupdf.open(stream=binary, filetype="pdf")
        # Repair is not proof of an intact original document. Reject it outright.
        if document.needs_pass or document.is_encrypted or document.is_repaired:
            raise PdfError()
        count = len(document)
        if not 1 <= count <= MAX_PAGES:
            raise PdfError()
        parts, pages = [], []
        details, targets = [], []
        legacy = False
        unresolved_images = False
        size, ordinary_size, offset, empty_count = 0, 0, 0, 0
        layout_applied = False
        for ordinal in range(count):
            page = document[ordinal]
            text = page.get_text()
            if type(text) is not str:
                raise PdfError()
            data = text.encode("utf-8")
            if (len(data) > MAX_PAGE_BYTES
                    or any((ord(c) < 32 and c not in "\t\n\r") or ord(c) == 127 for c in text)):
                raise PdfError()
            separator = 2 if ordinal else 0
            ordinary_size += separator + len(data)
            if ordinary_size > MAX_TEXT_BYTES:
                raise PdfError()
            ordinary = text
            if not inspect_pages and hasattr(page, "get_image_info") and page.get_image_info():
                unresolved_images = True
            plan = classify(page, ordinary, readings.get(ordinal + 1)) if inspect_pages else []
            hidden_layer = bool(plan) and plan[0][1] is None
            if hidden_layer:
                # A verified invisible layer and its pixels are one visible reading.
                text = ordinary = ""
                plan = [(plan[0][0], 0)]
            if ordered and text.strip() and not any(0 < pos < len(text) for _, pos in plan):
                reordered = layout_text(page, text, MAX_PAGE_BYTES)
                layout_applied |= reordered != text
                plan = [(box, len(reordered) if pos else 0) for box, pos in plan]
                text = reordered
            if inspect_pages:
                item = {"page": ordinal + 1, "rotation": page.rotation, "regions": [],
                        "layout": "ordered" if text != ordinary else "ordinary",
                        "kind": "text" if ordinary.strip() else "blank"}
                if plan:
                    targets.append(ordinal + 1)
                    item["kind"] = "mixed" if ordinary.strip() else "image_only"
                    legacy = (count == 1 and not hidden_layer and not ordinary and page.rotation == 0
                              and plan == [([0, 0, 1200, 600], 0)]
                              and b"/DeviceGray /BitsPerComponent 8 /Length 720000" in binary[:1024])
                    if ocr is not None:
                        reading = readings.get(ordinal + 1)
                        if not reading or reading["page_count"] != count:
                            raise PdfError()
                        text, item["regions"] = merge_regions(text, plan, reading["regions"])
                details.append(item)
            data = text.encode("utf-8")
            if len(data) > MAX_PAGE_BYTES:
                raise PdfError()
            size += separator + len(data)
            offset += separator
            if size > MAX_TEXT_BYTES:
                raise PdfError()
            empty = not text.strip()
            empty_count += int(empty)
            pages.append({"page": ordinal + 1, "start": offset, "end": offset + len(text),
                "empty": empty, "excerpt_sha256": hashlib.sha256(data).hexdigest()})
            parts.append(text)
            offset += len(text)
        if document.is_repaired:
            raise PdfError()
        if targets and ocr is None:
            raise PdfNeedsOCR(count, targets, legacy)
        if list(readings) != targets:
            raise PdfError()
        if empty_count == count:
            raise PdfAllBlank(count)
        if unresolved_images:
            raise PdfError()
        analysis = ({"page_analysis": details, "ocr_profile": profile(language) if targets else None}
                    if inspect_pages else None)
        return PdfExtraction("\n\n".join(parts), tuple(pages), count, empty_count, layout_applied, analysis)
    except PdfError:
        raise
    except Exception:
        raise PdfError() from None
    finally:
        if document is not None:
            try:
                document.close()
            except Exception:
                # No result survives native cleanup failure.
                raise PdfError("source_unavailable") from None
