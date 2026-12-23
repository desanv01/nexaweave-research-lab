"""Trusted local READY restore with one bounded JSON request on stdin.

Restore uses the installed read host settings and explicit
KNOWLEDGE_PREPARATION_MODEL, KNOWLEDGE_PREPARATION_BASE_URL and
KNOWLEDGE_PREPARATION_ARTIFACT_ROOT environment settings.
"""
from __future__ import annotations

import base64
from hashlib import sha256
from importlib import metadata
import os
from pathlib import Path
import re
import sys

from nexaweave_storage.portable_ready_graph_rehydration import (
    MAX_GRAPH_ATTRIBUTE_BYTES, MAX_RECONSTRUCTION_BYTES, verify_ready_graph_reconstruction,
)
from nexaweave_storage.portable_ready_graph_transfer import MAX_PROOF_BYTES, verify_ready_graph_transfer
from nexaweave_storage.portable_ready_material import verify_ready_material
from nexaweave_storage.research_bundle import BundleError, MAX_ARTIFACT_BYTES, canonical, decode
from nexaweave_storage.research_bundle_cli import MAX_REQUEST_BYTES, _ancestors, _path, _read
from nexaweave_storage.research_import import ImportError as RetainedImportError, prepare_import
from nexaweave_storage.store import Conflict
from nexaweave_storage.validation import HEX, InvalidProject, display_id, principal_id, uuid_value

from .knowledge_read_facade import KnowledgeReadFacade, ReadHostSettings
from .preparation_client import PreparationError

_LIMITS = {"retained": MAX_ARTIFACT_BYTES, "material": MAX_ARTIFACT_BYTES, "proof": MAX_PROOF_BYTES,
           "attributes": MAX_GRAPH_ATTRIBUTE_BYTES, "reconstruction": MAX_RECONSTRUCTION_BYTES}
_TARGET = ("principal", "display_graph_id", "target_project_id", "expected_revision")
_PINS = tuple(key + "_sha256" for key in _LIMITS)
_ERRORS = frozenset({
    "invalid_request", "invalid_path", "invalid_bundle", "invalid_import", "bundle_denied", "conflict",
    "not_found", "unauthorized", "tombstoned", "busy", "authority_unavailable", "preparation_unavailable",
    "preparation_failed", "preparation_uncertain", "result_too_large",
})


def parse_request(raw):
    try:
        if type(raw) is not bytes or len(raw) > MAX_REQUEST_BYTES:
            raise ValueError
        request = decode(raw)
        if type(request) is not dict or request.get("operation") not in ("plan", "restore"):
            raise ValueError
        keys = {"operation", *_TARGET, *_LIMITS, *_PINS}
        if request["operation"] == "restore":
            keys.add("operation_id")
            if "workbench_handoff" in request:
                if request["workbench_handoff"] is not True:
                    raise ValueError
                keys.add("workbench_handoff")
        if set(request) != keys:
            raise ValueError
        principal_id(request["principal"])
        display_id(request["display_graph_id"])
        id_fields = ("target_project_id", "operation_id") if "operation_id" in request else ("target_project_id",)
        for key in id_fields:
            if type(request[key]) is not str or str(uuid_value(request[key])) != request[key]:
                raise ValueError
        revision = request["expected_revision"]
        if type(revision) is not int or not 1 <= revision <= 2_147_483_647:
            raise ValueError
        for key, pin in zip(_LIMITS, _PINS, strict=True):
            _path(request[key])
            if type(request[pin]) is not str or not HEX.fullmatch(request[pin]):
                raise ValueError
        return request
    except (InvalidProject, ValueError, TypeError, OverflowError, RecursionError):
        raise BundleError("invalid_request") from None


def _read_inputs(request):
    try:
        return {key: _read(_path(request[key]), limit=limit, single_link=True) for key, limit in _LIMITS.items()}
    except OSError:
        raise BundleError("invalid_path") from None


def _validate_inputs(request, scope, inputs, pins):
    from .portable_ready_restore import _admit_ready_restore_sources

    verify_ready_graph_reconstruction(
        inputs["reconstruction"], pins["reconstruction_sha256"],
        **{key: inputs[key] for key in ("material", "proof", "attributes")},
        **{key + "_sha256": pins[key + "_sha256"] for key in ("material", "proof", "attributes")},
    )
    ready, _ = verify_ready_material(inputs["material"], pins["material_sha256"])
    source_context = ready.get("source_context")
    if source_context is not None:
        directed = verify_ready_graph_transfer(inputs["proof"], pins["proof_sha256"],
                                               material=inputs["material"], material_sha256=pins["material_sha256"])
        if directed.get("source_context") != source_context:
            raise BundleError("conflict")
    plan = prepare_import(inputs["retained"], request["principal"], request["target_project_id"],
                          request["expected_revision"], pins["retained_sha256"])
    _admit_ready_restore_sources(plan, ready)
    origin = ready["project"]
    if (origin["display_graph_id"] == request["display_graph_id"]
            or any(origin[key] == scope[key] for key in ("workspace_id", "project_id", "graph_id"))):
        raise BundleError("bundle_denied")


def _verify_installed_reader(settings):
    from .managed_research_startup import _verify_knowledge_child

    python, bootstrap = Path(settings.python), Path(settings.bootstrap)
    prefix, site = python.parent.parent, bootstrap.parent.parent
    # A POSIX venv may use a symlink for bin/python. Its configuration and
    # installed bootstrap and session files must belong to that venv.
    if (python.parent.name.casefold() not in {"bin", "scripts"}
            or not re.fullmatch(r"python(?:3(?:\.[0-9]+)?)?(?:\.exe)?", python.name.casefold())
            or prefix.resolve(strict=True) != prefix or not site.is_relative_to(prefix)
            or site == prefix or site.name != "site-packages"):
        raise BundleError("authority_unavailable")
    _read(prefix / "pyvenv.cfg", limit=16 * 1024, single_link=True)

    managed_pins = tuple("NEXAWEAVE_MANAGED_" + name for name in
                         ("KNOWLEDGE_PYTHON_SHA256", "KNOWLEDGE_PYVENV_SHA256", "KNOWLEDGE_BOOTSTRAP_SHA256"))
    if any(key in os.environ for key in managed_pins):
        _verify_knowledge_child(settings)

    installations = list(metadata.distributions(name="nexaweave-knowledge", path=[str(site)]))
    if len(installations) != 1:
        raise BundleError("authority_unavailable")
    distribution = installations[0]
    if Path(distribution.locate_file("")).resolve(strict=True) != site:
        raise BundleError("authority_unavailable")
    for name in ("read_bootstrap.py", "read_session_bootstrap.py", "read_runtime.py", "stdio.py"):
        relative = "nexaweave_knowledge/" + name
        entries = [entry for entry in distribution.files or () if entry.as_posix() == relative]
        if len(entries) != 1:
            raise BundleError("authority_unavailable")
        entry = entries[0]
        path = bootstrap.with_name(name)
        if (type(entry.size) is not int or not 0 < entry.size <= 1024 * 1024
                or entry.hash is None or entry.hash.mode != "sha256" or distribution.locate_file(entry) != path):
            raise BundleError("authority_unavailable")
        # The locked installer can hardlink package files to its cache.
        data = _read(path, limit=entry.size)
        digest = base64.urlsafe_b64encode(sha256(data).digest()).rstrip(b"=").decode("ascii")
        if len(data) != entry.size or digest != entry.hash.value:
            raise BundleError("authority_unavailable")


_LOCK_COLUMNS = {
    ("mf_knowledge", "scopes", "group_id"),
    ("mf_knowledge", "scope_bindings", "group_id"),
    ("mf_app", "projects", "project_id"),
    ("mf_app", "project_revisions", "project_id"),
    ("mf_transfer", "imports", "operation_id"),
}


def _verify_recovery_reader(conn, database, reader, owner):
    """Verify the opt-in transfer reader on each connection, before any project read."""
    identity = conn.execute("""
        SELECT current_database(), session_user, current_user, m.rolname
        FROM pg_catalog.pg_database d
        JOIN pg_catalog.pg_roles m ON m.oid = d.datdba
        JOIN pg_catalog.pg_roles r ON r.rolname = current_user
        WHERE d.datname = current_database() AND m.oid <> r.oid
          AND NOT (m.rolcanlogin OR m.rolsuper OR m.rolcreatedb OR m.rolcreaterole
                   OR m.rolreplication OR m.rolbypassrls)
          AND r.rolcanlogin AND NOT (r.rolsuper OR r.rolcreatedb OR r.rolcreaterole
                   OR r.rolreplication OR r.rolbypassrls OR r.rolinherit)
          AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members WHERE member = r.oid)
          AND NOT pg_catalog.has_database_privilege(d.oid, 'CREATE,TEMPORARY,CONNECT WITH GRANT OPTION')
          AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace n
                          WHERE n.nspowner = r.oid OR pg_catalog.has_schema_privilege(n.oid, 'CREATE'))
          AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_class c WHERE c.relowner = r.oid)
    """).fetchone()
    if identity != (database, reader, reader, owner):
        raise BundleError("authority_unavailable")

    # PostgreSQL requires UPDATE privilege on a column for FOR SHARE / FOR UPDATE.
    # Admit only the five row locks, with no policy permitting new row versions.
    rows = conn.execute("""
        SELECT n.nspname, c.relname, c.relowner = d.datdba,
               pg_catalog.has_table_privilege(c.oid,
                   'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,SELECT WITH GRANT OPTION')
               OR pg_catalog.has_any_column_privilege(c.oid,
                   'INSERT,REFERENCES,UPDATE WITH GRANT OPTION,SELECT WITH GRANT OPTION'),
               ARRAY(SELECT a.attname FROM pg_catalog.pg_attribute a
                     WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
                       AND pg_catalog.has_column_privilege(c.oid, a.attnum, 'UPDATE')),
               c.relrowsecurity AND pg_catalog.row_security_active(c.oid)
               AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_policy p WHERE p.polrelid = c.oid
                         AND p.polcmd IN ('*', 'w') AND p.polpermissive
                         AND pg_catalog.pg_get_expr(p.polwithcheck, c.oid) IS DISTINCT FROM 'false')
        FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_catalog.pg_database d ON d.datname = current_database()
        WHERE left(n.nspname, 3) = 'mf_' AND c.relkind IN ('r','p','v','f')
    """).fetchall()
    locks = set()
    for schema, table, owned, writable, columns, protected in rows:
        if not owned or writable or (columns and not protected):
            raise BundleError("authority_unavailable")
        locks.update((schema, table, column) for column in columns)
    if locks != _LOCK_COLUMNS:
        raise BundleError("authority_unavailable")


def _local_store(settings, *, recovery_read=False):
    import psycopg

    pg = settings.child_environment
    host, database, owner = (pg[key] for key in ("KNOWLEDGE_PG_HOST", "KNOWLEDGE_PG_DATABASE", "KNOWLEDGE_PG_USER"))
    if host not in {"127.0.0.1", "::1"} or any(key.upper().startswith("PG") for key in os.environ):
        raise BundleError("authority_unavailable")

    expected = os.environ.get("NEXAWEAVE_RECOVERY_READER_OWNER")
    if recovery_read != (expected is not None) or (recovery_read and (
            not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", expected) or expected == owner)):
        raise BundleError("authority_unavailable")

    def connect():
        conn = psycopg.connect(
            host=host, port=int(pg["KNOWLEDGE_PG_PORT"]), dbname=database, user=owner,
            password=pg["KNOWLEDGE_PG_PASSWORD"], passfile=os.devnull, connect_timeout=3,
            options="-c statement_timeout=5000 -c lock_timeout=2000 -c idle_in_transaction_session_timeout=10000"
                    + (" -c search_path=pg_catalog" if recovery_read else ""),
        )
        if recovery_read:
            try:
                _verify_recovery_reader(conn, database, owner, expected)
            except BaseException:
                conn.close()
                raise
        return conn

    if recovery_read:
        return connect

    with connect() as conn:
        authority = conn.execute(
            "SELECT current_database(), session_user, current_user, pg_get_userbyid(datdba) "
            "FROM pg_catalog.pg_database WHERE datname = current_database()"
        ).fetchone()
        if authority != (database, owner, owner, owner):
            raise BundleError("authority_unavailable")
    return connect


def _restore(settings, identity, operation, inputs, *, workbench_handoff=False):
    from neo4j import GraphDatabase

    from .durable_preparation_host import DurablePreparationHost
    from .managed_research_startup import _verify_local_neo4j
    from .portable_ready_restore import restore_portable_ready

    _verify_local_neo4j(settings)
    _verify_installed_reader(settings)
    root = _path(os.environ["KNOWLEDGE_PREPARATION_ARTIFACT_ROOT"])
    if root.parent == root or root.resolve(strict=True) != root or not root.is_dir():
        raise BundleError("authority_unavailable")
    _ancestors(root / "restored-ready")
    model = os.environ["KNOWLEDGE_PREPARATION_MODEL"]
    base_url = os.environ["KNOWLEDGE_PREPARATION_BASE_URL"]
    connect = _local_store(settings)
    host = DurablePreparationHost(settings=settings, connection_factory=connect,
                                  read_facade=KnowledgeReadFacade(settings), artifact_root=root,
                                  model_name=model, base_url=base_url)
    graph = settings.child_environment
    with GraphDatabase.driver(graph["KNOWLEDGE_NEO4J_URI"],
                              auth=(graph["KNOWLEDGE_NEO4J_USER"], graph["KNOWLEDGE_NEO4J_PASSWORD"]),
                              connection_timeout=3, connection_acquisition_timeout=3) as driver:
        row = restore_portable_ready(host, graph_driver=driver, operation_id=operation, **identity, **inputs)
    result = {"operation_id": str(row.operation_id), "plan_sha256": row.plan_sha256,
              "artifact_sha256": row.receipt["artifact_sha256"]}
    if workbench_handoff:
        status = host.status({"schema_version": 1, "operation_id": result["operation_id"],
                              "plan_sha256": result["plan_sha256"]})
        origin = status.get("ready_origin")
        if (status["state"] != "ready" or status["model_calls_started"] is not False
                or status["authorization"]["model_calls_enabled"] is not False
                or status["receipt"]["artifact_sha256"] != result["artifact_sha256"]
                or origin is None or origin["kind"] != "portable_restore"):
            raise BundleError("conflict")
        source = status["source"]
        result["workbench_handoff"] = {
            "schema_version": 1, "scope": status["scope"],
            "provenance_sha256": origin["provenance_sha256"],
            "source_revision": source["source_revision"], "source_sha256": source["source_sha256"],
        }
    return result


def _execute(request):
    from .portable_ready_restore import portable_ready_restore_operation_id

    settings = ReadHostSettings.from_config({})
    scope = settings.scope
    if (request["principal"] != settings.principal or request["display_graph_id"] != settings.display_graph_id
            or request["target_project_id"] != scope["project_id"] or scope["layer"] != "source"
            or scope["run_id"] is not None or scope["branch_id"] is not None):
        raise BundleError("bundle_denied")
    pins = {key: request[key] for key in _PINS}
    identity = dict(principal=settings.principal, display_graph_id=settings.display_graph_id, target_scope=scope,
                    expected_revision=request["expected_revision"], **pins)
    operation = portable_ready_restore_operation_id(**identity)
    if request["operation"] == "restore" and request["operation_id"] != str(operation):
        raise BundleError("conflict")
    inputs = _read_inputs(request)
    _validate_inputs(request, scope, inputs, pins)
    if request["operation"] == "plan":
        return {"operation_id": str(operation)}
    return _restore(settings, identity, operation, inputs,
                    workbench_handoff=request.get("workbench_handoff", False))


def main(*, stdin=None, stdout=None):
    stdin = sys.stdin.buffer if stdin is None else stdin
    binary = stdout is None
    stdout = sys.stdout.buffer if binary else stdout
    try:
        request = parse_request(stdin.read(MAX_REQUEST_BYTES + 1))
        reply, status = {"ok": True, "result": _execute(request)}, 0
    except (BundleError, PreparationError, RetainedImportError) as error:
        code = error.code if error.code in _ERRORS else "authority_unavailable"
        reply, status = {"ok": False, "error": code}, 2
    except Conflict:
        reply, status = {"ok": False, "error": "conflict"}, 2
    except Exception:
        reply, status = {"ok": False, "error": "authority_unavailable"}, 2
    raw = canonical(reply) + b"\n"
    stdout.write(raw if binary else raw.decode("utf-8"))
    stdout.flush()
    return status


if __name__ == "__main__":
    raise SystemExit(main())
