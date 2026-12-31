"""Explicit local operator commands for installing catalogs and binding source scope."""

import argparse
import json
import os
import sys

import psycopg
from psycopg.conninfo import conninfo_to_dict

from nexaweave_configuration import environment
from nexaweave_knowledge.bindings import ScopeBindingStore
from nexaweave_knowledge.contracts import KnowledgeScope, Layer
from nexaweave_knowledge.operations import migrate as migrate_knowledge
from nexaweave_storage.store import ProjectStore, migrate as migrate_app
from nexaweave_storage.validation import principal_id, uuid_value

from .actor_store import migrate as migrate_actor
from .activity_journal import migrate as migrate_activity
from .budget import migrate as migrate_budget
from .followup_store import migrate as migrate_followup
from .native_launch_store import migrate as migrate_native_launch
from .native_run_store import migrate_native_runs
from .preparation_store import migrate as migrate_preparation
from .report_store import migrate as migrate_report


_DRIVERS = (
    ("mf_app", migrate_app),
    ("mf_knowledge", migrate_knowledge),
    ("mf_execution", migrate_budget),
    ("mf_preparation", migrate_preparation),
    ("mf_native_execution", migrate_native_runs),
    ("mf_native_launch", migrate_native_launch),
    ("mf_actor", migrate_actor),
    ("mf_activity", migrate_activity),
    ("mf_report", migrate_report),
    ("mf_followup", migrate_followup),
)
_DSN_FIELDS = {"host", "port", "dbname", "user", "password", "connect_timeout", "application_name",
               "sslmode", "sslrootcert", "sslcert", "sslkey"}
_RECONSTRUCTION_FLAG = "--restored-ready-reconstruction"


class Refused(ValueError):
    """An operator prerequisite or persisted identity did not match."""


def _connection_factory(database, role):
    if any(key.upper().startswith("PG") for key in os.environ):
        raise Refused("ambient_postgres_settings")
    dsn = environment.get("NEXAWEAVE_APPSTORE_DSN")
    if not dsn or len(dsn) > 16384:
        raise Refused("explicit_dsn_required")
    settings = conninfo_to_dict(dsn)
    port = settings.get("port", "")
    if (set(settings) - _DSN_FIELDS or settings.get("dbname") != database
            or settings.get("user") != role or settings.get("host") not in {"127.0.0.1", "::1"}
            or not port.isascii() or not port.isdecimal() or not 1 <= int(port) <= 65535
            or not settings.get("password")):
        raise Refused("explicit_owned_local_database_required")
    settings.update(connect_timeout=5, options="-c statement_timeout=10000 -c lock_timeout=5000 "
                    "-c idle_in_transaction_session_timeout=15000")

    def connect():
        conn = psycopg.connect(**settings, autocommit=True)
        try:
            identity = conn.execute(
                "SELECT current_database(), session_user, current_user, pg_catalog.pg_get_userbyid(datdba) "
                "FROM pg_catalog.pg_database WHERE datname=current_database()"
            ).fetchone()
            if identity != (database, role, role, role):
                raise Refused("database_owner_mismatch")
        except BaseException:
            conn.close()
            raise
        return conn

    return connect


def _migrate(connect, *, restored_ready_reconstruction=False, controlled_experiments=False):
    with connect() as conn:
        for schema, driver in _DRIVERS:
            if schema == "mf_native_execution" and conn.execute(
                    "SELECT pg_catalog.to_regclass('mf_app.project_revisions') IS NOT NULL"
            ).fetchone() != (True,):
                raise Refused("project_revision_authority_missing")
            if schema == "mf_preparation" and controlled_experiments:
                driver(conn, controlled_variants=True)
            elif schema == "mf_preparation" and restored_ready_reconstruction:
                driver(conn, restored_ready_reconstruction=True)
            else:
                driver(conn)
    catalogs = [schema for schema, _ in _DRIVERS]
    if controlled_experiments:
        from .controlled_store import migrate
        with connect() as conn:
            migrate(conn)
        catalogs.append("mf_experiment")
    return {"schema_version": 1, "status": "ready", "catalogs": catalogs}


def _bind_source(connect, args):
    principal = principal_id(args.principal)
    workspace, project, graph = map(uuid_value, (args.workspace_id, args.project_id, args.graph_id))
    record = ProjectStore(connect).get(principal, project)
    if (record.principal, record.workspace_id, record.project_id) != (principal, workspace, project):
        raise Refused("project_authority_mismatch")
    scope = KnowledgeScope(workspace_id=workspace, project_id=project, graph_id=graph, layer=Layer.source)
    store = ScopeBindingStore(connect)
    bound = store.bind(principal, args.display_graph_id, scope)
    if store.resolve(principal, args.display_graph_id) != bound:
        raise Refused("binding_readback_mismatch")
    return {"schema_version": 1, "status": "bound", "principal": bound.principal,
            "display_graph_id": bound.display_graph_id, "scope": bound.scope.model_dump(mode="json")}


def _register_legacy_report(connect, args):
    from nexaweave_storage.legacy_report import LegacyReportStore, read_original_pair

    meta, markdown = read_original_pair(args.input_dir)
    return LegacyReportStore(connect).register(
        args.principal, args.workspace_id, args.project_id, args.legacy_report_id, meta, markdown,
    )


def _export_legacy_report(connect, args):
    from nexaweave_storage.legacy_report import LegacyReportStore
    from nexaweave_storage.research_bundle_cli import _path, _write_new

    destination = _path(args.output)
    data, receipt = LegacyReportStore(connect).export_archive(
        args.principal, args.workspace_id, args.project_id, args.legacy_report_id,
    )
    _write_new(destination, data)
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    migrate = commands.add_parser("migrate", allow_abbrev=False,
                                  help="install or verify core catalogs and the selected extensions")
    migrate.add_argument("--controlled-experiments", action="store_true",
                         help="install controlled variants and the experiment history catalog")
    migrate.add_argument("--research-transfer", action="store_true",
                         help="install the project transfer journal and enable recovered history indexing")
    migrate.add_argument(_RECONSTRUCTION_FLAG, action="store_true",
                         help="explicitly install or verify restored READY reconstruction authority")
    bind = commands.add_parser("bind-source", help="bind an owned project's source-layer scope")
    register = commands.add_parser("register-legacy-report", help="retain an owned original legacy report pair")
    export = commands.add_parser("export-legacy-report", help="export an owned original legacy report pair")
    for command in (register, export):
        for name in ("principal", "workspace-id", "project-id", "legacy-report-id"):
            command.add_argument("--" + name, required=True)
    register.add_argument("--input-dir", required=True)
    export.add_argument("--output", required=True)
    for command in (migrate, bind, register, export):
        # Preserve established address aliases without accepting a prefix
        # of a privileged migration switch as an opt-in.
        command.add_argument("--database", *(("--dat",) if command is migrate else ()), required=True)
        command.add_argument("--owner-role", *(("--owner",) if command is migrate else ()), required=True)
    for name in ("principal", "workspace-id", "project-id", "graph-id", "display-graph-id"):
        bind.add_argument("--" + name, required=True)
    arguments = sys.argv[1:] if argv is None else list(argv)
    args = parser.parse_args(arguments)
    if args.command == "migrate":
        # Argparse keeps the authority-option prefixes but does not retain the
        # spelling used for a parsed flag. The new opt-in must be exact.
        abbreviated = [token for token in arguments
                       if token.startswith("--") and 2 < len(token) < len(_RECONSTRUCTION_FLAG)
                       and _RECONSTRUCTION_FLAG.startswith(token)]
        if args.controlled_experiments and "--controlled-experiments" not in arguments:
            parser.error("spell --controlled-experiments in full")
        if args.research_transfer and "--research-transfer" not in arguments:
            parser.error("spell --research-transfer in full")
        if abbreviated:
            parser.error("unrecognized arguments: " + " ".join(abbreviated))
    try:
        connect = _connection_factory(args.database, args.owner_role)
        if args.command == "migrate":
            extra = {"controlled_experiments": True} if args.controlled_experiments else {}
            receipt = _migrate(connect, restored_ready_reconstruction=args.restored_ready_reconstruction, **extra)
            if args.research_transfer:
                from nexaweave_storage.transfer_journal import migrate as transfer_migration
                with connect() as conn:
                    transfer_migration(conn)
                receipt["catalogs"].append("mf_transfer")
        elif args.command == "bind-source":
            receipt = _bind_source(connect, args)
        elif args.command == "register-legacy-report":
            receipt = _register_legacy_report(connect, args)
        else:
            receipt = _export_legacy_report(connect, args)
    except Refused as error:
        print(f"operator_bootstrap_refused:{error}", file=sys.stderr)
        return 2
    except Exception:
        print("operator_bootstrap_refused", file=sys.stderr)
        return 2
    print(json.dumps(receipt, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
