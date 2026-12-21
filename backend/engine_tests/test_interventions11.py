"""Single-turn scheduling invariants and opt-in offline native sibling witnesses."""

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
import json
import random
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.services import native_interventions as changes
from nexaweave_execution.native_run_contracts import (
    NativeRunRequest, ReplaceCommenterV1, RunState, SelectedEvent, WithholdTurnV1,
)


@pytest.mark.parametrize("size", [2, 8])
def test_reddit_override_does_not_replace_manifest_command(size, monkeypatch):
    history = []
    monkeypatch.setattr(changes, "publish", history.append)
    for original, alternate in ((0, size - 1), (size - 1, 0)):
        command = {"actor_id": original, "post_id": 1, "action": "create_comment"}
        override = ReplaceCommenterV1("replace_commenter_v1", alternate)
        assert changes.reddit_commenter(None, original, size) == original
        effective = changes.reddit_commenter(override, command["actor_id"], size)
        assert effective == alternate
        event = changes.record_commenter(override, original, effective, 2)
        assert command == {"actor_id": original, "post_id": 1, "action": "create_comment"}
        assert event["simulated_minutes"] == 2 and event["round"] == 1
        assert event["data"]["natural_selection"] == [original]
        assert event["data"]["effective_selection"] == [alternate]
        for invalid in (True, -1, size, original):
            with pytest.raises(ValueError):
                changes.reddit_commenter(replace(override, actor_id=invalid), original, size)
    assert len(history) == 2


@pytest.mark.parametrize("selected", [[], [1], [1, 0, 2]])
def test_intervention_is_spent_once_without_redrawing(monkeypatch, selected):
    event = SelectedEvent("twitter", 0, "1" * 64)
    change = WithholdTurnV1("withhold_turn_v1", 0, "reddit", 2, event)
    history = []
    monkeypatch.setattr(changes, "publish", history.append)
    for invalid in (replace(change, round=3), replace(change, actor_id=3), replace(change, actor_id=False)):
        with pytest.raises(ValueError):
            changes.WithheldTurn(invalid, (0, 1, 2), 1)
    gate = changes.WithheldTurn(change, (0, 1, 2), 1)
    active = [(i, object()) for i in selected]
    state = random.getstate()
    assert gate.select("twitter", 2, 30, active) is active
    assert not history
    result = gate.select("reddit", 2, 30, active)
    assert result == [pair for pair in active if pair[0] != 0]
    assert [pair[0] for pair in active] == selected
    with pytest.raises(ValueError):
        gate.select("reddit", 2, 30, active)
    assert gate.select("reddit", 3, 60, active) is active
    assert random.getstate() == state
    receipt, = history
    assert receipt == dict(platform="reddit", round=2, simulated_minutes=30,
                           actor_id=0, kind="diagnostic", action="", native_id=None, outcome="observed",
                           data=dict(intervention=change.to_wire(), natural_selection=selected,
                                     effective_selection=[i for i in selected if i != 0],
                                     status="applied" if 0 in selected else "not_applied",
                                     reason="turn_withheld" if 0 in selected else "not_selected"))


@pytest.mark.parametrize("platform", ["twitter", "reddit"])
def test_empty_effective_turn_still_drains_delivery(platform, monkeypatch):
    from app.services import activity_channel
    from scripts import run_parallel_simulation as native

    history = []
    monkeypatch.setattr(changes, "publish", history.append)
    monkeypatch.setattr(activity_channel, "publish", history.append)
    monkeypatch.setattr(native, "random", random.Random(11))
    change = WithholdTurnV1("withhold_turn_v1", 0, platform, 2)
    config = dict(time_config=dict(agents_per_hour_min=1, agents_per_hour_max=1,
                                   off_peak_activity_multiplier=1),
                  agent_configs=[{"agent_id": 0}, {"agent_id": 1}], dynamic_bridge={})
    result = SimpleNamespace(env=SimpleNamespace(
        platform=object(), agent_graph=SimpleNamespace(get_agent=lambda actor: object())))

    async def deliver(p, owner, number, cursor, logger, names):
        assert history[-1]["data"]["status"] == "applied"
        assert (p, owner, number, cursor) == (platform, result, 2, 10)
        return 11, 1

    def after(p, owner, number, previous, cursor, logger):
        assert (p, owner, number, previous, cursor) == (platform, result, 2, 11, 11)
        history.append(dict(kind="drained"))

    dependencies = SimpleNamespace(
        paired_rounds=object(), dynamic_bridge=SimpleNamespace(before_round=deliver, after_round=after),
        schedule_for=lambda row, minutes, hour: (hour, [1] if not row["agent_id"] else [], 1),
        withheld_turn=changes.WithheldTurn(change, (0, 1), 1),
    )
    logger = SimpleNamespace(log_round_start=lambda *_: None, log_round_end=lambda *_: None)
    assert asyncio.run(native.step_native_round(
        platform, result, config, "", logger, {}, 1, 60, 10, 3, 2, dependencies,
    )) == (11, 4, False)
    assert [row["kind"] for row in history] == [
        "round_start", "selection", "selection", "diagnostic", "drained", "round_end",
    ]
    assert [row["outcome"] for row in history[1:3]] == ["selected", "ineligible"]


def _inventory(root):
    return {file.relative_to(root): sha256(file.read_bytes()).digest()
            for file in root.rglob("*") if file.is_file()}


def qualify_siblings(tmp_path, monkeypatch, *, platform, live=False, actors=2, rounds=2,
                     cut=1, early=False, absent=False):
    """Main's separate, bounded three-child fixture. No network or hosted model."""
    from native_reddit_checkpoint_fixture import _COMMENT, _COMMENT_TICK, _DB, _NAMES, _model, _rows
    from native_twitter_fresh_fixture import _run_child
    from nexaweave_execution.native_owned_binding import NativeOwnedSessionFactory, _manifest
    from nexaweave_execution.native_paired_checkpoint_binding import NativePairedCheckpointFactory
    from nexaweave_execution.native_reddit_checkpoint_binding import NativeRedditCheckpointFactory
    from nexaweave_execution.native_run_store import NativeRunRecord
    from test_native_paired_checkpoint import _PREPARED, _extend_cohort, _paired_models
    from test_native_prepared_workflow import _prepared
    from test_owned_native_process import terminal

    tmp_path = tmp_path.resolve()
    monkeypatch.chdir(tmp_path)
    comment = platform == "comment"
    assert platform in ("comment", "twitter", "reddit") and 2 <= actors <= 8
    assert not comment or not (live or early or absent)
    assert comment or 1 <= cut < rounds <= 24
    assert not early or cut > 1
    root = _prepared(tmp_path)
    config_path = root / "simulation_config.json"
    config = json.loads(config_path.read_bytes())
    if actors > 2:
        _extend_cohort(root, config, actors)
    active = actors - 1
    if comment:
        rounds, completed = 1, 0
        names, platforms, models = _NAMES, ("reddit",), _model
        state = root / "state.json"
        state.write_bytes(json.dumps(dict(json.loads(state.read_bytes()), enable_twitter=False)).encode())
        del config["twitter_config"]
        config["reddit_checkpoint_comment"] = _COMMENT
        change = ReplaceCommenterV1("replace_commenter_v1", 0)
    else:
        names, platforms, models = _PREPARED, ("twitter", "reddit"), _paired_models
        config["paired_checkpoint_round"] = cut
        config["time_config"].update(total_simulation_hours=rounds, minutes_per_round=60,
                                     agents_per_hour_min=1, agents_per_hour_max=1)
        for actor in config["agent_configs"]:
            actor["active_hours"] = (list(range(rounds)) if actor["agent_id"] == active
                                     else [rounds] if rounds < 24 else [])
        if live:
            config["dynamic_bridge"] = dict(enabled=True, direction="both", events=["CREATE_POST"],
                                             actors=None, delay_rounds=1, max_per_round=1,
                                             max_hops=2, transform="quote")
        completed = 1 if early else cut
        change = WithholdTurnV1("withhold_turn_v1", 0 if absent else active, platform, completed + 1)
    config_path.write_bytes(json.dumps(config).encode())
    request = NativeRunRequest.from_wire(dict(
        schema_version=1, principal="owner", project_id=uuid4(), project_revision=1,
        simulation_id="sim-fixture", run_id=uuid4(), artifact_sha256=_manifest(root, names, 2 * 1024**2),
        runtime_sha256="b" * 64, platforms=platforms, seed=active if comment else 7, max_rounds=rounds,
    ))
    prepared = NativeOwnedSessionFactory(
        str(root), "graph-fixture", request.simulation_id, request.principal, str(request.project_id),
        1, platforms, request.seed, rounds, request.runtime_sha256, models,
    )
    cut_dir, producer, control, fork = (tmp_path / name for name in ("cut", "producer", "control", "fork"))
    deadline, instances = monotonic() + 255, set()
    records = []

    def observe(driver, req, attempt, child, stop):
        if early and req == request:
            assert driver.observe(req, attempt, child).status == "running"
            flag = tmp_path / ("native_paired_stop_" + req.run_id.hex)
            pending = flag.with_suffix(".pending")
            pending.write_bytes(req.fingerprint.encode("ascii"))
            pending.rename(flag)
        outcome = terminal(driver, req, attempt, child, stop)
        records.append(outcome.receipt)
        return outcome

    def run(req, output, parent=None):
        args = prepared, req, str(cut_dir), str(output)
        if comment:
            factory = NativeRedditCheckpointFactory(*args, parent)
        else:
            scope = dict(project_id=str(request.project_id), layer="source")
            factory = NativePairedCheckpointFactory(*args, scope, parent)
        return _run_child(factory, req, observe, deadline, instances, require_closed=True)

    original = _inventory(root)
    child, digest = run(request, producer)
    frozen = _inventory(cut_dir), _inventory(producer)
    now = datetime.now(timezone.utc)
    receipt, = records
    parent = NativeRunRecord(request, request.fingerprint, RunState.completed, False,
                             receipt.attempt_id, uuid4(), None, child, receipt, now, now)
    resumed = replace(request, schema_version=4 if comment else 5, run_id=uuid4(),
                      source_run_id=request.run_id, checkpoint_sha256=digest)
    run(resumed, control, parent)
    baseline = _inventory(control)
    changed = replace(resumed, run_id=uuid4(), intervention=change)
    fork_child, _ = run(changed, fork, parent)
    assert len(instances) == 3 and len(records) == 3
    assert original == _inventory(root) and baseline == _inventory(control)
    assert frozen == (_inventory(cut_dir), _inventory(producer))
    local = json.loads((fork / "intervention.json").read_bytes())
    assert local["request_fingerprint"] == changed.fingerprint and local["checkpoint_sha256"] == digest
    assert local["attempt_id"] == str(records[-1].attempt_id)
    assert local["instance_id"] == str(fork_child.instance_id) and local["run_id"] == str(changed.run_id)
    event = local["event"]
    assert event["actor_id"] == change.actor_id and event["round"] == completed + 1
    assert event["platform"] == ("reddit" if comment else platform)
    assert event["data"]["intervention"] == change.to_wire()
    assert event["data"]["status"] == ("not_applied" if absent else "applied")
    assert event["data"]["natural_selection"] == [active]
    assert event["data"]["effective_selection"] == ([0] if comment else [active] if absent else [])
    if comment:
        before = _rows(cut_dir / _DB)
        for directory, actor in ((control, active), (fork, 0)):
            assert not (directory / _DB).samefile(cut_dir / _DB)
            rows = _rows(directory / _DB)
            assert rows[:2] == before[:2] and rows[3][:-1] == before[3]
            assert rows[2] == [(1, 1, actor, _COMMENT, _COMMENT_TICK)]
            assert rows[3][-1][1:3] == (actor, "create_comment")
    else:
        _paired_suffix(cut_dir, control, fork, completed, rounds, platform, active, live, absent)
    return local


def _paired_suffix(checkpoint, control, fork, completed, rounds, target, actor, live, absent):
    from test_native_paired_checkpoint import _events, _native_db

    manifest = json.loads((checkpoint / "manifest.json").read_bytes())
    assert manifest["completed_round"] == completed
    state = manifest["runtime_state"]
    for platform in ("twitter", "reddit"):
        db = checkpoint / (platform + ".sqlite3")
        prefix = _native_db(db)[1]
        log = (checkpoint / (platform + ".jsonl")).read_bytes()
        if live:
            pending, = [entry for entry in state["dynamic_bridge"]["queue"]
                        if entry["destination"] == platform]
            assert pending["due_round"] == completed + 1
            arrivals = [e["action_args"]["propagation"] for e in _events(log)
                        if "propagation" in e.get("action_args", {})]
            assert [e["delivery_round"] for e in arrivals] == list(range(2, completed + 1))
        for arm in (control, fork):
            path = arm / (platform + "_simulation.db")
            assert not db.samefile(path)
            trace = _native_db(path)[1]
            assert trace[:len(prefix)] == prefix
            raw = (arm / platform / "actions.jsonl").read_bytes()
            assert raw.startswith(log)
            suffix = _events(raw[len(log):])
            assert [e["round"] for e in suffix if e.get("event_type") == "round_end"] == list(
                range(completed + 1, rounds + 1))
            posts = [e for e in suffix if e.get("action_type") == "CREATE_POST"]
            assert len(posts) == sum(row[2] == "create_post" for row in trace[len(prefix):])
            turns = [e for e in posts if "propagation" not in e["action_args"]]
            skipped = arm == fork and platform == target and not absent
            assert [(e["round"], e["agent_id"]) for e in turns] == [
                (i, actor) for i in range(completed + 1 + int(skipped), rounds + 1)]
            if live:
                deliveries = [e["action_args"]["propagation"] for e in posts
                              if "propagation" in e["action_args"]]
                assert len({e["id"] for e in deliveries}) == len(deliveries)
                incoming, = [e for e in deliveries if e["id"] == pending["id"]]
                assert incoming["delivery_round"] == completed + 1 and incoming["status"] == "delivered"
                row, = [item for item in trace if item[0] == incoming["trace_id"]]
                assert row[2] == "create_post" and json.loads(row[3])["post_id"] == incoming["post_id"]
                assert not any(e.get("event_type") == "propagation_feed" and e["round"] == completed + 1
                               for e in suffix if skipped)
