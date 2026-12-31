"""Offline checks for native scheduling, compact legacy projection and dispatch."""
import asyncio
from contextlib import closing
import json
from types import SimpleNamespace
import sqlite3

import pytest

from app.services import activity_channel
from app.services.native_controls import parse_execution_controls
from scripts import run_parallel_simulation as runner
from scripts.simulation_action_trace import fetch_new_actions_from_db


def test_scheduler_evidence_does_not_draw_extra_random_numbers(monkeypatch):
    draws = iter([0.25, 0.25, 0.5, 0.75])
    calls = []

    def sample(pool, amount):
        calls.append((pool, amount))
        return [1, 2]

    monkeypatch.setattr(runner, "random", SimpleNamespace(
        uniform=lambda a, b: 4, random=lambda: next(draws), sample=sample))
    config = dict(
        time_config={"agents_per_hour_min": 4, "agents_per_hour_max": 4,
                     "off_peak_hours": [0], "off_peak_activity_multiplier": 0.5},
        agent_configs=[dict(agent_id=i, active_hours=[0], activity_level=1) for i in range(5)],
        execution_controls={"schema_version": 1, "agent_activity": [
            {"agent_id": 0, "timezone_offset_minutes": -60, "active_hours": [2]},
            {"agent_id": 1, "timezone_offset_minutes": 30, "active_hours": [1]},
            {"agent_id": 4, "activity_probability": 0},
        ]})
    controls = parse_execution_controls(config, ("reddit",), tuple(range(5)))
    agents = {0: "first", 1: "second", 3: "fourth", 4: "fifth"}
    env = SimpleNamespace(platform=object(), agent_graph=SimpleNamespace(get_agent=agents.__getitem__))
    events = []
    monkeypatch.setattr(activity_channel, "publish", events.append)
    activity = runner.RoundActivity(env, "reddit", 2, 30, {})
    selected = runner.get_active_agents_for_round(
        env, config, 0, 1, simulated_minutes=30, activity=activity,
        native_dependencies=SimpleNamespace(schedule_for=controls.schedule, _controls=controls))
    assert selected == [(1, "second")]
    assert calls == [([1, 2, 3], 2)]
    assert [(e["outcome"], e["data"]["reason"]) for e in events] == [
        ("ineligible", "outside_hours"), ("selected", "sample"), ("failed", "missing_actor"),
        ("unselected", "sample"), ("unselected", "probability")]
    assert events[0]["data"]["probability_draw"] is None
    assert events[0]["data"]["local_hour"] == 23
    assert events[1]["data"]["local_hour"] == 1
    assert events[1]["data"]["probability_draw"] == "0.25"
    assert all(e["data"]["target_count"] == 2 and e["data"]["candidate_count"] == 3 for e in events)


@pytest.mark.parametrize("version,hour,period,target", [
    (None, 7, "normal", 2), (True, 7, "normal", 2),
    (1, 7, "morning", 3), (1, 8, "work", 1),
    (1, 9, "peak", 4), (1, 5, "off_peak", 0),
])
def test_versioned_schedule_preserves_legacy_precedence(monkeypatch, version, hour, period, target):
    config = dict(feed_policy_version=version, agent_configs=[dict(agent_id=0, active_hours=[hour],
                                                                   activity_level=1)],
                  time_config=dict(agents_per_hour_min=2, agents_per_hour_max=2,
                                   peak_activity_multiplier=2, morning_activity_multiplier=1.5,
                                   work_activity_multiplier=0.5, morning_hours=[5, 7, 9],
                                   work_hours=[5, 7, 8, 9]))
    env = SimpleNamespace(platform=object(), agent_graph=SimpleNamespace(get_agent=lambda actor: actor))
    events = []
    monkeypatch.setattr(activity_channel, "publish", events.append)
    monkeypatch.setattr(runner, "random", SimpleNamespace(
        uniform=lambda a, b: 2, random=lambda: 0.5, sample=lambda pool, size: pool[:size]))
    runner.get_active_agents_for_round(env, config, hour, 0,
                                      activity=runner.RoundActivity(env, "twitter", 1, hour * 60, {}))
    selection, = events
    assert selection["data"]["period"] == period
    assert selection["data"]["target_count"] == target


@pytest.mark.parametrize("enabled,multiplier,probability,hours,expected", [
    (False, 0.05, 1, [0], []), (True, 0.05, 1, [0], [(0, "actor")]),
    (True, 0, 1, [0], []), (True, 0.05, 0, [0], []), (True, 0.05, 1, [1], []),
])
def test_small_population_quota_preserves_actor_filters(enabled, multiplier, probability, hours, expected):
    from app.services.feed_policy import freeze, validate
    controls = dict(schema_version=1, ranked=True, recommendation_presets={}, initial_follows={},
                    agent_activity=[])
    if enabled:
        controls["positive_quota_floor"] = True
    options = dict(platforms=["twitter", "reddit"], execution_controls=controls)
    config = dict(agent_configs=[dict(agent_id=0, active_hours=hours, activity_level=probability)],
                  time_config=dict(agents_per_hour_min=1, agents_per_hour_max=2,
                                   off_peak_activity_multiplier=multiplier))
    freeze(options, config)
    validate(options, config)
    env = SimpleNamespace(agent_graph=SimpleNamespace(get_agent=lambda actor: "actor"))
    assert runner.get_active_agents_for_round(env, config, 0, 0) == expected
    if enabled:
        with pytest.raises(ValueError):
            validate(dict(platforms=options["platforms"]), config)
        del config["execution_controls"]["positive_quota_floor"]
        with pytest.raises(ValueError):
            validate(options, config)
    for invalid in (False, 1, None, "true"):
        config["execution_controls"]["positive_quota_floor"] = invalid
        with pytest.raises(ValueError):
            validate(options, config)
        with pytest.raises(ValueError):
            freeze(dict(options, execution_controls=dict(controls, positive_quota_floor=invalid)), config)


def test_trace_reader_never_acknowledges_a_partial_or_invalid_prefix(tmp_path):
    path = tmp_path / "legacy.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE trace(user_id INTEGER, action TEXT, info TEXT);
            CREATE TABLE user(user_id INTEGER, agent_id INTEGER, name TEXT, user_name TEXT);
            INSERT INTO user VALUES(0,0,'zero','user-zero');
            INSERT INTO trace VALUES(1,'mute','{"mutee_id":0}');
            INSERT INTO trace VALUES(0,'search_user','{"query":"missing"}');
            INSERT INTO trace VALUES(1,'refresh','{"posts":[]}');
        """)
        actions, cursor = fetch_new_actions_from_db(path, 0, {0: "Mira"})
        assert cursor == 3 and len(actions) == 2
        assert actions[0]["action_args"] == {"mutee_id": 0, "target_user_name": "Mira"}
        assert actions[1]["success"] is False and actions[1]["result"] == "uncertain"
        db.execute("INSERT INTO trace VALUES(1,'mute','not-json')")
        db.commit()
        with pytest.raises(ValueError):
            fetch_new_actions_from_db(path, 0, {})


def test_bad_tool_arguments_are_refused_before_native_writes(monkeypatch):
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("CREATE TABLE user(user_id INTEGER,agent_id INTEGER); INSERT INTO user VALUES(0,0);")
        env = SimpleNamespace(platform=SimpleNamespace(db=db, pl_utils=object()), _activity_known={})
        activity = runner.RoundActivity(env, "reddit", 1, 0, {0: "Mira"})
        events = []
        monkeypatch.setattr(activity_channel, "publish", events.append)
        activity.selected = {0}
        for action, message in [("follow", True), ("mute", 0), ("like_post", "1"),
                                ("create_comment", (1, " ")), ("search_posts", None),
                                ("create_post", ""), ("follow", 9)]:
            result = asyncio.run(activity._dispatch(None, 0, action, message))
            assert result["success"] is False and events[-1]["outcome"] == "rejected"
            assert events[-1]["native_id"] is None
        assert db.total_changes == 1


def test_unverified_turn_stops_later_actions_without_publishing_exception(monkeypatch):
    events = []
    monkeypatch.setattr(activity_channel, "publish", events.append)
    env = SimpleNamespace(platform=SimpleNamespace(pl_utils=object()))
    activity = runner.RoundActivity(env, "twitter", 1, 0, {0: "Mira"})

    async def lost(*args):
        raise TimeoutError("private path or prompt")

    activity._perform = lost
    for _ in range(2):
        assert asyncio.run(activity._dispatch(None, 0, "create_post", "draft"))["success"] is False
    assert len(events) == 1 and events[0]["outcome"] == "uncertain"
    assert "private" not in json.dumps(events)
