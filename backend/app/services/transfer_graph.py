"""Preserve graph directions and origin properties in an inert recovery namespace."""
from __future__ import annotations

from uuid import UUID, uuid5
from .research_package import encode, require, sha


def _group(scope):
    from nexaweave_knowledge.contracts import KnowledgeScope
    obj = KnowledgeScope.model_validate_json(encode(scope))
    require(obj.model_dump(mode="json") == scope)
    return obj.group_id


def _property(v):
    if isinstance(v, list):
        return [_property(x) for x in v]
    if hasattr(v, "iso_format"):
        return v.iso_format()
    if type(v) in (str, int, float, bool, type(None)):
        return v
    raise ValueError("unsupported_graph_property")


def _props(p):
    # Search vectors are derived locally and never portable authority.
    return {k: _property(v) for k, v in p.items() if k not in {"name_embedding","fact_embedding","embedding"}}


def _node_id(labels, props):
    return sha(encode([labels, props["uuid"]]))


def _read(tx, group, scope):
    nodes, edges, ids = [], [], {}
    for r in tx.run("MATCH (n {group_id:$g}) RETURN elementId(n) AS key,labels(n) AS labels,"
                    "properties(n) AS p LIMIT 100001", g=group):
        labels = sorted(r["labels"])
        props = _props(r["p"])
        ident = _node_id(labels, props)
        ids[r["key"]] = ident
        nodes.append(dict(id=ident, labels=labels, properties=props))
    for r in tx.run("MATCH (a)-[r]->(b) WHERE a.group_id=$g OR b.group_id=$g OR r.group_id=$g "
                    "RETURN elementId(a) AS a,elementId(b) AS b,type(r) AS kind,properties(r) AS p LIMIT 200001",
                    g=group):
        require(r["a"] in ids and r["b"] in ids)
        edges.append(dict(source=ids[r["a"]], target=ids[r["b"]], kind=r["kind"], properties=_props(r["p"])))
    require(len(nodes) <= 100000 and len(edges) <= 200000)
    return dict(scope=scope, nodes=sorted(nodes, key=encode), edges=sorted(edges, key=encode))


def fence_graphs(conn, project_id):
    from nexaweave_knowledge.operations import _read_lock_key
    groups = [r[0] for r in conn.execute("SELECT group_id FROM mf_knowledge.scopes "
              "WHERE canonical_scope->>'project_id'=%s ORDER BY group_id", (str(project_id),))]
    for group in groups:
        require(conn.execute("SELECT pg_try_advisory_xact_lock_shared(%s)", (_read_lock_key(group),)).fetchone()[0])
    return groups


def export_graphs(conn, driver, project_id, workspace_id, owner, anchor, fenced):
    scopes = conn.execute("SELECT group_id,canonical_scope,tombstoned FROM mf_knowledge.scopes "
                          "WHERE canonical_scope->>'project_id'=%s ORDER BY group_id FOR SHARE",
                          (str(project_id),)).fetchall()
    graphs = []
    require([r[0] for r in scopes] == fenced)
    with driver.session() as session:
        for group, scope, tombstoned in scopes:
            require(not tombstoned and scope["workspace_id"] == str(workspace_id) and group == _group(scope))
            bound = conn.execute("SELECT principal FROM mf_knowledge.scope_bindings WHERE group_id=%s FOR SHARE",
                                 (group,)).fetchone()
            require(bound is None or bound == (owner,))
            if scope["run_id"]:
                require(scope["graph_id"] == anchor["graph_id"] and conn.execute(
                    "SELECT 1 FROM mf_native_execution.runs r JOIN mf_native_launch.plans p USING(run_id) "
                    "WHERE r.project_id=%s AND r.run_id=%s AND r.principal=%s AND p.principal=r.principal "
                    "AND p.frozen #> '{identity,scope}'=%s::jsonb FOR SHARE",
                    (project_id,UUID(scope["run_id"]),owner,encode(anchor).decode())).fetchone())
            else:
                require(bound == (owner,))
            require(not conn.execute("SELECT 1 FROM mf_knowledge.operations WHERE group_id=%s "
                                    "AND state IN ('pending','running','uncertain') LIMIT 1", (group,)).fetchone())
            graphs.append(session.execute_read(_read, group, scope))
    return graphs


def validate_graphs(graphs, project, docs, history):
    projected = {}
    if history.get("mf_activity.events"):
        from .portable_history import _index
        from .portable_history_native import _journals
        _journals(history, _index(history,UUID(project["project_id"])), projected)
    groups = set()
    passages = {p["evidence_id"]:(doc["text_sha256"],p["excerpt_sha256"])
                for doc in docs for p in doc["passages"]}
    for graph in graphs:
        require(set(graph) == {"scope","nodes","edges"})
        scope = graph["scope"]
        group = _group(scope)
        require(group not in groups and scope["project_id"] == project["project_id"]
                and scope["workspace_id"] == project["workspace_id"])
        groups.add(group)
        if scope["layer"] == "simulation":
            expected_nodes, expected_edges = [], []
            for projection in projected.pop(group, []):
                ids = []
                for node in projection.nodes:
                    ident = _node_id(node["labels"],node["props"])
                    ids.append(ident)
                    expected_nodes.append(dict(id=ident,labels=node["labels"],properties=node["props"]))
                for edge in projection.edges:
                    expected_edges.append(dict(source=ids[edge["start"]],target=ids[edge["end"]],
                                               kind=edge["kind"],properties=edge["props"]))
            require(sorted(expected_nodes,key=encode) == graph["nodes"] and
                    sorted(expected_edges,key=encode) == graph["edges"])
            continue
        nodes = {}
        episodes, markers, uuids = {}, {}, {}
        for n in graph["nodes"]:
            require(set(n) == {"id","labels","properties"})
            props, labels = n["properties"], n["labels"]
            require(labels and sorted(set(labels)) == labels and props["group_id"] == group
                    and n["id"] == _node_id(labels, props) and n["id"] not in nodes)
            require(str(UUID(props["uuid"])) == props["uuid"])
            nodes[n["id"]] = labels
            uuids[n["id"]] = props["uuid"]
            if "Episodic" in labels:
                require(props["uuid"] not in episodes)
                episodes[props["uuid"]] = props
            if "MiroFishIngest" in labels:
                require(props["status"] == "complete")
                require(props["uuid"] not in markers)
                markers[props["uuid"]] = props
                if scope["layer"] == "source":
                    require(set(props.get("evidence_ids", [])) <= passages.keys())
        require(episodes.keys() == markers.keys())
        for ident, marker in markers.items():
            digest = marker.get("sha256")
            if digest is not None:
                ep = episodes[ident]
                require(digest == ep["source_description"] == sha(ep["content"].encode()))
                ids = marker.get("evidence_ids", [])
                if scope["layer"] == "source":
                    require(all(digest == passages[i][0] or (len(ids)==1 and digest == passages[i][1]) for i in ids))
        seen = set()
        for e in graph["edges"]:
            require(set(e) == {"source","target","kind","properties"} and encode(e) not in seen)
            seen.add(encode(e))
            props = e["properties"]
            require(props.get("group_id", group) == group and set(props.get("episodes", [])) <= episodes.keys())
            for prop, key in (("source_node_uuid","source"),("target_node_uuid","target")):
                require(props.get(prop,uuids[e[key]]) == uuids[e[key]])
            a,b = nodes[e["source"]],nodes[e["target"]]
            require((e["kind"] == "MENTIONS" and "Episodic" in a and "Entity" in b)
                    or (e["kind"] == "RELATES_TO" and "Entity" in a and "Entity" in b))
    require(not projected)


def _projection(graphs, target):
    nodes,edges = [],[]
    for graph in graphs:
        group = _group(graph["scope"])
        def key(value):
            return str(uuid5(target, group + ":" + value))
        for n in graph["nodes"]:
            nodes.append(dict(id=key(n["id"]), body=encode(n).decode(), scope=encode(graph["scope"]).decode()))
        for e in graph["edges"]:
            edges.append(dict(a=key(e["source"]), b=key(e["target"]), body=encode(e).decode()))
    return sorted(nodes,key=encode),sorted(edges,key=encode)


def _lock_target( tx, target, pin, cancel):
    # PostgreSQL can disappear while a Bolt commit is in flight. The graph
    # serializes both outcomes too. A cancelled destination cannot be revived.
    row = tx.run("MERGE (f:NexaTransferFence {target:$t}) "
                 "ON CREATE SET f.pin=$pin, f.cancelled=false "
                 "SET f.serial=coalesce(f.serial,0)+1 "
                 "RETURN f.pin AS pin,f.cancelled AS cancelled", t=str(target),pin=pin).single(strict=True)
    require(row["pin"] == pin and (cancel or not row["cancelled"]))


def reconcile_graphs(driver, target, graphs, *, write=False, cancel=False):
    """Read after every commit. A lost reply never authorizes a second insertion."""
    expected = _projection(graphs, target)
    if not graphs:
        return
    pin = sha(encode(graphs))
    def read(tx):
        require(not tx.run("MATCH (n:NexaRecovered {target:$t})-[r]-(b) "
                           "WHERE type(r)<>'NEXA_ARCHIVED' OR NOT b:NexaRecovered OR "
                           "b.target IS NULL OR b.target<>$t RETURN 1 LIMIT 1",t=str(target)).single())
        nodes = [dict(r) for r in tx.run("MATCH (n:NexaRecovered {target:$t}) "
                 "RETURN n.id AS id,n.body AS body,n.scope AS scope", t=str(target))]
        edges = [dict(r) for r in tx.run("MATCH (a)-[r:NEXA_ARCHIVED]->(b) WHERE a.target=$t OR b.target=$t "
                 "RETURN a.id AS a,b.id AS b,r.body AS body", t=str(target))]
        return sorted(nodes,key=encode), sorted(edges,key=encode)
    with driver.session() as session:
        if write or cancel:
            session.run("CREATE CONSTRAINT nexa_transfer_fence_v1 IF NOT EXISTS "
                        "FOR (f:NexaTransferFence) REQUIRE f.target IS UNIQUE").consume()
            require(session.run("SHOW CONSTRAINTS YIELD type,labelsOrTypes,properties "
                                "WHERE type='UNIQUENESS' AND labelsOrTypes=['NexaTransferFence'] "
                                "AND properties=['target'] RETURN count(*) AS count").single()["count"] == 1)
        with session.begin_transaction(timeout=60) as tx:
            if write or cancel:
                _lock_target(tx,target,pin,cancel)
            else:
                require(tx.run("MATCH (f:NexaTransferFence {target:$t,pin:$pin,cancelled:false}) "
                               "RETURN count(*) AS count",t=str(target),pin=pin).single()["count"] == 1)
            current = read(tx)
            if cancel:
                require(current == ([], []) or current == expected)
                tx.run("MATCH (a:NexaRecovered {target:$t})-[r:NEXA_ARCHIVED]->"
                       "(b:NexaRecovered {target:$t}) DELETE r",t=str(target)).consume()
                tx.run("MATCH (a:NexaRecovered {target:$t}) DELETE a",t=str(target)).consume()
                tx.run("MATCH (f:NexaTransferFence {target:$t}) SET f.cancelled=true",t=str(target)).consume()
                require(read(tx) == ([], []))
                tx.commit()
                return
            if current != expected:
                require(write and current == ([], []))
                tx.run("UNWIND $rows AS row CREATE (n:NexaRecovered {target:$t}) SET n += row",
                       rows=expected[0], t=str(target)).consume()
                tx.run("UNWIND $rows AS row MATCH (a:NexaRecovered {target:$t,id:row.a}),"
                       "(b:NexaRecovered {target:$t,id:row.b}) CREATE (a)-[:NEXA_ARCHIVED {body:row.body}]->(b)",
                       rows=expected[1], t=str(target)).consume()
                require(read(tx) == expected)
            tx.commit()
        require(session.execute_read(read) == expected)


def discard_unpublished(driver, target, graphs):
    """Only remove a complete matching, fenced archive. Never detach unknown edges."""
    reconcile_graphs(driver,target,graphs,cancel=True)
