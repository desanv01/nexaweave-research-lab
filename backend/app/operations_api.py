"""Protected Workbench operation history and narrowly targeted transport cleanup."""

import json
import threading

from flask import g, jsonify, request
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge

from .services.recent_operations import RecoveryError, recent


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _request():
    if (request.args or request.mimetype != "application/json" or request.content_length is None
            or request.content_length > 2048 or request.headers.get("Content-Encoding")):
        raise RecoveryError("invalid_request")
    try:
        return json.loads(request.get_data(cache=False).decode("utf-8"), object_pairs_hook=_object)
    except (BadRequest, RequestEntityTooLarge, ValueError, RecursionError):
        raise RecoveryError("invalid_request") from None


def register_operation_routes(app, settings, **facades):
    # The application-wide before_request checks bearer, origin and preflight.
    capacity = threading.BoundedSemaphore(4)

    @app.after_request
    def operations_headers(response):
        if request.path.startswith("/api/operations/"):
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def run(graph_id, cleanup, *, allowance=False):
        try:
            if graph_id != settings.display_graph_id:
                raise RecoveryError("not_found")
            body = _request()
            if not capacity.acquire(blocking=False):
                raise RecoveryError("busy")
            try:
                if allowance:
                    from .services.recent_operations import spending_summary
                    summary = spending_summary(settings, facades, body)
                    binding = getattr(g, "project_binding", None)
                    if binding is not None and binding["project_id"] != summary["project_id"]:
                        raise RecoveryError("unauthorized")
                    summary["grant_revision"] = binding["revision"] if binding else None
                    return jsonify(success=True, data=summary)
                return jsonify(success=True, data=recent(settings, facades, body, cleanup=cleanup))
            finally:
                capacity.release()
        except RecoveryError as error:
            code = error.code
        except Exception:
            # Keep file paths, database errors, connection data and raw provider failures private.
            code = "unavailable"
        return jsonify(success=False, error={"code": code}), {
            "not_found": 404, "unauthorized": 401, "tombstoned": 410, "conflict": 409,
            "invalid_request": 400, "busy": 409,
        }.get(code, 503)

    @app.post("/api/operations/<graph_id>/recent")
    def operations_recent(graph_id):
        return run(graph_id, False)

    @app.post("/api/operations/<graph_id>/allowance")
    def operations_allowance(graph_id):
        return run(graph_id, False, allowance=True)

    @app.post("/api/operations/<graph_id>/retry-cleanup")
    def operations_retry_cleanup(graph_id):
        return run(graph_id, True)
