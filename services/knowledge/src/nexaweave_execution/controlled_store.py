"""Immutable, project-bound experiment plans and comparative report snapshots."""
from contextlib import contextmanager
from hashlib import sha256
import json

from psycopg.types.json import Jsonb


_SCHEMA = """
CREATE SCHEMA mf_experiment;
REVOKE ALL ON SCHEMA mf_experiment FROM PUBLIC;
CREATE TABLE mf_experiment.plans(
  experiment_id uuid PRIMARY KEY, principal text NOT NULL, project_id uuid NOT NULL,
  project_revision bigint NOT NULL, scope_sha256 text NOT NULL, revision text NOT NULL,
  body jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  CHECK(length(revision)=64 AND length(scope_sha256)=64)
);
CREATE INDEX plans_scope ON mf_experiment.plans(principal,project_id,scope_sha256,created_at);
CREATE TABLE mf_experiment.reports(
  experiment_id uuid NOT NULL REFERENCES mf_experiment.plans,
  digest text NOT NULL CHECK(length(digest)=64), snapshot jsonb NOT NULL,
  report bytea NOT NULL CHECK(octet_length(report) BETWEEN 1 AND 2097152),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY(experiment_id,digest)
);
CREATE TABLE mf_experiment.migration(version integer PRIMARY KEY, checksum text NOT NULL);
"""


def migrate(conn):
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(891422517)")
        created, = conn.execute("SELECT to_regnamespace('mf_experiment') IS NOT NULL").fetchone()
        checksum = sha256(_SCHEMA.encode()).hexdigest()
        if not created:
            conn.execute(_SCHEMA)
            conn.execute('INSERT INTO mf_experiment.migration VALUES (1,%s)', (checksum,))
        if conn.execute('SELECT * FROM mf_experiment.migration').fetchall() != [(1, checksum)]:
            raise ValueError('experiment migration mismatch')
        conn.execute('SELECT p.body,p.revision,p.scope_sha256,r.report,r.snapshot,r.digest '
                     'FROM mf_experiment.plans p JOIN mf_experiment.reports r USING(experiment_id) LIMIT 0')


def _sha(value):
    return sha256(json.dumps(value, ensure_ascii=True, allow_nan=False, sort_keys=True,
                             separators=(',', ':')).encode('ascii')).hexdigest()


class ExperimentStore:
    def __init__(self, connect, principal, scope, graph):
        self.connect = connect
        self.binding = (principal, scope['project_id'], _sha([scope, graph]))

    @contextmanager
    def session(self, key=None):
        """Serialize plan issue and queue mutations across tabs without holding a project row."""
        with self.connect() as conn, conn.transaction():
            conn.execute("SET LOCAL statement_timeout='5s'")
            conn.execute("SET LOCAL lock_timeout='2s'")
            conn.execute("SET LOCAL idle_in_transaction_session_timeout='150s'")
            if key:
                locked, = conn.execute(
                    "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 12045))", (key,)).fetchone()
                if not locked:
                    raise BlockingIOError()
            yield conn

    def find(self, conn, key):
        row = conn.execute(
            'SELECT revision,body FROM mf_experiment.plans WHERE experiment_id=%s AND principal=%s '
            'AND project_id=%s AND scope_sha256=%s', (key, *self.binding)).fetchone()
        if row is None:
            return None
        revision, body = row
        if (_sha(body) != revision or body['experiment_id'] != key or body['project_id'] != self.binding[1]
                or body['scope_sha256'] != self.binding[2]):
            raise ValueError('inconsistent experiment')
        return dict(body, revision=revision)

    def save(self, conn, body):
        saved = conn.execute(
            'INSERT INTO mf_experiment.plans(experiment_id,principal,project_id,scope_sha256,project_revision,'
            'revision,body) VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING revision',
            (body['experiment_id'], *self.binding, body['project_revision'], _sha(body), Jsonb(body))).fetchone()
        if not saved:
            raise ValueError('already bound')
        return dict(body, revision=saved[0])

    def history(self, conn, offset):
        return conn.execute(
            'SELECT experiment_id::text FROM mf_experiment.plans WHERE principal=%s AND project_id=%s '
            'AND scope_sha256=%s ORDER BY created_at DESC,experiment_id LIMIT 51 OFFSET %s',
            (*self.binding, offset)).fetchall()

    @staticmethod
    def reports(conn, key):
        return [dict(row[1], digest=row[0]) for row in conn.execute(
            "SELECT digest,snapshot->'query' FROM mf_experiment.reports WHERE experiment_id=%s "
            "ORDER BY created_at DESC,digest LIMIT 101", (key,))]

    @staticmethod
    def read(conn, key, digest):
        return conn.execute('SELECT snapshot,report FROM mf_experiment.reports '
                            'WHERE experiment_id=%s AND digest=%s', (key, digest)).fetchone()

    def publish(self, conn, key, digest, snapshot, raw):
        conn.execute('INSERT INTO mf_experiment.reports(experiment_id,digest,snapshot,report) '
                     'VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING', (key, digest, Jsonb(snapshot), raw))
        if self.read(conn, key, digest) != (snapshot, raw):
            raise ValueError('conflicting comparison')
