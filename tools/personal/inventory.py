"""Collect a quiescent inventory with the installed knowledge interpreter."""
import hashlib
import json
import sys


def digest(values):
    result = hashlib.sha256()
    count = 0
    for value in values:
        result.update(bytes.fromhex(value))
        count += 1
    return [count, result.hexdigest()]


def pending_delivery(con):
    # A worker can time out just before its parent records a provider reply.
    # Copy that late receipt only with a stopped, unpublished report and its full hold.
    # Never release, reconcile or rewrite spending rows during a backup.
    return con.execute("""
        SELECT 1 FROM mf_spending.calls c
        WHERE c.state='sent' AND NOT EXISTS (
            SELECT 1 FROM mf_spending.operations o
            JOIN mf_execution.reservations r USING (account_id,operation_id,attempt_id)
            JOIN mf_execution.accounts a ON a.account_id=o.account_id
            JOIN mf_report.plans p ON p.report_id=o.operation_id AND p.attempt_id=o.attempt_id
            WHERE o.account_id=c.account_id AND o.operation_id=c.operation_id
              AND p.frozen->'configuration'->>'account_id'=o.account_id::text
              AND p.principal=a.principal AND r.fingerprint=o.fingerprint
              AND (p.state='failed' OR (p.state='uncertain' AND p.error_code='report_uncertain'))
              AND p.first_possible_request AND p.receipt IS NULL AND p.manifest IS NULL
              AND p.cleanup='{"known":true,"pending":false,"owner_thread_alive":false}'::jsonb
              AND r.state='uncertain' AND r.error_code='dispatch_uncertain'
              AND r.ceiling_microusd=o.ceiling AND r.ceiling_microusd>=c.maximum
              AND o.closed_at IS NULL AND c.response_at IS NOT NULL
              AND c.provider_id_sha256 IS NOT NULL AND c.calculated IS NOT NULL
              AND c.confirmed IS NULL
        ) LIMIT 1
    """).fetchone() is not None


def tables(config):
    import psycopg
    from psycopg import sql

    con = psycopg.connect(host=config["PG_HOST"], port=int(config["PG_PORT"]),
                          dbname=config["PG_DATABASE"], user=config["PG_USER"],
                          password=config["PG_PASSWORD"], connect_timeout=5)
    rows = {}
    pending = False
    with con:
        con.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE READ ONLY DEFERRABLE")
        con.execute("SET LOCAL statement_timeout='90s'")
        con.execute("SET LOCAL TIME ZONE 'UTC'")
        con.execute("SET LOCAL bytea_output='hex'")
        names = con.execute("""
            SELECT n.nspname,c.relname FROM pg_class c JOIN pg_namespace n ON c.relnamespace=n.oid
            WHERE left(n.nspname,3)='mf_' AND c.relkind IN ('r','p') ORDER BY 1,2
        """).fetchall()
        if not {("mf_app", "schema_migrations"), ("mf_execution", "accounts"),
                ("mf_knowledge", "scope_bindings")} <= set(names):
            raise ValueError("catalog")
        for schema, table in names:
            name = schema + "." + table
            relation = sql.Identifier(schema, table)
            if name in {"mf_knowledge.operations", "mf_preparation.plans", "mf_report.plans",
                        "mf_followup.turns", "mf_native_launch.plans", "mf_native_execution.runs",
                        "mf_actor.operations", "mf_transfer.imports"}:
                if con.execute(sql.SQL("SELECT 1 FROM {} WHERE state=ANY(%s) LIMIT 1").format(relation),
                               (["queued", "pending", "running", "generating", "preparing",
                                 "starting", "staged", "graph"],)).fetchone():
                    pending = True
            if name == "mf_spending.calls" and pending_delivery(con):
                pending = True
            if name in {"mf_execution.reservations", "mf_spending.calls"}:
                if con.execute(sql.SQL("SELECT 1 FROM {} WHERE state=ANY(%s) LIMIT 1").format(relation),
                               (["reserved", "started", "possible"],)).fetchone():
                    pending = True
            with con.cursor(name="nw_read") as cursor:
                cursor.execute(sql.SQL("""
                    SELECT encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex') COLLATE "C" AS h
                    FROM {} AS t ORDER BY 1
                """).format(relation))
                rows[name] = digest(row[0] for row in cursor)
    return rows, pending


def graph(config):
    from neo4j import GraphDatabase

    def canonical(value):
        if isinstance(value, dict):
            return {k: canonical(v) for k, v in value.items()}
        if isinstance(value, list):
            return [canonical(v) for v in value]
        if isinstance(value, bytes):
            return {"bytes": value.hex()}
        if hasattr(value, "iso_format"):
            return {"temporal": value.iso_format()}
        return value

    def read(session, query):
        hashes = []
        for row in session.run(query):
            record = canonical(dict(row))
            if "labels" in record:
                record["labels"].sort()
            data = json.dumps(record, ensure_ascii=False, allow_nan=False,
                              separators=(",", ":"), sort_keys=True).encode()
            hashes.append(hashlib.sha256(data).hexdigest())
        return digest(sorted(hashes))

    with GraphDatabase.driver(config["NEO4J_URI"], auth=(config["NEO4J_USER"], config["NEO4J_PASSWORD"]),
                              connection_timeout=5) as driver, driver.session(database="neo4j") as session:
        return {
            "nodes": read(session, "MATCH (n) RETURN id(n) AS id, labels(n) AS labels, properties(n) AS props"),
            "edges": read(session, "MATCH (a)-[r]->(b) RETURN id(a) AS src, type(r) AS kind, "
                          "properties(r) AS props, id(b) AS dest"),
        }


def main():
    try:
        cfg = {k.removeprefix("KNOWLEDGE_"): v for k, v in json.load(sys.stdin).items()}
        rows, pending = tables(cfg)
        topology = graph(cfg)
        # Only issue this receipt after both stores passed the complete read.
        # Pending work never produces a usable backup inventory.
        if pending:
            print("operations_pending")
            return 3
        print(json.dumps(dict(tables=rows, graph=topology), sort_keys=True))
        return 0
    except Exception:
        return 2


if __name__ == "__main__":
    sys.exit(main())
