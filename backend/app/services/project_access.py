"""Per-request checks for a server-selected research project, including delivery."""

from __future__ import annotations

import json
from pathlib import Path
import re

from flask import g, jsonify, request

from .knowledge_transport import _json_object, KnowledgeProcessClient


class _GrantReader(KnowledgeProcessClient):
    """A short, one-frame PG-only check in the isolated store interpreter."""

    def _response_limit(self, raw):
        return 2048

    def _validate_request(self, raw):
        if not 0 < len(raw) <= 256:
            raise ValueError("invalid access request")

    def _validate_reply(self, raw, request_id):
        if not isinstance(_json_object(raw), dict):
            raise ValueError("invalid access result")


def live_access(settings, mode, initialize=None, *, in_process=False):
    env = settings.child_environment
    # A running native/managed owner already has the store SDK. A minimal
    # HTTP host must never try to import it, even as a capability probe.
    if in_process:
        from nexaweave_knowledge.project_access import ReadSettings, resolve
        source = ReadSettings.from_mapping(env)
        if getattr(settings, "managed_connect", None) is not None:
            from types import SimpleNamespace
            source = SimpleNamespace(principal=source.principal, display_graph_id=source.display_graph_id,
                                     scope=source.scope, connection=settings.managed_connect)
        value = resolve(source, mode, initialize)
    else:
        script = Path(settings.bootstrap).with_name("project_access.py")
        child = {k: v for k, v in env.items() if not k.startswith("KNOWLEDGE_NEO4J_")}
        reader = _GrantReader(settings.python, str(script), timeout_seconds=12, child_environment=child)
        raw = reader.call(json.dumps(dict(mode=mode, initialize=initialize)).encode())
        value = _json_object(raw)["result"]
    if isinstance(value, dict) and (
            value.get("graph_id") != settings.display_graph_id
            or value.get("project_id") != settings.scope["project_id"]
            or value.get("mode") != mode
            or type(value.get("can_initialize")) is not bool
            or not re.fullmatch("[a-f0-9]{64}", value.get("revision", ""))):
        raise ValueError("invalid access receipt")
    return value


def register_project_access(app, settings, mode, failure, *, in_process=False):
    def read(initialize=None):
        # A concurrent writer can lock the project row. Only retry the
        # read-only grant lookup for inert inspection, in a fresh transaction.
        # No retry of the handler, project initialization or failed permissions.
        inspection = (initialize is None and request.endpoint == "research_transfer"
                      and request.view_args.get("action") == "inspect")
        for attempt in range(2):
            try:
                if settings.access_reader is live_access:
                    return live_access(settings, mode, initialize, in_process=in_process)
                return settings.access_reader(settings, mode, initialize)
            except Exception as exc:
                if attempt or not inspection or getattr(exc, "sqlstate", None) != "55P03":
                    return "evidence_unavailable"

    def refused(value):
        if value == "source_denied":
            return failure("source_denied", 403)
        if value == "conflict":
            return failure("conflict", 409)
        return failure("evidence_unavailable", 503)

    @app.get("/api/projects/binding")
    def project_binding():
        if request.args or request.content_length not in (None, 0):
            return failure("invalid_request", 400)
        return jsonify(success=True, data=g.project_binding)

    if mode == "research_local":
        @app.post("/api/projects/initialize")
        def initialize_project():
            if (request.args or request.mimetype != "application/json"
                    or not 0 < (request.content_length or 0) <= 128
                    or request.headers.get("Transfer-Encoding") or request.headers.get("Content-Encoding")):
                return failure("invalid_request", 400)
            try:
                payload = _json_object(request.stream.read(129))
            except ValueError:
                return failure("invalid_request", 400)
            if (type(payload) is not dict or set(payload) != {"revision"}
                    or type(payload["revision"]) is not str
                    or not re.fullmatch("[0-9a-f]{64}", payload["revision"])):
                return failure("invalid_request", 400)
            if payload["revision"] != g.project_binding["revision"]:
                return failure("conflict", 409)
            receipt = read(payload["revision"])
            if not isinstance(receipt, dict):
                return refused(receipt)
            g.project_binding = receipt
            return jsonify(success=True, data=receipt)

    @app.before_request
    def admit_project():
        # Runs after the origin and bearer boundary. An inert inspection
        # validates only caller-supplied bytes and works without either store.
        if (not request.path.startswith("/api/") or request.method == "OPTIONS"
                or request.url_rule is None
                or (request.endpoint == "research_transfer" and request.view_args.get("action") == "inspect"
                    and "X-Project-Revision" not in request.headers)):
            return None
        discovery = request.endpoint in {"project_binding", "initialize_project"}
        if settings.access_reader is None:
            # Directly injected, isolated facade adapters have no database
            # authority. They cannot discover or initialize a project.
            return refused(None) if discovery else None
        current = read()
        if not isinstance(current, dict):
            return refused(current)
        expected = request.headers.get("X-Project-Revision")
        if expected is not None and expected != current["revision"]:
            return refused("source_denied")
        if current["can_initialize"] and not discovery:
            return refused("source_denied")
        g.project_binding = current

    @app.after_request
    def deliver_project(response):
        current = getattr(g, "project_binding", None)
        if current is not None:
            latest = read()
            if current != latest:
                response.close()
                return app.make_response(refused("source_denied" if isinstance(latest, dict) else latest))
            response.headers["X-Project-Revision"] = current["revision"]
            response.headers["X-Project-Mode"] = current["mode"]
            response.headers.add("Access-Control-Expose-Headers", "X-Project-Revision, X-Project-Mode")
        return response
