"""Installed PostgreSQL-only retained source authority. No graph runtime imports."""
import base64
import json
import os
import re
from dataclasses import dataclass

import psycopg

from nexaweave_storage.document import declarations, DOCX
from .source_validation import document_input
from .bindings import ScopeBindingStore
from .contracts import KnowledgeScope
from .operations import (NotFound as BindingNotFound, Tombstoned, Conflict as BindingConflict)
from .source_validation import TEXT_BYTES, ocr_page_text, pdf_input, text_value, uuid_value
from .stdio import _object, PipeProtocolError
from nexaweave_storage import ProjectStore, SourceStore, NotFound, Conflict

MAX_BYTES = 4 * 1024 * 1024
ENVELOPE_OVERHEAD = 1024
ERROR_CODES = {"invalid_request", "source_unavailable", "not_found", "source_denied",
               "conflict", "tombstoned", "result_too_large"}
SCOPE_FIELDS = {"schema_version", "workspace_id", "project_id", "graph_id", "run_id", "branch_id", "layer"}


class SourceError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def scope_value(value):
    if (type(value) is not dict or set(value) != SCOPE_FIELDS
            or type(value["schema_version"]) is not int or value["schema_version"] != 1):
        raise ValueError
    for key in ("workspace_id", "project_id", "graph_id"):
        uuid_value(value[key])
    for key in ("run_id", "branch_id"):
        if value[key] is not None:
            uuid_value(value[key])
    scope = KnowledgeScope.model_validate_json(encoded(value))
    if scope.model_dump(mode="json") != value:
        raise ValueError
    return scope


def validate_payload(method, payload):
    if type(payload) is not dict or len(encoded(payload)) > MAX_BYTES:
        raise ValueError
    if method in {"context", "list"}:
        if payload:
            raise ValueError
    elif method in {"get", "binary_metadata", "binary_read"}:
        if set(payload) != {"source_revision"}:
            raise ValueError
        uuid_value(payload["source_revision"])
    elif method == "legacy_report_read":
        if (set(payload) != {"legacy_report_id"} or type(payload["legacy_report_id"]) is not str
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", payload["legacy_report_id"])):
            raise ValueError
    elif method == "retain_document":
        document_input(payload)
    elif method == "retain":
        if set(payload) != {"source_revision", "source_name", "text", "blocks"}:
            raise ValueError
        uuid_value(payload["source_revision"])
        text_value(payload["source_name"], name=True)
        text_value(payload["text"])
        declarations(payload["source_revision"], payload["text"], payload["blocks"])
    elif method in {"retain_pdf", "retain_pdf_binary", "retain_pdf_binary_probe"}:
        pdf_input(payload, version=1 if method == "retain_pdf" else 2)
    elif method == "retain_pdf_binary_ocr":
        if set(payload) != {"upload", "ocr"}:
            raise ValueError
        pdf_input(payload["upload"], version=2)
        ocr_page_text(payload["ocr"], payload["upload"])
    else:
        raise ValueError


@dataclass(frozen=True, repr=False)
class SourceSettings:
    principal: str
    display_graph_id: str
    scope: KnowledgeScope
    pg: dict

    @classmethod
    def from_environment(cls):
        if any(key in os.environ for key in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGPASSFILE", "PGOPTIONS")):
            raise ValueError
        principal = os.environ["KNOWLEDGE_PRINCIPAL"]
        display = os.environ["KNOWLEDGE_DISPLAY_GRAPH_ID"]
        if (not 1 <= len(principal) <= 128 or not principal.strip()
                or any(not 32 <= ord(c) <= 126 for c in principal)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", display)):
            raise ValueError
        raw = os.environ["KNOWLEDGE_BOUND_SCOPE_JSON"].encode()
        if len(raw) > 32768:
            raise ValueError
        scope = scope_value(_object(raw))
        port = os.environ["KNOWLEDGE_PG_PORT"]
        if not port.isascii() or not port.isdecimal() or not 1 <= int(port) <= 65535 or str(int(port)) != port:
            raise ValueError
        pg = {"host": os.environ["KNOWLEDGE_PG_HOST"], "dbname": os.environ["KNOWLEDGE_PG_DATABASE"],
              "user": os.environ["KNOWLEDGE_PG_USER"], "password": os.environ["KNOWLEDGE_PG_PASSWORD"],
              "port": int(port), "connect_timeout": 3}
        for key in ("host", "dbname", "user"):
            value = pg[key]
            if not 1 <= len(value) <= (255 if key == "host" else 128) or any(not 33 <= ord(c) <= 126 for c in value):
                raise ValueError
        password = pg["password"]
        if not 1 <= len(password) <= 1024 or any(ord(c) < 32 or ord(c) == 127 for c in password):
            raise ValueError
        return cls(principal, display, scope, pg)

    def connect(self):
        return psycopg.connect(**self.pg)


def metadata(record):
    stamp = record.recorded_at
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise SourceError("source_unavailable")
    # Stored records retain the accepted SourceStore policy. New uploads still
    # use text_value: nonblank and control restricted before mutation.
    if type(record.name) is not str or not record.name or len(record.name) > 256 or "\x00" in record.name:
        raise SourceError("source_unavailable")
    record.name.encode("utf-8")
    return {"project_id": str(record.project_id), "source_revision": str(record.source_revision),
        "source_name": record.name, "text_sha256": record.text_sha256,
        "byte_length": record.byte_length, "codepoint_length": record.codepoint_length,
        "recorded_at": stamp.isoformat()}


def source_result(record, *, include_text=False):
    result = {"schema_version": 1, "binary_retained": False, "graph_ingestion_executed": False,
        "source": metadata(record), "offset_unit": "unicode_codepoint", "passages": [
            {"evidence_id": str(p.evidence_id), "start": p.start, "end": p.end,
             "page": p.page, "excerpt_sha256": p.excerpt_sha256} for p in record.passages]}
    if include_text:
        result["text"] = record.text
    return result


def binary_result(record, *, include_content=False):
    result = {"schema_version": 2, "binary_retained": True,
        "graph_ingestion_executed": False, "source": metadata(record.source),
        "binary": {"contract_version": record.contract_version, "project_id": str(record.source.project_id),
            "source_revision": str(record.source.source_revision), "media_type": record.media_type,
            "byte_length": record.byte_length, "sha256": record.sha256}}
    if record.blocks is not None:
        result["blocks"] = record.blocks
    if record.analysis is not None:
        result["analysis"] = record.analysis
    if include_content:
        result["content_base64"] = base64.b64encode(record.content).decode("ascii")
    return result


class SourceLibrary:
    def __init__(self, settings, *, connection_factory=None):
        self.settings = settings
        self.connect = connection_factory or settings.connect

    def authorize(self):
        setting = self.settings
        binding = ScopeBindingStore(self.connect).resolve(setting.principal, setting.display_graph_id)
        scope = binding.scope
        if (scope != setting.scope or scope.layer.value != "source"
                or scope.run_id is not None or scope.branch_id is not None):
            raise SourceError("source_denied")
        project = ProjectStore(self.connect).get(setting.principal, scope.project_id)
        if (project.principal != setting.principal or project.project_id != scope.project_id
                or project.workspace_id != scope.workspace_id):
            raise SourceError("source_denied")
        return scope

    def execute(self, method, payload):
        validate_payload(method, payload)
        scope = self.authorize()
        store = SourceStore(self.connect)
        common = {"schema_version": 1, "binary_retained": False, "graph_ingestion_executed": False}
        if method == "context":
            return {**common, "scope": scope.model_dump(mode="json")}
        if method == "list":
            records = store.list_sources(self.settings.principal, scope.project_id, limit=21)
            self.authorize()
            return {**common, "sources": [metadata(r) for r in records[:20]],
                    "has_more": len(records) > 20, "window_limit": 20}
        if method == "get":
            record = store.get_source(self.settings.principal, scope.project_id,
                                      payload["source_revision"])
            self.authorize()
            return source_result(record, include_text=True)
        if method == "legacy_report_read":
            from nexaweave_storage.legacy_report import LegacyReportStore

            report_id = payload["legacy_report_id"]
            markdown, digest = LegacyReportStore(self.connect).read(
                self.settings.principal, scope.workspace_id, scope.project_id, report_id,
            )
            self.authorize()
            return {"schema_version": 1, "project_id": str(scope.project_id),
                    "legacy_report_id": report_id, "byte_length": len(markdown), "sha256": digest,
                    "content_base64": base64.b64encode(markdown).decode("ascii")}
        if method == "retain_document":
            binary = document_input(payload)
            self.authorize()
            original = store.ingest_document(self.settings.principal, scope.project_id,
                payload["source_revision"], payload["source_name"], binary, media_type=payload["media_type"])
            self.authorize()
            if original.sha256 != payload["input_sha256"] or original.content != binary:
                raise SourceError("source_unavailable")
            docx = original.media_type == DOCX
            extraction = {"format": payload["format"], "input_hash_verified": True,
                "input_sha256": original.sha256, "input_digest_persisted": True,
                "blocks_persisted": docx, "original_document_verified": True,
                "binary_persistently_bound": True, "ocr_performed": False,
                "page_layout": "unknown", "semantic_quality": "unknown"}
            if docx:
                from nexaweave_storage.document_docx import COVERAGE, EXCLUDED_PARTS
                extraction.update(coverage=list(COVERAGE), excluded_parts=list(EXCLUDED_PARTS),
                    blocks=original.blocks, deleted_revision_text_included=False,
                    field_instruction_text_included=False)
            # Private child reply supplies derived text to verify passage hashes.
            # The public upload response retains only the bounded metadata.
            return {**source_result(original.source, include_text=True), "schema_version": 2,
                "binary_retained": True, "extraction": extraction, "binary": binary_result(original)["binary"]}
        if method in {"binary_metadata", "binary_read"}:
            original = store.get_original(self.settings.principal, scope.project_id,
                                          payload["source_revision"])
            self.authorize()
            result = binary_result(original, include_content=method == "binary_read")
            if len(encoded(result)) > MAX_BYTES:
                raise SourceError("result_too_large")
            return result
        if method in {"retain_pdf_binary", "retain_pdf_binary_probe", "retain_pdf_binary_ocr"}:
            from nexaweave_storage.pdf import extract_pdf, PdfNeedsOCR, PdfError, PdfExtraction
            ocr = payload["ocr"] if method == "retain_pdf_binary_ocr" else None
            if ocr is not None:
                payload = payload["upload"]
            binary = pdf_input(payload, version=2)
            batch = ocr if ocr and ocr["schema_version"] == 2 else None
            include_analysis = "ocr_language" in payload or batch is not None
            try:
                extracted = extract_pdf(binary, ordered=True, ocr=batch, language=payload.get("ocr_language", "eng"))
            except PdfNeedsOCR as error:
                if method == "retain_pdf_binary":
                    raise SourceError(error.code) from None
                legacy = error.legacy and not include_analysis
                if method == "retain_pdf_binary_probe":
                    self.authorize()
                    if not legacy:
                        return {"schema_version": 2, "kind": "ocr_required", "targets": error.targets,
                                "source_revision": payload["source_revision"],
                                "input_sha256": payload["input_sha256"], "page_count": error.page_count}
                    return {"schema_version": 1, "kind": "single_page_blank",
                            "source_revision": payload["source_revision"],
                            "input_sha256": payload["input_sha256"], "page_count": 1}
                if not legacy:
                    raise SourceError("invalid_request")
                text = ocr_page_text(ocr)
                page = {"page": 1, "start": 0, "end": len(text), "empty": False,
                        "excerpt_sha256": ocr["text_sha256"]}
                extracted = PdfExtraction(text, (page,), 1, 0)
            except PdfError as error:
                raise SourceError(error.code) from None
            else:
                if ocr is not None and batch is None:
                    raise SourceError("invalid_request")
            def retain(extracted):
                passages = extracted.declarations(payload["source_revision"])
                extraction = {"format": "pdf", "input_hash_verified": True,
                    "input_sha256": payload["input_sha256"], "input_digest_persisted": True,
                    "blocks_persisted": False, "original_document_verified": True,
                    "binary_persistently_bound": True, "ocr_performed": ocr is not None,
                    "page_layout": "unknown", "semantic_quality": "unknown", "coverage": ["page_text"],
                    "page_text": [extracted.text[p["start"]:p["end"]] for p in extracted.pages],
                    "pages": list(extracted.pages), "page_count": extracted.page_count,
                    "empty_page_count": extracted.empty_page_count, "declared_passage_count": len(passages)}
                analysis = extracted.analysis if include_analysis else None
                if analysis is not None:
                    extraction.update(analysis)
                if len(encoded(extraction)) + len(encoded(passages)) + 100 * 256 + 4096 > MAX_BYTES:
                    raise SourceError("result_too_large")
                text_value(extracted.text)
                self.authorize()
                original = store.ingest_pdf(self.settings.principal, scope.project_id,
                    payload["source_revision"], payload["source_name"], extracted.text, passages, binary,
                    **({"analysis": analysis} if analysis is not None else {}))
                self.authorize()
                if (original.sha256 != payload["input_sha256"] or original.content != binary
                        or (analysis is not None and original.analysis != analysis)):
                    raise SourceError("source_unavailable")
                result = {**source_result(original.source), "schema_version": 2,
                    "binary_retained": True, "extraction": extraction, "binary": binary_result(original)["binary"]}
                if len(encoded(result)) > MAX_BYTES:
                    raise SourceError("result_too_large")
                return result

            try:
                return retain(extracted)
            except Conflict:
                if include_analysis or ocr is not None or not extracted.layout_applied:
                    raise
                # A mixed-version retry must leave earlier immutable PDF text
                # and passage identities intact. Recheck the same original
                # under the same owner, then use the ordinary extraction.
                self.authorize()
                try:
                    previous = store.get_original(self.settings.principal, scope.project_id,
                                                  payload["source_revision"])
                except NotFound:
                    raise Conflict() from None
                if previous.sha256 != payload["input_sha256"] or previous.content != binary:
                    raise
                ordinary = extract_pdf(binary)
                if ordinary.text != previous.source.text:
                    raise
                return retain(ordinary)
        if method == "retain_pdf":
            # This lazy import is reached only after strict bytes/digest admission
            # and persisted scope/project authorization in the fixed source child.
            from nexaweave_storage.pdf import extract_pdf, PdfError
            try:
                extracted = extract_pdf(pdf_input(payload), inspect_pages=True)
            except PdfError as error:
                raise SourceError(error.code) from None
            passages = extracted.declarations(payload["source_revision"])
            extraction = {"format": "pdf", "input_hash_verified": True,
                "input_sha256": payload["input_sha256"], "input_digest_persisted": False,
                "blocks_persisted": False, "original_document_verified": False,
                "binary_persistently_bound": False, "ocr_performed": False,
                "page_layout": "unknown", "semantic_quality": "unknown", "coverage": ["page_text"],
                "page_text": [extracted.text[p["start"]:p["end"]] for p in extracted.pages],
                "pages": list(extracted.pages), "page_count": extracted.page_count,
                "empty_page_count": extracted.empty_page_count, "declared_passage_count": len(passages)}
            # Reserve the exact variable-size receipt and a conservative metadata
            # allowance before the one immutable source transaction.
            if len(encoded(extraction)) + len(encoded(passages)) + 100 * 256 + 4096 > MAX_BYTES:
                raise SourceError("result_too_large")
            text_value(extracted.text)
            self.authorize()
            record = store.ingest_text(self.settings.principal, scope.project_id, payload["source_revision"],
                payload["source_name"], extracted.text, passages)
            self.authorize()
            return {**source_result(record), "extraction": extraction}
        passages = declarations(payload["source_revision"], payload["text"], payload["blocks"])
        # The mutation result contains at most 100 small metadata records, no full text.
        # Admission reserves worst-case escaped name/time/offset fields before insert.
        if len(encoded(passages)) + len(encoded(payload["source_name"])) + 100 * 256 + 4096 > MAX_BYTES:
            raise SourceError("result_too_large")
        # Re-resolve persisted authority immediately before the independent source transaction.
        self.authorize()
        record = store.ingest_text(self.settings.principal, scope.project_id, payload["source_revision"],
                                   payload["source_name"], payload["text"], passages)
        self.authorize()
        return source_result(record)

    def dispatch(self, raw):
        request_id = None
        try:
            if type(raw) is not bytes or not 0 < len(raw) <= MAX_BYTES + ENVELOPE_OVERHEAD:
                raise ValueError
            value = _object(raw)
            if (set(value) != {"version", "request_id", "method", "scope", "payload"}
                    or type(value["version"]) is not int or value["version"] != 1):
                raise ValueError
            request_id = str(uuid_value(value["request_id"]))
            if scope_value(value["scope"]) != self.settings.scope:
                raise SourceError("source_denied")
            validate_payload(value["method"], value["payload"])
            result = self.execute(value["method"], value["payload"])
            if len(encoded(result)) > MAX_BYTES:
                raise SourceError("result_too_large")
            return encoded({"version": 1, "request_id": request_id, "ok": True, "result": result})
        except SourceError as error:
            code = error.code if error.code in ERROR_CODES else "source_unavailable"
        except (BindingNotFound, NotFound):
            code = "not_found"
        except Tombstoned:
            code = "tombstoned"
        except (Conflict, BindingConflict):
            code = "conflict"
        except (ValueError, TypeError, KeyError, UnicodeError, PipeProtocolError, RecursionError, OverflowError):
            code = "invalid_request"
        except Exception:
            code = "source_unavailable"
        return encoded({"version": 1, "request_id": request_id, "ok": False, "error": {"code": code}})
