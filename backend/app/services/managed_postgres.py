"""Admission for an already migrated, dedicated managed PostgreSQL database."""
from __future__ import annotations

import json
import os
import re
from uuid import UUID

from .knowledge_ingestion_client import _scope_group

OWNER_KEY = "NEXAWEAVE_MANAGED_PG_OWNER"
_ROLE = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_FORBIDDEN = {"NEXAWEAVE_RECOVERY_READER_OWNER", "NEXAWEAVE_APPSTORE_DSN", "MIROFISH_APPSTORE_DSN"}
_TABLES = {
    "mf_app": ("schema_migrations projects project_revisions research_imports source_revisions passage_evidence "
               "legacy_reports source_binaries investigations investigation_claims investigation_turns "
               "report_assessments report_review_intents report_review_results"),
    "mf_knowledge": "schema_migrations scopes scope_bindings operations attempts scope_admissions",
    "mf_execution": "schema_migrations accounts reservations",
    "mf_spending": "schema_migrations calls cap_increases events operations preparation_terms",
    "mf_preparation": "schema_migrations plans seed_pairs",
    "mf_native_execution": "schema_migrations runs",
    "mf_native_launch": "schema_migrations plans",
    "mf_actor": "schema_migrations operations slots conversations",
    "mf_activity": "schema_migrations recordings comparisons events",
    "mf_report": "schema_migrations plans",
    "mf_followup": "schema_migrations histories turns",
    "mf_experiment": "migration plans reports",
    "mf_transfer": "version exports imports parts search",
}
_OPTIONAL = {"mf_experiment", "mf_transfer"}
_EXTRA_PREPARATION = {"seed_ensembles", "seed_ensemble_members", "controlled_variants", "controlled_members",
                      "restored_ready", "restored_ready_reconstruction_claims"}
_METADATA = {"schema_migrations", "migration", "version"}
_DELETE = {"mf_knowledge.scope_admissions", "mf_transfer.parts"}
# PostgreSQL needs UPDATE for row locks. Permit the binding lock but forbid
# replacement via RLS. Keep project, account and scope identity columns private.
_COLUMNS = {
    "mf_knowledge.scope_bindings": "group_id",
    "mf_knowledge.scopes": "tombstoned",
    "mf_execution.accounts": "cap_microusd",
    "mf_app.projects": "current_revision",
}
_NO_INSERT = {"mf_knowledge.scope_bindings", "mf_execution.accounts"}

_IDENTITY = """
    SELECT current_database(), session_user, current_user, m.rolname, d.oid, r.oid, m.oid
    FROM pg_catalog.pg_database d
    JOIN pg_catalog.pg_roles m ON m.oid = d.datdba
    JOIN pg_catalog.pg_roles r ON r.rolname = current_user
    WHERE d.datname = current_database() AND m.oid <> r.oid
      AND current_setting('search_path') = 'pg_catalog'
      AND current_setting('transaction_isolation') = 'read committed'
      AND current_setting('transaction_read_only') = 'off'
      AND current_setting('row_security') = 'on'
      AND current_setting('session_replication_role') = 'origin'
      AND NOT (m.rolcanlogin OR m.rolsuper OR m.rolcreatedb OR m.rolcreaterole
               OR m.rolreplication OR m.rolbypassrls)
      AND r.rolcanlogin AND NOT (r.rolsuper OR r.rolcreatedb OR r.rolcreaterole
               OR r.rolreplication OR r.rolbypassrls OR r.rolinherit)
      AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members
                      WHERE member IN (r.oid,m.oid) OR roleid IN (r.oid,m.oid))
      AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_stat_activity WHERE usesysid = m.oid)
      AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_shdepend
                      WHERE refclassid = 'pg_authid'::regclass AND refobjid = r.oid AND deptype = 'o')
      AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_parameter_acl p,
                                      LATERAL pg_catalog.aclexplode(p.paracl) a
                      WHERE a.grantee IN (0,r.oid))
      AND NOT EXISTS (SELECT 1 FROM pg_catalog.aclexplode(d.datacl) a
                      WHERE a.grantee NOT IN (m.oid,r.oid))
      AND d.datacl IS NOT NULL
      AND NOT pg_catalog.has_database_privilege(d.oid,'CREATE,TEMPORARY,CONNECT WITH GRANT OPTION')
      AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace n
                      WHERE pg_catalog.has_schema_privilege(n.oid,'CREATE,USAGE WITH GRANT OPTION'))
      AND NOT EXISTS (
          SELECT 1 FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON p.pronamespace=n.oid
          WHERE n.nspname NOT IN ('pg_catalog','information_schema')
            AND (p.prosecdef OR p.proowner <> m.oid OR p.prorettype <> 'trigger'::regtype
                 OR pg_catalog.has_function_privilege(p.oid,'EXECUTE WITH GRANT OPTION')))
"""

# This profile uses a dedicated database. No third-party schemas, foreign
# relations, elevated object ACLs or unreviewed public data grants. Membership
# is forbidden above, so only the login and PUBLIC ACL entries can apply.
_CATALOG = """
    SELECT n.nspname,c.relname,c.relkind,n.nspowner=%(owner)s AND c.relowner=%(owner)s
           AND has_schema_privilege(n.oid,'USAGE'),
           ARRAY(SELECT CASE WHEN a.is_grantable OR a.grantee <> %(login)s THEN 'GRANT' ELSE a.privilege_type END
                 FROM aclexplode(c.relacl) a WHERE a.grantee <> %(owner)s),
           ARRAY(SELECT CASE WHEN a.is_grantable OR a.grantee <> %(login)s THEN 'GRANT'
                             ELSE a.privilege_type || ':' || att.attname::text END
                 FROM pg_catalog.pg_attribute att CROSS JOIN LATERAL aclexplode(att.attacl) a
                 WHERE att.attrelid=c.oid AND a.grantee <> %(owner)s),
           c.relrowsecurity, CASE WHEN c.relrowsecurity THEN
                row_security_active(c.oid) AND EXISTS (
                    SELECT 1 FROM pg_catalog.pg_policy p WHERE p.polrelid=c.oid
                    AND p.polcmd='w' AND p.polpermissive AND %(login)s::oid=ANY(p.polroles)
                    AND pg_get_expr(p.polqual,c.oid)='true')
                AND NOT EXISTS (
                    SELECT 1 FROM pg_catalog.pg_policy p WHERE p.polrelid=c.oid
                    AND p.polcmd IN ('*','w') AND p.polpermissive
                    AND pg_get_expr(p.polwithcheck,c.oid) IS DISTINCT FROM 'false')
                ELSE false END
    FROM pg_catalog.pg_namespace n LEFT JOIN pg_catalog.pg_class c ON c.relnamespace=n.oid
    WHERE n.nspname NOT IN ('pg_catalog','information_schema','pg_toast')
      AND NOT (n.nspname='public' AND c.oid IS NULL)
      AND n.nspname !~ '^pg_(toast_)?temp_[0-9]+$'
    LIMIT 513
"""

_BINDING = """
    SELECT b.created_at, s.created_at, p.created_at, p.display_id, a.created_at,
           anchor.digest, p.current_revision
    FROM mf_knowledge.scope_bindings b
    JOIN mf_knowledge.scopes s USING(group_id)
    JOIN mf_app.projects p ON p.principal=b.principal
    JOIN mf_app.project_revisions anchor ON anchor.project_id=p.project_id AND anchor.revision=%s
    JOIN mf_app.project_revisions live ON live.project_id=p.project_id AND live.revision=p.current_revision
    JOIN mf_execution.accounts a ON a.project_id=p.project_id AND a.principal=p.principal
    WHERE b.principal=%s AND b.display_graph_id=%s AND s.group_id=%s
      AND NOT s.tombstoned AND s.canonical_scope=%s::jsonb
      AND p.workspace_id=%s AND p.project_id=%s AND a.account_id=%s
"""


def _check_catalog(rows):
    schemas = set()
    tables = set()
    if len(rows) > 512:
        raise ValueError("managed catalog size mismatch")
    for schema, table, kind, owned, grants, columns, rls, protected in rows:
        if not owned or schema not in _TABLES or kind not in ("r", "i", "S"):
            raise ValueError("managed catalog ownership mismatch")
        if kind != "r":
            if grants or columns:
                raise ValueError("unexpected managed object grant")
            continue
        name = schema + "." + table
        if table not in _TABLES[schema].split() and not (schema == "mf_preparation" and table in _EXTRA_PREPARATION):
            raise ValueError("unknown managed table")
        tables.add(name)
        schemas.add(schema)
        expected = {"SELECT"}
        allowed_columns = set()
        if table not in _METADATA:
            if name not in _NO_INSERT:
                expected.add("INSERT")
            if name in _COLUMNS:
                allowed_columns.add("UPDATE:" + _COLUMNS[name])
            else:
                expected.add("UPDATE")
            if name in _DELETE:
                expected.add("DELETE")
        lock_only = name == "mf_knowledge.scope_bindings"
        if (set(grants) != expected or set(columns) != allowed_columns
                or rls != lock_only or (lock_only and not protected)):
            raise ValueError("managed catalog privileges mismatch")
    required = {schema + "." + table for schema, names in _TABLES.items()
                if schema not in _OPTIONAL or schema in schemas for table in names.split()}
    if not required <= tables:
        raise ValueError("incomplete managed catalog")


def runtime_factory(settings, owner, account, revision):
    """Prime once before publishing the factory. Hand callers a fresh IDLE connection."""
    import psycopg

    pg = dict(settings.child_environment)
    host, database, login = (pg["KNOWLEDGE_PG_" + key] for key in ("HOST", "DATABASE", "USER"))
    if (host not in {"127.0.0.1", "::1"} or not _ROLE.fullmatch(login) or not _ROLE.fullmatch(owner)
            or owner == login or not pg["KNOWLEDGE_PG_PASSWORD"] or not _ROLE.fullmatch(database)):
        raise ValueError("invalid managed PostgreSQL identity")
    scope = settings.scope.copy()
    binding = (revision, settings.principal, settings.display_graph_id, _scope_group(scope),
               json.dumps(scope), UUID(scope["workspace_id"]), UUID(scope["project_id"]), account)

    def open_checked(expected):
        if (os.environ.get(OWNER_KEY) != owner or settings.child_environment != pg or settings.scope != scope
                or any(key.upper().startswith("PG") or key.upper() in _FORBIDDEN for key in os.environ)):
            raise ValueError("managed PostgreSQL settings mismatch")
        conn = psycopg.connect(
            host=host, hostaddr=host, port=int(pg["KNOWLEDGE_PG_PORT"]), dbname=database,
            user=login, password=pg["KNOWLEDGE_PG_PASSWORD"], passfile=os.devnull, connect_timeout=3,
            require_auth="scram-sha-256",
            options="-c statement_timeout=5000 -c lock_timeout=2000 -c idle_in_transaction_session_timeout=10000 "
                    "-c search_path=pg_catalog",
        )
        try:
            with conn.transaction():
                identity = conn.execute(_IDENTITY).fetchone()
                if not identity or identity[:4] != (database, login, login, owner):
                    raise ValueError("managed database authority mismatch")
                rows = conn.execute(_CATALOG, {"login": identity[5], "owner": identity[6]}).fetchall()
                _check_catalog(rows)
                row = conn.execute(_BINDING, binding).fetchone()
                # A valid project may advance after startup. Require the original
                # revision and its digest as well as the current live revision.
                if not row or row[-1] < revision or (expected is None and row[-1] != revision):
                    raise ValueError("managed project binding mismatch")
                stamp = (identity, row[:-1])
                if expected is not None and stamp != expected:
                    raise ValueError("managed project incarnation mismatch")
            return conn, stamp
        except BaseException:
            conn.close()
            raise

    initial, stamp = open_checked(None)
    initial.close()

    def connect():
        return open_checked(stamp)[0]

    return connect
