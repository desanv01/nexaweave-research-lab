"""One protected graph-read witness for cold portable READY restoration."""

import asyncio
from copy import deepcopy
import hashlib
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from psycopg.conninfo import conninfo_to_dict
import pytest

from nexaweave_execution.budget import BudgetLedger, migrate as migrate_budget
from nexaweave_execution.native_owned_binding import _regular_bound_file
from nexaweave_execution.preparation_store import migrate as migrate_preparations
from nexaweave_knowledge.bindings import ScopeBindingStore
from nexaweave_knowledge.contracts import KnowledgeScope, Layer
from nexaweave_storage import ProjectStore, SourceStore
from nexaweave_storage.portable_ready_bundle import export_ready_bundle
from nexaweave_storage.portable_ready_material import export_ready_material, verify_ready_material
from nexaweave_storage.portable_ready_projection import project_ready_material
from nexaweave_storage.research_bundle import canonical, decode, export_bundle
from nexaweave_storage.research_import import ResearchImportStore, prepare_import, remap_id
from test_evidence_research_integration import retained_graph
from test_portable_ready_bundle import ready, uid
from test_portable_ready_material import prepare_files
from test_research_import_postgres import OWNER, _fixture_origin, target as make_target
from test_source_bridge_postgres import factory

pytestmark = [pytest.mark.postgres, pytest.mark.neo4j]
_FACT = "Mira supports the retained finding"
_ORIGIN_ENTITY, _ORIGIN_EPISODE, _ORIGIN_EDGE = uid(7), uid(8), uid(9)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _scope_identity(scope, display, revision):
    return {"workspace_id": str(scope.workspace_id), "project_id": str(scope.project_id),
            "graph_id": str(scope.graph_id), "display_graph_id": display, "revision": revision}


def _origin_transfer(connect, origin, retained, ready_fixture, tmp_path):
    scope = KnowledgeScope(workspace_id=origin.workspace_id, project_id=origin.project_id,
                           graph_id=uuid4(), layer=Layer.source)
    display, operation = "source_" + scope.graph_id.hex, uuid4()
    simulation_id = "sim_" + operation.hex
    blobs, template = prepare_files(ready_fixture, tmp_path / "origin")
    directory = template.with_name(simulation_id)
    template.rename(directory)
    for name in ("state.json", "simulation_config.json"):
        document = decode(blobs[name])
        document.update(project_id=str(origin.project_id), graph_id=display, simulation_id=simulation_id)
        blobs[name] = canonical(document)
    passages = [{"evidence_id": str(p.evidence_id), "start": p.start, "end": p.end, "page": p.page,
                 "excerpt": p.excerpt, "excerpt_sha256": p.excerpt_sha256} for p in retained.passages]
    evidence_ids = [p["evidence_id"] for p in passages]
    grounding = decode(blobs["source_grounding.json"])
    grounding[_ORIGIN_ENTITY].update(
        labels=["Entity", "Person"], attributes={}, evidence_ids=evidence_ids,
        facts=[{"edge_uuid": _ORIGIN_EDGE, "fact": _FACT,
                "episode_ids": [_ORIGIN_EPISODE], "evidence_ids": evidence_ids}],
    )
    blobs["source_grounding.json"] = canonical(grounding)
    for name, content in blobs.items():
        (directory / name).write_bytes(content)
    pins = [{"name": name, "size": len(content), "sha256": sha(content)} for name, content in blobs.items()]
    receipt = {"simulation_id": simulation_id, "files": pins,
               "artifact_sha256": sha(canonical({"schema_version": 1, "files": pins}))}
    bindings = ScopeBindingStore(connect)
    bindings.bind(origin.principal, display, scope)
    # Synthetic origin READY receipt and bytes keep this witness model-free.
    # All origin project, binding and source reads use the persisted stores.
    record = SimpleNamespace(
        principal=origin.principal, project_id=origin.project_id, project_revision=origin.revision,
        display_graph_id=display, operation_id=operation, plan_sha256="a" * 64,
        state="ready", stage="ready", completed=100, model_calls_started=True, receipt=receipt,
        frozen={"public": {"schema_version": 2, "scope": scope.model_dump(mode="json"),
                           "options": {"platforms": ["twitter", "reddit"], "seed": 9, "max_rounds": 5},
                           "projection_sha256": "b" * 64},
                "sources": [{"source_revision": str(retained.source_revision), "source_name": retained.name,
                             "source_sha256": retained.text_sha256, "text": retained.text, "passages": passages}]},
    )

    def read_preparation(principal, operation_id, plan_sha256):
        assert (principal, operation_id, plan_sha256) == (record.principal, str(operation), record.plan_sha256)
        return deepcopy(record)

    def authorize():
        return export_ready_bundle(
            SimpleNamespace(get=read_preparation), ProjectStore(connect), SourceStore(connect), bindings,
            principal=origin.principal, project_id=str(origin.project_id), revision=origin.revision,
            operation_id=str(operation), plan_sha256=record.plan_sha256, artifact_sha256=receipt["artifact_sha256"],
        )

    def read_files(simulation, manifest):
        assert simulation == simulation_id and manifest == pins
        return {pin["name"]: _regular_bound_file(directory, pin["name"], pin["size"]) for pin in manifest}

    transfer = export_ready_material(authorize, read_files)
    pin = sha(transfer)
    verified, _ = verify_ready_material(transfer, pin)
    return transfer, pin, verified, _scope_identity(scope, display, origin.revision)


def _settings(monkeypatch, scope, display):
    from app.services.knowledge_read_facade import ReadHostSettings

    python, bootstrap = os.getenv("KNOWLEDGE_PYTHON"), os.getenv("KNOWLEDGE_BOOTSTRAP_SCRIPT")
    if not python or not bootstrap:
        pytest.fail("Main must supply the qualified knowledge interpreter and installed read bootstrap", pytrace=False)
    session = Path(bootstrap).with_name("read_session_bootstrap.py")
    if not session.is_file() or session.is_symlink():
        pytest.fail("The qualified profile must include the installed read-session bootstrap", pytrace=False)
    pg = conninfo_to_dict(os.environ["PROJECT_STORE_POSTGRES_TEST_DSN"])
    with monkeypatch.context() as scoped:
        for key, value in {
            "KNOWLEDGE_READ_TOKEN": "0123456789abcdef" * 4,
            "KNOWLEDGE_PRINCIPAL": OWNER, "KNOWLEDGE_DISPLAY_GRAPH_ID": display,
            "KNOWLEDGE_BOUND_SCOPE_JSON": scope.model_dump_json(),
            "KNOWLEDGE_PG_HOST": pg["host"], "KNOWLEDGE_PG_PORT": pg["port"],
            "KNOWLEDGE_PG_DATABASE": pg["dbname"], "KNOWLEDGE_PG_USER": pg["user"],
            "KNOWLEDGE_PG_PASSWORD": pg["password"], "KNOWLEDGE_NEO4J_URI": "bolt://127.0.0.1:17687",
            "KNOWLEDGE_NEO4J_USER": "neo4j", "KNOWLEDGE_NEO4J_PASSWORD": os.environ["KNOWLEDGE_TEST_PASSWORD"],
        }.items():
            scoped.setenv(key, value)
        return ReadHostSettings.from_config({})


def _owned_manifest(directory, row, projection):
    receipt = row.receipt
    assert directory.name == receipt["simulation_id"]
    assert {entry.name for entry in directory.iterdir()} == {pin["name"] for pin in receipt["files"]}
    files, manifest = {}, []
    for pin in receipt["files"]:
        raw = _regular_bound_file(directory, pin["name"], pin["size"])
        files[pin["name"]] = raw
        manifest.append({"name": pin["name"], "size": len(raw), "sha256": sha(raw)})
    assert manifest == receipt["files"]
    assert sha(canonical({"schema_version": 1, "files": manifest})) == receipt["artifact_sha256"]
    expected = dict(projection.files)
    for name in expected.keys() - {"source_grounding.json"}:
        assert files[name] == expected[name]
    # The qualifier orders graph support by the protected read before sealing.
    return files


@pytest.mark.asyncio
async def test_connected_cold_ready_restore_and_replay(retained_graph, ready, tmp_path, monkeypatch):
    from app.services import portable_ready_artifact_publication
    from app.services.durable_preparation_host import DurablePreparationHost
    from app.services.knowledge_preparation_facade import KnowledgePreparationFacade
    from app.services.knowledge_read_facade import KnowledgeReadFacade
    from app.services.portable_ready_publication import publish_portable_ready
    from app.services.preparation_client import PreparationError

    connect = retained_graph["factory"]
    origin, retained = _fixture_origin(connect)
    raw = export_bundle(ProjectStore(connect), SourceStore(connect), origin.principal, str(origin.project_id),
                        origin.revision, [str(retained.source_revision)], schema_version=2)
    retained_pin = sha(raw)
    target_id, _, current = make_target(connect)
    imported = ResearchImportStore(connect).import_bundle(raw, OWNER, target_id, current.revision, retained_pin)
    plan = prepare_import(raw, OWNER, target_id, current.revision, retained_pin)
    transfer, transfer_pin, verified, origin_scope = _origin_transfer(connect, origin, retained, ready, tmp_path)
    scope = KnowledgeScope(workspace_id=current.workspace_id, project_id=target_id,
                           graph_id=uuid4(), layer=Layer.source)
    display = "ready_" + scope.graph_id.hex
    with connect() as conn:
        migrate_budget(conn)
        migrate_preparations(conn, restored_ready=True)
    bindings = ScopeBindingStore(connect)
    bindings.bind(OWNER, display, scope)
    account = uuid4()
    budget = BudgetLedger(connect)
    balance = budget.create_account(OWNER, target_id, account, 4)
    target_scope = _scope_identity(scope, display, current.revision)
    operation = uuid4()
    target = dict(target_scope, operation_id=str(operation), simulation_id="sim_" + operation.hex,
                  restored_at="2026-11-22T00:00:00+00:00")
    entity, neighbor, episode, edge = (str(uuid4()) for _ in range(4))
    source = str(remap_id(target_id, "source", retained_pin, retained.source_revision))
    evidence = {str(p.evidence_id): str(remap_id(target_id, "passage", retained_pin, p.evidence_id))
                for p in retained.passages}
    lineage = {"origin_scope": origin_scope, "target_scope": target_scope,
               "retained_artifact_sha256": retained_pin, "retained_selectors": verified["sources"],
               "graph": {origin_scope["graph_id"]: str(scope.graph_id)},
               "sources": {str(retained.source_revision): source}, "evidence": evidence,
               "entities": {_ORIGIN_ENTITY: entity}, "edges": {_ORIGIN_EDGE: edge},
               "episodes": {_ORIGIN_EPISODE: episode}}
    provider = {"model": "target-model", "base_url": "https://target.invalid/v1"}
    projection = project_ready_material(transfer, transfer_pin, target=target, provider=provider, lineage=lineage)
    arguments = dict(transfer=transfer, transfer_sha256=transfer_pin, import_plan=plan, projection=projection)
    root = tmp_path / "target-artifacts"
    root.mkdir()
    destination = root / target["simulation_id"]
    settings = _settings(monkeypatch, scope, display)

    def forbidden(*args, **kwargs):
        pytest.fail("cold publication attempted regeneration, scheduling, or unauthorized file publication")

    def new_host():
        # No injected read client: this uses the installed protected private-pipe session.
        reader = KnowledgeReadFacade(settings)
        return DurablePreparationHost(
            settings=settings, connection_factory=connect, read_facade=reader, artifact_root=root,
            account_id=account, ceiling_microusd=1, authorize=lambda: False, chat_client_factory=forbidden,
            model_name=provider["model"], base_url=provider["base_url"], scheduler=forbidden,
        )

    writer = retained_graph["writer"]
    params = {"group": scope.group_id, "entity": entity, "neighbor": neighbor, "episode": episode,
              "edge": edge, "evidence": list(evidence.values()), "fact": _FACT}
    try:
        # One bounded test group on the existing disposable Neo4j writer.
        await writer.execute_query(
            "CREATE (a:Entity:Person {uuid:$entity, group_id:$group, name:'Mira'}), "
            "(b:Entity:Person {uuid:$neighbor, group_id:$group, name:'Neighbor'}), "
            "(e:Episodic {uuid:$episode, group_id:$group}), "
            "(:MiroFishIngest {uuid:$episode, group_id:$group, status:'complete', evidence_ids:$evidence}) "
            "CREATE (e)-[:MENTIONS]->(a), (e)-[:MENTIONS]->(b), "
            "(a)-[:RELATES_TO {uuid:$edge, group_id:$group, name:'SUPPORTS', "
            "fact:'Wrong target fact', episodes:[$episode]}]->(b)",
            parameters_=params,
        )
        host = new_host()
        with monkeypatch.context() as scoped:
            scoped.setattr(portable_ready_artifact_publication, "publish_ready_artifacts", forbidden)
            with pytest.raises(PreparationError, match="^conflict$"):
                await asyncio.to_thread(publish_portable_ready, host, **arguments)
        assert list(root.iterdir()) == []
        with connect() as conn:
            assert conn.execute(
                "SELECT 1 FROM mf_preparation.plans WHERE operation_id=%s", (operation,)
            ).fetchone() is None
            assert conn.execute(
                "SELECT 1 FROM mf_preparation.restored_ready WHERE operation_id=%s", (operation,)
            ).fetchone() is None

        rows, _, _ = await writer.execute_query(
            "MATCH (:Entity {uuid:$entity,group_id:$group})-[r:RELATES_TO {uuid:$edge, group_id:$group}]"
            "->(:Entity {uuid:$neighbor,group_id:$group}) SET r.fact=$fact RETURN r.uuid AS uuid",
            parameters_=params,
        )
        assert len(rows) == 1 and rows[0]["uuid"] == edge

        restored = await asyncio.to_thread(publish_portable_ready, host, **arguments)
        assert restored.principal == OWNER and restored.project_id == target_id
        assert restored.project_revision == current.revision and restored.operation_id == operation
        assert restored.state == restored.stage == "ready" and restored.completed == 100
        assert restored.attempt_id is restored.budget_attempt_id is None and restored.model_calls_started is False
        assert restored.frozen["public"]["scope"] == scope.model_dump(mode="json")
        assert restored.frozen["sources"][0]["source_revision"] == source
        assert list(root.iterdir()) == [destination]
        before = destination.stat()
        files = _owned_manifest(destination, restored, projection)
        support = decode(files["source_grounding.json"])[entity]
        assert support["source_entity_uuid"] == entity and support["episode_ids"] == [episode]
        assert set(support["evidence_ids"]) == set(evidence.values())
        fact, = support["facts"]
        assert fact["edge_uuid"] == edge and fact["fact"] == _FACT and fact["episode_ids"] == [episode]
        assert set(fact["evidence_ids"]) == set(evidence.values())
        config = decode(files["simulation_config.json"])
        assert (config["project_id"], config["graph_id"], config["simulation_id"]) == (
            str(target_id), display, target["simulation_id"])
        assert (config["llm_model"], config["llm_base_url"]) == (provider["model"], provider["base_url"])

        reopened = new_host()
        assert reopened.store.get(OWNER, operation, restored.plan_sha256) == restored
        replay = await asyncio.to_thread(publish_portable_ready, reopened, **arguments)
        assert replay == restored and os.path.samestat(before, destination.stat())
        assert _owned_manifest(destination, replay, projection) == files
        assert budget.status(OWNER, account) == balance
        with connect() as conn:
            assert conn.execute(
                "SELECT count(*) FROM mf_execution.reservations WHERE account_id=%s OR operation_id=%s",
                (account, operation),
            ).fetchone() == (0,)
            authority, = conn.execute(
                "SELECT provenance FROM mf_preparation.restored_ready WHERE operation_id=%s", (operation,)
            ).fetchone()
        assert authority["retained_import_provenance_sha256"] == imported.provenance_sha256
        assert authority["projection"]["target_artifact_sha256"] == restored.receipt["artifact_sha256"]
        assert authority["target_plan_sha256"] == restored.plan_sha256

        # Exercise normal status last so its public contract cannot conceal an
        # earlier authority, publication, replay, or budget failure.
        status = KnowledgePreparationFacade(settings, host=reopened).execute(
            "status", display, {"schema_version": 1, "operation_id": str(operation),
                                "plan_sha256": restored.plan_sha256})
        assert status["state"] == "ready" and status["receipt"] == restored.receipt
        assert status["project_revision"] == current.revision
        assert status["model_calls_started"] is status["simulation_executed"] is False
        assert status["authorization"]["model_calls_enabled"] is False
    finally:
        await writer.execute_query("MATCH (n {group_id:$group}) DETACH DELETE n",
                                   parameters_={"group": scope.group_id})
