"""A real READY transfer envelope projected onto separately pinned target lineage."""
from copy import deepcopy

import pytest

from nexaweave_storage.portable_ready_bundle import SELECTED_SCHEMA_VERSION, export_ready_bundle
from nexaweave_storage.portable_ready_material import export_ready_material
from nexaweave_storage.portable_ready_projection import project_ready_material
from nexaweave_storage.research_bundle import BundleError, canonical, decode
from nexaweave_storage.research_import import remap_id
from test_portable_ready_bundle import ready, sha, uid
from test_portable_ready_material import prepare_files, replace_member


def test_ready_material_projection_rebinds_exact_target_lineage(ready, tmp_path):
    blobs, _ = prepare_files(ready, tmp_path / "owned")
    config = decode(blobs["simulation_config.json"])
    config["event_config"]["initial_posts"] = [
        {"poster_agent_id": 0, "poster_type": "Person", "content": "Retained seed"}
    ]
    config["twitter_to_reddit_seed_index"] = 0
    blobs["simulation_config.json"] = canonical(config)
    grounding = decode(blobs["source_grounding.json"])
    grounding[uid(7)]["facts"] = [
        {"edge_uuid": uid(9), "fact": "Retained support", "episode_ids": [uid(8)], "evidence_ids": [uid(6)]}
    ]
    blobs["source_grounding.json"] = canonical(grounding)
    pins = [{"name": key, "size": len(value), "sha256": sha(value)} for key, value in blobs.items()]
    manifest_sha = sha(canonical({"schema_version": 1, "files": pins}))
    ready.row.receipt.update(files=pins, artifact_sha256=manifest_sha)
    ready.request["artifact_sha256"] = manifest_sha
    raw = export_ready_material(lambda: export_ready_bundle(*ready.stores, **ready.request),
                                lambda simulation, files: blobs)
    transfer_sha = sha(raw)
    operation = uid(14)
    target_scope = {"workspace_id": uid(11), "project_id": uid(12), "revision": 3,
                    "graph_id": uid(13), "display_graph_id": "restored_graph"}
    target = dict(target_scope, operation_id=operation, simulation_id="sim_" + operation.replace("-", ""),
                  restored_at="2026-11-22T00:00:00+00:00")
    provider = {"model": "target-model", "base_url": "https://target.invalid/v1"}
    retained_pin = sha(b"independently verified retained-source artifact")
    source = str(remap_id(target["project_id"], "source", retained_pin, uid(5)))
    evidence = str(remap_id(target["project_id"], "passage", retained_pin, uid(6)))
    lineage = {
        "origin_scope": {"workspace_id": uid(2), "project_id": uid(1), "revision": 2,
                         "graph_id": uid(3), "display_graph_id": "source_graph"},
        "target_scope": target_scope, "retained_artifact_sha256": retained_pin,
        "retained_selectors": [{
            "source_revision": uid(5), "text_sha256": ready.retained.text_sha256,
            "byte_length": 4, "codepoint_length": 2,
            "passages": [{"evidence_id": uid(6), "start": 1, "end": 2, "page": 3,
                          "excerpt_sha256": sha("猫".encode("utf-8"))}],
        }],
        "graph": {uid(3): target["graph_id"]}, "sources": {uid(5): source},
        "evidence": {uid(6): evidence}, "entities": {uid(7): uid(17)},
        "edges": {uid(9): uid(19)}, "episodes": {uid(8): uid(18)},
    }
    result = project_ready_material(raw, transfer_sha, target=target, provider=provider, lineage=lineage)
    files = dict(result.files)
    state = decode(files["state.json"])
    target_config = decode(files["simulation_config.json"])
    for member in (state, target_config):
        assert (member["simulation_id"], member["project_id"], member["graph_id"]) == (
            target["simulation_id"], target["project_id"], target["display_graph_id"])
    assert state["created_at"] == state["updated_at"] == target["restored_at"]
    assert target_config["generated_at"] == config["generated_at"]
    assert target_config["llm_model"] == provider["model"]
    assert target_config["llm_base_url"] == provider["base_url"]
    assert target_config["agent_configs"][0]["entity_uuid"] == uid(17)
    assert target_config["event_config"] == config["event_config"]
    for name in ("twitter_profiles.csv", "reddit_profiles.json"):
        assert files[name] == blobs[name]

    node, = decode(files["source_grounding.json"]).values()
    assert node["source_entity_uuid"] == uid(17) and node["episode_ids"] == [uid(18)]
    assert node["evidence_ids"] == [evidence] and node["attributes"] == grounding[uid(7)]["attributes"]
    assert node["facts"] == [{"edge_uuid": uid(19), "fact": "Retained support",
                              "episode_ids": [uid(18)], "evidence_ids": [evidence]}]
    receipt = result.receipt
    assert receipt["artifact_sha256"] != manifest_sha
    assert receipt["artifact_sha256"] == sha(canonical({"schema_version": 1, "files": receipt["files"]}))
    assert all((pin["size"], pin["sha256"]) == (len(files[pin["name"]]), sha(files[pin["name"]]))
               for pin in receipt["files"])
    provenance = result.provenance
    assert provenance["schema_version"] == 1 and "source_context" not in provenance
    assert provenance["target"] == target and provenance["transfer_sha256"] == transfer_sha
    assert provenance["retained_artifact_sha256"] == retained_pin
    assert provenance["sources"][0]["source_revision"] == source
    assert provenance["sources"][0]["passages"][0]["evidence_id"] == evidence
    assert provenance["native_controls"] == {"platforms": ["twitter", "reddit"], "seed": 9,
                                             "max_rounds": 5, "twitter_to_reddit_seed_index": 0}
    assert result.provenance_sha256 == sha(canonical(provenance))
    assert project_ready_material(raw, transfer_sha, target=target, provider=provider, lineage=lineage) == result

    for key in ("sources", "evidence", "entities", "edges", "episodes"):
        incomplete = dict(lineage, **{key: {}})
        with pytest.raises(BundleError):
            project_ready_material(raw, transfer_sha, target=target, provider=provider, lineage=incomplete)
    wrong_evidence = dict(lineage, evidence={uid(6): uid(66)})
    wrong_graph = dict(lineage, target_scope=dict(target_scope, graph_id=uid(67)))
    for invalid in (wrong_evidence, wrong_graph):
        with pytest.raises(BundleError):
            project_ready_material(raw, transfer_sha, target=target, provider=provider, lineage=invalid)
    with pytest.raises(BundleError):
        project_ready_material(raw, "0" * 64, target=target, provider=provider, lineage=lineage)
    with pytest.raises(BundleError):
        project_ready_material(raw, transfer_sha, target=target,
                               provider=dict(provider, budget_attempt_id=uid(52)), lineage=lineage)

    wrong_selectors = deepcopy(lineage["retained_selectors"])
    wrong_selectors[0]["passages"][0]["excerpt_sha256"] = sha(b"different excerpt")
    with pytest.raises(BundleError):
        project_ready_material(raw, transfer_sha, target=target, provider=provider,
                               lineage=dict(lineage, retained_selectors=wrong_selectors))
    for key in ("model", "base_url"):
        with pytest.raises(BundleError):
            project_ready_material(raw, transfer_sha, target=target,
                                   provider=dict(provider, **{key: ""}), lineage=lineage)

    opaque = deepcopy(grounding)
    opaque[uid(7)]["attributes"]["affiliations"][0]["other_reference"] = uid(7)
    changed = replace_member(raw, "source_grounding.json", canonical(opaque))
    with pytest.raises(BundleError):
        project_ready_material(changed, sha(changed), target=target, provider=provider, lineage=lineage)


def test_selected_ready_target_projection_rebinds_exact_windows(ready, tmp_path):
    blobs, _ = prepare_files(ready, tmp_path / "selected")
    grounding = decode(blobs["source_grounding.json"])
    grounding[uid(7)].update(evidence_ids=[uid(6), uid(60)], facts=[])
    blobs["source_grounding.json"] = canonical(grounding)
    pins = [{"name": name, "size": len(raw), "sha256": sha(raw)} for name, raw in blobs.items()]
    artifact_sha256 = sha(canonical({"schema_version": 1, "files": pins}))
    ready.row.receipt.update(files=pins, artifact_sha256=artifact_sha256)
    ready.request["artifact_sha256"] = artifact_sha256
    bundle = decode(export_ready_bundle(*ready.stores, **ready.request))

    text = "a猫" + "x" * 33000 + "éz"
    first = {"evidence_id": uid(60), "start": 1, "end": 2, "page": 2,
             "excerpt_sha256": sha("猫".encode("utf-8"))}
    last = {"evidence_id": uid(6), "start": len(text) - 2, "end": len(text) - 1, "page": 4,
            "excerpt_sha256": sha("é".encode("utf-8"))}
    unselected = {"evidence_id": uid(61), "start": 2, "end": 3, "page": None, "excerpt_sha256": sha(b"x")}
    source_bytes = text.encode("utf-8")
    source = {"source_revision": uid(5), "text_sha256": sha(source_bytes),
              "byte_length": len(source_bytes), "codepoint_length": len(text), "passages": [last, first]}
    context = {"schema_version": 1, "kind": "selected_passages"}
    bundle["payload"].update(sources=[source], source_context=context)
    bundle.update(schema_version=SELECTED_SCHEMA_VERSION, payload_sha256=sha(canonical(bundle["payload"])))
    raw = export_ready_material(lambda: canonical(bundle), lambda simulation, files: blobs)

    operation = uid(14)
    target_scope = {"workspace_id": uid(11), "project_id": uid(12), "revision": 3,
                    "graph_id": uid(13), "display_graph_id": "restored_graph"}
    target = dict(target_scope, operation_id=operation, simulation_id="sim_" + operation.replace("-", ""),
                  restored_at="2026-11-22T00:00:00+00:00")
    provider = {"model": "target-model", "base_url": "https://target.invalid/v1"}
    retained_pin = sha(b"complete retained-source artifact")
    mapped_source = str(remap_id(target["project_id"], "source", retained_pin, uid(5)))
    mapped_evidence = {key: str(remap_id(target["project_id"], "passage", retained_pin, key))
                       for key in (uid(6), uid(60))}
    lineage = {
        "origin_scope": {"workspace_id": uid(2), "project_id": uid(1), "revision": 2,
                         "graph_id": uid(3), "display_graph_id": "source_graph"},
        "target_scope": target_scope, "retained_artifact_sha256": retained_pin,
        "retained_selectors": [dict(source, passages=[first, unselected, last])],
        "graph": {uid(3): target["graph_id"]}, "sources": {uid(5): mapped_source},
        "evidence": mapped_evidence, "entities": {uid(7): uid(17)},
        "edges": {}, "episodes": {uid(8): uid(18)},
    }
    result = project_ready_material(raw, sha(raw), target=target, provider=provider, lineage=lineage)
    provenance = result.provenance
    assert provenance["schema_version"] == 2 and provenance["source_context"] == context
    assert provenance["sources"] == [dict(source, source_revision=mapped_source, passages=[
        dict(passage, evidence_id=mapped_evidence[passage["evidence_id"]]) for passage in (last, first)
    ])]
    assert result.provenance_sha256 == sha(canonical(provenance))
    assert decode(dict(result.files)["source_grounding.json"])[uid(17)]["evidence_ids"] == list(mapped_evidence.values())
    for passages in ([first, unselected], [first, unselected, dict(last, page=5)]):
        with pytest.raises(BundleError):
            project_ready_material(raw, sha(raw), target=target, provider=provider,
                                   lineage=dict(lineage, retained_selectors=[dict(source, passages=passages)]))
