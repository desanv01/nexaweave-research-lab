"""Offline native boundary fixtures. Installed paired execution is a separate witness."""
import asyncio
from copy import deepcopy
import json
import sqlite3
from types import SimpleNamespace

import pytest

from app.services.native_dynamic_bridge import DynamicBridge, transform_content
from scripts.action_logger import PlatformActionLogger


def _config(**overrides):
    policy = dict(enabled=True, direction="both", actors=None, delay_rounds=1,
                  max_per_round=2, max_hops=2, transform="verbatim",
                  events=["CREATE_POST", "CREATE_COMMENT", "QUOTE_POST", "REPOST"])
    policy.update(overrides)
    return dict(dynamic_bridge=policy, agent_configs=[{"agent_id": 0}, {"agent_id": 1}],
                time_config=dict(total_simulation_hours=8, minutes_per_round=60))


class _Platform:
    def __init__(self, name, root):
        self.name = name
        self.logger = PlatformActionLogger(name, str(root))
        self.profiles = [{"username": f"{name}_{i}"} for i in range(2)]
        self.db = sqlite3.connect(":memory:")
        self.db.executescript("""
            CREATE TABLE user(user_id INTEGER PRIMARY KEY, agent_id INTEGER, name TEXT);
            CREATE TABLE post(post_id INTEGER PRIMARY KEY, user_id INTEGER, content TEXT DEFAULT '',
                              original_post_id INTEGER, quote_content TEXT);
            CREATE TABLE comment(comment_id INTEGER PRIMARY KEY, user_id INTEGER, post_id INTEGER, content TEXT);
            CREATE TABLE trace(user_id INTEGER, action TEXT, info TEXT);
        """)
        self.db.executemany("INSERT INTO user VALUES (?,?,?)",
                            [(i, i, p["username"]) for i, p in enumerate(self.profiles)])
        self.db.commit()
        self.calls = []
        self.mode = "success"
        self.cursor = 0
        graph = SimpleNamespace(get_agent=self.actor)
        env = SimpleNamespace(platform_type=SimpleNamespace(value=name), platform=self, agent_graph=graph)
        self.result = SimpleNamespace(env=env, agent_graph=graph)

    def actor(self, actor_id):
        async def perform(action, *, content):
            assert action == "create_post"
            self.calls.append((actor_id, content))
            post_id = self.post(actor_id, content)
            if self.mode == "cancel":
                raise asyncio.CancelledError()
            if self.mode == "bad_trace":
                self.db.execute("UPDATE trace SET info = '{}' WHERE rowid = (SELECT MAX(rowid) FROM trace)")
                self.db.commit()
            if self.mode == "extra":
                self.trace(actor_id, "do_nothing")
            return {"success": True, "post_id": True if self.mode == "bool_id" else post_id}

        return SimpleNamespace(social_agent_id=actor_id, perform_action_by_data=perform,
                               user_info=SimpleNamespace(name=self.profiles[actor_id]["username"]))

    def trace(self, actor, action, **info):
        row = self.db.execute("INSERT INTO trace VALUES (?,?,?)", (actor, action, json.dumps(info)))
        self.db.commit()
        return row.lastrowid

    def post(self, actor, text):
        row = self.db.execute("INSERT INTO post(user_id, content) VALUES (?,?)", (actor, text))
        oid = row.lastrowid
        self.trace(actor, "create_post", post_id=oid, content=text)
        return oid

    def comment(self, actor, post, text):
        row = self.db.execute("INSERT INTO comment(user_id,post_id,content) VALUES (?,?,?)", (actor, post, text))
        self.trace(actor, "create_comment", content=text, comment_id=row.lastrowid)

    def derivative(self, actor, target, link, quote=None):
        content = "" if quote is None else self.db.execute(
            "SELECT content FROM post WHERE post_id=?", (link,)).fetchone()[0]
        oid = self.db.execute("INSERT INTO post(user_id,content,original_post_id,quote_content) "
                              "VALUES (?,?,?,?)", (actor, content, link, quote)).lastrowid
        if quote is None:
            self.trace(actor, "repost", reposted_id=target, new_post_id=oid)
        else:
            self.trace(actor, "quote_post", quoted_id=target, new_post_id=oid)
        return oid

    async def turn(self, bridge, number, act=None):
        self.logger.log_round_start(number, number - 1)
        prior, count = await bridge.before_round(self.name, self.result, number, self.cursor, self.logger, {})
        assert prior == self.cursor + count
        if act:
            act()
        self.cursor = self.db.execute("SELECT COALESCE(MAX(rowid),0) FROM trace").fetchone()[0]
        bridge.after_round(self.name, self.result, number, prior, self.cursor, self.logger)
        self.logger.log_round_end(number, count + self.cursor - prior)

    def rows(self):
        with open(self.logger.log_path, encoding="utf-8") as journal:
            return [json.loads(line) for line in journal]

    def records(self):
        return [row["transfer"] for row in self.rows() if row.get("event_type") == "propagation"]


@pytest.fixture
def pair(tmp_path):
    twitter, reddit = (_Platform(p, tmp_path) for p in ("twitter", "reddit"))
    profiles = {item.name: item.profiles for item in (twitter, reddit)}

    def make(config, **options):
        return DynamicBridge(config, profiles, tmp_path, max_rounds=3, **options)

    try:
        yield twitter, reddit, make
    finally:
        twitter.db.close()
        reddit.db.close()


def test_common_cuts_restore_identity_hops_feed_and_exclusions(pair):
    from app.services.native_paired_checkpoint_bundle import _validate_state, paired_checkpoint_plan

    twitter, reddit, make = pair
    config = _config(max_per_round=1)
    config["paired_checkpoint_round"] = 2
    assert paired_checkpoint_plan(config, 3) == (2, (0, 1))
    original = "雨 and rain.\nSecond sentence."

    async def run():
        live = make(config)
        await twitter.turn(live, 1, lambda: (twitter.post(1, original), twitter.post(1, original)))
        with pytest.raises(ValueError):
            live.snapshot()
        await reddit.turn(live, 1, lambda: reddit.post(0, "independent"))
        assert twitter.calls == reddit.calls == []
        first, overflow = twitter.records()
        assert first["status"] == "queued" and overflow["status"] == "quota"
        assert first["id"] != overflow["id"] and first["id"] == first["root"]
        saved = json.loads(json.dumps(live.snapshot()))
        assert len(saved["queue"]) == 2
        for field, bad in (("queue", []), ("completed_round", True), ("horizon", 4)):
            with pytest.raises(ValueError):
                make(config, snapshot=dict(saved, **{field: bad}), completed_round=1)
        restored = make(config, snapshot=saved, completed_round=1)
        restored.validate_restored({"twitter": twitter.result, "reddit": reddit.result})
        assert restored.snapshot() == saved
        saved["queue"].clear()

        def twitter_actions():
            assert twitter.calls == [(0, "independent")]
            share = twitter.derivative(1, 3, 3)
            twitter.derivative(0, share, 3)  # A second share still resolves to the incoming root.
            twitter.derivative(1, 3, 3, "New quote")

        def reddit_actions():
            assert reddit.calls == [(1, original)]
            reddit.trace(0, "refresh", posts=[{"post_id": 1, "content": "PRIVATE FEED"},
                                              {"post_id": 2}, {"post_id": 2}])
            reddit.comment(0, 2, "New reply")

        await twitter.turn(restored, 2, twitter_actions)
        await reddit.turn(restored, 2, reddit_actions)
        echo, second_share, quoted = twitter.records()[2:]
        assert echo["status"] == "echo" and echo["original"] == "independent"
        assert second_share["status"] == "echo" and second_share["parent"] == echo["parent"]
        assert quoted["original"] == "New quote" and quoted["source_object_id"] == 6
        assert quoted["parent"] == reddit.records()[0]["id"]
        reply = reddit.records()[1]
        assert reply["source_object_id"] == 1 and reply["parent"] == reply["root"] == first["id"]
        assert reply["hop"] == 2 and reply["status"] == "queued"
        rows = reddit.rows()
        delivered, = [r for r in rows if r.get("action_type") == "CREATE_POST"]
        assert json.loads(delivered["result"]) == {"success": True, "post_id": 2}
        assert delivered["action_args"] == dict(content=original, propagation=dict(
            first, status="delivered", post_id=2, trace_id=2, delivery_round=2))
        assert [r for r in rows if r.get("event_type") == "propagation_feed"] == [
            dict(event_type="propagation_feed", round=2, agent_id=0, trace_id=3, post_ids=[2])]
        assert "PRIVATE FEED" not in json.dumps(rows)
        late = restored.snapshot()
        anchors = dict(dynamic_bridge=config["dynamic_bridge"], round_limit=3)
        state = dict(random=[], platforms={"twitter": {}, "reddit": {}}, dynamic_bridge=late)
        _validate_state(anchors, 2, state)
        with pytest.raises(ValueError):
            _validate_state(anchors, 1, state)
        with pytest.raises(ValueError):
            _validate_state(dict(anchors, round_limit=4), 2, state)
        resumed = make(config, snapshot=late, completed_round=2)
        resumed.validate_restored({"twitter": twitter.result, "reddit": reddit.result})
        assert resumed.snapshot() == late and len(late["queue"]) == 2
        await twitter.turn(resumed, 3, lambda: twitter.derivative(1, 7, 7, "third hop"))
        await reddit.turn(resumed, 3, lambda: reddit.post(0, "too late"))
        assert twitter.calls == [(0, "independent"), (0, "New reply")]
        assert reddit.calls == [(1, original), (1, "New quote")]
        assert twitter.records()[-1]["status"] == "hop_limit"
        assert twitter.records()[-1]["root"] == first["id"]
        assert reddit.records()[-1]["status"] == "horizon"
        assert resumed.snapshot()["queue"] == []

    asyncio.run(run())


@pytest.mark.parametrize("enabled", [False, True])
def test_one_direction_filters_flattened_native_ids_and_delay(pair, enabled):
    twitter, reddit, make = pair
    live = make(_config(enabled=enabled, direction="twitter_to_reddit", actors=[1],
                        events=["QUOTE_POST", "REPOST"], delay_rounds=2, transform="quote"))

    def generate():
        target = twitter.post(0, "Original")
        first = twitter.derivative(0, target, target)
        twitter.derivative(1, first, target)  # OASIS stores the root, not first.
        twitter.derivative(1, first, target, "My view")
        twitter.post(1, "Filtered kind")

    async def run():
        await twitter.turn(live, 1, generate)
        await reddit.turn(live, 1, lambda: reddit.post(1, "Other direction"))
        await twitter.turn(live, 2)
        await reddit.turn(live, 2)
        assert twitter.calls == reddit.calls == []
        await twitter.turn(live, 3)
        await reddit.turn(live, 3)
        assert twitter.calls == [] and reddit.records() == []
        if enabled:
            assert [r["source_object_id"] for r in twitter.records()] == [3, 4]
            assert reddit.calls == [(1, "[via twitter by 1]\nOriginal"), (1, "[via twitter by 1]\nMy view")]
        else:
            assert reddit.calls == twitter.records() == []

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["cancel", "bad_trace", "extra", "bool_id", "wrong_actor"])
def test_no_replay_or_fabricated_delivery_after_uncertain_write(pair, mode):
    twitter, reddit, make = pair
    live = make(_config())

    async def run():
        await twitter.turn(live, 1, lambda: twitter.post(1, "transfer"))
        await reddit.turn(live, 1)
        await twitter.turn(live, 2)
        reddit.mode = mode
        if mode == "wrong_actor":
            reddit.db.execute("UPDATE user SET agent_id=0 WHERE user_id=1")
            reddit.db.commit()
        with pytest.raises(asyncio.CancelledError if mode == "cancel" else ValueError):
            await reddit.turn(live, 2)
        with pytest.raises(ValueError):
            await reddit.turn(live, 2)
        with pytest.raises(ValueError):
            live.snapshot()
        assert reddit.calls == ([] if mode == "wrong_actor" else [(1, "transfer")])
        assert not any("action_type" in row for row in reddit.rows())

    asyncio.run(run())


@pytest.mark.parametrize("source", ["twitter", "reddit"])
def test_restore_refuses_changed_native_source_before_next_turn(pair, source):
    twitter, reddit, make = pair
    config = _config()

    async def run():
        live = make(config)
        await twitter.turn(live, 1, lambda: twitter.post(1, "retained"))
        await reddit.turn(live, 1, lambda: reddit.post(1, "retained"))
        saved = deepcopy(live.snapshot())
        db = (twitter if source == "twitter" else reddit).db
        db.execute("UPDATE post SET content='changed'")
        db.commit()
        restored = make(config, snapshot=saved, completed_round=1)
        with pytest.raises(ValueError):
            restored.validate_restored({"twitter": twitter.result, "reddit": reddit.result})
        with pytest.raises(ValueError):
            await twitter.turn(restored, 2)
        assert twitter.calls == reddit.calls == []

    asyncio.run(run())


def test_incompatible_seed_controls_and_unverified_trigger_refused(pair):
    from app.services.native_paired_checkpoint_bundle import paired_checkpoint_plan

    twitter, reddit, make = pair
    legacy = _config()
    assert paired_checkpoint_plan(legacy, 3) == (1, (0, 1))
    assert "paired_checkpoint_round" not in legacy
    largest = dict(legacy, agent_configs=[{"agent_id": index} for index in range(8)],
                   paired_checkpoint_round=23,
                   time_config={"total_simulation_hours": 24, "minutes_per_round": 60})
    assert paired_checkpoint_plan(largest, 24) == (23, tuple(range(8)))
    for changes in (dict(paired_checkpoint_round=True), dict(paired_checkpoint_round=24),
                    dict(execution_controls={}), dict(agent_configs=[{"agent_id": 0}, {"agent_id": 2}]),
                    dict(agent_configs=largest["agent_configs"] + [{"agent_id": 8}]),
                    dict(time_config={"total_simulation_hours": 23, "minutes_per_round": 60})):
        with pytest.raises(ValueError):
            paired_checkpoint_plan(dict(largest, **changes), 24)
    for key in ("information_bridge", "twitter_to_reddit_seed_index"):
        with pytest.raises(ValueError):
            make(dict(_config(), **{key: 0}))
        with pytest.raises(ValueError):
            paired_checkpoint_plan(dict(legacy, **{key: 0}), 3)

    def bad_share():
        twitter.post(0, "One")
        twitter.post(1, "Two")
        twitter.derivative(0, 1, 2)

    async def run():
        live = make(_config())
        with pytest.raises(ValueError):
            await twitter.turn(live, 1, bad_share)
        with pytest.raises(ValueError):
            live.snapshot()
        assert not twitter.records() and not reddit.calls

    asyncio.run(run())


def test_reaction_targets_are_observable_even_without_forwarding(pair):
    from scripts.native_seed_posts import bind_transfer_target
    _, platform, _ = pair
    original = platform.post(0, 'arrived')
    platform.comment(1, original, 'reply')
    repost = platform.derivative(1, original, original)
    for kind, args, target in [('CREATE_COMMENT', {'comment_id': 1}, 'post_id'),
                               ('REPOST', {'new_post_id': repost}, 'reposted_id')]:
        bind_transfer_target(platform.result.env, dict(action_type=kind, agent_id=1, action_args=args))
        assert args[target] == original


def test_transforms_are_deterministic_and_explicit():
    text = "In order to help, wait.\nKeep this."
    assert transform_content("verbatim", "reddit", 0, text) == text
    assert transform_content("summary", "reddit", 0, text) == "In order to help, wait."
    assert transform_content("summary", "reddit", 0, "雨。天晴。") == "雨。"
    assert transform_content("paraphrase", "reddit", 0, text) == "[Rule-based paraphrase]\nTo help, wait.\nKeep this."
    commentary = transform_content("commentary", "reddit", 0, text)
    assert commentary.startswith("[Simulated commentary on reddit actor 0]") and commentary.endswith("\n" + text)
    with pytest.raises(ValueError):
        transform_content("unknown", "reddit", 0, text)
