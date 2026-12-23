"""Private one-shot helper. Run only with the verified, installed knowledge Python."""
from __future__ import annotations

from contextlib import nullcontext
import json
import os
from pathlib import Path
import secrets
import sys
from types import SimpleNamespace
from uuid import UUID


def _require(value):
    if not value:
        raise ValueError("provisioning authority mismatch")


def _login(admin, role, password):
    # Send only a salted SCRAM verifier through DDL, never the login secret.
    from psycopg import sql
    verifier = admin.pgconn.encrypt_password(password.encode(), role.encode(), b"scram-sha-256")
    admin.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
        sql.Identifier(role), sql.Literal(verifier.decode())))


def _grants(path, existing):
    # The store owner creates both NOLOGIN roles before pg_restore so the
    # original owners, policies and object privileges survive the round trip.
    source = path.read_text("utf-8")
    role = "CREATE ROLE nwruntime NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;"
    _require(source.count(role) == 1)
    source = source.replace(role, "")
    if existing:
        for name in ("managed_read", "managed_lock"):
            marker = f"CREATE POLICY {name} ON mf_knowledge.scope_bindings "
            _require(source.count(marker) == 1)
            source = "\n".join(line for line in source.splitlines() if not line.startswith(marker))
    return source


def _project(connection, identity, *, initialize=False, allowance=None):
    from nexaweave_execution.budget import BudgetLedger
    from nexaweave_knowledge.bindings import ScopeBindingStore
    from nexaweave_knowledge.contracts import KnowledgeScope, Layer
    from nexaweave_knowledge.project_access import resolve
    from nexaweave_storage import ProjectStore

    scope = KnowledgeScope(workspace_id=UUID(identity["workspace"]), project_id=UUID(identity["project"]),
                           graph_id=UUID(identity["graph"]), layer=Layer.source)
    owner = identity["principal"]
    display = "graph_" + scope.graph_id.hex
    account = UUID(identity["account"])

    # Bind, inspect the empty slot and commit its initial project and budget
    # together. Store operations use savepoints under this outer transaction.
    def connect():
        return nullcontext(connection)

    settings = SimpleNamespace(connection=connect, scope=scope, principal=owner, display_graph_id=display)
    bindings = ScopeBindingStore(connect)
    ledger = BudgetLedger(connect)
    if initialize:
        _require(not connection.execute(
            "SELECT 1 FROM mf_app.projects UNION ALL SELECT 1 FROM mf_knowledge.scope_bindings "
            "UNION ALL SELECT 1 FROM mf_execution.accounts LIMIT 1").fetchone())
        bindings.bind(owner, display, scope)
        access = resolve(settings, "research_local")
        _require(isinstance(access, dict) and access["can_initialize"])
        result = resolve(settings, "research_local", initialize=access["revision"])
        _require(isinstance(result, dict) and not result["can_initialize"])
        ledger.create_account(owner, scope.project_id, account, allowance)
    _require(bindings.resolve(owner, display).scope == scope)
    access = resolve(settings, "research_local")
    _require(isinstance(access, dict) and not access["can_initialize"])
    project = ProjectStore(connect).get(owner, scope.project_id)
    _require(project.workspace_id == scope.workspace_id and project.principal == owner
             and project.display_id == "proj_" + scope.project_id.hex
             and ledger._account(connection, owner, account)[2] == scope.project_id)
    if not initialize:
        _require(identity["grant_revision"] == access["revision"])
    return dict(scope=scope.model_dump(mode="json"), display_graph=display, display_project=project.display_id,
                grant_revision=access["revision"], revision=project.revision)


def _restore_document_contract(conn):
    """PG 18 pg_dump moves the varchar array cast onto each literal. Restore
    only that exact shape, and only if the entire saved catalog then matches."""
    from nexaweave_storage.store import _catalog
    with conn.transaction():
        conn.execute("LOCK TABLE mf_app.source_binaries IN ACCESS EXCLUSIVE MODE")
        saved = conn.execute("SELECT catalog_sha256 FROM mf_app.schema_migrations "
                             "ORDER BY version DESC LIMIT 1").fetchone()[0]
        if _catalog(conn) == saved:
            return
        actual = conn.execute("SELECT pg_get_constraintdef(oid,true) FROM pg_constraint "
                              "WHERE conrelid='mf_app.source_binaries'::regclass "
                              "AND conname='source_document_contract' AND convalidated").fetchone()
        expected = ("CHECK (contract_version = 1 AND media_type::text = 'application/pdf'::text OR "
                    "contract_version = 2 AND document_map IS NOT NULL AND ((media_type::text = ANY "
                    "(ARRAY['text/plain'::character varying::text, 'text/markdown'::character varying::text])) "
                    "AND byte_length <= 1048576 OR media_type::text = "
                    "'application/vnd.openxmlformats-officedocument.wordprocessingml.document'::text))")
        _require(actual == (expected,))
        conn.execute("""ALTER TABLE mf_app.source_binaries DROP CONSTRAINT source_document_contract,
            ADD CONSTRAINT source_document_contract CHECK (
                (contract_version = 1 AND media_type = 'application/pdf')
                OR (contract_version = 2 AND document_map IS NOT NULL AND (
                     (media_type IN ('text/plain', 'text/markdown') AND byte_length <= 1048576)
                     OR media_type = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
                )))""")
        _require(_catalog(conn) == saved)


def _migrate(config, request):
    import psycopg
    from nexaweave_execution import operator_bootstrap
    from nexaweave_storage.transfer_journal import migrate as migrate_transfer

    with psycopg.connect(**config, autocommit=True) as admin:
        _require(admin.execute(
            "SELECT current_database(),session_user,pg_get_userbyid(datdba) FROM pg_database "
            "WHERE datname=current_database()").fetchone() == ("nwmanaged", "postgres", "nwmigrate"))
        _require(admin.execute("""
            SELECT count(*) FROM pg_roles WHERE rolname IN ('nwmigrate','nwruntime')
              AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls OR rolinherit)
              AND NOT EXISTS (SELECT 1 FROM pg_stat_activity WHERE usesysid=pg_roles.oid)
              AND NOT EXISTS (SELECT 1 FROM pg_auth_members WHERE member=pg_roles.oid OR roleid=pg_roles.oid)
        """).fetchone() == (2,))
        admin.execute("ALTER ROLE nwruntime NOLOGIN PASSWORD NULL")
        password = secrets.token_hex(32)
        try:
            _login(admin, "nwmigrate", password)
            os.environ["NEXAWEAVE_APPSTORE_DSN"] = psycopg.conninfo.make_conninfo(
                host=config["host"], port=config["port"], dbname="nwmanaged", user="nwmigrate", password=password)
            connect = operator_bootstrap._connection_factory("nwmanaged", "nwmigrate")
            if not request["initialize"]:
                with connect() as conn:
                    _restore_document_contract(conn)
            receipt = operator_bootstrap._migrate(connect, controlled_experiments=True,
                                                   restored_ready_reconstruction=True)
            with connect() as conn:
                migrate_transfer(conn)
                catalogs = sorted(row[0] for row in conn.execute(
                    "SELECT nspname FROM pg_namespace WHERE left(nspname,3)='mf_'"))
                _require(set(catalogs) == {*receipt["catalogs"], "mf_spending", "mf_transfer"})
                for table in ("controlled_variants", "restored_ready_reconstruction_claims"):
                    _require(conn.execute("SELECT to_regclass(%s)", ("mf_preparation." + table,)).fetchone()[0])
                with conn.transaction():
                    state = _project(conn, request["identity"], initialize=request["initialize"],
                                     allowance=request["allowance"])
        finally:
            os.environ.pop("NEXAWEAVE_APPSTORE_DSN", None)
            admin.execute("ALTER ROLE nwmigrate NOLOGIN PASSWORD NULL")
        policies = {row[0] for row in admin.execute(
            "SELECT polname FROM pg_policy WHERE polrelid='mf_knowledge.scope_bindings'::regclass")}
        _require(not policies or policies == {"managed_read", "managed_lock"})
        admin.execute(_grants(Path(request["grants"]), bool(policies)), prepare=False)
        _login(admin, "nwruntime", request["password"])
        return dict(state, catalogs=catalogs)


def execute(request):
    import psycopg

    pg = request["pg"]
    _require(pg["HOST"] == "127.0.0.1" and pg["DATABASE"] == "nwmanaged")
    config = dict(host=pg["HOST"], port=int(pg["PORT"]), dbname=pg["DATABASE"], user=pg["USER"],
                  password=pg["PASSWORD"], connect_timeout=5, require_auth="scram-sha-256",
                  options="-c statement_timeout=30000 -c lock_timeout=5000 -c search_path=pg_catalog")
    if request["action"] == "provision":
        _require(pg["USER"] == "postgres")
        return _migrate(config, request)
    _require(request["action"] == "inspect" and pg["USER"] == "nwruntime")
    with psycopg.connect(**config) as conn, conn.transaction():
        return _project(conn, request["identity"])


if __name__ == "__main__":
    try:
        print(json.dumps(execute(json.load(sys.stdin)), sort_keys=True))
    except Exception as error:
        # Never serialize exception text, SQL, environment, snapshots or passwords.
        frame = error.__traceback__
        while frame.tb_next and frame.tb_next.tb_frame.f_code.co_filename == __file__:
            frame = frame.tb_next
        print(json.dumps(dict(error=type(error).__name__, line=frame.tb_lineno)))
        sys.exit(2)
