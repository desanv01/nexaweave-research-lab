"""Focused origin-authorized directed graph proof over real READY wire bytes."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from nexaweave_execution.preparation_contracts import digest, document_envelope, selected_document_envelope
from nexaweave_storage.portable_ready_bundle import export_ready_bundle
from nexaweave_storage.portable_ready_graph_transfer import (
    export_ready_graph_transfer, verify_ready_graph_transfer,
)
from nexaweave_storage.portable_ready_graph_rehydration import (
    export_ready_graph_attributes, verify_ready_graph_attributes,
)
from nexaweave_storage.portable_ready_material import export_ready_material
from nexaweave_storage.research_bundle import BundleError, canonical, decode
from test_portable_ready_bundle import ready, select_long_ready_source, sha, uid
from test_portable_ready_material import prepare_files


def _reseal(proof):
    proof["payload_sha256"] = sha(canonical(proof["payload"]))
    return canonical(proof)


def test_owned_directed_graph_transfer_binds_incidence_and_exact_evidence(ready, tmp_path):
    blobs, _ = prepare_files(ready, tmp_path / "origin")
    grounding = decode(blobs["source_grounding.json"])
    actor = grounding[uid(7)]
    incoming = {"uuid": uid(10), "name": "SUPPORTS", "source_node_uuid": uid(9), "target_node_uuid": uid(7),
                "fact": "Direct support", "episodes": [uid(8)], "evidence_ids": [uid(6)],
                "attributes": {"strength": 2, "qualifiers": ["direct"]}}
    actor["facts"] = [{"edge_uuid": incoming["uuid"], "fact": incoming["fact"],
                       "episode_ids": incoming["episodes"], "evidence_ids": incoming["evidence_ids"]}]
    blobs["source_grounding.json"] = canonical(grounding)
    pins = [{"name": name, "size": len(raw), "sha256": sha(raw)} for name, raw in blobs.items()]
    artifact_hash = sha(canonical({"schema_version": 1, "files": pins}))
    ready.row.receipt.update(files=pins, artifact_sha256=artifact_hash)
    ready.request["artifact_sha256"] = artifact_hash

    selected = {"uuid": uid(7), "name": "Mira", "labels": actor["labels"], "summary": actor["summary"],
                "episodes": actor["episode_ids"], "evidence_ids": actor["evidence_ids"], "attributes": actor["attributes"]}
    neighbor = dict(selected, uuid=uid(9), name="Mira", evidence_ids=[uid(6), uid(90)],
                    attributes={"role": "neighbor", "active": True})
    unrelated = dict(selected, uuid=uid(11), name="Unselected isolated node")
    graph = {"graph_id": ready.row.display_graph_id, "node_count": 3, "edge_count": 1,
             "nodes": [neighbor, unrelated, selected], "edges": [incoming]}
    public = ready.row.frozen["public"]
    options = dict(public["options"], types=None, max_agents=1, simulation_requirement="Test a local scenario")
    sources = ready.row.frozen["sources"]
    metadata = [{key: source[key] for key in ("source_revision", "source_name", "source_sha256")}
                for source in sources]
    identities = [source["source_revision"] for source in sources]
    public.update(options=options, source=metadata[0], sources=metadata, operation_id=ready.row.operation_id,
                  display_graph_id=ready.row.display_graph_id, project_revision=ready.row.project_revision,
                  projection_sha256=digest(graph), actors=[dict(source_entity_uuid=uid(7), name="Mira", labels=["Person"])])
    identity = dict(public)
    public["plan_sha256"] = ready.row.plan_sha256 = digest(identity)
    ready.request["plan_sha256"] = ready.row.plan_sha256
    request = dict(schema_version=2, operation_id=ready.row.operation_id, options=options,
                   source_revision=identities[0], source_revisions=identities)
    ready.row.frozen.update(plan_identity=identity, request=request, graph=graph, source_text=document_envelope(sources))
    ready.row.request_sha256 = digest(request)
    reads = []

    def get_preparation(*selector):
        assert selector == (ready.request["principal"], ready.request["operation_id"], ready.request["plan_sha256"])
        reads.append(selector)
        return deepcopy(ready.row)

    stores = (SimpleNamespace(get=get_preparation), *ready.stores[1:])

    def authorize():
        return export_ready_bundle(*stores, **ready.request)

    material = export_ready_material(authorize, lambda simulation, files: blobs)
    transfer = dict(material=material, material_sha256=sha(material))
    reads.clear()
    raw = export_ready_graph_transfer(*stores, **ready.request, **transfer)
    assert len(reads) == 2
    proof_sha = sha(raw)
    payload = verify_ready_graph_transfer(raw, proof_sha, **transfer)
    assert payload == decode(raw)["payload"]
    assert payload["actors"] == [uid(7)]
    assert [node["uuid"] for node in payload["nodes"]] == [uid(7), uid(9)]
    assert [node["name"] for node in payload["nodes"]] == ["Mira", "Mira"]
    assert payload["nodes"][1]["evidence_ids"] == [uid(6)]
    assert "attributes" not in payload["nodes"][0]
    assert payload["nodes"][0]["attributes_sha256"] == sha(canonical(actor["attributes"]))
    assert payload["preparation"]["projection_sha256"] == digest(graph)
    assert payload["preparation_artifact_sha256"] == artifact_hash
    edge, = payload["edges"]
    assert (edge["uuid"], edge["source_node_uuid"], edge["target_node_uuid"]) == (uid(10), uid(9), uid(7))
    assert edge["episode_ids"] == [uid(8)] and edge["evidence_ids"] == [uid(6)]

    reads.clear()
    graph_inputs = dict(proof=raw, proof_sha256=proof_sha, **transfer)
    attributes = export_ready_graph_attributes(*stores, **ready.request, **graph_inputs)
    assert len(reads) == 2
    restored = verify_ready_graph_attributes(attributes, sha(attributes), **graph_inputs)
    assert restored == {
        "proof_sha256": proof_sha, "material_sha256": transfer["material_sha256"],
        "nodes": [{"uuid": uid(7), "attributes": actor["attributes"]},
                  {"uuid": uid(9), "attributes": neighbor["attributes"]}],
        "edges": [{"uuid": uid(10), "attributes": incoming["attributes"]}],
    }
    restored["nodes"][1]["attributes"]["role"] = "changed"
    assert verify_ready_graph_attributes(attributes, sha(attributes), **graph_inputs)["nodes"][1]["attributes"] == neighbor["attributes"]
    for path, bad in (("proof_sha256", "0" * 64), ("material_sha256", "0" * 64),
                      ("edges", [{"uuid": uid(10), "attributes": {"strength": 3}}]),
                      ("nodes", [*decode(attributes)["payload"]["nodes"], {"uuid": uid(11), "attributes": {}}])):
        tampered = decode(attributes)
        tampered["payload"][path] = bad
        resealed = _reseal(tampered)
        with pytest.raises(BundleError):
            verify_ready_graph_attributes(resealed, sha(resealed), **graph_inputs)

    swapped = decode(raw)
    swapped_edge = swapped["payload"]["edges"][0]
    swapped_edge["source_node_uuid"], swapped_edge["target_node_uuid"] = uid(7), uid(9)
    with pytest.raises(BundleError):
        verify_ready_graph_transfer(_reseal(swapped), proof_sha, **transfer)
    resealed = _reseal(swapped)
    # Material alone has no edge direction. The owned exporter still refuses it.
    with pytest.raises(BundleError, match="^bundle_denied$"):
        export_ready_graph_attributes(*stores, **ready.request, proof=resealed, proof_sha256=sha(resealed), **transfer)
    bad_evidence = decode(raw)
    bad_evidence["payload"]["edges"][0]["evidence_ids"] = []
    modified = _reseal(bad_evidence)
    with pytest.raises(BundleError):
        verify_ready_graph_transfer(modified, sha(modified), **transfer)

    # Changing the trusted frozen topology while retaining its pinned digest
    # cannot mint a proof, even though material facts do not contain direction.
    incoming["source_node_uuid"], incoming["target_node_uuid"] = uid(7), uid(9)
    with pytest.raises(BundleError, match="^bundle_denied$"):
        export_ready_graph_transfer(*stores, **ready.request, **transfer)
    incoming["source_node_uuid"], incoming["target_node_uuid"] = uid(9), uid(7)

    def change_on_recheck(*selector):
        row = get_preparation(*selector)
        if len(reads) == 2:
            row.frozen["graph"]["edges"][0]["name"] = "changed after authorization"
        return row

    reads.clear()
    with pytest.raises(BundleError, match="^bundle_denied$"):
        export_ready_graph_transfer(SimpleNamespace(get=change_on_recheck), *stores[1:], **ready.request, **transfer)
    reads.clear()
    with pytest.raises(BundleError, match="^bundle_denied$"):
        export_ready_graph_attributes(SimpleNamespace(get=change_on_recheck), *stores[1:], **ready.request, **graph_inputs)


def test_selected_ready_graph_material_binds_context(ready, tmp_path):
    select_long_ready_source(ready)
    blobs, _ = prepare_files(ready, tmp_path / "selected")
    support = decode(blobs["source_grounding.json"])[uid(7)]
    sealed = ready.row.frozen
    public = sealed["public"]
    options = dict(public["options"], types=None, max_agents=1, simulation_requirement="Test a local scenario")
    sources = sealed["sources"]
    source, = sources
    metadata = {key: source[key] for key in ("source_revision", "source_name", "source_sha256")}
    graph = dict(graph_id=ready.row.display_graph_id, node_count=1, edge_count=0, edges=[], nodes=[
        dict(uuid=uid(7), name="Mira", labels=support["labels"], summary=support["summary"],
             attributes=support["attributes"], episodes=support["episode_ids"], evidence_ids=support["evidence_ids"]),
    ])
    public.update(options=options, source=metadata, sources=[metadata], operation_id=ready.row.operation_id,
                  display_graph_id=ready.row.display_graph_id, project_revision=ready.row.project_revision,
                  projection_sha256=digest(graph),
                  actors=[dict(source_entity_uuid=uid(7), name="Mira", labels=support["labels"])])
    identity = dict(public)
    public["plan_sha256"] = ready.row.plan_sha256 = ready.request["plan_sha256"] = digest(identity)
    request = dict(schema_version=2, operation_id=ready.row.operation_id, options=options,
                   source_revision=source["source_revision"], source_revisions=[source["source_revision"]])
    ready.row.request_sha256 = digest(request)
    sealed.update(plan_identity=identity, request=request, graph=graph, source_text=selected_document_envelope(sources))
    stores = (SimpleNamespace(get=lambda *_: deepcopy(ready.row)), *ready.stores[1:])
    material = export_ready_material(lambda: export_ready_bundle(*stores, **ready.request), lambda *_: blobs)
    pins = dict(material=material, material_sha256=sha(material))
    raw = export_ready_graph_transfer(*stores, **ready.request, **pins)
    wire = decode(raw)
    assert "source_context" not in wire["payload"]
    checked = verify_ready_graph_transfer(raw, sha(raw), **pins)
    marker = checked.pop("source_context")
    assert marker == {"schema_version": 1, "kind": "selected_passages"}
    assert checked == wire["payload"]
    marker["kind"] = "changed"
    assert verify_ready_graph_transfer(raw, sha(raw), **pins)["source_context"]["kind"] == "selected_passages"

    wire["payload"]["source_context"] = {"schema_version": 1, "kind": "selected_passages"}
    injected = _reseal(wire)
    with pytest.raises(BundleError):
        verify_ready_graph_transfer(injected, sha(injected), **pins)
