"""Origin episode evidence read across the disposable PostgreSQL and Neo4j stores."""

from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from nexaweave_execution.preparation_contracts import digest, document_envelope
from nexaweave_execution.native_owned_binding import _regular_bound_file
from nexaweave_execution.preparation_store import PreparationStore
from nexaweave_knowledge.bindings import ScopeBindingStore
from nexaweave_knowledge.contracts import KnowledgeScope
from nexaweave_knowledge.operations import CompletionReceipt, Ledger
from nexaweave_storage import ProjectStore, SourceStore
from nexaweave_storage.portable_ready_bundle import export_ready_bundle
from nexaweave_storage.portable_ready_graph_rehydration import (
    export_ready_graph_attributes, export_ready_graph_reconstruction, verify_ready_graph_reconstruction,
)
from nexaweave_storage.portable_ready_graph_transfer import export_ready_graph_transfer
from nexaweave_storage.portable_ready_material import export_ready_material
from nexaweave_storage.research_bundle import BundleError, canonical, decode
from test_evidence_research_integration import factory, retained_graph
from test_portable_ready_bundle import ready, sha, uid
from test_portable_ready_material import prepare_files


@asynccontextmanager
async def _owned_episode_export(retained_graph, ready, tmp_path, *, attributes=None, persist_ready=False):
    f = retained_graph
    ready = deepcopy(ready)
    projects, sources = ProjectStore(f["factory"]), SourceStore(f["factory"])
    bindings, ledger = ScopeBindingStore(f["factory"]), Ledger(f["factory"])
    row = ready.row
    public = row.frozen["public"]
    graph_id, preparation_id = uuid4(), uuid4()
    public["scope"].update(workspace_id=str(uuid4()), project_id=str(uuid4()), graph_id=str(graph_id))
    row.project_id = ready.project.project_id = ready.request["project_id"] = public["scope"]["project_id"]
    row.operation_id = ready.request["operation_id"] = str(preparation_id)
    row.receipt["simulation_id"] = "sim_" + preparation_id.hex
    row.display_graph_id = "source_" + graph_id.hex
    scope = KnowledgeScope.model_validate_json(canonical(public["scope"]))
    owner, display = ready.request["principal"], row.display_graph_id
    saved_at = "2026-01-02T03:04:05.123456+00:00"
    valid_at = "2026-01-02T04:05:06.654321+00:00"
    project_label = "proj_episode_export"
    snapshot = {
        "project_id": project_label, "name": "Episode export", "status": "created",
        "created_at": saved_at, "updated_at": saved_at, "files": [], "total_text_length": 0,
        "ontology": None, "analysis_summary": None, "graph_id": None, "graph_build_task_id": None,
        "zep_batch_id": "inert", "zep_batch_operation_id": None, "simulation_requirement": None,
        "chunk_size": 500, "chunk_overlap": 50, "error": None,
    }
    frozen_sources = row.frozen["sources"]
    source, = frozen_sources
    revision = uuid4()
    source["source_revision"] = str(revision)
    for passage in source["passages"]:
        passage["evidence_id"] = str(uuid4())
    references = [
        {"evidence_id": passage["evidence_id"], "source_revision": str(revision),
         "sha256": passage["excerpt_sha256"], "object_key": "retained/passage.txt",
         "byte_length": len(passage["excerpt"].encode("utf-8"))}
        for passage in source["passages"]
    ]
    project = projects.create(owner, scope.workspace_id, scope.project_id, project_label, snapshot, references)
    row.project_revision = ready.request["revision"] = project.revision
    bindings.bind(owner, display, scope)
    selected_passages = [
        {key: passage[key] for key in ("evidence_id", "start", "end", "page")}
        for passage in source["passages"]
    ]
    sources.ingest_text(owner, scope.project_id, revision, source["source_name"], source["text"], selected_passages)
    evidence = [passage["evidence_id"] for passage in source["passages"]]
    operation = uuid4()
    episode = str(scope.episode_uuid(operation))
    fingerprint = "b" * 64
    ledger.admit(scope, operation, fingerprint)
    claim = ledger.claim(scope, operation)
    ledger.complete(scope, operation, claim.attempt_id,
                    CompletionReceipt(scope.group_id, UUID(episode), fingerprint, tuple(map(UUID, evidence))))

    blobs, directory = prepare_files(ready, tmp_path / "owned")
    grounding = decode(blobs["source_grounding.json"])
    support = grounding[uid(7)]
    support.update(episode_ids=[episode], evidence_ids=evidence,
                   facts=[dict(edge_uuid=uid(10), fact="Direct support", episode_ids=[episode], evidence_ids=evidence)])
    if attributes is not None:
        support["attributes"] = attributes
    if persist_ready:
        support["labels"] = ["Entity", *support["labels"]]
    blobs["source_grounding.json"] = canonical(grounding)
    (directory / "source_grounding.json").write_bytes(blobs["source_grounding.json"])
    pins = [{"name": name, "size": len(raw), "sha256": sha(raw)} for name, raw in blobs.items()]
    artifact_sha256 = sha(canonical({"schema_version": 1, "files": pins}))
    row.receipt.update(files=pins, artifact_sha256=artifact_sha256)
    ready.request["artifact_sha256"] = artifact_sha256
    actor = dict(uuid=uid(7), name="Mira", labels=support["labels"], summary=support["summary"],
                 attributes=support["attributes"], episodes=[episode], evidence_ids=evidence, created_at=saved_at)
    neighbor = dict(actor, uuid=uid(9), name="Neighbor", attributes={})
    edge = dict(uuid=uid(10), name="SUPPORTS", source_node_uuid=uid(9), target_node_uuid=uid(7),
                fact="Direct support", episodes=[episode], evidence_ids=evidence, attributes={},
                created_at=saved_at, valid_at=valid_at, invalid_at=None, expired_at=None)
    graph = dict(graph_id=display, node_count=2, edge_count=1, nodes=[actor, neighbor], edges=[edge])
    metadata = {key: source[key] for key in ("source_revision", "source_name", "source_sha256")}
    options = dict(public["options"], types=None, max_agents=1, simulation_requirement="Test a local scenario")
    actor_labels = [label for label in actor["labels"] if label not in {"Entity", "Node"}]
    public.update(options=options, source=metadata, sources=[metadata], operation_id=row.operation_id,
                  display_graph_id=display, project_revision=row.project_revision,
                  projection_sha256=digest(graph),
                  actors=[dict(source_entity_uuid=uid(7), name="Mira", labels=actor_labels)])
    identity = dict(public)
    public["plan_sha256"] = row.plan_sha256 = ready.request["plan_sha256"] = digest(identity)
    request = dict(schema_version=2, operation_id=row.operation_id, options=options,
                   source_revision=str(revision), source_revisions=[str(revision)])
    row.frozen.update(plan_identity=identity, request=request, graph=graph, source_text=document_envelope(frozen_sources))
    row.request_sha256 = digest(request)

    def get_preparation(*selector):
        assert selector == (owner, row.operation_id, row.plan_sha256)
        return deepcopy(row)

    preparations = SimpleNamespace(get=get_preparation)
    if persist_ready:
        # Seed the origin preparation lifecycle without dispatching a provider.
        preparations = PreparationStore(f["factory"])
        planned = preparations.put(owner, row.frozen)
        queued, won = preparations.queue(owner, planned.operation_id, planned.plan_sha256, uuid4())
        assert won
        preparations.claim(owner, queued.dispatch)
        preparations.update(owner, queued.dispatch, calls_started=True)
        completed = preparations.update(owner, queued.dispatch, state="ready", stage="ready",
                                        completed=100, receipt=row.receipt)
        assert completed.receipt == row.receipt
    stores = (preparations, projects, sources, bindings)

    def read_files(simulation, manifest):
        assert simulation == directory.name and manifest == pins
        return {pin["name"]: _regular_bound_file(directory, pin["name"], pin["size"]) for pin in manifest}

    material = export_ready_material(lambda: export_ready_bundle(*stores, **ready.request), read_files)
    material_input = dict(material=material, material_sha256=sha(material))
    proof = export_ready_graph_transfer(*stores, **ready.request, **material_input)
    proof_input = dict(proof=proof, proof_sha256=sha(proof), **material_input)
    attributes = export_ready_graph_attributes(*stores, **ready.request, **proof_input)
    inputs = dict(attributes=attributes, attributes_sha256=sha(attributes), **proof_input)

    async def read_rows(query, **parameters):
        records, _, _ = await f["writer"].execute_query(query, routing_="r", parameters_=parameters)
        return records

    async def export():
        return await export_ready_graph_reconstruction(
            *stores, **ready.request, **inputs, ledger=ledger, read_rows=read_rows,
        )

    parameters = dict(episode=episode, group=scope.group_id, name=source["source_name"], text=source["text"],
                      sha256=source["source_sha256"], recorded=saved_at, valid=valid_at,
                      fingerprint=fingerprint, evidence=evidence)
    await f["writer"].execute_query(
        "CREATE (e:Episodic {uuid:$episode, group_id:$group, name:$name, source:'text', "
        "content:$text, source_description:$sha256, created_at:datetime($recorded), valid_at:datetime($valid)}) "
        "CREATE (m:MiroFishIngest {uuid:$episode, group_id:$group, sha256:$sha256, fingerprint:$fingerprint, "
        "status:'complete', evidence_ids:$evidence})", parameters_=parameters,
    )
    try:
        yield SimpleNamespace(project=project, source=source, revision=revision, scope=scope, episode=episode,
                              evidence=evidence, fingerprint=fingerprint, saved_at=saved_at, valid_at=valid_at,
                              export=export, inputs=inputs)
    finally:
        await f["writer"].execute_query(
            "MATCH (n {uuid:$episode, group_id:$group}) WHERE n:Episodic OR n:MiroFishIngest DETACH DELETE n",
            parameters_=dict(episode=episode, group=scope.group_id),
        )


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_portable_ready_episode_export_authority(retained_graph, ready, tmp_path):
    async with _owned_episode_export(retained_graph, ready, tmp_path) as origin:
        source, revision, evidence = origin.source, origin.revision, origin.evidence
        episode, scope, fingerprint = origin.episode, origin.scope, origin.fingerprint
        saved_at, valid_at = origin.saved_at, origin.valid_at
        export, inputs = origin.export, origin.inputs
        raw = await export()
        payload = verify_ready_graph_reconstruction(raw, sha(raw), **inputs)
        assert payload["episodes"] == [{
            "uuid": episode, "name": source["source_name"], "source_id": "text", "source_revision": str(revision),
            "selector": {"kind": "whole", "source_revision": str(revision)}, "content_sha256": source["source_sha256"],
            "fingerprint": fingerprint, "evidence_ids": evidence, "created_at": saved_at,
            "valid_at": valid_at, "asserted_valid_at": None,
        }]
        assert payload["node_clocks"] == [{"uuid": uid(7), "created_at": saved_at},
                                          {"uuid": uid(9), "created_at": saved_at}]
        assert payload["edge_clocks"] == [{"uuid": uid(10), "created_at": saved_at, "valid_at": valid_at,
                                          "invalid_at": None, "expired_at": None}]
        assert await export() == raw
        with pytest.raises(BundleError):
            verify_ready_graph_reconstruction(raw, "0" * 64, **inputs)
        await retained_graph["writer"].execute_query(
            "MATCH (m:MiroFishIngest {uuid:$episode, group_id:$group}) SET m.evidence_ids = $evidence",
            parameters_=dict(episode=episode, group=scope.group_id, evidence=[str(uuid4())]),
        )
        with pytest.raises(BundleError, match="^bundle_denied$"):
            await export()
