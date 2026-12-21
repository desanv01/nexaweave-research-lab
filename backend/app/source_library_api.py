"""Protected text/DOCX/PDF retention through the fixed source facade and child."""
import os
import threading

from flask import Response, request
from werkzeug.exceptions import BadRequest

from .config import Config
from .services.knowledge_source_client import (MAX_BYTES, ENVELOPE_OVERHEAD, ONTOLOGY_METHODS,
    encoded, legacy_report_id, validate_ontology_payload, validate_ontology_result)
from .services.knowledge_source_facade import (KnowledgeSourceFacade, validate_upload,
    validate_public_result, validate_original_upload, validate_original_public_result)
from .services.knowledge_transport import KnowledgeTransportError, _json_object, _uuid
from .services.knowledge_reader import KnowledgeReadError

STATUS = {"invalid_request": 400, "unauthorized": 401, "origin_denied": 403,
    "source_denied": 403, "not_found": 404, "conflict": 409, "tombstoned": 410,
    "result_too_large": 413, "limit_exceeded": 413, "busy": 503, "timeout": 504,
    "source_unavailable": 503, "outcome_unknown": 503, "internal_error": 500}


def register_source_routes(app, settings, *, source_facade=None):
    lock = threading.Lock()
    facade = source_facade
    # Rollback can close new document admissions while keeping all readers
    # and both legacy retention contracts available.
    document_writes = os.environ.get("NEXAWEAVE_DOCUMENT_ORIGINALS_ENABLED", "1") == "1"

    def reader():
        nonlocal facade
        with lock:
            if facade is None:
                facade = KnowledgeSourceFacade(settings)
            return facade

    @app.after_request
    def source_headers(response):
        if request.path.startswith("/api/source/"):
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def failure(code):
        if code not in STATUS:
            code = "source_unavailable"
        return Response(encoded({"success": False, "error": {"code": code}}),
                        status=STATUS[code], content_type="application/json")

    def run(method, graph_id, revision=None):
        try:
            if graph_id != settings.display_graph_id:
                raise KnowledgeReadError("not_found")
            if request.args or request.headers.get("Transfer-Encoding") or request.headers.get("Content-Encoding"):
                raise KnowledgeReadError("invalid_request")
            if method in {"retain", "retain_pdf_binary", "ontology_save", "review_pdf"}:
                if (request.mimetype != "application/json" or request.content_length is None
                        or not 0 < request.content_length <= MAX_BYTES):
                    raise KnowledgeReadError("invalid_request")
                raw = request.stream.read(MAX_BYTES + 1)
                if len(raw) != request.content_length or len(raw) > MAX_BYTES:
                    raise KnowledgeReadError("invalid_request")
                payload = _json_object(raw)
                if method == "review_pdf":
                    from .utils.ocr_review import request_bytes, validate_result as validate_review
                    request_bytes(payload)
                elif method == "retain_pdf_binary":
                    validate_original_upload(payload)
                    if payload["format"] != "pdf":
                        if not document_writes:
                            raise KnowledgeReadError("source_unavailable")
                        method = "retain_document"
                elif method == "ontology_save":
                    validate_ontology_payload(method, payload)
                else:
                    validate_upload(payload)
            else:
                if request.content_length not in (None, 0) or request.stream.read(1):
                    raise KnowledgeReadError("invalid_request")
                if method == "legacy_report_read":
                    payload = {"legacy_report_id": legacy_report_id(revision)}
                else:
                    payload = {} if method in {"list", "ontology_load"} else {"source_revision": _uuid(revision)}
            data = (reader().review_pdf(graph_id, payload) if method == "review_pdf"
                    else reader().execute(method, graph_id, payload))
            if method == "review_pdf":
                try:
                    validate_review(data, payload, Config.SCANNED_PDF_OCR_ENABLED)
                except (KeyError, ValueError, TypeError, RecursionError, OverflowError):
                    raise KnowledgeReadError("source_unavailable") from None
            elif method in ONTOLOGY_METHODS:
                validate_ontology_result(method, data, settings.scope, payload)
            elif method in {"retain_document", "retain_pdf_binary", "binary_metadata", "binary_read"}:
                validate_original_public_result(method, data, settings.scope, payload,
                    allow_ocr=source_facade is None and Config.SCANNED_PDF_OCR_ENABLED)
            else:
                validate_public_result(method, data, settings.scope, payload)
            body = encoded({"success": True, "data": data})
            if len(body) > MAX_BYTES + ENVELOPE_OVERHEAD:
                raise KnowledgeReadError("result_too_large")
            return Response(body, content_type="application/json")
        except (BadRequest, ValueError, UnicodeError, TypeError, RecursionError):
            return failure("invalid_request")
        except KnowledgeReadError as error:
            return failure(error.code)
        except KnowledgeTransportError as error:
            if error.outcome_unknown:
                return failure("source_unavailable" if method == "ontology_load" else "outcome_unknown")
            return failure(error.code)
        except Exception:
            return failure("internal_error")

    app.add_url_rule("/api/source/library/<graph_id>", "source_library",
                     lambda graph_id: run("list", graph_id), methods=["GET"])
    app.add_url_rule("/api/source/item/<graph_id>/<source_revision>", "source_item",
                     lambda graph_id, source_revision: run("get", graph_id, source_revision), methods=["GET"])
    app.add_url_rule("/api/source/retain/<graph_id>", "source_retain",
                     lambda graph_id: run("retain", graph_id), methods=["POST"])
    app.add_url_rule("/api/source/retain-original/<graph_id>", "source_retain_original",
                     lambda graph_id: run("retain_pdf_binary", graph_id), methods=["POST"])
    app.add_url_rule("/api/source/review-pdf/<graph_id>", "source_review_pdf",
                     lambda graph_id: run("review_pdf", graph_id), methods=["POST"])
    app.add_url_rule("/api/source/original-metadata/<graph_id>/<source_revision>",
                     "source_original_metadata",
                     lambda graph_id, source_revision: run("binary_metadata", graph_id, source_revision),
                     methods=["GET"])
    app.add_url_rule("/api/source/original/<graph_id>/<source_revision>",
                     "source_original_read",
                     lambda graph_id, source_revision: run("binary_read", graph_id, source_revision),
                     methods=["GET"])
    app.add_url_rule("/api/source/legacy-report/<graph_id>/<report_id>",
                     "source_legacy_report",
                     lambda graph_id, report_id: run("legacy_report_read", graph_id, report_id),
                     methods=["GET"])

    def ontology(graph_id):
        operation = "ontology_save" if request.method == "POST" else "ontology_load"
        return run(operation, graph_id)

    app.add_url_rule("/api/source/ontology/<graph_id>", "source_ontology",
                     ontology, methods=["GET", "POST"])
