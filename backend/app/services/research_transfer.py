"""One owner, one immutable transfer, one fresh destination. No execution authority."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import UUID, uuid4, uuid5

from .research_package import encode, pack, require, sha, unpack
from .transfer_graph import export_graphs, reconcile_graphs


class TransferError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _assert(ok, code="conflict"):
    if not ok:
        raise TransferError(code)


def _receipt(row):
    op, digest, state, target = row[:4]
    return dict(operation_id=str(op), sha256=digest, state=state, target_id=str(target))


def _view(data, receipt, mapping, summary):
    return dict(receipt=receipt, summary=summary, documents=data["documents"], mapping=mapping,
                graphs=data["graphs"], history=data["history"],
                archives=[dict(name=a["name"],sha256=a["sha256"],byte_length=a["size"])
                          for a in data["history"].get("archives", [])],
                legacy=[{k:v for k,v in r.items() if k != "files"} for r in data["legacy"]])


def _revisions(conn, project):
    rows = conn.execute("SELECT revision,snapshot,evidence,digest,created_at FROM mf_app.project_revisions "
                        "WHERE project_id=%s ORDER BY revision", (project,))
    return [dict(revision=n, snapshot=s, evidence=e, digest=h,
                 created_at=stamp.astimezone(timezone.utc).isoformat()) for n,s,e,h,stamp in rows]


def _snapshot(data, target, mapping):
    from nexaweave_storage.validation import canonical_payload
    name = "recovered_" + target.hex
    project = data["project"]
    if project["revisions"]:
        source = project["revisions"][-1]
        snap = dict(source["snapshot"], project_id=name, graph_id=None, graph_build_task_id=None,
                    zep_batch_id=None, zep_batch_operation_id=None, status="created", error=None)
        # Paths are historical metadata only and must never become active destination paths.
        snap["files"] = []
        pairs = {(d["source_revision"], p["evidence_id"]) for d in data["documents"] for p in d["passages"]}
        evidence = [dict(e, source_revision=mapping[e["source_revision"]], evidence_id=mapping[e["evidence_id"]],
                         object_key="recovered/" + mapping[e["evidence_id"]])
                    for e in source["evidence"] if data["history"] and
                    (e["source_revision"],e["evidence_id"]) in pairs]
    else:
        stamp = datetime.now(timezone.utc).isoformat()
        snap = dict(project_id=name, name="Recovered collection", status="created", created_at=stamp,
                    updated_at=stamp, files=[], total_text_length=sum(d["codepoint_length"] for d in data["documents"]),
                    ontology=None, analysis_summary=None, graph_id=None, graph_build_task_id=None, zep_batch_id=None,
                    zep_batch_operation_id=None, simulation_requirement=None,chunk_size=0,chunk_overlap=0,error=None)
        evidence = []
    return canonical_payload(snap, evidence, name)


def _verify_target(conn, target, target_workspace, owner, data, mapping, pin):
    from nexaweave_storage.portable_documents import export_documents, document_mapping
    from nexaweave_storage.portable_legacy import export_legacy
    rows = conn.execute("SELECT p.current_revision,v.digest,v.snapshot,v.evidence FROM mf_app.projects p "
                        "JOIN mf_app.project_revisions v ON v.project_id=p.project_id AND v.revision=1 "
                        "WHERE p.project_id=%s AND p.principal=%s AND p.workspace_id=%s FOR SHARE",
                        (target,owner,target_workspace)).fetchone()
    _assert(rows and rows[0] == 1, "not_found")
    from nexaweave_storage.validation import canonical_payload
    _assert(canonical_payload(rows[2],rows[3],"recovered_"+target.hex)[2] == rows[1])
    docs, _ = export_documents(conn, target)
    _assert(mapping == document_mapping(data["documents"], target))
    expected = {mapping[d["source_revision"]]:d for d in data["documents"]}
    _assert(len(docs) == len(expected))
    for actual in docs:
        original = expected[actual["source_revision"]]
        _assert(all(actual[k] == original[k] for k in ("name","text","text_sha256","recorded_at")))
        _assert([dict(p, evidence_id=mapping[p["evidence_id"]]) for p in original["passages"]] == actual["passages"])
        _assert(bool(actual["original"]) == bool(original["original"]))
        if original["original"]:
            _assert(all(actual["original"][k] == original["original"][k]
                        for k in ("media_type","sha256","byte_length","document_map")))
    reports = export_legacy(conn, target)
    _assert(sorted(map(encode,reports)) == sorted(encode(r) for r in data["legacy"] if r["kind"] == "report"))
    current = sha(encode([rows[1], docs, reports]))
    _assert(pin is None or current == pin)
    return current


class Transfer:
    def __init__(self, settings, connect, driver):
        self.connect, self.driver = connect, driver
        self.scope = settings.scope
        self.owner = settings.principal
        self.graph = settings.display_graph_id
        self.project = UUID(self.scope["project_id"])
        self.workspace = UUID(self.scope["workspace_id"])
        self.binding = UUID(self.scope["graph_id"])
        self.keys = (self.owner, self.workspace, self.project, self.binding)

    def authority(self, conn):
        from nexaweave_storage.transfer_journal import check
        from .transfer_graph import _group
        check(conn)
        _assert(self.scope["layer"] == "source" and not self.scope["run_id"] and not self.scope["branch_id"], "unauthorized")
        row = conn.execute("SELECT p.display_id,p.current_revision FROM mf_app.projects p "
                           "JOIN mf_knowledge.scope_bindings b ON b.principal=p.principal "
                           "JOIN mf_knowledge.scopes s ON b.group_id=s.group_id "
                           "WHERE p.principal=%s AND p.workspace_id=%s AND p.project_id=%s "
                           "AND b.display_graph_id=%s AND b.group_id=%s AND NOT s.tombstoned FOR SHARE",
                           (*self.keys[:3], self.graph, _group(self.scope))).fetchone()
        _assert(row, "not_found")
        return row

    def catalog(self):
        with self.connect() as conn:
            _, revision = self.authority(conn)
            sources = conn.execute("SELECT source_revision,name FROM mf_app.source_revisions WHERE project_id=%s "
                                   "ORDER BY recorded_at,source_revision", (self.project,))
            receipts = conn.execute("SELECT operation_id,digest,state,target_id FROM mf_transfer.imports "
                                    "WHERE principal=%s AND workspace_id=%s AND anchor=%s AND graph_id=%s "
                                    "ORDER BY created_at DESC", self.keys)
            return dict(revision=revision, sources=[dict(source_revision=str(s), name=n) for s,n in sources],
                        operations=[_receipt(r) for r in receipts])

    def export(self, revision, selection=None, *, expected=None):
        from nexaweave_storage.portable_documents import export_documents
        from nexaweave_storage.portable_legacy import export_legacy
        from .portable_history import export_history
        from .transfer_graph import fence_graphs
        with self.connect() as gate, self.connect() as conn:
            gate.execute("SET LOCAL idle_in_transaction_session_timeout='180s'")
            self.authority(gate)
            fenced = fence_graphs(gate,self.project) if selection is None else []
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            conn.execute("SET LOCAL idle_in_transaction_session_timeout='180s'")
            display,current = self.authority(conn)
            _assert(type(revision) is int and revision == current)
            docs, blobs = export_documents(conn, self.project, selection)
            limited = selection is not None
            project = dict(project_id=str(self.project), workspace_id=str(self.workspace), revision=current,
                           display_id="collection" if limited else display, scope="limited" if limited else "full",
                           omissions=["outside_selection"] if limited else [],
                           revisions=[] if limited else _revisions(conn, self.project))
            data = dict(project=project, documents=docs, graphs=[], history={}, legacy=[])
            if not limited:
                data["graphs"] = export_graphs(conn, self.driver, self.project, self.workspace,
                                              self.owner, self.scope, fenced)
                data["history"], files = export_history(conn, self.project, self.owner)
                _assert(not set(files).intersection(blobs))
                blobs.update(files)
                data["legacy"] = export_legacy(conn,self.project)
                if data["history"].get("omissions"):
                    project["omissions"].append("incomplete_history")
            result = pack(data, blobs)
            _assert(self.authority(gate) == (display,current))
            _assert(self.authority(conn) == (display,current))
            digest = sha(result)
            receipt = uuid5(self.binding, "export:" + digest)
            selection_digest = sha(encode(sorted(selection) if limited else None))
            if expected is not None:
                # Final Save verifies an existing receipt. Never admit a new
                # export if source membership, access or contents changed.
                _assert(digest == expected)
            else:
                gate.execute("INSERT INTO mf_transfer.exports "
                             "(operation_id,principal,workspace_id,anchor,graph_id,anchor_revision,digest,"
                             "selection_sha256,byte_length) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                             "ON CONFLICT (operation_id) DO NOTHING",
                             (receipt,*self.keys,current,digest,selection_digest,len(result)))
            _assert(gate.execute("SELECT principal,workspace_id,anchor,graph_id,anchor_revision,digest,"
                                 "selection_sha256,byte_length FROM mf_transfer.exports WHERE operation_id=%s",
                                 (receipt,)).fetchone() == (*self.keys,current,digest,selection_digest,len(result)))
            return result

    def stage(self, raw, expected, after=None):
        data, _, summary = unpack(raw, expected)
        digest = summary["sha256"]
        with self.connect() as conn:
            _,rev = self.authority(conn)
            key = uuid5(self.project, encode([*map(str,self.keys),digest]).decode())
            if after is not None:
                prior = self._row(conn, UUID(after))
                _assert(prior[1] == digest and prior[2] == "cancelled")
                key = uuid5(key, str(prior[0]))
            target, workspace = uuid4(), uuid4()
            first = conn.execute("INSERT INTO mf_transfer.imports "
                         "(operation_id,principal,workspace_id,anchor,graph_id,anchor_revision,digest,state,target_id,target_workspace)"
                         " VALUES (%s,%s,%s,%s,%s,%s,%s,'staged',%s,%s) ON CONFLICT DO NOTHING RETURNING operation_id",
                         (key,*self.keys,rev,digest,target,workspace)).fetchone()
            if first:
                _assert(str(target) != data["project"]["project_id"])
                chunk = 4 * 1024 ** 2
                for i in range(0,len(raw),chunk):
                    conn.execute("INSERT INTO mf_transfer.parts VALUES (%s,%s,%s)", (key,i//chunk,raw[i:i+chunk]))
            return _receipt(self._row(conn,key))

    def _row(self,conn,key):
        row = conn.execute("SELECT operation_id,digest,state,target_id,target_workspace,mapping,target_digest,anchor_revision "
                           "FROM mf_transfer.imports WHERE principal=%s AND workspace_id=%s AND anchor=%s "
                           "AND graph_id=%s AND operation_id=%s FOR UPDATE", (*self.keys,key)).fetchone()
        _assert(row,"not_found")
        return row

    def operation(self, action, operation_id, **params):
        from nexaweave_storage.portable_documents import document_mapping, restore_documents
        from nexaweave_storage.portable_legacy import restore_legacy
        from psycopg.types.json import Jsonb
        with self.connect() as conn:
            conn.execute("SET LOCAL idle_in_transaction_session_timeout='180s'")
            _,current = self.authority(conn)
            row = self._row(conn,UUID(operation_id))
            op,digest,state,target,workspace,mapping,pin,revision = row
            if action == "status":
                return _receipt(row)
            if action == "cancel":
                _assert(state != "completed")
                if state == "cancelled":
                    return _receipt(row)
                from .transfer_graph import discard_unpublished
                staged = b"".join(bytes(p[0]) for p in conn.execute(
                    "SELECT content FROM mf_transfer.parts WHERE operation_id=%s ORDER BY ordinal", (op,)))
                discard_unpublished(self.driver,target,unpack(staged,digest)[0]["graphs"])
                conn.execute("UPDATE mf_transfer.imports SET state='cancelled' WHERE operation_id=%s", (op,))
                conn.execute("DELETE FROM mf_transfer.parts WHERE operation_id=%s", (op,))
                return _receipt(self._row(conn,op))
            _assert(state != "cancelled")
            if state != "completed":
                _assert(action == "resume" and current == revision)
            raw = b"".join(bytes(p[0]) for p in conn.execute(
                "SELECT content FROM mf_transfer.parts WHERE operation_id=%s ORDER BY ordinal", (op,)))
            data, blobs, summary = unpack(raw, digest)
            if state == "staged":
                reconcile_graphs(self.driver,target,data["graphs"],write=True)
                conn.execute("UPDATE mf_transfer.imports SET state='graph' WHERE operation_id=%s", (op,))
                return _receipt(self._row(conn,op))
            reconcile_graphs(self.driver,target,data["graphs"])
            if state == "graph":
                mapping = document_mapping(data["documents"],target)
                snapshot,evidence,h = _snapshot(data,target,mapping)
                conn.execute("INSERT INTO mf_app.projects(project_id,principal,workspace_id,display_id,current_revision) "
                             "VALUES (%s,%s,%s,%s,1)",(target,self.owner,workspace,snapshot["project_id"]))
                conn.execute("INSERT INTO mf_app.project_revisions(project_id,revision,snapshot,evidence,digest) "
                             "VALUES (%s,1,%s,%s,%s)",(target,Jsonb(snapshot),Jsonb(evidence),h))
                _assert(mapping == restore_documents(conn,data["documents"],blobs,
                                                     UUID(data["project"]["project_id"]),target))
                restore_legacy(conn,data["legacy"],target)
                conn.execute("INSERT INTO mf_transfer.search SELECT %s,evidence_id,excerpt "
                             "FROM mf_app.passage_evidence WHERE project_id=%s",(op,target))
                pin = _verify_target(conn,target,workspace,self.owner,data,mapping,None)
                conn.execute("UPDATE mf_transfer.imports SET state='completed',mapping=%s,target_digest=%s "
                             "WHERE operation_id=%s",(Jsonb(mapping),pin,op))
                return _receipt(self._row(conn,op))
            _verify_target(conn,target,workspace,self.owner,data,mapping,pin)
            if action == "resume":
                return _receipt(row)
            if action == "open":
                return _view(data,_receipt(row),mapping,summary)
            if action == "original":
                for d in data["documents"]:
                    if d["source_revision"] == params["source_revision"] and d["original"]:
                        return blobs[d["original"]["path"]]
            if action == "archive":
                from .portable_history import read_history_blob
                return read_history_blob(data["history"],blobs,UUID(data["project"]["project_id"]),
                                         data["documents"],params["sha256"])
            if action == "reexport":
                return pack(data,blobs)
            if action == "replay":
                from .portable_history import replay_history
                return replay_history(data["history"],blobs,UUID(data["project"]["project_id"]),
                                      data["documents"],params["run_id"])
            if action == "search":
                query = params["text"]
                require(type(query) is str and 0 < len(query.strip()) <= 1024)
                rows = conn.execute("SELECT s.evidence_id,e.excerpt FROM mf_transfer.search s "
                                    "JOIN mf_app.passage_evidence e ON s.evidence_id=e.evidence_id "
                                    "WHERE s.operation_id=%s AND e.project_id=%s AND s.passage=e.excerpt "
                                    "AND (to_tsvector('simple',s.passage) @@ plainto_tsquery('simple',%s) "
                                    "OR strpos(lower(s.passage),lower(%s))>0) ORDER BY s.evidence_id LIMIT 100",
                                    (op,target,query,query))
                return [dict(evidence_id=str(e),excerpt=p) for e,p in rows]
            raise TransferError("not_found")


@contextmanager
def service(settings, *, recovery_read=False):
    if settings.child_environment["KNOWLEDGE_NEO4J_USER"] == "nw_read":
        # The graph read capability is never used to open a transfer session.
        # Missing or invalid transfer authority must not fall back to Bolt.
        from .transfer_service import TransferProxy
        yield TransferProxy(settings, recovery_read=recovery_read)
        return
    from neo4j import GraphDatabase
    from .portable_ready_restore_cli import _local_store
    from .managed_research_startup import _verify_local_neo4j
    _verify_local_neo4j(settings)
    connect = getattr(settings, "managed_connect", None)
    if connect is None:
        connect = _local_store(settings, recovery_read=recovery_read)
    elif recovery_read:
        raise TransferError("unavailable")
    pg = settings.child_environment
    with GraphDatabase.driver(pg["KNOWLEDGE_NEO4J_URI"],
                              auth=(pg["KNOWLEDGE_NEO4J_USER"],pg["KNOWLEDGE_NEO4J_PASSWORD"]),
                              connection_timeout=3,connection_acquisition_timeout=4) as driver:
        yield Transfer(settings,connect,driver)
