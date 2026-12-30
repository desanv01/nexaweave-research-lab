"""R10. One scripted tool per round, real OASIS writes and reopened evidence.

The actor's automatic feed is a separate observation. The final turn requests
no tool so even the last explicit action has a following exposure to inspect.
"""

from contextlib import closing
from datetime import UTC, datetime
import json
import sqlite3
from types import SimpleNamespace
from uuid import UUID

import pytest

from app.config import Config
from app.services import activity_channel
from app.services.native_actor_context import _actions
from app.services.native_simulation import NativeSimulationSession
from nexaweave_execution.activity_journal import _event, _validate
from nexaweave_knowledge import activity_graph as graph
from nexaweave_knowledge.contracts import KnowledgeScope, Layer
from test_native_activity_engine import _controlled
from test_native_prepared_workflow import _prepared


# Reddit has a decoy post. The reply ID (1) must never be used as its parent (2).
_TURNS = {
    "twitter": {
        "like_post": {"post_id": 1},
        "follow": {"followee_id": 0},
        "repost": {"post_id": 1},
        "quote_post": {"post_id": 1, "quote_content": "Check the June record."},
        "create_post": {"content": "Riverside reading room"},
        "do_nothing": {},
    },
    "reddit": {
        "like_post": {"post_id": 2},
        "dislike_post": {"post_id": 2},
        "create_comment": {"post_id": 2, "content": "When does this take effect?"},
        "like_comment": {"comment_id": 1},
        "dislike_comment": {"comment_id": 1},
        "search_posts": {"query": "East wing"},
        "search_user": {"query": "actor0"},
        "trend": {},
        "refresh": {},
        "follow": {"followee_id": 0},
        "create_post": {"content": "Riverside hours"},
        "mute": {"mutee_id": 0},
        "do_nothing": {},
    },
}
_READS = {"search_user", "search_posts", "trend", "refresh"}
_VOTES = {
    "like_post": ("post", "like", "num_likes"),
    "dislike_post": ("post", "dislike", "num_dislikes"),
    "like_comment": ("comment", "comment_like", "num_likes"),
    "dislike_comment": ("comment", "comment_dislike", "num_dislikes"),
}


def _state(db):
    # Include both vote directions, both relationship directions and all
    # authored objects. A trace append alone is never a social mutation.
    tables = ("user", "post", "comment", "like", "dislike", "comment_like",
              "comment_dislike", "follow", "mute")
    state = {}
    for table in tables:
        cursor = db.execute(f'SELECT * FROM "{table}" ORDER BY rowid')
        columns = [item[0] for item in cursor.description]
        state[table] = [dict(zip(columns, row)) for row in cursor]
    return state


@pytest.fixture(scope="module")
def run(request, tmp_path_factory):
    platform = request.param
    turns = _TURNS[platform]
    script = [[(name, args)] for name, args in turns.items()] + [[]]
    hours = list(range(len(script)))
    preset = "balanced_random" if platform == "twitter" else "broad_popularity"
    tmp_path = tmp_path_factory.mktemp(f"parity-{platform}")
    root = _prepared(tmp_path)
    path = root / "simulation_config.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    state = json.loads((root / "state.json").read_text(encoding="utf-8"))
    other = "reddit" if platform == "twitter" else "twitter"
    del config[other + "_config"]
    state["enable_" + other] = False
    (root / "state.json").write_text(json.dumps(state), encoding="utf-8")
    if platform == "reddit":
        config["event_config"]["initial_posts"].append(
            {"poster_agent_id": 0, "content": "Riverside East wing opens on June 10."})
    config["time_config"]["total_simulation_hours"] = len(script)
    config["execution_controls"] = {
        "schema_version": 1, "recommendation_presets": {platform: preset},
        "agent_activity": [{"agent_id": 0, "active_hours": [23]},
                           {"agent_id": 1, "active_hours": hours}],
    }
    path.write_text(json.dumps(config), encoding="utf-8")
    submitted = path.read_bytes()
    events, snapshots, contexts = [], {}, []

    def observe(event):
        events.append(event)
        if event["kind"] in ("exposure", "action"):
            db = session._results[platform].env.platform.db
            snapshots[event["round"], event["kind"]] = _state(db)

    with pytest.MonkeyPatch.context() as patch:
        patch.chdir(tmp_path)
        patch.setattr(activity_channel, "publish", observe)
        session = NativeSimulationSession(
            root, graph_id="graph-fixture", simulation_id="sim-fixture",
            models={platform: _controlled(script, contexts)}, seed=19, max_rounds=len(script))
        with session:
            agent = session._results[platform].agent_graph.get_agent(1)
            actual = sorted(tool.func.__name__ for tool in agent.action_tools)
            assert actual == sorted(turns)
            assert [name.upper() for name in actual] == sorted(
                getattr(Config, f"OASIS_{platform.upper()}_ACTIONS"))

    assert path.read_bytes() == submitted
    settings = json.loads((root / "native_effective_controls.json").read_text(encoding="utf-8"))
    assert settings["execution_status"] == "completed"
    assert settings["agent_activity"][1]["active_hours"] == hours
    assert settings["recommendations"][platform]["preset"] == preset
    assert {e["platform"] for e in events} == {platform}
    assert not any(e["kind"] == "transfer" for e in events)
    assert [e["round"] for e in events if e["kind"] == "exposure"] == list(range(1, len(script) + 1))
    assert [e["round"] for e in events if e["kind"] == "action"] == list(range(1, len(script)))
    assert any(e["round"] == len(script) and e["data"].get("reason") == "no_tool_call" for e in events)
    log = [json.loads(line) for line in (root / platform / "actions.jsonl").read_text(
        encoding="utf-8").splitlines()]
    explicit = [entry for entry in log if "action_type" in entry and entry["round"] > 0]
    assert len(explicit) == len(turns)
    database = (root / f"{platform}_simulation.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(database, uri=True)) as db:
        assert _state(db) == snapshots[len(script), "exposure"]
        assert db.execute("SELECT rowid,user_id,action FROM trace ORDER BY rowid").fetchall() == [
            (e["native_id"], e["actor_id"], e["action"].lower() or "sign_up")
            for e in events if e["native_id"] is not None]
    return SimpleNamespace(platform=platform, events=events, states=snapshots, log=explicit,
                           contexts=contexts, database=database,
                           effective=settings["recommendations"][platform]["resolved"])


def _graph_edges(event):
    """Exercise actual journal admission and in-memory projection, without a server."""
    _validate(SimpleNamespace(platforms=(event["platform"],), source_run_id=None), event)
    scope = KnowledgeScope(workspace_id=UUID(int=1), project_id=UUID(int=2), graph_id=UUID(int=3),
                           run_id=UUID(int=4), layer=Layer.simulation)
    origin = graph.Origin(scope, 1, "a"*64, "b"*64, "c"*64, "d"*64, "e"*64, None, None)
    entry = _event(origin, event, event["native_id"], datetime(2026, 6, 10, tzinfo=UTC), 0)
    fingerprint = origin.fingerprint(entry, UUID(int=5), UUID(int=6))
    projection = graph.projection(origin, entry, fingerprint, UUID(int=7))

    def endpoint(index):
        node = projection.nodes[index]
        label, = set(node["labels"]) - {"Entity"}
        return label, node["props"].get("native_id")

    return [(endpoint(edge["start"]), edge["props"]["name"], endpoint(edge["end"]))
            for edge in projection.edges if edge["kind"] == "RELATES_TO"]


def _check_effect(action, args, data, before, after, following, saved):
    actor = ("NativeActor", 1)
    if action in _READS or action == "do_nothing":
        assert before == after
        if action.startswith("search_"):
            assert data["query"] == saved["query"] == args["query"]
            assert data["search_policy"] == "literal_public_v1"
        if action == "search_user":
            assert data["user_ids"] == saved["user_ids"] == [0]
        elif action in _READS:
            assert data["post_ids"] == saved["post_ids"]
            if action == "trend":
                # OASIS ranks by raw likes. Post 2 also has a dislike, so
                # ranking by net score would tie it with the decoy.
                assert (data["window_days"], data["top_k"]) == (7, 1)
                assert [(p["post_id"], p["num_likes"], p["num_dislikes"])
                        for p in before["post"]] == [(1, 0, 0), (2, 1, 1)]
                assert data["post_ids"] == [2]
            elif action == "search_posts":
                assert data["post_ids"] == [2]
            else:
                assert action == "refresh" and sorted(data["post_ids"]) == [1, 2]
            assert data["comment_ids"] == saved["comment_ids"] == [1]
        else:
            assert saved == {}
        label = "NativeDecision" if action == "do_nothing" else "NativeObservation"
        return [(actor, "RECORDED_ACTIVITY", (label, None))]

    if action in ("follow", "mute"):
        target = "followee_id" if action == "follow" else "mutee_id"
        assert data[target] == saved[target] == args[target] == 0
        assert not before[action]
        row, = after[action]
        assert row[target] == 0 and row[action + "_id"] == data[action + "_id"]
        if action == "follow":
            assert row["follower_id"] == 1 and following["followed_ids"] == [0]
            for index, field in ((1, "num_followings"), (0, "num_followers")):
                assert (before["user"][index][field], after["user"][index][field]) == (0, 1)
        else:
            assert row["muter_id"] == 1 and following["muted_ids"] == [0]
            assert following["post_ids"] == [3] and following["comment_ids"] == []
        return [(actor, "FOLLOWS" if action == "follow" else "MUTES", ("NativeActor", 0))]

    if action in _VOTES:
        table, vote, counter = _VOTES[action]
        key = table + "_id"
        target = args[key]
        assert data[key] == saved[key] == target
        assert not before[vote]
        row, = after[vote]
        assert (row["user_id"], row[key], row[vote + "_id"]) == (1, target, data[vote + "_id"])
        assert before[table][target - 1][counter] == data["counter_before"] == 0
        assert after[table][target - 1][counter] == data["counter_after"] == 1
        verb = "LIKED" if action.startswith("like_") else "DISLIKED"
        if table == "post":
            return [(actor, verb, ("NativePost", target))]
        assert data["post_id"] == saved["post_id"] == 2
        return [(actor, verb, ("NativeComment", 1)), (("NativeComment", 1), "COMMENT_ON", ("NativePost", 2))]

    table = "comment" if action == "create_comment" else "post"
    assert len(after[table]) == len(before[table]) + 1
    row = after[table][-1]
    assert row["user_id"] == 1
    if action == "create_comment":
        assert row["comment_id"] == data["comment_id"] == saved["comment_id"] == 1
        assert row["post_id"] == data["post_id"] == saved["post_id"] == args["post_id"] == 2
        assert row["content"] == data["content"] == saved["content"] == args["content"]
        assert 1 in following["comment_ids"]
        return [(actor, "AUTHORED", ("NativeComment", 1)), (("NativeComment", 1), "COMMENT_ON", ("NativePost", 2))]
    post = ("NativePost", row["post_id"])
    if action == "create_post":
        assert row["post_id"] == data["post_id"] == saved["post_id"]
        assert row["content"] == data["content"] == saved["content"] == args["content"]
        return [(actor, "AUTHORED", post)]
    assert action in ("repost", "quote_post")
    assert row["post_id"] == data["new_post_id"] == saved["new_post_id"]
    assert row["original_post_id"] == data["original_post_id"] == saved["original_post_id"] == 1
    assert row["quote_content"] == saved.get("quote_content") == args.get("quote_content")
    assert before["post"][0]["num_shares"] == data["counter_before"]
    assert after["post"][0]["num_shares"] == data["counter_after"] == data["counter_before"] + 1
    return [(actor, "AUTHORED", post), (post, "REPOSTS" if action == "repost" else "QUOTES", ("NativePost", 1))]


@pytest.mark.parametrize("run,action", [
    (platform, name) for platform, turns in _TURNS.items() for name in turns
], indirect=["run"], scope="module")
def test_scripted_native_action_and_reopened_witness(run, action):
    platform = run.platform
    args = _TURNS[platform][action]
    number = list(_TURNS[platform]).index(action) + 1
    events = [e for e in run.events if e["round"] == number and e["actor_id"] == 1]
    selected, = [e for e in events if e["kind"] == "selection"]
    exposure, = [e for e in events if e["kind"] == "exposure"]
    event, = [e for e in events if e["kind"] == "action"]
    following, = [e["data"] for e in run.events if e["round"] == number + 1 and e["kind"] == "exposure"]
    assert selected["outcome"] == "selected" and exposure["data"]["origin"] == "automatic"
    assert exposure["data"]["recommendation_limit"] == run.effective["refresh_rec_post_count"]
    assert exposure["native_id"] < event["native_id"] and event["action"] == action.upper()
    assert event["simulated_minutes"] == (number - 1) * 60
    assert event["outcome"] == ("observed" if action in _READS else
                                "abstained" if action == "do_nothing" else "committed")
    data = event["data"]
    assert data["origin"] == "explicit" and data["call_index"] == 1
    if "post_id" in args:
        assert data["requested_post_id"] == args["post_id"]
        witness, = [e for e in run.events if e["native_id"] == data["visibility_trace_id"]]
        assert witness["actor_id"] == 1 and witness["native_id"] < event["native_id"]
        assert args["post_id"] in witness["data"]["post_ids"]
    assert run.contexts[number] == (0, int(number >= list(_TURNS[platform]).index("follow") + 1))
    before, after = run.states[number, "exposure"], run.states[number, "action"]
    assert after == run.states[number + 1, "exposure"]
    saved, = [row for row in run.log if row["round"] == number]
    assert (saved["agent_id"], saved["action_type"], saved["success"]) == (1, action.upper(), True)
    expected = _check_effect(action, args, data, before, after, following, saved["action_args"])
    assert _graph_edges(event) == expected

    with closing(sqlite3.connect(run.database, uri=True)) as db:
        actor, name, stamp, raw = db.execute(
            "SELECT user_id,action,created_at,info FROM trace WHERE rowid=?", (event["native_id"],)).fetchone()
        assert (actor, name, str(stamp)) == (1, action, data["native_clock"])
        info = json.loads(raw)
        if action in ("trend", "refresh"):
            assert [p["post_id"] for p in info["posts"]] == data["post_ids"]
        elif action in ("search_posts", "search_user"):
            assert info["outcome"] == "observed" and info["query"] == args["query"]
            for key in ("post_ids", "comment_ids", "user_ids"):
                if key in data:
                    assert info[key] == data[key]
        elif action == "do_nothing":
            assert info == {}
        clock = {"tick": stamp} if platform == "twitter" else {"at": stamp}
        account = _actions(db, 1, platform, event["native_id"], clock, {})
        assert (account[-1]["row"], account[-1]["action"]) == (event["native_id"], action)
        assert all(row["row"] <= event["native_id"] for row in account)
        assert all(row["row"] != event["native_id"]
                   for row in _actions(db, 0, platform, event["native_id"], clock, {}))
