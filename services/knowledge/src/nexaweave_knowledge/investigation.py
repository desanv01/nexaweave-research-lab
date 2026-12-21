"""Authenticated research over one bounded, immutable evidence selection."""
import asyncio
from contextlib import ExitStack
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time
from uuid import UUID

from psycopg.types.json import Jsonb

from nexaweave_storage.source import SourceStore
from nexaweave_storage.store import NotFound, ProjectStore, _transaction
from .bindings import ScopeBindingStore
from .evidence_research import ResearchFailure, MAX_RESPONSE_BYTES
from .investigation_contract import Investigation
from .investigation_history import scan
from .investigation_models import LocalModels, options
from .investigation_rank import rank, paths
from .operations import Ledger
from .research_contracts import Citation


def digest(data):
    body = json.dumps(data, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


def methods(config):
    result = ["lexical", "graph"]
    if "EMBEDDING" in config:
        result.extend(("embedding", "hybrid"))
        if "RERANKER" in config:
            result.append("reranked")
    return result


def _compatible(scope, anchor):
    return (scope.workspace_id, scope.project_id, scope.graph_id) == (
        anchor.workspace_id, anchor.project_id, anchor.graph_id)


def _permit(condition):
    if not condition:
        raise ResearchFailure("research_unavailable")


def _catalogue(settings, project, bindings):
    scope = settings.scope
    with _transaction(settings.connection) as db:
        candidates = db.execute(
            "SELECT b.display_graph_id FROM mf_knowledge.scope_bindings b "
            "JOIN mf_knowledge.scopes s USING(group_id) "
            "WHERE b.principal=%s AND NOT s.tombstoned "
            "AND s.canonical_scope->>'project_id'=%s AND s.canonical_scope->>'graph_id'=%s "
            "AND s.canonical_scope->>'workspace_id'=%s ORDER BY b.display_graph_id LIMIT 101",
            (settings.principal, str(scope.project_id), str(scope.graph_id), str(scope.workspace_id))).fetchall()
        saved = db.execute(
            "SELECT operation_id,created_at FROM mf_app.investigations WHERE project_id=%s "
            "AND principal=%s AND display_id=%s AND project_revision=%s "
            "ORDER BY created_at DESC,operation_id LIMIT 50",
            (scope.project_id, settings.principal, settings.display_graph_id, project.revision)).fetchall()
    _permit(len(candidates) <= 100)
    layers = []
    for display, in candidates:
        layer = bindings.resolve(settings.principal, display).scope
        _permit(_compatible(layer, scope))
        layers.append(dict(display_graph_id=display, layer=layer.layer.value,
                           run_id=str(layer.run_id) if layer.run_id else None,
                           branch_id=str(layer.branch_id) if layer.branch_id else None))
    return dict(schema_version=4, operation="catalogue", display_graph_id=settings.display_graph_id,
                project_id=str(scope.project_id), project_revision=project.revision,
                methods=methods(options()), layers=layers,
                saved=[dict(operation_id=str(key), created_at=stamp.isoformat()) for key, stamp in saved])


def _load(db, settings, project, key):
    row = db.execute(
        "SELECT request_sha256,dependencies,result FROM mf_app.investigations "
        "WHERE project_id=%s AND operation_id=%s AND principal=%s AND project_revision=%s AND display_id=%s",
        (project.project_id, key, settings.principal, project.revision, settings.display_graph_id)).fetchone()
    if row:
        request_hash, dependencies, result = row
        _permit(result["operation_id"] == str(key) and result["project_id"] == str(project.project_id)
                and result["project_revision"] == project.revision
                and result["display_graph_id"] == settings.display_graph_id
                and digest(result["request"]) == request_hash
                and digest({k:v for k,v in result.items() if k != "digest"}) == result["digest"])
    return row


def _save(settings, project, req, result, dependencies):
    # Atomically save the pinned answer and claim observations. A concurrent reader
    # gets the first identical request, never a replacement under the same ID.
    with _transaction(settings.connection) as db:
        _permit(db.execute("SELECT 1 FROM mf_app.projects WHERE project_id=%s AND principal=%s "
                           "AND current_revision=%s FOR SHARE",
                           (project.project_id, settings.principal, project.revision)).fetchone())
        written = db.execute(
            "INSERT INTO mf_app.investigations(project_id,project_revision,operation_id,principal,"
            "display_id,request_sha256,dependencies,result) VALUES(%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT DO NOTHING RETURNING operation_id",
            (project.project_id, project.revision, req.operation_id, settings.principal,
             settings.display_graph_id, digest(req.canonical()), dependencies, Jsonb(result))).fetchone()
        if not written:
            row = _load(db, settings, project, req.operation_id)
            _permit(row and row[0] == digest(req.canonical()) and row[1] == dependencies)
            return row[2]
        if result["edges"]:
            with db.cursor() as cur:
                cur.executemany("INSERT INTO mf_app.investigation_claims "
                                "(project_id,operation_id,display_id,edge_id,version_sha256,observed) "
                                "VALUES(%s,%s,%s,%s,%s,%s)",
                                [(project.project_id,req.operation_id,e["display_graph_id"],e["provider_id"],
                                  digest(e),Jsonb(e)) for e in result["edges"]])
    return result


def _sync_driver(settings):
    from neo4j import GraphDatabase
    return GraphDatabase.driver(settings.neo4j_uri, auth=(settings.neo4j_user, settings.neo4j_password),
                                connection_timeout=3, connection_acquisition_timeout=3)


def _conflicts(edges):
    groups = {}
    for e in edges:
        if e["name"]:
            key = (e["display_graph_id"],e["source_node_id"],e["name"])
            groups.setdefault(key, []).append(e)
    return [sorted(x["provider_id"] for x in group) for group in groups.values()
            if len({(x["target_node_id"],x["fact"]) for x in group}) > 1]


def _verify_observed(settings, scope, display, edges, known):
    """Immutable facts may acquire a recorded end. They cannot change in place."""
    if not edges:
        return
    by_id = {e["provider_id"]: e for e in edges}
    with _transaction(settings.connection) as db:
        rows = db.execute(
            "SELECT DISTINCT ON (c.edge_id, (c.observed->>'expired_at') IS NULL) "
            " c.edge_id, c.version_sha256, c.observed FROM mf_app.investigation_claims c "
            "JOIN mf_app.investigations i USING(project_id,operation_id) "
            "WHERE c.project_id=%s AND i.principal=%s AND c.display_id=%s "
            "AND c.edge_id=ANY(%s) ORDER BY c.edge_id, (c.observed->>'expired_at') IS NULL, i.created_at",
            (scope.project_id,settings.principal,display,list(by_id))).fetchall()
    for key, fingerprint, old in rows:
        _permit(digest(old) == fingerprint)
        current = by_id[key]
        for field, value in old.items():
            if field in ("invalid_at", "expired_at") and (
                    not old["expired_at"] or datetime.fromisoformat(old["expired_at"]) > known):
                continue
            _permit(current.get(field) == value)


async def _snapshot(settings, req, displays, effective, known, check):
    store = SourceStore(settings.connection)
    cache = {}

    def resolve(key):
        check()
        key = UUID(str(key))
        if key not in cache:
            try:
                item = store.resolve_evidence(settings.principal, settings.scope.project_id, key)
            except NotFound:
                return None
            _permit(item.principal == settings.principal and item.evidence_id == key
                    and item.project_id == settings.scope.project_id)
            fields = asdict(item)
            fields.pop("principal")
            cache[key] = Citation.model_validate(fields)
        return cache[key]

    allowed = {str(key) for key in req.evidence_ids} if req.evidence_ids else None
    if allowed is not None:
        _permit(all(scope.layer.value == "source" for _,scope in displays))
        for key in req.evidence_ids:
            item = resolve(key)
            _permit(item and item.source_recorded_at <= known)
    native = any(scope.layer.value == "simulation" for _,scope in displays)
    _permit(native or (req.round_number is None and req.platform is None))
    edges, coverage, events = [], [], []
    driver = settings.driver()
    try:
        for display, scope in displays:
            check()
            simulation = scope.layer.value == "simulation"
            root = os.getenv("KNOWLEDGE_RESEARCH_NATIVE_ROOT")
            data = await scan(scope=scope, driver=driver, connection=settings.connection,
                              principal=settings.principal, effective=effective, known=known,
                              round_number=req.round_number if simulation else None,
                              platform=req.platform if simulation else None, allowed=allowed,
                              resolve=resolve, check=check, native_root=Path(root) if root else None,
                              native_driver=lambda: _sync_driver(settings))
            group = dict(display_graph_id=display, layer=scope.layer.value)
            coverage.append({**data["coverage"], **group})
            events.extend({**event, **group} for event in data["events"])
            admitted = [{**edge, **group} for edge in data["edges"]]
            _verify_observed(settings, scope, display, admitted, known)
            edges.extend(admitted)
    finally:
        await asyncio.wait_for(driver.close(), timeout=3)
    _permit(len({e["provider_id"] for e in edges}) == len(edges))
    # A selected passage can establish text, never historical applicability
    # without an eligible episode. For graph queries only cite admitted links.
    citations = {}
    for edge in edges:
        if edge["layer"] == "simulation":
            continue
        for key in edge["evidence_ids"]:
            _permit(allowed is None or key in allowed)
            item = resolve(key)
            _permit(item and item.source_recorded_at <= known)
            citations[key] = item.model_dump(mode="json")
    # Selection only restricts claims. Direct reading of unindexed text
    # stays in the passage reader, outside the current-claims answer set.
    return edges, coverage, events, citations


def _result(settings, project, req, stamp, effective, known, snapshot, deadline, check):
    edges, coverage, events, citations = snapshot
    provider = LocalModels(deadline)
    _permit(req.method in methods(provider.config))
    # Alternative links with a different subject or predicate cannot settle conflicts.
    conflicts = _conflicts(edges)
    routes = dict(status="not_requested", paths=[])
    if req.source_node_id:
        routes = paths(req.text, [e for e in edges if e["layer"] != "simulation"],
                       str(req.source_node_id), str(req.target_node_id), check=check)
    usable = [e for e in edges if e["layer"] != "simulation"
              and e["evidence_ids"] and all(i in citations for i in e["evidence_ids"])]
    hits = rank(req.text, list(citations.values()), usable, method=req.method, limit=req.top_k,
                check=check, embed=provider.embed, rerank=provider.rerank)
    for hit in hits:
        hit["citation"] = citations[hit["evidence_id"]]
    incomplete = any(c["unknown"] or c["truncated"] or c["pending"] for c in coverage)
    if incomplete or routes["status"] == "incomplete_scan":
        state = "incomplete_scan"
    elif req.source_node_id and routes["status"] not in ("candidate", "alternatives"):
        state = "insufficient_evidence"
    elif conflicts or routes["status"] == "alternatives":
        state = "competing"
    elif hits or events or routes["paths"]:
        state = "evidence"
    else:
        state = "insufficient_evidence"
    history = [{key:e[key] for key in ("provider_id","display_graph_id","fact","valid_at",
                                      "invalid_at","expired_at","evidence_ids")} for e in edges]
    model = None
    if req.method in {"embedding", "hybrid", "reranked"}:
        model = provider.config["EMBEDDING"][1]
        if req.method == "reranked":
            model += " + " + provider.config["RERANKER"][1]
    result = dict(schema_version=4,operation="investigate",display_graph_id=settings.display_graph_id,
                  project_id=str(project.project_id),project_revision=project.revision,operation_id=str(req.operation_id),
                  request=req.canonical(),effective=effective.isoformat(),known=known.isoformat(),
                  created_at=stamp.isoformat(),model=model,status=state,hits=hits,edges=edges,
                  citations=list(citations.values()),coverage=coverage,events=events,routes=routes,
                  conflicts=conflicts,history=history,usage=provider.usage)
    result["digest"] = digest(result)
    if len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()) > MAX_RESPONSE_BYTES:
        raise ResearchFailure("result_too_large")
    check()
    return result


async def investigate(settings, req):
    """Recheck the original dependencies on every read, including exports."""
    started = datetime.now(timezone.utc)
    deadline = time.monotonic() + 90

    def check():
        if time.monotonic() > deadline:
            raise ResearchFailure("research_deadline")

    anchor = settings.scope
    principal = settings.principal
    _permit(req.display_graph_id == settings.display_graph_id)
    bindings = ScopeBindingStore(settings.connection)
    projects = ProjectStore(settings.connection)
    project = projects.get(principal,anchor.project_id)
    _permit(project.workspace_id == anchor.workspace_id)
    _permit(bindings.resolve(principal,req.display_graph_id).scope == anchor)
    if req.operation == "catalogue":
        return _catalogue(settings,project,bindings)
    with _transaction(settings.connection) as db:
        existing = _load(db, settings, project, req.operation_id)
    if existing:
        fingerprint, expected, prior = existing
        if req.operation == "investigate":
            _permit(digest(req.canonical()) == fingerprint)
        req = Investigation.model_validate_json(json.dumps(prior["request"]))
        _permit(req.operation_id == UUID(prior["operation_id"]) and req.operation == "investigate")
        started = datetime.fromisoformat(prior["created_at"])
    _permit(req.operation == "investigate" and req.project_revision == project.revision)
    known = req.recorded_before or req.valid_at or started
    effective = req.valid_at or known
    _permit(known <= started)
    targets = [(name,bindings.resolve(principal,name).scope) for name in req.displays]
    _permit(all(_compatible(scope,anchor) for _,scope in targets))
    _permit(len({scope.group_id for _,scope in targets}) == len(targets))
    ledger = Ledger(settings.connection)
    with ExitStack() as locks:
        scopes = {scope.group_id:scope for _,scope in targets}
        scopes[anchor.group_id] = anchor
        for key in sorted(scopes):
            locks.enter_context(ledger.read_scope(scopes[key]))
        def validate():
            check()
            _permit(projects.get(principal,anchor.project_id) == project)
            for display, scope in [*targets, (settings.display_graph_id,anchor)]:
                _permit(bindings.resolve(principal,display).scope == scope)
        validate()
        snapshot = await _snapshot(settings,req,targets,effective if req.valid_at or req.recorded_before else None,known,check)
        edges, coverage, events, citations = snapshot
        # Later out-of-scope documents can change page/exclusion counts.
        # A loss of coverage, however, must invalidate a complete result.
        gaps = [(c["unknown"], c["pending"], c["truncated"]) for c in coverage]
        dependencies = digest(dict(project=project.digest,edges=edges,events=events,citations=citations,gaps=gaps,
                                   groups=[scope.group_id for _,scope in targets]))
        if existing:
            validate()
            _permit(dependencies == expected)
            return prior
        result = _result(settings,project,req,started,effective,known,snapshot,deadline,check)
        validate()
        return _save(settings,project,req,result,dependencies)
