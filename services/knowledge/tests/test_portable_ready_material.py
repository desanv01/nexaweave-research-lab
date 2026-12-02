"""Actual owned-root file reads and offline READY material verification."""
import base64

import pytest

from nexaweave_storage import research_bundle_cli as cli
from nexaweave_storage.portable_ready_bundle import inspect_ready_bundle
from nexaweave_storage.portable_ready_material import KIND, inspect_ready_material, verify_ready_material
from nexaweave_storage.research_bundle import BundleError, canonical, decode
from nexaweave_storage.research_import import ImportError, prepare_import
from test_portable_ready_bundle import call, ready, sha, uid


def prepare_files(ready, root):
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
                             attributes=attributes, episode_ids=[uid(8)], evidence_ids=[uid(6)], facts=[])}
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
