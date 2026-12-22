"""Per-request checks for a server-selected research project, including delivery."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import tempfile

from flask import g, jsonify, request

from .knowledge_transport import _json_object, _private_environment


def live_access(settings, mode, initialize=None):
    env = settings.child_environment
    try:
        from nexaweave_knowledge.project_access import ReadSettings, resolve
    except ModuleNotFoundError as error:
        if error.name not in ("nexaweave_knowledge", "psycopg"):
            raise
        # Base Flask installations keep the store driver in the dedicated
        # knowledge interpreter. Only the fixed installed helper is callable.
        script = Path(settings.bootstrap).with_name("project_access.py")
        if script.is_symlink() or not script.is_file():
            raise ValueError("missing access reader")
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [settings.python, "-I", "-B", str(script)], cwd=directory,
                env=_private_environment(directory, settings.python, env),
                input=json.dumps(dict(mode=mode, initialize=initialize)).encode(),
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=12)
            value = json.loads(result.stdout)
    else:
        value = resolve(ReadSettings.from_mapping(env), mode, initialize)
    if isinstance(value, dict) and (
            value.get("graph_id") != settings.display_graph_id
            or value.get("project_id") != settings.scope["project_id"]
            or value.get("mode") != mode
            or type(value.get("can_initialize")) is not bool
            or not re.fullmatch("[a-f0-9]{64}", value.get("revision", ""))):
        raise ValueError("invalid access receipt")
    return value


def register_project_access(app, settings, mode, failure):
    def read(initialize=None):
        try:
            return settings.access_reader(settings, mode, initialize)
        except Exception:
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
