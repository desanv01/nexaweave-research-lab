"""Installed Riverside transfer witness, run only against disposable local services.

Requires two blank PostgreSQL databases (NEXAWEAVE_TRANSFER_SOURCE_DSN and
NEXAWEAVE_TRANSFER_TARGET_DSN), KNOWLEDGE_NEO4J_{URI,USER,PASSWORD}, installed
knowledge and backend packages, and the backend's pinned English OCR data.
Use --output with a NEW private directory to preserve the archives and inventories.
For physically disconnected runs use --phase export, then --phase recover on the
copied directory with only the destination credentials. Main owns service cleanup.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import UUID, uuid4
from zipfile import ZipFile, ZipInfo


SOURCE = "NEXAWEAVE_TRANSFER_SOURCE_DSN"
TARGET = "NEXAWEAVE_TRANSFER_TARGET_DSN"
NEO = tuple("KNOWLEDGE_NEO4J_" + k for k in ("URI", "USER", "PASSWORD"))
DISPLAY = "riverside"
GRAPH = "library"
SIMULATION = "sim_0192ab34cd58"
CANARY = "RIVERSIDE_STAFF_ONLY_7vDF"
ANNOUNCEMENT = "announcement.txt"
ORIGINAL = "capacity.pdf"
CORRECTED = "revision.pdf"
STAFF = "staff.docx"
PRIVATE = "internal.md"
PACKAGES = ("owner", "limited", "legacy", "cancel")
DAYS = {ORIGINAL: 2, CORRECTED: 12, ANNOUNCEMENT: 2, STAFF: 8, PRIVATE: 9}
TABLE = (("Branch", "Evening"), ("East", "32"), ("West", "25"))
BOXES = [[0, 200 + i * 200, 1200, 400 + i * 200] for i in range(3)]


def _sha(raw):
    return sha256(raw).hexdigest()


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode()


def _write(path, raw):
    with path.open("xb") as output:
        output.write(raw)


def _save(root, name, value):
    _write(root / (name + ".json"), _json(value))


def _read(root, name):
    return json.loads((root / (name + ".json")).read_bytes())


def _day(n):
    return datetime(2026, 6, n, tzinfo=timezone.utc)


@contextmanager
def _refused(error, code=None):
    try:
        yield
    except error as exc:
        if code is not None:
            assert exc.code == code
    else:
        raise AssertionError("operation unexpectedly permitted")


def _settings(key, scope, principal):
    from nexaweave_knowledge.read_runtime import ReadSettings
    from psycopg.conninfo import conninfo_to_dict

    pg = conninfo_to_dict(os.environ[key])
    assert not set(pg) - {"host", "port", "dbname", "user", "password", "connect_timeout", "sslmode"}
    assert pg["host"] in ("127.0.0.1", "::1", "localhost")
    assert pg["dbname"] not in ("postgres", "template0", "template1")
    uri, user, password = (os.environ[name] for name in NEO)
    parsed = urlsplit(uri)
    assert parsed.scheme == "bolt" and parsed.hostname in ("127.0.0.1", "::1", "localhost")
    assert not (parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment)
    return ReadSettings(principal, GRAPH, scope, pg["host"], int(pg.get("port", "5432")),
                        pg["dbname"], pg["user"], pg["password"], uri, user, password)


def _snapshot():
    return dict(project_id=DISPLAY, name="Riverside Library", status="graph_completed",
                created_at=_day(2).isoformat(), updated_at=_day(12).isoformat(), files=[],
                total_text_length=0, ontology={"entity_types": [{"name": "Library"}, {"name": "Branch"}]},
                analysis_summary=None, graph_id=GRAPH, graph_build_task_id=None, zep_batch_id=None,
                zep_batch_operation_id=None, simulation_requirement="Compare East evening capacity.",
                chunk_size=500, chunk_overlap=50, error=None)


def _install(root, key):
    from nexaweave_execution.budget import migrate as budget
    from nexaweave_knowledge.bindings import ScopeBindingStore
    from nexaweave_knowledge.contracts import KnowledgeScope, Layer
    from nexaweave_knowledge.operations import migrate as knowledge
    from nexaweave_storage import ProjectStore, migrate as storage
    from nexaweave_storage.transfer_journal import migrate as journal

    scope = KnowledgeScope(workspace_id=uuid4(), project_id=uuid4(), graph_id=uuid4(), layer=Layer.source)
    role = "source" if key == SOURCE else "target"
    settings = _settings(key, scope, "riverside_" + role)
    with settings.connection() as conn:
        assert not conn.execute(
            "SELECT 1 FROM pg_namespace WHERE nspname NOT IN ('public','information_schema') "
            "AND nspname !~ '^pg_' UNION ALL SELECT 1 FROM pg_class "
            "WHERE relnamespace='public'::regnamespace LIMIT 1").fetchone(), "blank database required"
    for migrate in (storage, knowledge, budget, journal):
        with settings.connection() as conn:
            migrate(conn)
    ProjectStore(settings.connection).create(settings.principal, scope.workspace_id, scope.project_id,
                                             DISPLAY, _snapshot())
    ScopeBindingStore(settings.connection).bind(settings.principal, GRAPH, scope)
    _save(root, role, dict(principal=settings.principal, display_graph_id=GRAPH,
                           scope=scope.model_dump(mode="json"), group_id=scope.group_id))
    return settings


@contextmanager
def _operator(settings):
    from neo4j import GraphDatabase
    from app.services.research_transfer import Transfer

    with GraphDatabase.driver(settings.neo4j_uri, auth=(settings.neo4j_user, settings.neo4j_password),
                              connection_timeout=4, connection_acquisition_timeout=5) as driver:
        bound = SimpleNamespace(principal=settings.principal, display_graph_id=GRAPH,
                                scope=settings.scope.model_dump(mode="json"))
        yield Transfer(bound, settings.connection, driver)


def _staff_docx():
    # Same minimal OOXML writer shape as the Group 08 document source integration.
    def paragraph(value):
        return f"<w:p><w:r><w:t>{value}</w:t></w:r></w:p>"

    rows = (("Branch", "Evening"), ("East", "Two librarians"))
    table = "".join("<w:tr>" + "".join("<w:tc>" + paragraph(v) + "</w:tc>" for v in row)
                    + "</w:tr>" for row in rows)
    body = paragraph("Riverside staffing · 图书馆") + "<w:tbl>" + table + "</w:tbl>"
    xml = "http://schemas.openxmlformats.org"
    files = {
        "[Content_Types].xml": f'<Types xmlns="{xml}/package/2006/content-types">'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-'
            'officedocument.wordprocessingml.document.main+xml"/></Types>',
        "_rels/.rels": f'<Relationships xmlns="{xml}/package/2006/relationships">'
            f'<Relationship Id="r1" Type="{xml}/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/></Relationships>',
        "word/document.xml": f'<w:document xmlns:w="{xml}/wordprocessingml/2006/main">'
            f"<w:body>{body}</w:body></w:document>",
    }
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for name, content in files.items():
            archive.writestr(ZipInfo(name), content.encode())
    return output.getvalue()


def _pdf(corrected):
    import pymupdf

    with pymupdf.open() as doc:
        doc.new_page().insert_text((40, 50), "Riverside Library")
        if not corrected:
            doc.new_page().insert_text((40, 50), "East Evening 40 seats")
        else:
            doc.new_page().insert_text((40, 50), "Effective 10 June. Recorded 12 June.")
            page = doc.new_page(width=432, height=432)
            page.insert_text((36, 42), "Evening capacity by branch", fontsize=16)
            for i, row in enumerate(TABLE):
                with pymupdf.open() as scan:
                    strip = scan.new_page(width=432, height=72)
                    for x, value in zip((76, 195), row):
                        strip.insert_text((x, 44), value, fontsize=22, fontname="hebo")
                    top = 72 * (i + 1)
                    page.insert_image(pymupdf.Rect(0, top, 432, top + 72), pixmap=strip.get_pixmap(
                        dpi=200, colorspace=pymupdf.csGRAY))
        return doc.tobytes(deflate=True, no_new_id=True)


def _originals(root, ops):
    from app.utils.parser_process import extract_pdf_regions_isolated
    from nexaweave_storage import ProjectStore, SourceStore
    from nexaweave_storage.document import DOCX
    from nexaweave_storage.pdf import extract_pdf, PdfNeedsOCR

    raw = {ORIGINAL: _pdf(False), CORRECTED: _pdf(True), STAFF: _staff_docx(),
           ANNOUNCEMENT: b"\xef\xbb\xbfAnnouncement: East Evening 40 seats.\r\n",
           PRIVATE: ("# Internal\n" + CANARY + "\n").encode()}
    store = SourceStore(ops.connect)
    refs = []
    snap = _snapshot()
    for name, body in raw.items():
        revision = uuid4()
        path = root / name
        _write(path, body)
        if name in (ORIGINAL, CORRECTED):
            ocr = None
            if name == CORRECTED:
                with _refused(PdfNeedsOCR):
                    extract_pdf(body, ordered=True)
                reading = extract_pdf_regions_isolated(str(path), page=3, page_count=3,
                    input_sha256=_sha(body), ocr_language="eng", timeout_seconds=45)
                assert [r["box"] for r in reading["regions"]] == BOXES
                assert tuple(tuple(r["text"].split()) for r in reading["regions"]) == TABLE, reading
                ocr = dict(schema_version=2, readings=[reading])
                _save(root, "ocr", ocr)
            pdf = extract_pdf(body, ordered=True, ocr=ocr)
            saved = store.ingest_pdf(ops.owner, ops.project, revision, name, pdf.text,
                                     pdf.declarations(str(revision)), body, analysis=pdf.analysis)
            passage = saved.source.passages[-1]
            refs.append(dict(source_revision=str(revision), evidence_id=str(passage.evidence_id),
                             sha256=passage.excerpt_sha256, object_key="selected/" + str(revision),
                             byte_length=len(passage.excerpt.encode())))
        else:
            media = {STAFF: DOCX, ANNOUNCEMENT: "text/plain", PRIVATE: "text/markdown"}
            saved = store.ingest_document(ops.owner, ops.project, revision, name, body, media_type=media[name])
        assert saved.content == body
        # Backdate only the disposable source fixture, before creating its first investigation.
        with ops.connect() as conn:
            conn.execute("UPDATE mf_app.source_revisions SET recorded_at=%s "
                         "WHERE project_id=%s AND source_revision=%s", (_day(DAYS[name]), ops.project, revision))
        snap["files"].append(dict(filename=name, size=len(body)))
        snap["total_text_length"] += len(saved.source.text)
    ProjectStore(ops.connect).update(ops.owner, ops.project, 1, snap, refs)
    return refs, snap


def _seed_graph(ops, scope, refs):
    # The retained-marker writer predates the optional ingestion receipt fields.
    # Use real Neo4j temporal properties for valid, recorded and supersession time.
    with ops.driver.session() as session, session.begin_transaction() as tx:
        group = scope.group_id
        assert not list(tx.run("MATCH (n {group_id:$g}) RETURN n LIMIT 1", g=group))
        tx.run("CREATE (:Entity {group_id:$g,uuid:$a,name:'Riverside Library'}),"
               "(:Entity {group_id:$g,uuid:$b,name:'East'})",
               g=group, a=str(uuid4()), b=str(uuid4())).consume()
        for ref, value, effective, recorded in zip(refs, (40, 32), (2, 10), (2, 12), strict=True):
            episode = str(scope.episode_uuid(uuid4()))
            tx.run("""
                MATCH (a:Entity {group_id:$g,name:'Riverside Library'}),(b:Entity {group_id:$g,name:'East'})
                CREATE (e:Episodic {group_id:$g,uuid:$episode,content:$fact,created_at:$recorded}),
                    (:MiroFishIngest {group_id:$g,uuid:$episode,status:'complete',evidence_ids:[$eid]}),
                    (e)-[:MENTIONS {group_id:$g,uuid:$m1}]->(a),
                    (e)-[:MENTIONS {group_id:$g,uuid:$m2}]->(b),
                    (a)-[r:RELATES_TO {group_id:$g,uuid:$edge,name:'EVENING_SEATS',episodes:[$episode],
                        fact:$fact,created_at:$recorded,valid_at:$effective}]->(b)
                SET r.invalid_at=$invalid, r.expired_at=$expired
            """, g=group, episode=episode, eid=ref["evidence_id"], edge=str(uuid4()),
                   m1=str(uuid4()), m2=str(uuid4()), fact=f"East Evening {value} seats",
                   recorded=_day(recorded), effective=_day(effective),
                   invalid=_day(10) if value == 40 else None, expired=_day(12) if value == 40 else None).consume()
        tx.commit()


def _source_graph(driver, group):
    """Obtain A by reading endpoints and properties directly, including both marker identities."""
    def native(props):
        return {key: value.iso_format() if hasattr(value, "iso_format") else value
                for key, value in props.items()}

    with driver.session() as session:
        nodes = [[sorted(row["labels"]), native(row["props"])] for row in session.run(
            "MATCH (n {group_id:$g}) RETURN labels(n) AS labels,properties(n) AS props", g=group)]
        edges = [[r["a"], r["b"], r["kind"], native(r["props"])] for r in session.run(
            "MATCH (a {group_id:$g})-[r]->(b {group_id:$g}) "
            "RETURN a.uuid AS a,b.uuid AS b,type(r) AS kind,properties(r) AS props", g=group)]
    assert len(nodes) == len(edges) == 6
    return dict(nodes=sorted(nodes, key=_json), edges=sorted(edges, key=_json))


def _target_graph(driver, target, expected_scope):
    """Read B independently of Transfer. Resolve the actual endpoints, not the serialized edge IDs."""
    with driver.session() as session:
        nodes, edges, ids = [], [], {}
        for row in session.run("MATCH (n:NexaRecovered {target:$target}) RETURN n", target=target):
            n = row["n"]
            data = json.loads(n["body"])
            assert json.loads(n["scope"]) == expected_scope
            assert n["id"] not in ids
            ids[n["id"]] = data
            nodes.append([data["labels"], data["properties"]])
        for r in session.run("MATCH (a)-[r]->(b) WHERE a.target=$target OR b.target=$target "
                             "RETURN a.id AS a,b.id AS b,type(r) AS kind,r.body AS body", target=target):
            a, b = ids[r["a"]], ids[r["b"]]
            edge = json.loads(r["body"])
            assert r["kind"] == "NEXA_ARCHIVED"
            assert (edge["source"], edge["target"]) == (a["id"], b["id"])
            edges.append([a["properties"]["uuid"], b["properties"]["uuid"], edge["kind"], edge["properties"]])
    assert len({n["id"] for n in ids.values()}) == len(nodes)
    return dict(nodes=sorted(nodes, key=_json), edges=sorted(edges, key=_json))


def _investigations(settings):
    from nexaweave_knowledge.investigation import investigate
    from nexaweave_knowledge.investigation_contract import Investigation

    for known, question in ((11, "East Evening"), (13, "East Evening"), (13, "planetarium")):
        req = Investigation(schema_version=4, operation="investigate", display_graph_id=GRAPH,
                            operation_id=uuid4(), project_revision=2, text=question, displays=(GRAPH,),
                            valid_at=_day(11), recorded_before=_day(known))
        result = asyncio.run(investigate(settings, req))
        reopened = asyncio.run(investigate(settings, Investigation(
            schema_version=4, operation="reopen", display_graph_id=GRAPH, operation_id=req.operation_id)))
        assert result == reopened


def _answers(records):
    assert len(records) == 3
    answers = {}
    for record in records:
        assert record["effective"] == _day(11).isoformat()
        assert not record["usage"]["local_embedding_inputs"] and not record["usage"]["local_reranking_inputs"]
        if record["request"]["text"] == "planetarium":
            assert record["status"] == "insufficient_evidence" and not record["hits"]
            answers["unsupported"] = None
            continue
        known = datetime.fromisoformat(record["known"]).day
        assert known in (11, 13)
        count, page, source = (40, 2, ORIGINAL) if known == 11 else (32, 3, CORRECTED)
        assert record["status"] == "evidence"
        hit, = record["hits"]
        edge, = record["edges"]
        citation, = record["citations"]
        assert edge["layer"] == "source" and edge["fact"] == f"East Evening {count} seats"
        assert edge["evidence_ids"] == [citation["evidence_id"]] and hit["citation"] == citation
        assert citation["source_name"] == source and citation["declared_page"] == page
        assert str(count) in citation["excerpt"].split()
        assert datetime.fromisoformat(edge["created_at"]) == _day(DAYS[source])
        assert datetime.fromisoformat(edge["valid_at"]) == _day(2 if known == 11 else 10)
        assert edge["invalid_at"] is edge["expired_at"] is None
        answers[str(known)] = int(edge["fact"].split()[2])
    answers["difference"] = answers["13"] - answers["11"]
    assert answers == {"11": 40, "13": 32, "difference": -8, "unsupported": None}
    return answers


def _documents(connect, project):
    """Normalize a SQL inventory, preserving actual IDs to derive the independent bijection."""
    docs = {}
    with connect() as conn:
        rows = conn.execute("""
            SELECT s.name,s.source_revision,s.retained_text,s.text_sha256,s.recorded_at,s.byte_length,
                   s.codepoint_length,b.original_bytes,b.sha256,b.document_map,b.media_type,b.byte_length,
                   b.contract_version,s.original_sha256,s.original_binding_sha256,b.binding_sha256
            FROM mf_app.source_revisions s LEFT JOIN mf_app.source_binaries b USING(project_id,source_revision)
            WHERE s.project_id=%s ORDER BY s.name""", (project,)).fetchall()
        for name, rev, text, pin, stamp, size, length, raw, sha, layout, media, n, ver, orig, bound, stored in rows:
            assert name not in docs and len(raw) == n and _sha(raw) == sha == orig
            assert bound == stored and bound
            assert _sha(text.encode()) == pin and len(text) == length and len(text.encode()) == size
            assert stamp == _day(DAYS[name])
            ps = []
            for eid, ordinal, start, end, excerpt, digest, page in conn.execute(
                "SELECT evidence_id,ordinal,start_offset,end_offset,excerpt,excerpt_sha256,page "
                "FROM mf_app.passage_evidence WHERE project_id=%s AND source_revision=%s ORDER BY ordinal",
                (project, rev),
            ):
                assert text[start:end] == excerpt and _sha(excerpt.encode()) == digest and ordinal == len(ps)
                ps.append(dict(evidence_id=str(eid), start=start, end=end, page=page,
                               excerpt=excerpt, excerpt_sha256=digest))
            assert ps
            docs[name] = dict(source_revision=str(rev), text=text, text_sha256=pin, recorded_at=stamp.isoformat(),
                              passages=ps, sha256=sha, document_map=layout, media_type=media, contract_version=ver)
    if CORRECTED in docs:
        current = docs[CORRECTED]
        scan = current["document_map"]["analysis"]["page_analysis"][2]
        assert scan["page"] == 3 and scan["kind"] == "mixed"
        assert [r["box"] for r in scan["regions"]] == BOXES
        body = current["passages"][2]["excerpt"]
        assert tuple(tuple(body[r["start"]:r["end"]].split()) for r in scan["regions"]) == TABLE
    if STAFF in docs:
        word = docs[STAFF]
        assert [(b["row"], b["cell"], word["text"][b["start"]:b["end"]])
                for b in word["document_map"]["blocks"] if b["kind"] == "table_cell"] == [
                    (0, 0, "Branch"), (0, 1, "Evening"), (1, 0, "East"), (1, 1, "Two librarians")]
    return docs


def _mapping(a, b):
    assert a.keys() == b.keys()
    pairs = []
    for name, d in a.items():
        dest = b[name]
        pairs.append((d["source_revision"], dest["source_revision"]))
        for p, q in zip(d["passages"], dest["passages"], strict=True):
            pairs.append((p["evidence_id"], q["evidence_id"]))
            assert dict(p, evidence_id=q["evidence_id"]) == q
        assert dict(d, source_revision=dest["source_revision"], passages=dest["passages"]) == dest
    mapping = dict(pairs)
    assert len(pairs) == len(mapping) == len(set(mapping.values()))
    assert set(mapping).isdisjoint(mapping.values())
    return mapping


def _legacy(root, ops, snapshot):
    from app.services.research_transfer_cli import _run
    from nexaweave_storage.legacy_report import LegacyReportStore

    text = "# Riverside Library\n\nEast evening seating changed from 40 to 32 (−8). See revision.pdf, p. 3.\n"
    metadata = dict(report_id="report_1", simulation_id=SIMULATION, graph_id=GRAPH, status="completed",
                    simulation_requirement=snapshot["simulation_requirement"], error=None,
                    outline=dict(title="Riverside Library", summary="", sections=[dict(title="East", content="32")]),
                    created_at=_day(12).isoformat(), completed_at=_day(13).isoformat(), markdown_content=text)
    config = dict(project_id=DISPLAY, graph_id=GRAPH, simulation_id=SIMULATION,
                  agent_configs=[dict(agent_id=i) for i in range(3)],
                  twitter_config=dict(platform="twitter"), reddit_config=dict(platform="reddit"))
    profiles = [dict(user_id=i, username=username, name=name, bio="", persona="")
                for i, (username, name) in enumerate((("library", "图书馆"), ("east", ""), ("staff", "Mira")))]
    files = {"project.json": _json(snapshot), "meta.json": _json(metadata),
             "full_report.md": text.replace("\n", "\r\n").encode(),
             "simulation_config.json": _json(config), "reddit_profiles.json": _json(profiles),
             "twitter_profiles.csv": ('user_id,name,username,user_char,description\r\n'
                                      '0,图书馆,library,"News, events",😀\r\n1,,east,,\r\n2,Mira,staff,,\r\n').encode()}
    for name, raw in files.items():
        _write(root / name, raw)
    LegacyReportStore(ops.connect).register(ops.owner, ops.workspace, ops.project,
                                           "report_1", files["meta.json"], files["full_report.md"])
    records = [["project", "project.json"], ["paired", "simulation_config.json",
                "twitter_profiles.csv", "reddit_profiles.json"], ["report", "meta.json", "full_report.md"]]
    args = SimpleNamespace(command="legacy", record=[[kind, *(str(root / n) for n in names)]
                                                    for kind, *names in records])
    return _run(args), {name: _sha(raw) for name, raw in files.items()}


def _export(root):
    from app.services.research_transfer import TransferError
    from nexaweave_execution.budget import BudgetLedger

    settings = _install(root, SOURCE)
    with _operator(settings) as ops:
        refs, snapshot = _originals(root, ops)
        _seed_graph(ops, settings.scope, refs)
        _investigations(settings)
        account, hold = uuid4(), uuid4()
        ledger = BudgetLedger(ops.connect)
        ledger.create_account(ops.owner, ops.project, account, 1000)
        ledger.reserve(ops.owner, account, settings.scope, hold, _sha(_json(refs)), 71,
                       tuple(UUID(ref["evidence_id"]) for ref in refs))
        before = ledger.status(ops.owner, account)
        legacy, pins = _legacy(root, ops, snapshot)
        with ops.connect() as conn:
            records = [r[0] for r in conn.execute("SELECT result FROM mf_app.investigations "
                       "WHERE project_id=%s ORDER BY operation_id", (ops.project,))]
        docs = _documents(ops.connect, ops.project)
        assert set(docs) == set(DAYS)
        for name, doc in docs.items():
            assert doc["sha256"] == _sha((root / name).read_bytes())
        graph = _source_graph(ops.driver, settings.scope.group_id)
        _save(root, "A", dict(documents=docs, graph=graph, investigations=records, answers=_answers(records),
                              selections=refs, account=str(account), hold=str(hold), legacy=pins, snapshot=snapshot))
        with _refused(TransferError, "conflict"):
            ops.export(1)
        bundles = dict(owner=ops.export(2), legacy=legacy,
                       limited=ops.export(2, [d["source_revision"] for d in refs]),
                       cancel=ops.export(2, [docs[ANNOUNCEMENT]["source_revision"]]))
        assert CANARY.encode() in bundles["owner"] and CANARY.encode() not in bundles["limited"]
        assert ops.export(2) == bundles["owner"]
        with ops.connect() as db:
            audit = db.execute("SELECT digest,byte_length FROM mf_transfer.exports WHERE anchor=%s",
                               (ops.project,)).fetchall()
            assert sorted(audit) == sorted((_sha(raw),len(raw)) for name,raw in bundles.items() if name != "legacy")
        assert _documents(ops.connect, ops.project) == docs
        assert _source_graph(ops.driver, settings.scope.group_id) == graph
        assert ledger.status(ops.owner, account) == before
        for name, raw in bundles.items():
            _write(root / (name + ".zip"), raw)
        _save(root, "pins", {name: _sha(raw) for name, raw in bundles.items()})


def _members(raw):
    # Fixture output only. Independently reconstruct the archive inventory and check every byte.
    with ZipFile(BytesIO(raw)) as z:
        names = z.namelist()
        assert names[0] == "manifest.json" and len(set(names)) == len(names)
        assert sum(i.file_size for i in z.infolist()) < 16 * 1024 ** 2
        manifest = json.loads(z.read("manifest.json"))
        members = {name: z.read(name) for name in names[1:]}
    inventory = [dict(name=k, size=len(v), version=1, sha256=_sha(v)) for k, v in sorted(members.items())]
    assert manifest["entries"] == inventory and manifest["inventory_sha256"] == _sha(_json(inventory))
    assert manifest["kind"] == "nexaweave_project" and manifest["version"] == manifest["minimum_reader"] == 1
    return members


def _forged(raw):
    """Change a graph join and recalculate every outer checksum, including the manifest."""
    members = _members(raw)
    graphs = json.loads(members["graphs.json"])
    marker = next(n for n in graphs[0]["nodes"] if "MiroFishIngest" in n["labels"])
    marker["properties"]["evidence_ids"] = [str(uuid4())]
    members["graphs.json"] = _json(graphs)
    rows = [dict(name=k, size=len(v), version=1, sha256=_sha(v)) for k, v in sorted(members.items())]
    manifest = _json(dict(kind="nexaweave_project", version=1, minimum_reader=1, entries=rows,
                          inventory_sha256=_sha(_json(rows))))
    output = BytesIO()
    with ZipFile(output, "w") as z:
        for name, body in [("manifest.json", manifest), *sorted(members.items())]:
            entry = ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG | 0o600) << 16
            z.writestr(entry, body)
    return output.getvalue()


def _inspect(root):
    from app.services.research_transfer_cli import _run

    assert not any(k in os.environ for k in (SOURCE, TARGET, *NEO))
    summaries = {}
    for name, pin in _read(root, "pins").items():
        assert name in PACKAGES
        path = root / (name + ".zip")
        summary = _run(SimpleNamespace(command="inspect", input=str(path), sha256=pin))
        assert summary["sha256"] == pin
        assert summary["documents"] == {"owner": 5, "limited": 2, "legacy": 0, "cancel": 1}[name]
        summaries[name] = summary
        if name == "limited":
            members = _members(path.read_bytes())
            assert summary["omissions"] == ["outside_selection"] and summary["scope"] == "limited"
            assert not any(json.loads(members[k + ".json"]) for k in ("graphs", "history", "legacy"))
            assert not json.loads(members["project.json"])["revisions"]
            assert {doc["name"] for doc in json.loads(members["documents.json"])} == {ORIGINAL, CORRECTED}
    assert set(summaries) == set(PACKAGES)
    _save(root, "inspected", summaries)


def _stage(root):
    from app.services.research_transfer import TransferError

    settings = _install(root, TARGET)
    with _operator(settings) as ops:
        assert not ops.catalog()["sources"] and not ops.catalog()["operations"]
        staged = {}
        for name, pin in _read(root, "pins").items():
            assert name in PACKAGES
            raw = (root / (name + ".zip")).read_bytes()
            with _refused(ValueError):
                ops.stage(raw, "0" * 64)
            with _refused(ValueError):
                ops.stage(raw[:-1], pin)
            if name == "owner":
                forged = _forged(raw)
                assert _members(forged)["graphs.json"] != _members(raw)["graphs.json"]
                with _refused(ValueError):
                    ops.stage(forged, _sha(forged))
            receipt = ops.stage(raw, pin)
            assert receipt["state"] == "staged" and receipt == ops.stage(raw, pin)
            key = receipt["operation_id"]
            assert ops.operation("status", key) == receipt
            with _refused(TransferError, "conflict"):
                ops.operation("open", key)
            if name == "cancel":
                receipt = ops.operation("cancel", key)
                assert receipt["state"] == "cancelled"
                with _refused(TransferError, "conflict"):
                    ops.operation("resume", key)
            staged[name] = receipt
        assert len({r["target_id"] for r in staged.values()}) == len(PACKAGES) == len(ops.catalog()["operations"])
        with ops.connect() as conn:
            assert conn.execute("SELECT count(*) FROM mf_app.projects").fetchone() == (1,)
            assert not conn.execute("SELECT 1 FROM mf_transfer.parts WHERE operation_id=%s",
                                    (staged["cancel"]["operation_id"],)).fetchone()
        cancelled = staged["cancel"]
        cancel_raw = (root / "cancel.zip").read_bytes()
        assert ops.stage(cancel_raw, cancelled["sha256"]) == cancelled
        second = ops.stage(cancel_raw, cancelled["sha256"], cancelled["operation_id"])
        assert second["state"] == "staged" and second["target_id"] != cancelled["target_id"]
        assert second == ops.stage(cancel_raw, cancelled["sha256"], cancelled["operation_id"])
        assert ops.operation("cancel", second["operation_id"])["state"] == "cancelled"
        _save(root, "staged", staged)


def _lose_reply(root, ops):
    from app.services import research_transfer
    from app.services.research_package import unpack
    from app.services.transfer_graph import discard_unpublished

    staged = _read(root, "staged")["owner"]
    key = staged["operation_id"]
    original = research_transfer.reconcile_graphs
    graphs = unpack((root / "owner.zip").read_bytes(), staged["sha256"])[0]["graphs"]
    abandoned = uuid4()
    original(ops.driver, abandoned, graphs, write=True)
    discard_unpublished(ops.driver, abandoned, graphs)
    discard_unpublished(ops.driver, abandoned, graphs)
    with _refused(ValueError):
        original(ops.driver, abandoned, graphs, write=True)
    assert _target_graph(ops.driver, str(abandoned), _read(root,"source")["scope"]) == dict(nodes=[], edges=[])
    with ops.connect() as conn, conn.transaction(force_rollback=True):
        # Simulate an anchor revision change in the same SQL snapshot as the
        # resumed request. The stale operation must stop before touching Neo4j.
        conn.execute("UPDATE mf_transfer.imports SET anchor_revision=anchor_revision+1 "
                     "WHERE operation_id=%s", (key,))

        @contextmanager
        def transaction():
            yield conn

        with patch.object(ops, "connect", transaction), _refused(research_transfer.TransferError, "conflict"):
            ops.operation("resume", key)
    assert _target_graph(ops.driver, staged["target_id"], ops.scope) == dict(nodes=[], edges=[])

    def committed(*args, **kwargs):
        original(*args, **kwargs)
        assert kwargs["write"]
        raise InterruptedError("graph committed before SQL acknowledgement")

    with patch.object(research_transfer, "reconcile_graphs", committed), _refused(InterruptedError):
        ops.operation("resume", key)
    assert ops.operation("status", key) == staged
    assert _target_graph(ops.driver, staged["target_id"], _read(root, "source")["scope"]) == _read(root, "A")["graph"]
    with ops.connect() as conn:
        assert not conn.execute("SELECT 1 FROM mf_app.projects WHERE project_id=%s", (staged["target_id"],)).fetchone()


def _publish(root, ops):
    from app.services.research_transfer import TransferError
    from nexaweave_storage import portable_legacy

    completed = {}
    for name, receipt in _read(root, "staged").items():
        key = receipt["operation_id"]
        if name == "cancel":
            assert ops.operation("status", key) == receipt
            continue
        assert ops.operation("status", key) == receipt
        assert ops.operation("resume", key) == dict(receipt, state="graph")
        if name == "owner":
            restore = portable_legacy.restore_legacy

            def interrupted(*args, **kwargs):
                restore(*args, **kwargs)
                raise InterruptedError("after document and report inserts")

            with patch.object(portable_legacy, "restore_legacy", interrupted), _refused(InterruptedError):
                ops.operation("resume", key)
            assert ops.operation("status", key)["state"] == "graph"
            with ops.connect() as conn:
                assert not conn.execute("SELECT 1 FROM mf_app.projects WHERE project_id=%s",
                                        (receipt["target_id"],)).fetchone()
        completed[name] = ops.operation("resume", key)
        assert completed[name] == dict(receipt, state="completed")
        with _refused(TransferError, "conflict"):
            ops.operation("cancel", key)
    _save(root, "completed", completed)


def _verify_legacy(root, members, pins):
    from nexaweave_storage import portable_legacy

    records = json.loads(members["legacy.json"])
    assert [r["kind"] for r in records] == ["project", "paired", "report"]
    assert {k: _sha(base64.b64decode(v, validate=True)) for r in records for k, v in r["files"].items()} == pins
    paired = records[1]
    assert paired["metadata"]["actor_count"] == 3
    output = root / "profiles"
    original = portable_legacy._write_member

    def stop(path, *args):
        if path.name == "reddit_profiles.json":
            assert (output / "twitter_profiles.csv").is_file()
            raise InterruptedError("between paired profile writes")
        original(path, *args)

    with patch.object(portable_legacy, "_write_member", stop), _refused(InterruptedError):
        portable_legacy.write_legacy_files(paired, output)
    assert not output.exists()
    portable_legacy.write_legacy_files(paired, output)
    with _refused(FileExistsError):
        portable_legacy.write_legacy_files(paired, output)
    assert {p.name: _sha(p.read_bytes()) for p in output.iterdir()} == paired["sha256"]
    assert json.loads((output / "reddit_profiles.json").read_bytes())[1] == dict(
        user_id=1, username="east", name="", bio="", persona="")


def _verify_history(ops, target, history, expected, mapping):
    from nexaweave_storage import SourceStore

    results = [row["result"] for row in history["mf_app.investigations"]]
    assert results == expected["investigations"]
    assert _answers(results) == expected["answers"]
    for result in results:
        for ref in result["citations"]:
            p = SourceStore(ops.connect).resolve_evidence(ops.owner, target, mapping[ref["evidence_id"]])
            assert str(p.source_revision) == mapping[ref["source_revision"]]
            assert (p.declared_page, p.start, p.end, p.excerpt, p.excerpt_sha256) == (
                ref["declared_page"], ref["start"], ref["end"], ref["excerpt"], ref["excerpt_sha256"])
    account, = history["mf_execution.accounts"]
    hold, = history["mf_execution.reservations"]
    assert account["account_id"] == hold["account_id"] == expected["account"]
    assert (account["currency"], account["cap_microusd"]) == ("USD", 1000)
    assert (hold["operation_id"], hold["state"], hold["ceiling_microusd"]) == (expected["hold"], "reserved", 71)
    assert not history["mf_spending.calls"] and not history["mf_spending.events"]
    assert not history["omissions"]


def _verify(root, ops):
    from app.services.research_transfer import TransferError
    from nexaweave_storage import NotFound, ProjectStore, SourceStore
    from nexaweave_storage.legacy_report import LegacyReportStore

    expected = _read(root, "A")
    completed = _read(root, "completed")
    assert set(completed) == {"owner", "limited", "legacy"}
    inventory = {}
    for name, receipt in completed.items():
        key, target = receipt["operation_id"], UUID(receipt["target_id"])
        assert ops.operation("status", key) == ops.operation("resume", key) == receipt
        raw = (root / (name + ".zip")).read_bytes()
        assert ops.stage(raw, receipt["sha256"]) == receipt
        opened = ops.operation("open", key)
        assert opened["receipt"] == receipt
        project = ProjectStore(ops.connect).get(ops.owner, target)
        assert project.revision == 1 and project.workspace_id != ops.workspace
        assert not project.snapshot["files"] and project.snapshot["graph_id"] is None
        with _refused(NotFound):
            ProjectStore(ops.connect).get("outsider", target)
        with _refused(TransferError):
            ops.operation("launch", key)
        second = ops.operation("reexport", key)
        _write(root / (name + "-second.zip"), second)
        contents = _members(second)
        assert contents == _members(raw)
        docs = _documents(ops.connect, target)
        allowed = {"owner": set(DAYS), "limited": {ORIGINAL, CORRECTED}, "legacy": set()}[name]
        mapping = _mapping({k: expected["documents"][k] for k in allowed}, docs)
        assert mapping == opened["mapping"]
        for filename in allowed:
            d = expected["documents"][filename]
            old = d["source_revision"]
            blob = ops.operation("original", key, source_revision=old)
            assert blob == contents["originals/" + old] and _sha(blob) == d["sha256"]
            assert SourceStore(ops.connect).get_original(ops.owner, target, mapping[old]).content == blob
            with _refused(NotFound):
                SourceStore(ops.connect).get_original("outsider", target, mapping[old])
        if name != "legacy":
            hits = ops.operation("search", key, text="32")
            assert hits == [dict(evidence_id=docs[CORRECTED]["passages"][2]["evidence_id"],
                                 excerpt=docs[CORRECTED]["passages"][2]["excerpt"])]
        if name != "limited":
            report = LegacyReportStore(ops.connect)
            with _refused(NotFound):
                report.read_originals("outsider", project.workspace_id, target, "report_1")
            meta, m, text, t = report.read_originals(ops.owner, project.workspace_id, target, "report_1")
            assert m == expected["legacy"]["meta.json"] == _sha(meta)
            assert t == expected["legacy"]["full_report.md"] == _sha(text)
        graph = _target_graph(ops.driver, str(target), _read(root, "source")["scope"])
        if name == "owner":
            assert graph == expected["graph"]
            assert project.snapshot["ontology"] == expected["snapshot"]["ontology"]
            assert list(project.evidence) == [dict(item, source_revision=mapping[item["source_revision"]],
                evidence_id=mapping[item["evidence_id"]], object_key="recovered/" + mapping[item["evidence_id"]])
                for item in expected["selections"]]
            _verify_history(ops, target, opened["history"], expected, mapping)
        else:
            assert graph == dict(nodes=[], edges=[]) and not project.evidence
            if name == "limited":
                assert CANARY.encode() not in second and CANARY.encode() not in _json(opened)
                assert not ops.operation("search", key, text=CANARY)
                with _refused(TransferError, "not_found"):
                    ops.operation("original", key, source_revision=expected["documents"][PRIVATE]["source_revision"])
            else:
                _verify_legacy(root, contents, expected["legacy"])
        inventory[name] = dict(target=str(target), documents=docs, graph=graph,
                               mapping=mapping, reexport_sha256=_sha(second))
    assert len(ops.catalog()["operations"]) == 5
    assert sum(r["state"] == "cancelled" for r in ops.catalog()["operations"]) == 2
    with ops.connect() as conn:
        assert conn.execute("SELECT count(*) FROM mf_app.projects").fetchone() == (4,)
        assert conn.execute("SELECT count(*) FROM mf_app.source_revisions").fetchone() == (7,)
        assert conn.execute("SELECT count(*) FROM mf_app.legacy_reports").fetchone() == (2,)
        assert conn.execute("SELECT count(*) FROM mf_transfer.search").fetchone() == conn.execute(
            "SELECT count(*) FROM mf_app.passage_evidence").fetchone()
        assert conn.execute("SELECT count(*) FROM mf_execution.accounts").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM mf_execution.reservations").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM mf_spending.calls").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM mf_spending.events").fetchone() == (0,)
    _save(root, "B", inventory)


def _access(root, ops):
    from app.services.research_transfer import Transfer, TransferError

    receipt = _read(root, "completed")["owner"]
    key = receipt["operation_id"]
    foreign = Transfer(SimpleNamespace(principal="outsider", display_graph_id=GRAPH, scope=ops.scope),
                       ops.connect, ops.driver)
    with _refused(TransferError, "not_found"):
        foreign.operation("open", key)
    # Temporarily revoke only this disposable anchor's binding. Roll the change
    # back to preserve a usable installation for the separate browser check.
    with ops.connect() as conn:
        with conn.transaction(force_rollback=True):
            assert conn.execute("DELETE FROM mf_knowledge.scope_bindings WHERE principal=%s "
                                "AND display_graph_id=%s", (ops.owner, GRAPH)).rowcount == 1

            @contextmanager
            def transaction():
                yield conn

            revoked = Transfer(SimpleNamespace(principal=ops.owner, display_graph_id=GRAPH, scope=ops.scope),
                               transaction, ops.driver)
            for action in ("status", "open", "original", "search", "archive", "resume", "reexport"):
                with _refused(TransferError, "not_found"):
                    revoked.operation(action, key)
    assert ops.operation("status", key) == receipt


def _child(root, action):
    def guard(event, args):
        if event == "socket.connect" and isinstance(args[1], tuple):
            if action == "inspect" or args[1][0] not in ("127.0.0.1", "::1", "localhost"):
                raise AssertionError("unexpected outbound socket")

    sys.addaudithook(guard)
    if action == "export":
        assert TARGET not in os.environ
        _export(root)
    elif action == "inspect":
        with patch("psycopg.connect", side_effect=AssertionError("unexpected database connection")):
            _inspect(root)
    elif action == "stage":
        assert SOURCE not in os.environ
        _stage(root)
    else:
        from nexaweave_knowledge.contracts import KnowledgeScope

        assert SOURCE not in os.environ
        anchor = _read(root, "target")
        scope = KnowledgeScope.model_validate_json(_json(anchor["scope"]))
        with _operator(_settings(TARGET, scope, anchor["principal"])) as ops:
            if action == "lose":
                _lose_reply(root, ops)
            elif action == "publish":
                _publish(root, ops)
            elif action == "reopen":
                _verify(root, ops)
                _access(root, ops)
            else:
                raise ValueError("invalid phase")


def _run(root, phase):
    actions = (["export"] if phase != "recover" else [])
    if phase != "export":
        actions += ["inspect", "stage", "lose", "publish", "reopen"]
    if phase == "all":
        assert os.environ[SOURCE] != os.environ[TARGET]
    for action in actions:
        env = {k: os.environ[k] for k in ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "OS",
               "SYSTEMDRIVE", "LANG", "LC_ALL", "TZ", "TMP", "TEMP", "TMPDIR", "PYTHONPATH") if k in os.environ}
        env.update(PYTHONDONTWRITEBYTECODE="1", PYTHON_DOTENV_DISABLED="1", PYTHONUTF8="1")
        if action != "inspect":
            for key in (*NEO, SOURCE if action == "export" else TARGET):
                env[key] = os.environ[key]
        subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "--output", str(root),
                        "--child", action], env=env, check=True, timeout=180)
    result = dict(phase=phase, completed=actions, pins=_read(root, "pins"),
                  source_group=_read(root, "source")["group_id"])
    if phase != "export":
        b = _read(root, "B")
        result.update(answers=_read(root, "A")["answers"], receipts=_read(root, "completed"),
                      reexports={n: v["reexport_sha256"] for n, v in b.items()},
                      originals=len(b["owner"]["documents"]), limited=len(b["limited"]["documents"]),
                      graph_nodes=len(b["owner"]["graph"]["nodes"]), graph_edges=len(b["owner"]["graph"]["edges"]))
    print(json.dumps(result, sort_keys=True))


def main():
    if not __debug__:
        raise RuntimeError("qualification requires enabled assertions")
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--phase", choices=("all", "export", "recover"), default="all")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--child", choices=("export", "inspect", "stage", "lose", "publish", "reopen"),
                        help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.output:
        root = args.output.resolve()
        if args.child:
            _child(root, args.child)
        else:
            if args.phase != "recover":
                root.mkdir(mode=0o700)
            _run(root, args.phase)
    elif args.child or args.phase != "all":
        parser.error("--output is required for separate phases")
    else:
        with TemporaryDirectory(prefix="riverside-") as private:
            _run(Path(private).resolve(), "all")


if __name__ == "__main__":
    main()
