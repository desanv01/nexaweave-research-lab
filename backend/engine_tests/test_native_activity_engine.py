"""Controlled CAMEL decisions through the ordinary prepared session and native writer."""
from contextlib import closing
from copy import deepcopy
import json
import re
import sqlite3

import pytest

from app.services import activity_channel
from app.services.native_simulation import NativeSimulationSession
from test_native_prepared_workflow import _offline_model, _prepared


_COMMON = [
    ("like_post", {"post_id": 1}),
    ("follow", {"followee_id": 0}),
    ("create_post", {"content": "Later library hours"}),
]
_TURNS = {
    "twitter": [
        _COMMON + [("repost", {"post_id": 1})],
        [("quote_post", {"post_id": 1, "quote_content": "Library response"})],
        [("like_post", {"post_id": 1}), ("follow", {"followee_id": 1}),
         ("repost", {"post_id": 9999})],
        [("do_nothing", {})],
    ],
    "reddit": [
        _COMMON + [("dislike_post", {"post_id": 1}),
                   ("create_comment", {"post_id": 1, "content": "Which days?"})],
        [("like_comment", {"comment_id": 1}), ("dislike_comment", {"comment_id": 1}),
         ("search_user", {"query": "actor0"}), ("trend", {}), ("refresh", {})],
        [("mute", {"mutee_id": 0}), ("search_posts", {"query": "%_"}),
         ("search_user", {"query": "no-such-account"})],
        [("search_posts", {"query": "initial event"}), ("do_nothing", {}),
         ("mute", {"mutee_id": 0}), ("like_comment", {"comment_id": 9999})],
    ],
}


def _controlled(turns, contexts=None):
    model = _offline_model()
    scripted = iter(turns)

    def reply(messages, response_format=None, tools=None):
        response = model._response(tools)
        if tools:
            if contexts is not None:
                newest = next(item["content"] for item in reversed(messages) if item["role"] == "user")
                counts = re.search(r"I have (\d+) followers?\.\nI follow (\d+) accounts?\.", newest)
                contexts.append(tuple(map(int, counts.groups())) if counts else None)
            choice = response.choices[0]
            prototype, = choice.message.tool_calls
            calls = []
            for index, (action, args) in enumerate(next(scripted)):
                call = deepcopy(prototype)
                call.id = f"native-{model.calls}-{index}"
                call.function.name = action
                call.function.arguments = json.dumps(args)
                calls.append(call)
            choice.message.tool_calls = calls or None
            if not calls:
                choice.finish_reason = "stop"
                choice.message.content = "No tool requested."
        return response

    async def reply_async(messages, response_format=None, tools=None):
        return reply(messages, response_format, tools)

    model._run, model._arun = reply, reply_async
    return model


def _run(tmp_path, monkeypatch, planned, session=NativeSimulationSession, *, contexts=None, initial=None):
    monkeypatch.chdir(tmp_path)
    root = _prepared(tmp_path)
    events = []
    monkeypatch.setattr(activity_channel, "publish", events.append)
    config = json.loads((root / "simulation_config.json").read_text(encoding="utf-8"))
    state = json.loads((root / "state.json").read_text(encoding="utf-8"))
    rounds = max(map(len, planned.values()))
    config["time_config"]["total_simulation_hours"] = rounds
    config["agent_configs"][0]["active_hours"] = [23]
    config["agent_configs"][1]["active_hours"] = list(range(rounds))
    if initial is not None:
        config["execution_controls"] = {"schema_version": 1, "initial_follows": initial}
    for name in set(_TURNS) - set(planned):
        del config[name + "_config"]
        state["enable_" + name] = False
    for name, data in (("simulation_config", config), ("state", state)):
        (root / (name + ".json")).write_text(json.dumps(data), encoding="utf-8")
    with session(root, graph_id="graph-fixture", simulation_id="sim-fixture",
                 models={p: _controlled(turns, contexts[p] if contexts is not None else None)
                         for p, turns in planned.items()},
                 seed=19, max_rounds=rounds, timeout_seconds=120):
        pass
    return root, events


@pytest.mark.parametrize("platform", ["twitter", "reddit"])
@pytest.mark.parametrize("completed", [0, 1])
def test_shutdown_logs_only_completed_rounds(tmp_path, monkeypatch, platform, completed):
    from scripts import run_parallel_simulation as native

    class StopAfter:
        remaining = completed

        def is_set(self):
            self.remaining -= 1
            return self.remaining < 0

    monkeypatch.setattr(native, "_shutdown_event", StopAfter())
    root, _ = _run(tmp_path, monkeypatch, {platform: [[("do_nothing", {})]] * 3})
    records = [json.loads(line) for line in
               (root / platform / "actions.jsonl").read_text(encoding="utf-8").splitlines()]
    assert records[0]["total_rounds"] == 3
    assert [r["round"] for r in records if r.get("event_type") == "round_end"] == list(range(completed + 1))
    assert records[-1]["event_type"] == "simulation_end"
    assert records[-1]["total_rounds"] == completed


@pytest.mark.parametrize("platforms", [("twitter",), ("reddit",), ("twitter", "reddit")])
def test_native_actor_decisions_reconcile_with_independent_rows(tmp_path, monkeypatch, platforms):
    contexts = {p: [] for p in platforms}
    root, events = _run(tmp_path, monkeypatch, {p: _TURNS[p] for p in platforms}, contexts=contexts)
    assert set(event["platform"] for event in events) == set(platforms)
    assert "Synthetic description" not in json.dumps(events)
    assert "Synthetic persona" not in json.dumps(events)
    for platform in platforms:
        observed = [event for event in events if event["platform"] == platform]
        actions = [event for event in observed if event["kind"] == "action"]
        feeds = [event["data"] for event in observed if event["kind"] == "exposure"]
        assert len(feeds) == 4
        assert feeds[0]["post_ids"] == [1] and feeds[1]["followed_ids"] == [0]
        assert contexts[platform] == [(0, 0), (0, 1), (0, 1), (0, 1)]
        assert [(feed["context_num_followers"], feed["context_num_followings"])
                for feed in feeds] == contexts[platform]
        assert all(feed["origin"] == "automatic" for feed in feeds)
        assert all(event["actor_id"] == 1 and event["data"]["origin"] == "explicit" for event in actions)
        assert [e["round"] for e in observed if e["kind"] == "round_end"] == list(range(5))
        assert [e["simulated_minutes"] for e in observed if e["outcome"] == "ineligible"] == [0, 60, 120, 180]
        for index, turn in enumerate(_TURNS[platform], 1):
            actual = [e for e in actions if e["round"] == index]
            assert sorted(e["action"] for e in actual) == sorted(name.upper() for name, _ in turn)
            assert [e["data"]["call_index"] for e in actual] == list(range(1, len(turn) + 1))
        successful = {e["action"]: e["data"] for e in actions
                      if e["outcome"] in ("committed", "observed", "abstained")}
        assert len(successful) == (6 if platform == "twitter" else 13)
        assert successful["FOLLOW"]["followee_id"] == 0
        assert successful["LIKE_POST"]["counter_after"] == 1
        assert [e["outcome"] for e in actions if e["action"] == "DO_NOTHING"] == ["abstained"]
        assert {e["data"]["reason"] for e in actions if e["outcome"] == "rejected"} >= (
            {"self_relationship", "duplicate", "missing_post"} if platform == "twitter"
            else {"duplicate", "missing_comment"})
        with closing(sqlite3.connect(root / f"{platform}_simulation.db")) as db:
            rows = db.execute("SELECT rowid,user_id,action FROM trace ORDER BY rowid").fetchall()
            assert [(e["native_id"], e["actor_id"], e["action"].lower() or "sign_up")
                    for e in observed if e["native_id"] is not None] == rows
            assert db.execute("SELECT follower_id,followee_id FROM follow").fetchall() == [(1, 0)]
            if platform == "twitter":
                assert successful["REPOST"]["original_post_id"] == successful["QUOTE_POST"]["original_post_id"] == 1
                assert db.execute("SELECT num_likes,num_shares FROM post WHERE post_id=1").fetchone() == (1, 2)
                assert db.execute("SELECT user_id,quote_content FROM post WHERE post_id=?",
                                  (successful["QUOTE_POST"]["new_post_id"],)).fetchone() == (1, "Library response")
            else:
                assert successful["MUTE"]["mutee_id"] == 0
                assert successful["SEARCH_USER"]["user_ids"] == [0]
                assert successful["SEARCH_POSTS"]["post_ids"] == [1]
                assert successful["REFRESH"]["comment_ids"] == [1]
                assert successful["CREATE_COMMENT"]["post_id"] == 1
                assert feeds[-1]["muted_ids"] == [0] and feeds[-1]["post_ids"] == [2]
                assert db.execute("SELECT num_likes,num_dislikes FROM post WHERE post_id=1").fetchone() == (1, 1)
                assert db.execute("SELECT user_id,post_id,num_likes,num_dislikes FROM comment").fetchall() == [(1, 1, 1, 1)]
                assert {e["action"] for e in actions if e["outcome"] == "empty"} == {"SEARCH_POSTS", "SEARCH_USER"}
                legacy = [json.loads(line) for line in (root / platform / "actions.jsonl").read_text(
                    encoding="utf-8").splitlines()]
                assert sum(e.get("result") == "empty" and not e["success"] for e in legacy) == 2
                assert sum(e.get("action_type") == "REFRESH" for e in legacy) == 1


def test_owned_directional_counts_are_distinct_in_paired_actor_context(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from oasis.social_agent import agent_environment

    ambient = []

    def forbidden():
        ambient.append(True)
        raise RuntimeError("ambient database")

    monkeypatch.setattr(agent_environment, "get_db_path", forbidden)
    contexts = {"twitter": [], "reddit": []}
    initial = {"twitter": [{"follower_agent_id": 0, "followee_agent_id": 1}],
               "reddit": [{"follower_agent_id": 1, "followee_agent_id": 0}]}
    turns = {"twitter": [[("follow", {"followee_id": 0})], [("do_nothing", {})]],
             "reddit": [[("do_nothing", {})], [("do_nothing", {})]]}
    root, events = _run(tmp_path, monkeypatch, turns, contexts=contexts, initial=initial)
    assert ambient == []
    assert contexts == {"twitter": [(1, 0), (1, 1)], "reddit": [(0, 1), (0, 1)]}
    for platform, observed in contexts.items():
        feeds = [e["data"] for e in events if e["platform"] == platform and e["kind"] == "exposure"]
        assert [(feed["num_followers"], feed["num_followings"]) for feed in feeds] == observed
        assert [(feed["context_num_followers"], feed["context_num_followings"])
                for feed in feeds] == observed
        assert [feed["follower_ids"] for feed in feeds] == ([[0], [0]] if platform == "twitter" else [[], []])
        with closing(sqlite3.connect(root / f"{platform}_simulation.db")) as db:
            assert db.execute("SELECT num_followers,num_followings FROM user WHERE user_id=1").fetchone() == observed[-1]


@pytest.mark.parametrize("input_bytes", [65536, 1024])
def test_managed_context_budget_is_independent_of_reply_limit(tmp_path, monkeypatch, input_bytes):
    from app.services.native_launch_models import BoundedNativeModelFactory, ManagedHostedNativeBackend
    from app.services.native_metering import _flash_body

    monkeypatch.chdir(tmp_path)
    root = _prepared(tmp_path)
    for name in ("twitter_profiles.csv", "reddit_profiles.json"):
        path = root / name
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("Synthetic profile", "研究员" * 200)
                        .replace("Synthetic persona", "研究员" * 200), encoding="utf-8")
    events, requests = [], []
    monkeypatch.setattr(activity_channel, "publish", events.append)
    stub = _offline_model()

    class OfflineChannel:
        async def complete(self, raw, deadline):
            body = json.loads(raw)
            wire, _ = _flash_body(body, "native")
            requests.append((len(wire), body["max_tokens"]))
            from openai.types.completion_usage import CompletionUsage
            reply = stub._response(body["tools"])
            reply.usage = CompletionUsage(prompt_tokens=2000, completion_tokens=510, total_tokens=2510)
            reply.choices[0].message.tool_calls[0].function.arguments = json.dumps(
                {"content": "研究图书馆。" * 60}, ensure_ascii=False)
            return reply

    limits = dict(max_calls=8, max_input_bytes=input_bytes, max_output_tokens=1024, max_run_seconds=120)
    factory = BoundedNativeModelFactory(("twitter", "reddit"), limits,
        ManagedHostedNativeBackend("deepseek-flash", "e" * 64), mode="hosted", cooperative_transport=True)
    models = factory(channel=OfflineChannel())
    with NativeSimulationSession(root, graph_id="graph-fixture", simulation_id="sim-fixture",
                                 models=models, seed=19, max_rounds=1, timeout_seconds=120):
        pass
    turns = [(e["platform"], e["actor_id"]) for e in events
             if e["kind"] == "selection" and e["outcome"] == "selected"]
    assert len(turns) == 4
    assert not any(e["data"].get("reason") == "no_tool_call" for e in events)
    if input_bytes == 1024:
        assert not requests
        observed = [e for e in events if e["outcome"] == "failed"
                    and e["data"].get("reason") == "context_limit"]
    else:
        assert len(requests) == 4
        assert all(1024 < size <= input_bytes and output == 1024 for size, output in requests)
        observed = [e for e in events if e["kind"] == "action" and e["outcome"] == "committed"]
    assert sorted((e["platform"], e["actor_id"]) for e in observed) == sorted(turns)


def test_interrupted_vote_is_rolled_back_and_no_tool_is_distinct(tmp_path, monkeypatch):
    class RejectVote(NativeSimulationSession):
        async def apply_initial_network(self, platform, env, action_logger, agent_names):
            env.platform.db.executescript(
                "CREATE TRIGGER vote_failure BEFORE INSERT ON 'like' BEGIN "
                "SELECT RAISE(FAIL,'private failure detail'); END;")
            return 0

    root, events = _run(tmp_path, monkeypatch, {"reddit": [[("like_post", {"post_id": 1})], []]}, RejectVote)
    assert any(e["action"] == "LIKE_POST" and e["outcome"] == "failed" for e in events)
    assert any(e["data"].get("reason") == "no_tool_call" for e in events)
    assert "private failure detail" not in json.dumps(events)
    with closing(sqlite3.connect(root / "reddit_simulation.db")) as db:
        assert db.execute("SELECT num_likes FROM post").fetchall() == [(0,)]
        assert db.execute("SELECT count(*) FROM 'like'").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM trace WHERE action='like_post'").fetchone() == (0,)


def test_ranked_feed_mute_precedes_ordering_and_search_stays_public(tmp_path, monkeypatch):
    seen = []

    class Ranked(NativeSimulationSession):
        def adopt(self, platform, result):
            super().adopt(platform, result)

            def rank(rows, data, actor):
                seen.append((actor, [item[0] for item in rows]))
                return list(reversed(rows))

            result.env.platform.rank_activity = rank

    turns = [[("create_post", {"content": "Another public item"})],
             [("mute", {"mutee_id": 0}), ("refresh", {})],
             [("search_posts", {"query": "initial event"})]]
    root, events = _run(tmp_path, monkeypatch, {"reddit": turns}, Ranked)
    assert seen == [(1, [1]), (1, [1, 2]), (1, [2]), (1, [2])]
    assert [e["data"]["post_ids"] for e in events if e["action"] == "REFRESH"] == [
        [1], [2, 1], [2], [2]]
    assert [e["data"]["post_ids"] for e in events if e["action"] == "SEARCH_POSTS"] == [[1]]
    with closing(sqlite3.connect(root / "reddit_simulation.db")) as db:
        actual = [json.loads(raw)["posts"] for raw, in db.execute(
            "SELECT info FROM trace WHERE action='refresh' ORDER BY rowid")]
        assert [[item["post_id"] for item in page] for page in actual] == [[1], [2, 1], [2], [2]]


def test_lost_tool_reply_keeps_one_verified_effect(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from oasis.social_agent.agent_action import SocialAction

    original = SocialAction.perform_action

    async def lose_reply(self, message, type):
        result = await original(self, message, type)
        if self.agent_id == 1 and type == "create_post":
            raise TimeoutError("private tool response")
        return result

    monkeypatch.setattr(SocialAction, "perform_action", lose_reply)
    root, events = _run(tmp_path, monkeypatch, {"twitter": [[("create_post", {"content": "Only once"})]]})
    assert [e["outcome"] for e in events if e["actor_id"] == 1 and e["action"] == "CREATE_POST"] == [
        "committed", "uncertain"]
    assert "private tool response" not in json.dumps(events)
    with closing(sqlite3.connect(root / "twitter_simulation.db")) as db:
        assert db.execute("SELECT user_id,content FROM post WHERE user_id=1").fetchall() == [(1, "Only once")]
