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


def tables(config):
    import psycopg
    from psycopg import sql

    con = psycopg.connect(host=config["PG_HOST"], port=int(config["PG_PORT"]),
                          dbname=config["PG_DATABASE"], user=config["PG_USER"],
                          password=config["PG_PASSWORD"], connect_timeout=5)
    rows = {}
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
                    raise ValueError("operations_pending")
            if name in {"mf_execution.reservations", "mf_spending.calls"}:
                if con.execute(sql.SQL("SELECT 1 FROM {} WHERE state=ANY(%s) LIMIT 1").format(relation),
                               (["reserved", "started", "possible", "sent"],)).fetchone():
                    raise ValueError("operations_pending")
            with con.cursor(name="nw_read") as cursor:
                cursor.execute(sql.SQL("""
                    SELECT encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex') COLLATE "C" AS h
                    FROM {} AS t ORDER BY 1
                """).format(relation))
                rows[name] = digest(row[0] for row in cursor)
    return rows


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


if __name__ == "__main__":
    try:
        cfg = {k.removeprefix("KNOWLEDGE_"): v for k, v in json.load(sys.stdin).items()}
        print(json.dumps(dict(tables=tables(cfg), graph=graph(cfg)), sort_keys=True))
    except Exception as error:
        sys.exit(3 if type(error) is ValueError and error.args == ("operations_pending",) else 2)
