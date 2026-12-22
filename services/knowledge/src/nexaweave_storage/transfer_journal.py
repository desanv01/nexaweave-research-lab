"""Explicit one-way installation for private research recovery. No application-time DDL."""
from hashlib import sha256

_SCHEMA = """
CREATE SCHEMA mf_transfer;
CREATE TABLE mf_transfer.version (
    version integer PRIMARY KEY CHECK(version=1), ddl_hash char(64) NOT NULL
);
CREATE TABLE mf_transfer.exports (
    operation_id uuid PRIMARY KEY, principal text NOT NULL, workspace_id uuid NOT NULL,
    anchor uuid NOT NULL REFERENCES mf_app.projects(project_id), anchor_revision integer NOT NULL,
    graph_id uuid NOT NULL, digest char(64) NOT NULL CHECK(digest ~ '^[0-9a-f]{64}$'),
    selection_sha256 char(64) NOT NULL, byte_length bigint NOT NULL CHECK(byte_length>0),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE mf_transfer.imports (
    operation_id uuid PRIMARY KEY, principal text NOT NULL, workspace_id uuid NOT NULL,
    anchor uuid NOT NULL REFERENCES mf_app.projects(project_id), anchor_revision integer NOT NULL,
    graph_id uuid NOT NULL, target_id uuid NOT NULL UNIQUE, target_workspace uuid NOT NULL UNIQUE,
    digest char(64) NOT NULL CHECK(digest ~ '^[0-9a-f]{64}$'),
    state text NOT NULL CHECK(state IN ('staged','graph','completed','cancelled')),
    mapping jsonb, target_digest char(64), created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX transfer_active ON mf_transfer.imports(principal,anchor,graph_id,digest)
    WHERE state <> 'cancelled';
CREATE TABLE mf_transfer.parts (
    operation_id uuid REFERENCES mf_transfer.imports(operation_id),
    ordinal integer NOT NULL CHECK(ordinal >= 0), content bytea NOT NULL,
    PRIMARY KEY(operation_id,ordinal)
);
CREATE TABLE mf_transfer.search (
    operation_id uuid REFERENCES mf_transfer.imports(operation_id),
    evidence_id uuid NOT NULL, passage text NOT NULL,
    PRIMARY KEY(operation_id,evidence_id)
);
CREATE INDEX transfer_search_tokens ON mf_transfer.search USING gin(to_tsvector('simple',passage));
"""
_PIN = sha256(_SCHEMA.encode()).hexdigest()


def check(conn):
    if (conn.execute("SELECT version,ddl_hash FROM mf_transfer.version").fetchall() != [(1, _PIN)]
            or conn.execute("SELECT count(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n "
                            "ON c.relnamespace=n.oid WHERE n.nspname='mf_transfer' AND c.relkind='r' "
                            "AND c.relname IN ('imports','parts','search','version','exports')").fetchone() != (5,)):
        raise ValueError("transfer_schema_mismatch")


def migrate(conn):
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(208913001)")
        if conn.execute("SELECT to_regnamespace('mf_transfer')").fetchone() == (None,):
            conn.execute(_SCHEMA)
            conn.execute("INSERT INTO mf_transfer.version VALUES (1,%s)", (_PIN,))
        check(conn)
