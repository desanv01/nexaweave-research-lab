"""Question-only reads of actual retained actors and producer checkpoints."""

from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
import json
import random
from time import monotonic
from uuid import uuid4

import pytest

from app.services.native_actor_boundary import live_boundary, restored_boundary
from app.services.native_recording_contracts import canonical
from nexaweave_execution.native_owned_binding import _manifest
from nexaweave_execution.native_paired_checkpoint_binding import NativePairedCheckpointFactory
from nexaweave_execution.native_reddit_checkpoint_binding import NativeRedditCheckpointFactory
from nexaweave_execution.native_run_contracts import RunState
from nexaweave_execution.native_run_store import NativeRunRecord
from nexaweave_execution.native_twitter_checkpoint_binding import (
    NativeRestoredTwitterFactory, NativeTwitterCaptureFactory,
)


def _identity(request):
    return dict(run_id=str(request.run_id), instance_id=str(uuid4()), attempt_id=str(uuid4()))


def _check_responses(boundary, owner, slots):
    command = str(uuid4())
    answer = "我只知道我看到的。"
    late = str(uuid4())
    boundary.context(*slots[0], command_id=late)
    for index, (platform, actor) in enumerate(slots):
        context = boundary.context(platform, actor)
        assert context["platform"] == platform and context["agent_id"] == actor
        context["memory"].append("foreign")
        assert "foreign" not in boundary.context(platform, actor)["memory"]
        uid = command if not index else str(uuid4())
        boundary.context(platform, actor, command_id=uid)
        with pytest.raises(ValueError):
            boundary.record(platform, actor, late, "a" * 64, "late reply")
        with pytest.raises(ValueError):
            boundary.record(platform, 1 - actor, uid, "a" * 64, "wrong actor")
        row = boundary.record(platform, actor, uid, "a" * 64, answer)
        assert row.pop("trace_sha256") == sha256(canonical(row)).hexdigest()
        assert row["owner"] == owner and row["command_id"] == uid
        assert row["entity_id"] == context["entity_id"] and row["platform"] == platform
        assert row["before"] == index and row["position"] == index + 1
        assert row["answer_sha256"] == sha256(answer.encode()).hexdigest()
        assert row["clock"] == context["clock"]
        assert datetime.fromisoformat(row["at"]).tzinfo is not None
        with pytest.raises(ValueError):
            boundary.context(platform, actor, command_id=command)
        with pytest.raises(ValueError):
            boundary.record(platform, actor, command, "a" * 64, "late duplicate")
    with pytest.raises(ValueError):
        boundary.context(slots[0][0], True)
    oversized = str(uuid4())
    boundary.context(*slots[0], command_id=oversized)
    with pytest.raises(ValueError):
        boundary.record(*slots[0], oversized, "a" * 64, "我" * 1366)


def test_live_actor_survey_does_not_change_simulation(tmp_path, monkeypatch):
    from test_owned_native_process import prepared_binding

    monkeypatch.chdir(tmp_path)
    root, prepared, request, _ = prepared_binding(tmp_path.resolve())
    owner = _identity(request)
    with prepared.create_session(request) as session:
        def files():
            return {p: (root / (p + "_simulation.db")).read_bytes() for p in request.platforms}

        before = files()
        with closing(live_boundary(session, owner=owner)) as boundary:
            summary = boundary.describe()
            assert summary["round"] == 1 and len(summary["roster"]) == 4
            assert boundary.context("reddit", 0)["persona"] == "Synthetic persona"
            assert boundary.context("twitter", 0)["persona"] == "Synthetic profile"
            _check_responses(boundary, owner, [("reddit", 1), ("twitter", 0), ("reddit", 0)])
            assert files() == before
            with closing(live_boundary(session, owner=owner)) as again:
                assert again.describe() == summary
            # Same time and same membership are insufficient after a new native write.
            db = session._results["twitter"].env.platform.db
            db.execute("UPDATE trace SET created_at=created_at WHERE rowid=1")
            db.commit()
            with pytest.raises(ValueError, match="stale"):
                boundary.context("reddit", 1)
        with pytest.raises(ValueError):
            boundary.describe()
    with pytest.raises(ValueError):
        live_boundary(session)


def _capture(tmp_path, version):
    from native_reddit_checkpoint_fixture import _model
    from native_twitter_fresh_fixture import _prepared_twitter, _producer_models
    from test_native_paired_checkpoint import _paired_models
    from test_owned_native_process import prepared_binding

    root, prepared, request, originals = prepared_binding(tmp_path)
    output = str(tmp_path / "producer")
    if version == 2:
        root, _, prepared, request = _prepared_twitter(tmp_path / "twitter", request, 1, _producer_models)
        anchors = dict(graph_id=prepared.graph_id, simulation_id=request.simulation_id,
                       project_id=str(request.project_id), project_revision=request.project_revision,
                       run_id=str(request.run_id), branch_id=str(uuid4()))
        return NativeTwitterCaptureFactory(
            prepared, str(root.parent / "cut"), str(tmp_path / "lineage"), anchors,
        ), request
    config = json.loads(originals["simulation_config.json"])
    if version == 4:
        state = json.loads(originals["state.json"])
        (root / "state.json").write_bytes(canonical(dict(state, enable_twitter=False)))
        del config["twitter_config"]
        config["reddit_checkpoint_comment"] = "Future comment only"
        del originals["twitter_profiles.csv"]
        prepared = replace(prepared, model_factory=_model, platforms=("reddit",))
    else:
        config["dynamic_bridge"] = dict(enabled=True, direction="both", events=["CREATE_POST"],
                                        actors=None, delay_rounds=1, max_per_round=1,
                                        max_hops=2, transform="quote")
        config["time_config"].update(total_simulation_hours=2, agents_per_hour_min=1,
                                     agents_per_hour_max=1)
        config["agent_configs"][0]["active_hours"] = [0, 1]
        config["agent_configs"][1]["active_hours"] = [2]
        prepared = replace(prepared, model_factory=_paired_models, max_rounds=2)
    (root / "simulation_config.json").write_bytes(canonical(config))
    request = replace(request, max_rounds=prepared.max_rounds, platforms=prepared.platforms,
                      artifact_sha256=_manifest(root, tuple(originals), 2 * 1024 * 1024))
    args = prepared, request, str(tmp_path / "cut"), output
    if version == 4:
        return NativeRedditCheckpointFactory(*args), request
    scope = {"project_id": str(request.project_id), "layer": "source"}
    return NativePairedCheckpointFactory(*args, scope), request


@pytest.mark.parametrize("version", [2, 4, 5])
def test_actor_restore_does_not_advance_or_deliver(tmp_path, monkeypatch, version):
    from pathlib import Path

    from native_twitter_fresh_fixture import _run_child
    from test_owned_native_process import terminal

    root = tmp_path.resolve()
    monkeypatch.chdir(root)
    capture, request = _capture(root, version)
    receipts = []

    def observe(*args):
        result = terminal(*args)
        receipts.append(result.receipt)
        return result

    child, digest = _run_child(capture, request, observe, monotonic() + 120, set(), require_closed=True)
    cut = Path(capture.checkpoint_dir)
    files = {p: p.read_bytes() for p in cut.iterdir()}
    now = datetime.now(timezone.utc)
    receipt, = receipts
    parent = NativeRunRecord(request, request.fingerprint, RunState.completed, False, receipt.attempt_id,
                             uuid4(), None, child, receipt, now, now)
    if version == 5:
        saved = json.loads(files[cut / "manifest.json"])["runtime_state"]
        assert len(saved["dynamic_bridge"]["queue"]) == 2
    summary = None
    for iteration in range(2):
        query = replace(request, schema_version=version, source_run_id=request.run_id,
                        checkpoint_sha256=digest, run_id=uuid4())
        scratch = str(root / ("private-" + str(iteration)))
        if version == 2:
            factory = NativeRestoredTwitterFactory(
                capture.prepared, str(cut), capture.lineage_dir, scratch, digest,
                child.process_id, str(request.run_id), None, child.instance_id,
            )
        else:
            factory = replace(capture, request=query, producer_record=parent, output_dir=scratch)
        owner = _identity(query)
        rng = random.getstate()
        with closing(restored_boundary(factory, query, owner=owner)) as boundary:
            assert boundary.describe()["round"] == (0 if version == 4 else 1)
            if summary is not None:
                assert boundary.describe() == summary
            summary = boundary.describe()
            slots = [(row["platform"], row["agent_id"]) for row in summary["roster"]]
            assert len(slots) == 2 * len(request.platforms)
            _check_responses(boundary, owner, slots)
            if version == 4:
                assert boundary.context("reddit", 0)["clock"]["elapsed_seconds"] == 60
                assert "Future comment only" not in str(boundary.context("reddit", 0))
                assert boundary.context("reddit", 1)["account_actions"] == []
            if version == 5:
                for source, other in (("twitter", "reddit"), ("reddit", "twitter")):
                    context = json.dumps(boundary.context(source, 0))
                    assert f"Paired {source} checkpoint post" in context
                    assert f"Paired {other} checkpoint post" not in context
        assert random.getstate() == rng
        assert {p: p.read_bytes() for p in cut.iterdir()} == files
        with pytest.raises(ValueError):
            restored_boundary(factory, query, owner=owner)
