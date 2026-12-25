"""Actual owned-root file reads and offline READY material verification."""
import base64
from copy import deepcopy
from types import SimpleNamespace

import pytest

from nexaweave_execution.preparation_contracts import digest, document_envelope
from nexaweave_storage import research_bundle_cli as cli
from nexaweave_storage.portable_ready_bundle import export_ready_bundle, inspect_ready_bundle
from nexaweave_storage.portable_ready_material import KIND, export_ready_material, inspect_ready_material, verify_ready_material
from nexaweave_storage.research_bundle import BundleError, canonical, decode
from nexaweave_storage.research_import import ImportError, prepare_import
from test_portable_ready_bundle import call, ready, select_long_ready_source, sha, uid


def prepare_files(ready, root, *, facts=()):
    identity = dict(simulation_id=ready.row.receipt["simulation_id"], project_id=ready.project.project_id,
                    graph_id=ready.row.display_graph_id)
    timestamp = "2026-11-21T00:00:00"
    state = dict(identity, status="ready", entities_count=1, profiles_count=1, entity_types=["Person"],
                 enable_twitter=True, enable_reddit=True, profiles_generated=True, config_generated=True,
                 config_reasoning="", current_round=0, twitter_status="not_started",
                 reddit_status="not_started", created_at=timestamp, updated_at=timestamp, error=None)
    time = dict(total_simulation_hours=72, minutes_per_round=60, agents_per_hour_min=1, agents_per_hour_max=1)
    for period in ("peak", "off_peak", "morning", "work"):
        time[period + "_hours"] = []
        time[period + "_activity_multiplier"] = 1
    actor = dict(agent_id=0, entity_uuid=uid(7), entity_name="Mira", entity_type="Person",
                 activity_level=0.5, posts_per_hour=1, comments_per_hour=1, active_hours=[12],
                 response_delay_min=5, response_delay_max=10, sentiment_bias=0, stance="neutral", influence_weight=1)
    controls = dict(recency_weight=0.4, popularity_weight=0.3, relevance_weight=0.3, viral_threshold=10,
                    echo_chamber_strength=0.5)
    config = dict(identity, simulation_requirement="Test a local scenario", time_config=time, agent_configs=[actor],
                  event_config=dict(initial_posts=[], scheduled_events=[], hot_topics=[], narrative_direction=""),
                  twitter_config=dict(controls, platform="twitter"), reddit_config=dict(controls, platform="reddit"),
                  llm_model="scripted", llm_base_url="https://[2001:db8::1]:8443/api/v1",
                  generated_at=timestamp, generation_reasoning="")
    attributes = {"affiliations": [{"name": "研究会", "years": [2025, 2026]}],
                  "profile": {"active": True, "aliases": ["Mira", None]}}
    grounding = {uid(7): dict(source_entity_uuid=uid(7), labels=["Person"], summary="",
                             attributes=attributes, episode_ids=[uid(8)], evidence_ids=[uid(6)], facts=list(facts))}
    reddit = [dict(user_id=0, username="mira", name="Mira", bio="Bio", persona="Persona", karma=1000,
                   created_at="2026-11-21")]
    blobs = {"state.json": canonical(state),
             "simulation_config.json": canonical(config) + b"\n",
             "source_grounding.json": canonical(grounding),
             "twitter_profiles.csv": b"user_id,name,username,user_char,description\r\n0,Mira,mira,Bio Persona,Bio\r\n",
             "reddit_profiles.json": canonical(reddit)}
    directory = root / identity["simulation_id"]
    directory.mkdir(parents=True)
    for name, raw in blobs.items():
        (directory / name).write_bytes(raw)
    files = [dict(name=name, size=len(raw), sha256=sha(raw)) for name, raw in blobs.items()]
    digest = sha(canonical(dict(schema_version=1, files=files)))
    ready.row.receipt.update(files=files, artifact_sha256=digest)
    ready.request["artifact_sha256"] = digest
    return blobs, directory


def replace_member(raw, name, changed):
    transfer = decode(raw)
    payload = transfer["payload"]
    companion = payload["ready"]
    receipt = companion["payload"]["receipt"]
    pin, = [pin for pin in receipt["files"] if pin["name"] == name]
    pin.update(sha256=sha(changed), size=len(changed))
    receipt["artifact_sha256"] = sha(canonical(dict(schema_version=1, files=receipt["files"])))
    companion["payload_sha256"] = sha(canonical(companion["payload"]))
    member, = [member for member in payload["files"] if member["name"] == name]
    member["content_base64"] = [base64.b64encode(changed).decode("ascii")]
    transfer["payload_sha256"] = sha(canonical(payload))
    return canonical(transfer)


def test_portable_ranked_controls_preserve_exact_percentage():
    from nexaweave_storage.portable_ready_material import portable_execution_controls
    controls = {"schema_version": 1, "recommendation_presets": {"twitter": "following_only"},
                "initial_follows": {"twitter": [{"follower_agent_id": 1, "followee_agent_id": 0}]},
                "agent_activity": [{"agent_id": 0, "activity_probability": 0.29}]}
    config = {"execution_controls": controls, "feed_policy_version": 1}
    restored = portable_execution_controls(config, ["twitter"], 2)
    assert restored["ranked"] and restored["agent_activity"][0]["probability_percent"] == 29
    assert controls["agent_activity"][0]["activity_probability"] == 0.29
    assert "positive_quota_floor" not in restored
    def with_floor(value):
        return portable_execution_controls(
            dict(config, execution_controls=dict(controls, positive_quota_floor=value)), ["twitter"], 2)
    assert with_floor(True)["positive_quota_floor"] is True
    for malformed in (1, False, None, "true"):
        with pytest.raises(ValueError):
            with_floor(malformed)
    for invalid in ({"feed_policy_version": 1}, dict(config, feed_policy_version=True),
                    dict(config, execution_controls=dict(controls, agent_activity=[
                        {"agent_id": 0, "activity_probability": 0.299}]))):
        with pytest.raises(ValueError):
            portable_execution_controls(invalid, ["twitter"], 2)


def test_local_cli_round_trips_owned_files_and_refuses_unsafe_material(ready, tmp_path, monkeypatch):
    root = tmp_path / "owned"
    blobs, directory = prepare_files(ready, root)
    # A nearby file outside the accepted manifest contributes no bytes.
    (directory / "checkpoint.json").write_bytes(b"{}")
    monkeypatch.setenv("KNOWLEDGE_PREPARATION_ARTIFACT_ROOT", str(root))
    monkeypatch.setattr(cli, "_ready_stores", lambda: ready.stores)
    output = tmp_path / "transfer.json"
    request = dict(ready.request, operation="export_ready_material", artifact_root=str(root), output=str(output))
    status, exported = call(request)
    assert status == 0 and exported["result"]["kind"] == KIND
    raw = output.read_bytes()
    provenance, material = verify_ready_material(raw, sha(raw))
    assert material == blobs and provenance["receipt"] == ready.row.receipt
    assert exported["result"]["material_byte_length"] == sum(map(len, blobs.values()))
    assert call(request) == (2, {"ok": False, "error": "invalid_path"})
    assert output.read_bytes() == raw
    assert call(dict(request, artifact_root=str(tmp_path), output=str(tmp_path / "wrong.json"))) == (
        2, {"ok": False, "error": "bundle_denied"},
    )

    # A same-length mutation in an otherwise ordinary file must fail before output.
    (directory / "simulation_config.json").write_bytes(blobs["simulation_config.json"].replace(b"Mira", b"Nora"))
    denied = tmp_path / "changed.json"
    assert call(dict(request, output=str(denied))) == (2, {"ok": False, "error": "invalid_bundle"})
    assert not denied.exists()

    def forbidden():
        pytest.fail("offline inspection tried to open authority stores")
    monkeypatch.setattr(cli, "_ready_stores", forbidden)
    assert call(dict(operation="inspect_ready_material", input=str(output), expected_sha256=sha(raw))) == (0, exported)
    with pytest.raises(BundleError):
        inspect_ready_bundle(raw)
    with pytest.raises(ImportError):
        prepare_import(raw, ready.request["principal"], uid(99), 1, sha(raw))

    # Rehashing every layer cannot admit credentials or operational attributes.
    config = decode(blobs["simulation_config.json"])
    for url in ("https://user:credential@example.invalid/v1",
                "https://user:credential@[2001:db8::1]:8443/api/v1"):
        config["llm_base_url"] = url
        with pytest.raises(BundleError):
            inspect_ready_material(replace_member(raw, "simulation_config.json", canonical(config)))

    grounding = decode(blobs["source_grounding.json"])
    grounding[uid(7)]["attributes"]["affiliations"][0]["Budget-Attempt_ID"] = uid(99)
    with pytest.raises(BundleError):
        inspect_ready_material(replace_member(raw, "source_grounding.json", canonical(grounding)))


def test_selected_ready_material_binds_receipt_variant(ready, tmp_path):
    blobs, _ = prepare_files(ready, tmp_path / "owned")

    def authorize():
        return export_ready_bundle(*ready.stores, **ready.request)

    def read_files(simulation, files):
        assert simulation == ready.row.receipt["simulation_id"] and files == ready.row.receipt["files"]
        return blobs

    legacy_receipt = authorize()
    legacy = export_ready_material(authorize, read_files)
    original_payload = {
        "scope": "ready_preparation_material_only", "ready": decode(legacy_receipt),
        "files": [dict(name=name, content_base64=[base64.b64encode(blob).decode("ascii")])
                  for name, blob in blobs.items()],
    }
    original = dict(schema_version=1, kind=KIND, payload=original_payload,
                    payload_sha256=sha(canonical(original_payload)))
    assert legacy == canonical(original)
    assert verify_ready_material(legacy, sha(legacy)) == (decode(legacy_receipt)["payload"], blobs)

    select_long_ready_source(ready)
    receipt = authorize()
    raw = export_ready_material(authorize, read_files)
    envelope = decode(raw)
    assert envelope["schema_version"] == 2 and envelope["payload"]["ready"] == decode(receipt)
    summary = inspect_ready_material(raw, sha(raw))
    assert summary["schema_version"] == 2 and summary["ready_receipt_sha256"] == sha(receipt)
    assert summary["material_byte_length"] == sum(map(len, blobs.values()))
    assert verify_ready_material(raw, sha(raw)) == (decode(receipt)["payload"], blobs)
    assert envelope["payload"]["files"] == original_payload["files"]
    assert b"unselected original" not in raw

    for wrong_pair in (dict(envelope, schema_version=1), dict(original, schema_version=2),
                       dict(envelope, schema_version=3)):
        encoded = canonical(wrong_pair)
        with pytest.raises(BundleError):
            verify_ready_material(encoded, sha(encoded))
    answers = iter((receipt, legacy_receipt))
    with pytest.raises(BundleError, match="^bundle_denied$"):
        export_ready_material(lambda: next(answers), read_files)


def test_local_cli_exports_and_inspects_pinned_ready_graph(ready, tmp_path, monkeypatch):
    from nexaweave_knowledge.contracts import KnowledgeScope
    from nexaweave_knowledge.read_runtime import ReadSettings
    from nexaweave_storage.portable_ready_graph_rehydration import KIND as ATTRIBUTES_KIND, RECONSTRUCTION_KIND

    actor_id, episode_id, neighbor_id, edge_id = map(uid, (7, 8, 9, 10))
    episodes, evidence = [episode_id], [uid(6)]
    edge = dict(uuid=edge_id, name="SUPPORTS", source_node_uuid=neighbor_id, target_node_uuid=actor_id,
                fact="Direct support", episodes=episodes, evidence_ids=evidence,
                attributes={"strength": 2, "qualifiers": ["direct"]})
    root = tmp_path / "owned"
    blobs, _ = prepare_files(ready, root, facts=[
        dict(edge_uuid=edge_id, fact=edge["fact"], episode_ids=episodes, evidence_ids=evidence),
    ])
    grounding = decode(blobs["source_grounding.json"])[actor_id]
    actor = dict(uuid=actor_id, name="Mira", labels=grounding["labels"], summary=grounding["summary"],
                 episodes=episodes, evidence_ids=evidence, attributes=grounding["attributes"])
    neighbor = dict(actor, uuid=neighbor_id, name="Neighbor", attributes={"active": True})
    row = ready.row
    graph = dict(graph_id=row.display_graph_id, node_count=2, edge_count=1,
                 nodes=[neighbor, actor], edges=[edge])
    sources = row.frozen["sources"]
    metadata = [{key: source[key] for key in ("source_revision", "source_name", "source_sha256")}
                for source in sources]
    revisions = [source["source_revision"] for source in sources]
    public = row.frozen["public"]
    options = dict(public["options"], types=None, max_agents=1, simulation_requirement="Test a local scenario")
    public.update(options=options, source=metadata[0], sources=metadata, operation_id=row.operation_id,
                  display_graph_id=row.display_graph_id, project_revision=row.project_revision,
                  projection_sha256=digest(graph),
                  actors=[dict(source_entity_uuid=actor_id, name="Mira", labels=actor["labels"])])
    identity = dict(public)
    public["plan_sha256"] = ready.request["plan_sha256"] = row.plan_sha256 = digest(identity)
    plan_request = dict(schema_version=2, operation_id=row.operation_id, options=options,
                        source_revision=revisions[0], source_revisions=revisions)
    row.frozen.update(plan_identity=identity, request=plan_request, graph=graph, source_text=document_envelope(sources))
    row.request_sha256 = digest(plan_request)

    def get_preparation(*selector):
        assert selector == (row.principal, row.operation_id, row.plan_sha256)
        return deepcopy(row)

    monkeypatch.setattr(cli, "_ready_stores", lambda: (SimpleNamespace(get=get_preparation), *ready.stores[1:]))
    monkeypatch.setenv("KNOWLEDGE_PREPARATION_ARTIFACT_ROOT", str(root))
    material = tmp_path / "material.json"
    proof = tmp_path / "proof.json"
    assert call(dict(ready.request, operation="export_ready_material", artifact_root=str(root),
                     output=str(material)))[0] == 0
    material_input = dict(material=str(material), material_sha256=sha(material.read_bytes()))
    proof_request = dict(ready.request, **material_input, operation="export_ready_graph_proof", output=str(proof))
    bad_pin = "0" * 64
    invalid_bundle = (2, {"ok": False, "error": "invalid_bundle"})
    invalid_request = (2, {"ok": False, "error": "invalid_request"})
    invalid_path = (2, {"ok": False, "error": "invalid_path"})
    assert call(dict(proof_request, material_sha256=bad_pin)) == invalid_bundle
    assert not proof.exists()
    status, proof_reply = call(proof_request)
    assert status == 0
    proof_raw = proof.read_bytes()
    proof_pin = sha(proof_raw)
    assert proof_reply == {"ok": True, "result": {
        "kind": "mirofish_ready_directed_graph_proof", "artifact_sha256": proof_pin,
        "artifact_byte_length": len(proof_raw), "actor_count": 1, "node_count": 2, "edge_count": 1,
    }}
    directed, = decode(proof_raw)["payload"]["edges"]
    assert (directed["source_node_uuid"], directed["target_node_uuid"]) == (neighbor_id, actor_id)
    assert call(proof_request) == invalid_path
    assert proof.read_bytes() == proof_raw

    attributes = tmp_path / "attributes.json"
    proof_input = dict(material_input, proof=str(proof), proof_sha256=proof_pin)
    export_attributes = dict(ready.request, **proof_input, operation="export_ready_graph_attributes",
                             output=str(attributes))
    assert call(dict(export_attributes, proof_sha256=bad_pin)) == invalid_bundle
    assert not attributes.exists()
    status, attributes_reply = call(export_attributes)
    assert status == 0
    attribute_raw = attributes.read_bytes()
    attribute_pin = sha(attribute_raw)
    assert attributes_reply == {"ok": True, "result": {
        "kind": ATTRIBUTES_KIND, "artifact_sha256": attribute_pin, "artifact_byte_length": len(attribute_raw),
        "node_count": 2, "edge_count": 1,
    }}
    assert call(export_attributes) == invalid_path
    assert attributes.read_bytes() == attribute_raw

    stamp = "2026-11-21T00:00:00+00:00"
    payload = dict(
        material_sha256=material_input["material_sha256"], proof_sha256=proof_pin, attributes_sha256=attribute_pin,
        episodes=[dict(uuid=episode_id, name=sources[0]["source_name"], source_id="text",
                       source_revision=revisions[0], selector=dict(kind="whole", source_revision=revisions[0]),
                       content_sha256=sources[0]["source_sha256"], fingerprint="e" * 64,
                       evidence_ids=evidence, created_at=stamp, valid_at=stamp, asserted_valid_at=None)],
        node_clocks=[dict(uuid=node_id, created_at=stamp) for node_id in sorted((actor_id, neighbor_id))],
        edge_clocks=[dict(uuid=edge_id, created_at=stamp, valid_at=stamp, invalid_at=None, expired_at=None)],
    )
    reconstruction = tmp_path / "reconstruction.json"
    reconstruction_raw = canonical(dict(schema_version=1, kind=RECONSTRUCTION_KIND, payload=payload,
                                        payload_sha256=sha(canonical(payload))))
    reconstruction.write_bytes(reconstruction_raw)
    reconstruction_inputs = dict(proof_input, attributes=str(attributes), attributes_sha256=attribute_pin)

    def forbidden():
        pytest.fail("graph operation tried to open unapproved settings or stores")

    monkeypatch.setattr(cli, "_ready_stores", lambda *_: forbidden())
    monkeypatch.setattr(ReadSettings, "from_environment", staticmethod(forbidden))
    inspect_proof = dict(material_input, operation="inspect_ready_graph_proof",
                         input=str(proof), expected_sha256=proof_pin)
    assert call(inspect_proof) == (0, proof_reply)
    for pin in ("expected_sha256", "material_sha256"):
        assert call(dict(inspect_proof, **{pin: bad_pin})) == invalid_bundle
        assert call({key: value for key, value in inspect_proof.items() if key != pin}) == invalid_request
    assert call(dict(inspect_proof, extra=True)) == invalid_request

    inspect_attributes = dict(proof_input, operation="inspect_ready_graph_attributes", input=str(attributes),
                              expected_sha256=attribute_pin)
    assert call(inspect_attributes) == (0, attributes_reply)
    reconstruction_pin = sha(reconstruction_raw)
    inspect_reconstruction = dict(reconstruction_inputs, operation="inspect_ready_graph_reconstruction",
                                  input=str(reconstruction), expected_sha256=reconstruction_pin)
    assert call(inspect_reconstruction) == (0, {"ok": True, "result": {
        "kind": RECONSTRUCTION_KIND, "artifact_sha256": reconstruction_pin,
        "artifact_byte_length": len(reconstruction_raw), "node_count": 2, "edge_count": 1, "episode_count": 1,
    }})
    for request in (inspect_attributes, inspect_reconstruction):
        for pin in (key for key in request if key.endswith("_sha256")):
            assert call(dict(request, **{pin: bad_pin})) == invalid_bundle
            assert call({key: value for key, value in request.items() if key != pin}) == invalid_request

    denied = tmp_path / "denied.json"
    export_reconstruction = dict(ready.request, **reconstruction_inputs,
                                 operation="export_ready_graph_reconstruction", output=str(denied))
    assert call(dict(export_reconstruction, attributes_sha256=bad_pin)) == invalid_bundle
    assert call(dict(export_reconstruction, neo4j_uri="bolt://invalid.invalid")) == invalid_request
    bound = KnowledgeScope.model_validate_json(canonical(public["scope"]))
    wrong_scope = bound.model_copy(update={"graph_id": bound.project_id})
    monkeypatch.setattr(ReadSettings, "from_environment", staticmethod(lambda: SimpleNamespace(
        principal=ready.request["principal"], display_graph_id=row.display_graph_id, scope=wrong_scope,
        connection=forbidden, driver=forbidden,
    )))
    assert call(export_reconstruction) == (2, {"ok": False, "error": "bundle_denied"})
    assert not denied.exists()
