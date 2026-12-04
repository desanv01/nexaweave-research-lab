"""Disposable PostgreSQL witness for the optional cold READY authority."""
from contextlib import nullcontext
from copy import deepcopy
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from nexaweave_execution.preparation_contracts import (
    PreparationAuthorityError, digest, document_envelope, selected_document_envelope,
)
from nexaweave_execution.preparation_store import PreparationStore, migrate
from nexaweave_knowledge.bindings import ScopeBindingStore
from nexaweave_knowledge.contracts import KnowledgeScope
from nexaweave_storage import ProjectStore
from nexaweave_storage.portable_ready_bundle import KIND, SCOPE
from nexaweave_storage.portable_ready_material import export_ready_material, verify_ready_material
from nexaweave_storage.portable_ready_projection import project_ready_material
from nexaweave_storage.research_bundle import canonical, decode
from nexaweave_storage.research_import import ResearchImportStore, prepare_import, remap_id
from test_portable_ready_bundle import ready, sha, uid
from test_portable_ready_material import prepare_files
from test_project_store import snapshot
from test_research_import_postgres import OWNER, fixture_bundle, target as make_target
from test_source_bridge_postgres import factory

pytestmark = pytest.mark.postgres


def _candidate(raw, retained_pin, origin, retained, current, material_fixture, tmp_path, *,
               display_graph_id="target_graph", selected=False):
    acquired = decode(raw)["payload"]["sources"][0]
    windows = retained.passages[::2] if selected else retained.passages
    window_ids = {str(p.evidence_id) for p in windows}
    source_selectors = [{key: acquired[key] for key in (
        "source_revision", "text_sha256", "byte_length", "codepoint_length")}]
    source_selectors[0]["passages"] = [
        {key: p[key] for key in ("evidence_id", "start", "end", "page", "excerpt_sha256")}
        for p in acquired["passages"] if p["evidence_id"] in window_ids
    ]
    origin_graph, origin_operation, graph, operation = (uuid4() for _ in range(4))
    origin_scope = {"workspace_id": str(origin.workspace_id), "project_id": str(origin.project_id),
                    "revision": origin.revision, "graph_id": str(origin_graph), "display_graph_id": "source_graph"}
    origin_sim = "sim_" + origin_operation.hex
    blobs, _ = prepare_files(material_fixture, tmp_path / "origin-artifacts")
    for name in ("state.json", "simulation_config.json"):
        value = decode(blobs[name])
        value.update(project_id=str(origin.project_id), graph_id="source_graph", simulation_id=origin_sim)
        blobs[name] = canonical(value)
    grounding = decode(blobs["source_grounding.json"])
    grounding[uid(7)]["evidence_ids"] = [p["evidence_id"] for p in source_selectors[0]["passages"]]
    blobs["source_grounding.json"] = canonical(grounding)
    files = [dict(name=name, size=len(content), sha256=sha(content)) for name, content in blobs.items()]
    origin_artifact = sha(canonical(dict(schema_version=1, files=files)))
    ready_payload = {
        "scope": SCOPE, "project": dict(origin_scope, project_sha256=origin.digest),
        "preparation": dict(operation_id=str(origin_operation), plan_sha256="a" * 64,
                            projection_sha256="b" * 64, state="ready",
                            platforms=["twitter", "reddit"], seed=9, max_rounds=5),
        "sources": source_selectors,
        "receipt": dict(simulation_id=origin_sim, artifact_sha256=origin_artifact, files=files),
    }
    if selected:
        ready_payload["source_context"] = dict(schema_version=1, kind="selected_passages")
    companion = canonical(dict(schema_version=2 if selected else 1, kind=KIND, payload=ready_payload,
                               payload_sha256=sha(canonical(ready_payload))))
    transfer = export_ready_material(lambda: companion, lambda simulation, manifest: blobs)
    transfer_pin = sha(transfer)
    ready_payload, _ = verify_ready_material(transfer, transfer_pin)
    target_scope = {"workspace_id": str(current.workspace_id), "project_id": str(current.project_id),
                    "revision": current.revision, "graph_id": str(graph), "display_graph_id": display_graph_id}
    target = dict(target_scope, operation_id=str(operation), simulation_id="sim_" + operation.hex,
                  restored_at="2026-11-22T00:00:00+00:00")
    source = str(remap_id(current.project_id, "source", retained_pin, retained.source_revision))
    evidence = {str(p.evidence_id): str(remap_id(current.project_id, "passage", retained_pin, p.evidence_id))
                for p in windows}
    entity, episode = str(uuid4()), str(uuid4())
    lineage = dict(origin_scope=origin_scope, target_scope=target_scope, retained_artifact_sha256=retained_pin,
                   retained_selectors=source_selectors, graph={str(origin_graph): str(graph)},
                   sources={str(retained.source_revision): source}, evidence=evidence,
                   entities={uid(7): entity}, edges={}, episodes={uid(8): episode})
    projection = project_ready_material(
        transfer, transfer_pin, target=target, lineage=lineage,
        provider={"model": "target-model", "base_url": "https://target.invalid/v1"})

    sources = [dict(source_revision=source, source_name=retained.name, source_sha256=retained.text_sha256,
                    text=retained.text, passages=[
                        dict(evidence_id=evidence[str(p.evidence_id)], start=p.start, end=p.end,
                             page=p.page, excerpt=p.excerpt, excerpt_sha256=p.excerpt_sha256)
                        for p in windows])]
    scope = dict(schema_version=1, workspace_id=target["workspace_id"], project_id=target["project_id"],
                 graph_id=target["graph_id"], layer="source", run_id=None, branch_id=None)
    options = dict(types=None, max_agents=1, seed=9, platforms=["twitter", "reddit"], max_rounds=5,
                   simulation_requirement="Test a local scenario")
    if selected:
        sources[0].update(byte_length=acquired["byte_length"], codepoint_length=acquired["codepoint_length"])
        del sources[0]["text"]
        options["source_context"] = dict(ready_payload["source_context"], sources=[
            dict(source_revision=source, evidence_ids=list(evidence.values()))])
    graph_projection = dict(graph_id=display_graph_id, nodes=[
        dict(uuid=entity, name="Mira", labels=["Person"], summary="", attributes=grounding[uid(7)]["attributes"],
             episodes=[episode], evidence_ids=list(evidence.values()))], edges=[])
    sources_meta = [{key: sources[0][key] for key in ("source_revision", "source_name", "source_sha256")}]
    identity = dict(schema_version=2, operation_id=str(operation), display_graph_id=display_graph_id, scope=scope,
                    project_revision=current.revision, source=sources_meta[0], sources=sources_meta, options=options,
                    actors=[dict(source_entity_uuid=entity, name="Mira", labels=["Person"])],
                    projection_sha256=digest(graph_projection))
    request = dict(schema_version=2, operation_id=str(operation), options=options,
                   source_revision=source, source_revisions=[source])
    frozen = dict(public=dict(identity, plan_sha256=digest(identity)), plan_identity=identity,
                  request=request,
                  source_text=selected_document_envelope(sources) if selected else document_envelope(sources),
                  graph=graph_projection, sources=sources)
    return ready_payload, transfer_pin, projection, frozen


def test_restored_ready_retains_cold_authority_and_fences_replay(factory, ready, tmp_path):
    raw, retained_pin, origin, retained = fixture_bundle(factory)
    project, _, current = make_target(factory)
    project_v2, _, current_v2 = make_target(factory)
    retained_receipt = ResearchImportStore(factory).import_bundle(raw, OWNER, project, current.revision, retained_pin)
    plan = prepare_import(raw, OWNER, project, current.revision, retained_pin)
    foreign = prepare_import(raw, "foreign", project, current.revision, retained_pin)
    ready_payload, transfer_pin, projection, frozen = _candidate(raw, retained_pin, origin, retained, current, ready, tmp_path)
    arguments = dict(ready=ready_payload, transfer_sha256=transfer_pin, projection=projection, frozen=frozen)

    # Keep the optional DDL and restored rows isolated from the rest of the
    # shared disposable fixture. Force deferred constraints before rollback.
    with factory() as conn, conn.transaction(force_rollback=True):
        migrate(conn, seed_ensembles=True)
        before = conn.execute(
            "SELECT version,checksum,schema_checksum FROM mf_preparation.schema_migrations ORDER BY version"
        ).fetchall()
        migrate(conn, restored_ready=True)
        migrate(conn)
        after = conn.execute(
            "SELECT version,checksum,schema_checksum FROM mf_preparation.schema_migrations ORDER BY version"
        ).fetchall()
        assert [row[0] for row in after] == [1, 2, 3, 4] and after[:len(before)] == before
        store = PreparationStore(lambda: nullcontext(conn))
        bindings = ScopeBindingStore(lambda: nullcontext(conn))
        with pytest.raises(PreparationAuthorityError, match="^preparation_unavailable$"):
            store.require_restored_ready_reconstruction()
        assert conn.execute(
            "SELECT version,checksum,schema_checksum FROM mf_preparation.schema_migrations ORDER BY version"
        ).fetchall() == after
        with pytest.raises(PreparationAuthorityError, match="^not_found$"):
            store.publish_restored_ready(conn, import_plan=foreign, **arguments)
        row = store.publish_restored_ready(conn, import_plan=plan, **arguments)
        assert row.state == row.stage == "ready" and row.completed == 100
        assert row.model_calls_started is False and row.attempt_id is row.budget_attempt_id is None
        assert row.receipt == projection.receipt
        assert store.get(OWNER, row.operation_id, row.plan_sha256) == row
        assert store.publish_restored_ready(conn, import_plan=plan, **arguments) == row
        persisted, = conn.execute(
            "SELECT provenance FROM mf_preparation.restored_ready WHERE operation_id=%s", (row.operation_id,)
        ).fetchone()
        assert persisted["schema_version"] == 1 and "reconstruction_sha256" not in persisted
        assert persisted["projection_sha256"] == projection.provenance_sha256
        assert persisted["retained_import_provenance_sha256"] == retained_receipt.provenance_sha256
        assert persisted["target_plan_sha256"] == row.plan_sha256
        conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
        conn.execute("SET CONSTRAINTS ALL DEFERRED")

        conflicting = deepcopy(frozen)
        for value in (conflicting["public"], conflicting["plan_identity"], conflicting["request"]):
            value["options"]["max_agents"] = 2
        conflicting["public"]["plan_sha256"] = digest(conflicting["plan_identity"])
        with pytest.raises(PreparationAuthorityError, match="^conflict$"):
            store.publish_restored_ready(conn, import_plan=plan, **dict(arguments, frozen=conflicting))
        with pytest.raises(PreparationAuthorityError, match="^conflict$"):
            store.put(OWNER, frozen)
        with pytest.raises(PreparationAuthorityError, match="^conflict$"):
            store.queue(OWNER, row.operation_id, row.plan_sha256, uuid4())

        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            conn.execute("UPDATE mf_preparation.restored_ready SET provenance=provenance WHERE operation_id=%s",
                         (row.operation_id,))
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            conn.execute("UPDATE mf_preparation.plans SET model_calls_started=true WHERE operation_id=%s",
                         (row.operation_id,))

        unlinked = uuid4()
        with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
            conn.execute(
                "INSERT INTO mf_preparation.plans(operation_id,principal,project_id,project_revision,"
                "display_graph_id,request_sha256,plan_sha256,frozen,state,stage,completed,receipt,restored_ready_id) "
                "SELECT %s,principal,project_id,project_revision,display_graph_id,request_sha256,plan_sha256,"
                "frozen,state,stage,completed,jsonb_set(receipt,'{simulation_id}',to_jsonb(%s::text)),%s "
                "FROM mf_preparation.plans WHERE operation_id=%s",
                (unlinked, "sim_" + unlinked.hex, unlinked, row.operation_id))
            conn.execute("SET CONSTRAINTS ALL IMMEDIATE")

        with pytest.raises(PreparationAuthorityError, match="^preparation_unavailable$"), conn.transaction():
            conn.execute("ALTER TABLE mf_preparation.restored_ready DISABLE TRIGGER restored_ready_authority_guard")
            migrate(conn, restored_ready_reconstruction=True)
        migrate(conn, restored_ready_reconstruction=True)
        migrate(conn, restored_ready=True)
        migrate(conn)
        upgraded = conn.execute(
            "SELECT version,checksum,schema_checksum FROM mf_preparation.schema_migrations ORDER BY version"
        ).fetchall()
        assert [receipt[0] for receipt in upgraded] == [1, 2, 3, 4, 5] and upgraded[:4] == after
        store.require_restored_ready_reconstruction()
        with pytest.raises(PreparationAuthorityError, match="^preparation_unavailable$"), conn.transaction():
            conn.execute("ALTER TABLE mf_preparation.restored_ready DISABLE TRIGGER restored_ready_authority_guard")
            store.require_restored_ready_reconstruction()

        assert store.publish_restored_ready(conn, import_plan=plan, **arguments) == row
        scope_wire = frozen["public"]["scope"]
        bindings.bind(OWNER, row.display_graph_id, KnowledgeScope.model_validate_json(canonical(scope_wire)))
        assert store.restored_ready_origin(row, scope_wire) == {
            "kind": "portable_restore", "provenance_sha256": sha(canonical(persisted)),
        }
        reconstruction_pin = "e" * 64
        with pytest.raises(PreparationAuthorityError, match="^conflict$"):
            store.publish_restored_ready(conn, import_plan=plan, **arguments, reconstruction_sha256=reconstruction_pin)

        ready_v2, transfer_v2, projection_v2, frozen_v2 = _candidate(
            raw, retained_pin, origin, retained, current_v2, ready, tmp_path / "reconstruction",
            display_graph_id="target_graph_reconstruction",
        )
        plan_v2 = prepare_import(raw, OWNER, project_v2, current_v2.revision, retained_pin)
        scope_v2 = frozen_v2["public"]["scope"]
        graph_v2 = scope_v2["graph_id"]
        operation_v2 = frozen_v2["public"]["operation_id"]
        bindings.bind(OWNER, "target_graph_reconstruction", KnowledgeScope.model_validate_json(canonical(scope_v2)))
        identity_pin = sha(canonical(dict(
            principal=OWNER, display_graph_id="target_graph_reconstruction", scope=scope_v2,
            expected_revision=current_v2.revision, retained_sha256=retained_pin, material_sha256=transfer_v2,
            proof_sha256="a" * 64, attributes_sha256="b" * 64, reconstruction_sha256=reconstruction_pin,
        )))
        claim = dict(import_plan=plan_v2, graph_id=graph_v2, operation_id=operation_v2,
                     material_sha256=transfer_v2, reconstruction_sha256=reconstruction_pin,
                     identity_sha256=identity_pin)
        with pytest.raises(PreparationAuthorityError, match="^conflict$"):
            store.claim_restored_ready_reconstruction(conn, **dict(claim, import_plan=plan))
        store.claim_restored_ready_reconstruction(conn, **claim)
        store.claim_restored_ready_reconstruction(conn, **claim)
        with pytest.raises(PreparationAuthorityError, match="^conflict$"):
            store.put(OWNER, frozen_v2)
        with pytest.raises(PreparationAuthorityError, match="^conflict$"):
            store.issue_seed_pair(
                row, None, None, {"idempotency_key": str(uuid4())}, frozen_v2,
                lambda **_: pytest.fail("reserved restore operation reached alternate publication"),
            )
        ResearchImportStore(lambda: nullcontext(conn)).import_bundle(
            raw, OWNER, project_v2, current_v2.revision, retained_pin,
        )
        assert conn.execute("SELECT 1 FROM mf_preparation.plans WHERE operation_id=%s", (operation_v2,)).fetchone() is None
        store.claim_restored_ready_reconstruction(conn, **claim)
        for change in (dict(identity_sha256="f" * 64), dict(operation_id=uuid4()), dict(graph_id=uuid4())):
            with pytest.raises(PreparationAuthorityError, match="^conflict$"):
                store.claim_restored_ready_reconstruction(conn, **dict(claim, **change))
        assert conn.execute(
            "SELECT operation_id::text,graph_id::text,project_revision,identity_sha256 "
            "FROM mf_preparation.restored_ready_reconstruction_claims WHERE project_id=%s",
            (project_v2,),
        ).fetchone() == (operation_v2, graph_v2, current_v2.revision, identity_pin)
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            conn.execute(
                "UPDATE mf_preparation.restored_ready_reconstruction_claims SET identity_sha256=identity_sha256 "
                "WHERE project_id=%s", (project_v2,),
            )

        arguments_v2 = dict(ready=ready_v2, transfer_sha256=transfer_v2, projection=projection_v2, frozen=frozen_v2)
        with pytest.raises(PreparationAuthorityError, match="^invalid_request$"):
            store.publish_restored_ready(conn, import_plan=plan_v2, **arguments_v2, reconstruction_sha256="E" * 64)
        row_v2 = store.publish_restored_ready(conn, import_plan=plan_v2, **arguments_v2, reconstruction_sha256=reconstruction_pin)
        assert store.get(OWNER, row_v2.operation_id, row_v2.plan_sha256) == row_v2
        assert store.publish_restored_ready(
            conn, import_plan=plan_v2, **arguments_v2, reconstruction_sha256=reconstruction_pin,
        ) == row_v2
        store.claim_restored_ready_reconstruction(conn, **claim)
        for pin in (None, "f" * 64):
            with pytest.raises(PreparationAuthorityError, match="^conflict$"):
                store.publish_restored_ready(conn, import_plan=plan_v2, **arguments_v2, reconstruction_sha256=pin)
        authority_v2, digest_v2 = conn.execute(
            "SELECT provenance,provenance_sha256 FROM mf_preparation.restored_ready WHERE operation_id=%s",
            (row_v2.operation_id,),
        ).fetchone()
        assert authority_v2["schema_version"] == 2 and authority_v2["reconstruction_sha256"] == reconstruction_pin
        assert digest_v2 == sha(canonical(authority_v2))
        assert store.restored_ready_origin(row_v2, scope_v2) == {
            "kind": "portable_restore", "provenance_sha256": digest_v2,
        }

        missing_pin = dict(authority_v2)
        del missing_pin["reconstruction_sha256"]
        for malformed in (
            missing_pin, dict(authority_v2, reconstruction_sha256=None),
            dict(authority_v2, reconstruction_sha256="E" * 64), dict(authority_v2, schema_version=1),
            dict(authority_v2, schema_version=3), dict(authority_v2, extra=True),
        ):
            # The original plan still satisfies the preserved insert trigger.
            # A malformed witness must fail the shape check before uniqueness.
            with pytest.raises(psycopg.errors.CheckViolation) as error, conn.transaction():
                conn.execute(
                    "INSERT INTO mf_preparation.restored_ready(operation_id,project_id,transfer_sha256,"
                    "retained_artifact_sha256,artifact_sha256,provenance_sha256,provenance) "
                    "SELECT operation_id,project_id,transfer_sha256,retained_artifact_sha256,artifact_sha256,"
                    "provenance_sha256,%s FROM mf_preparation.restored_ready WHERE operation_id=%s",
                    (Jsonb(malformed), row_v2.operation_id),
                )
            assert error.value.diag.constraint_name == "restored_ready_exact_provenance"
        conn.execute("SET CONSTRAINTS ALL IMMEDIATE")

        next_v2 = ProjectStore(lambda: nullcontext(conn)).update(OWNER, project_v2, current_v2.revision, snapshot())
        next_plan_v2 = prepare_import(raw, OWNER, project_v2, next_v2.revision, retained_pin)
        with pytest.raises(PreparationAuthorityError, match="^conflict$"):
            store.claim_restored_ready_reconstruction(conn, **dict(claim, import_plan=next_plan_v2))
        ProjectStore(lambda: nullcontext(conn)).update(OWNER, project, current.revision, snapshot())
        with pytest.raises(PreparationAuthorityError, match="^conflict$"):
            store.publish_restored_ready(conn, import_plan=plan, **arguments)


def test_selected_restored_ready_publishes_replays_and_validates_cold_authority(factory, ready, tmp_path):
    raw, retained_pin, origin, retained = fixture_bundle(factory)
    project, _, current = make_target(factory)
    plan = prepare_import(raw, OWNER, project, current.revision, retained_pin)
    ready_payload, transfer_pin, projection, frozen = _candidate(
        raw, retained_pin, origin, retained, current, ready, tmp_path,
        display_graph_id="target_graph_selected", selected=True,
    )
    public = frozen["public"]
    operation, scope = public["operation_id"], public["scope"]
    reconstruction_pin = "e" * 64
    identity_pin = sha(canonical(dict(
        principal=OWNER, display_graph_id=public["display_graph_id"], scope=scope,
        expected_revision=current.revision, retained_sha256=retained_pin, material_sha256=transfer_pin,
        proof_sha256="a" * 64, attributes_sha256="b" * 64, reconstruction_sha256=reconstruction_pin,
    )))
    arguments = dict(import_plan=plan, ready=ready_payload, transfer_sha256=transfer_pin,
                     projection=projection, frozen=frozen, reconstruction_sha256=reconstruction_pin)

    with factory() as conn, conn.transaction(force_rollback=True):
        migrate(conn, restored_ready_reconstruction=True)
        connect = lambda: nullcontext(conn)
        store = PreparationStore(connect)
        ScopeBindingStore(connect).bind(
            OWNER, public["display_graph_id"], KnowledgeScope.model_validate_json(canonical(scope)),
        )
        store.claim_restored_ready_reconstruction(
            conn, import_plan=plan, operation_id=operation, graph_id=scope["graph_id"],
            material_sha256=transfer_pin, reconstruction_sha256=reconstruction_pin, identity_sha256=identity_pin,
        )
        imported = ResearchImportStore(connect).import_bundle(raw, OWNER, project, current.revision, retained_pin)

        altered = deepcopy(frozen)
        window = altered["sources"][0]["passages"][0]
        window["page"] = 2 if window["page"] == 1 else 1
        altered["source_text"] = selected_document_envelope(altered["sources"])
        crossed_marker = {key: value for key, value in ready_payload.items() if key != "source_context"}
        for changed in (dict(frozen=altered), dict(ready=crossed_marker),
                        dict(reconstruction_sha256=None), dict(reconstruction_sha256="f" * 64)):
            with pytest.raises(PreparationAuthorityError, match="^conflict$"):
                store.publish_restored_ready(conn, **dict(arguments, **changed))
        assert conn.execute("SELECT 1 FROM mf_preparation.plans WHERE operation_id=%s", (operation,)).fetchone() is None

        row = store.publish_restored_ready(conn, **arguments)
        assert row.state == "ready" and row.model_calls_started is False
        assert store.publish_restored_ready(conn, **arguments) == row
        authority, authority_pin = conn.execute(
            "SELECT provenance,provenance_sha256 FROM mf_preparation.restored_ready WHERE operation_id=%s", (operation,),
        ).fetchone()
        assert authority["schema_version"] == authority["projection"]["schema_version"] == 2
        assert authority["projection"]["source_context"] == ready_payload["source_context"]
        assert authority["retained_import_provenance_sha256"] == imported.provenance_sha256
        assert authority["reconstruction_sha256"] == reconstruction_pin
        assert authority_pin == sha(canonical(authority))
        cold = PreparationStore(connect)
        assert cold.get(OWNER, operation, row.plan_sha256) == row
        assert cold.restored_ready_origin(row, scope) == {
            "kind": "portable_restore", "provenance_sha256": authority_pin,
        }
        conn.execute("SET CONSTRAINTS ALL IMMEDIATE")

        # Exercise cold revalidation with consistent hashes but a different retained window.
        changed = deepcopy(authority)
        changed["projection"]["sources"][0]["passages"][0]["page"] = window["page"]
        changed["projection_sha256"] = sha(canonical(changed["projection"]))
        with conn.transaction(force_rollback=True):
            conn.execute("ALTER TABLE mf_preparation.restored_ready DISABLE TRIGGER restored_ready_authority_guard")
            conn.execute(
                "UPDATE mf_preparation.restored_ready SET provenance=%s,provenance_sha256=%s WHERE operation_id=%s",
                (Jsonb(changed), sha(canonical(changed)), operation),
            )
            with pytest.raises(PreparationAuthorityError, match="^preparation_uncertain$"):
                cold.restored_ready_origin(row, scope)
        assert cold.restored_ready_origin(row, scope)["provenance_sha256"] == authority_pin
