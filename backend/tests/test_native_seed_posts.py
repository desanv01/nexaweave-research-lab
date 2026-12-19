"""Offline boundary cases. Native SDK proof lives in engine_tests separately."""
import asyncio
import json
import random
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexaweave_execution import native_seed_contracts
from nexaweave_execution.native_seed_contracts import validate_native_seed_plan
from scripts.native_seed_posts import NativeSeedError, apply_native_seed_posts


def _config(posts):
    return {"agent_configs": [{"agent_id": 0}, {"agent_id": 1}],
            "event_config": {"initial_posts": posts}}


def _post(actor=0, content="same 雨 🐟 <script>"):
    return {"poster_agent_id": actor, "content": content}


class Boundary:
    """Only the pure helper seam is mocked; these are not engine proofs."""
    def __init__(self, mode="success", fail_at=1):
        self.db = sqlite3.connect(":memory:")
        self.db.executescript(
            "CREATE TABLE post(post_id INTEGER PRIMARY KEY, user_id, content);"
            "CREATE TABLE trace(user_id, action, info);")
        self.calls = []
        self.refreshes = 0
        self.records = []
        self.mode = mode
        self.fail_at = fail_at
        self.clock = SimpleNamespace(time_step=0)
        self.env = SimpleNamespace(
            platform_type=SimpleNamespace(value="twitter"),
            platform=SimpleNamespace(db=self.db, sandbox_clock=self.clock,
                                     update_rec_table=self.refresh),
            agent_graph=SimpleNamespace(get_agent=self.actor))

    async def refresh(self):
        self.refreshes += 1
        assert self.calls == []

    def actor(self, actor_id):
        async def action(name, *, content):
            assert name == "create_post"
            self.calls.append((actor_id, content))
            mode = self.mode if len(self.calls) == self.fail_at else "success"
            if mode == "throw":
                raise RuntimeError("SECRET provider/path text")
            if mode == "cancel":
                raise asyncio.CancelledError()
            if mode == "failure":
                return {"success": False, "error": "SECRET provider/path text"}
            if mode == "malformed":
                return None
            cur = self.db.execute("INSERT INTO post(user_id,content) VALUES (?,?)",
                                  (actor_id, content))
            post_id = cur.lastrowid
            trace_content = "wrong" if mode == "wrong_trace" else content
            self.db.execute("INSERT INTO trace VALUES (?,?,?)", (
                actor_id, "create_post", json.dumps(
                    {"post_id": post_id, "content": trace_content})))
            if mode != "uncommitted":
                self.db.commit()
            if mode == "partial_failure":
                return {"success": False, "error": "SECRET"}
            if mode == "bool_id":
                return {"success": True, "post_id": True}
            if mode == "extra_response":
                return {"success": True, "post_id": post_id, "extra": "SECRET"}
            return {"success": True, "post_id": post_id}
        return SimpleNamespace(social_agent_id=actor_id, perform_action_by_data=action)

    def log_action(self, **record):
        if record["success"]:
            post_id = json.loads(record["result"])["post_id"]
            assert self.db.execute("SELECT COUNT(*) FROM post WHERE post_id=?",
                                   (post_id,)).fetchone()[0] == 1
            assert not self.db.in_transaction
        self.records.append(record)


@pytest.fixture
def boundary():
    item = Boundary()
    yield item
    item.db.close()


@pytest.mark.parametrize("bad", [
    {}, {"content": "missing actor"}, {"poster_agent_id": 0},
    _post(True), _post(-1), _post(2), _post(0, None), _post(0, 7),
    _post(0, "\ud800"), [],
])
def test_whole_batch_invalid_tail_has_no_effects(boundary, bad):
    with pytest.raises(ValueError, match="invalid native seed plan"):
        asyncio.run(apply_native_seed_posts(
            boundary.env, _config([_post(), bad]), "twitter", boundary))
    assert boundary.calls == [] and boundary.refreshes == 0
    assert boundary.records == [] and boundary.clock.time_step == 0


@pytest.mark.parametrize("actors", [None, [], [{"agent_id": True}],
                                   [{"agent_id": 1}], [{"agent_id": 0}, {"agent_id": 0}]])
def test_nonempty_plan_requires_exact_admitted_actor_ids(actors):
    config = _config([_post()])
    config["agent_configs"] = actors
    with pytest.raises(ValueError):
        validate_native_seed_plan(config)


@pytest.mark.parametrize("config", [{}, {"event_config": {}},
                                   {"event_config": {"initial_posts": []}}])
def test_empty_plan_keeps_minimal_binding_and_clock(boundary, config):
    boundary.db.execute("INSERT INTO trace VALUES (0,'follow','{}')")
    boundary.db.commit()
    result = asyncio.run(apply_native_seed_posts(boundary.env, config, "twitter"))
    assert result.successful_count == 0 and result.trace_cursor == 1
    assert boundary.refreshes == 0 and boundary.clock.time_step == 0


@pytest.mark.parametrize("logger", [True, False])
@pytest.mark.parametrize("platform", ["twitter", "reddit"])
def test_exact_interleaved_repeated_seeds_count_without_logger(boundary, logger, platform):
    boundary.env.platform_type.value = platform
    posts = [_post(0), _post(1, "其他\n"), _post(0), _post(1, "")]
    rng = random.getstate()
    result = asyncio.run(apply_native_seed_posts(
        boundary.env, _config(posts), platform, boundary if logger else None))
    assert boundary.calls == [(p["poster_agent_id"], p["content"]) for p in posts]
    assert result.successful_count == 4 and result.trace_cursor == 4
    assert boundary.refreshes == 1
    assert boundary.clock.time_step == (1 if platform == "twitter" else 0)
    assert random.getstate() == rng
    assert len(boundary.records) == (4 if logger else 0)
    if logger:
        assert [json.loads(r["result"])["post_id"] for r in boundary.records] == [1, 2, 3, 4]
        assert all(r["round_num"] == 0 and r["success"] is True for r in boundary.records)


@pytest.mark.parametrize("mode", ["failure", "partial_failure", "malformed", "throw",
                                  "bool_id", "extra_response", "wrong_trace", "uncommitted"])
def test_failed_or_unknown_seed_stops_no_retry_no_completion(boundary, mode):
    boundary.mode, boundary.fail_at = mode, 2
    with pytest.raises(NativeSeedError) as caught:
        asyncio.run(apply_native_seed_posts(
            boundary.env, _config([_post(0), _post(1), _post(0)]), "twitter", boundary))
    assert "SECRET" not in str(caught.value)
    assert len(boundary.calls) == 2 and boundary.refreshes == 1
    assert boundary.clock.time_step == 0
    assert len(boundary.records) == (2 if mode in ("failure", "partial_failure") else 1)
    assert boundary.records[0]["success"] is True
    if mode in ("failure", "partial_failure"):
        assert boundary.records[-1]["success"] is False
        assert boundary.records[-1]["result"] == "native_seed_response_failed"
    assert "SECRET" not in json.dumps(boundary.records)
    if mode == "partial_failure":
        assert boundary.db.execute("SELECT COUNT(*) FROM post").fetchone()[0] == 2


def test_cancelled_action_propagates_no_fabricated_record(boundary):
    boundary.mode = "cancel"
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(apply_native_seed_posts(
            boundary.env, _config([_post(), _post(1)]), "twitter", boundary))
    assert len(boundary.calls) == 1 and boundary.records == []
    assert boundary.clock.time_step == 0


def test_platform_mismatch_precedes_effects(boundary):
    with pytest.raises(NativeSeedError, match="native_seed_platform_mismatch"):
        asyncio.run(apply_native_seed_posts(boundary.env, _config([_post()]), "reddit"))
    assert boundary.calls == [] and boundary.refreshes == 0


def test_missing_actual_actor_refuses_whole_batch(boundary):
    original = boundary.env.agent_graph.get_agent
    def missing(actor_id):
        if actor_id == 1:
            raise KeyError("private path")
        return original(actor_id)
    boundary.env.agent_graph.get_agent = missing
    with pytest.raises(NativeSeedError):
        asyncio.run(apply_native_seed_posts(
            boundary.env, _config([_post(), _post(1)]), "twitter"))
    assert boundary.calls == [] and boundary.refreshes == 0


def test_contract_snapshot_and_no_text_normalization():
    posts = [_post(0, "e\u0301"), _post(0, "é")]
    plan = validate_native_seed_plan(_config(posts))
    posts[0]["content"] = "changed"
    assert [p.content for p in plan] == ["e\u0301", "é"]


def _paired_seed_boundaries(twitter, reddit):
    platforms = ("twitter", "reddit")
    platforms_boundaries = dict(zip(platforms, (twitter, reddit), strict=True))
    profiles = {platform: [{"username": f"{platform}_{index}"} for index in range(2)] for platform in platforms}
    results = {platform: SimpleNamespace(env=item.env, agent_graph=item.env.agent_graph)
               for platform, item in platforms_boundaries.items()}
    for platform, item in platforms_boundaries.items():
        item.env.platform_type.value = platform
        item.db.execute("CREATE TABLE user(user_id INTEGER PRIMARY KEY, agent_id, name)")
        item.db.executemany("INSERT INTO user VALUES (?,?,?)",
                            [(index, index, profile["username"]) for index, profile in enumerate(profiles[platform])])
        item.db.commit()

        def owned_actor(index, *, native=item.actor, platform=platform):
            actor = native(index)
            actor.user_info = SimpleNamespace(name=profiles[platform][index]["username"])
            return actor

        item.env.agent_graph.get_agent = owned_actor
    return platforms, profiles, results


@pytest.mark.parametrize("destination", ["idle", "active", "uncertain"])
def test_owned_delayed_seed_is_projected_once_at_due_reddit_boundary(monkeypatch, boundary, destination):
    from scripts import run_parallel_simulation as runner
    from native_seed_posts import NativeSeedError as RunnerSeedError, owned_seed_bridge

    reddit = Boundary()
    platforms, profiles, results = _paired_seed_boundaries(boundary, reddit)
    if destination == "uncertain":
        reddit.mode, reddit.fail_at = "wrong_trace", 3
    posts = [_post(1, "earlier"), _post(0)]
    config = dict(_config(posts), twitter_to_reddit_seed_index=1,
                  twitter_to_reddit_seed_delay_rounds=1,
                  time_config={"total_simulation_hours": 4, "minutes_per_round": 120})

    async def refresh():
        reddit.refreshes += 1

    async def decisions(_):
        assert reddit.calls[-1] == (0, posts[1]["content"])
        assert reddit.records[-1]["action_args"]["seed_transfer"]["reddit_trace_id"] == 3
        reddit.records.append(("decisions",))

    def projected(_path, cursor, _names):
        assert cursor == 3
        return [], cursor

    reddit.env.platform.update_rec_table = refresh
    reddit.env.step = decisions
    reddit.log_round_start = lambda number, hour: reddit.records.append(("start", number, hour))
    reddit.log_round_end = lambda number, count: reddit.records.append(("end", number, count))
    monkeypatch.setattr(runner, "get_active_agents_for_round",
        lambda _env, _config, _hour, index, **_: [(0, "decider")] if index == 1 and destination == "active" else [])
    monkeypatch.setattr(runner, "LLMAction", object, raising=False)
    monkeypatch.setattr(runner, "fetch_new_actions_from_db", projected)

    async def run():
        with owned_seed_bridge(config, platforms, profiles, results) as bridge:
            with pytest.raises(ValueError):
                runner._validate_seed_delay(config, 1)
            assert boundary.calls == [] and reddit.calls == []
            runner._validate_seed_delay(config, 2)
            await runner.apply_native_seed_posts(boundary.env, config, "twitter", boundary)
            bridge.verify_source(results["twitter"])
            runner._validate_seed_delay(config, 2)
            initial = await runner.apply_native_seed_posts(reddit.env, config, "reddit", reddit)
            assert (initial.successful_count, initial.trace_cursor) == (2, 2)
            assert reddit.calls == [(1, "earlier"), (0, posts[1]["content"])]
            assert not any("seed_transfer" in record["action_args"] for record in reddit.records)
            prior = await runner.step_native_round("reddit", results["reddit"], config, None, reddit, {},
                                                   0, 120, initial.trace_cursor, initial.successful_count, 2)
            assert prior == (2, 2, False) and reddit.records[-1] == ("end", 1, 0)
            if destination == "uncertain":
                with pytest.raises(RunnerSeedError, match="native_seed_outcome_uncertain"):
                    await runner.step_native_round("reddit", results["reddit"], config, None, reddit, {},
                                                   1, 120, prior[0], prior[1], 2)
                assert reddit.records[4:] == [("start", 2, 2)]
                with pytest.raises(RunnerSeedError, match="native_seed_bridge_mismatch"):
                    await runner.apply_delayed_seed_transfer(reddit.env, config, 2, 3, reddit)
                assert len(reddit.calls) == 3 and reddit.refreshes == 2
                return  # The owned scope must also reject incomplete delivery.
            due = await runner.step_native_round("reddit", results["reddit"], config, None, reddit, {},
                                                  1, 120, prior[0], prior[1], 2)
            assert due == (3, 3, destination == "active")
            start, curated, *tail = reddit.records[4:]
            assert start == ("start", 2, 2)
            assert tail == ([("decisions",)] if destination == "active" else []) + [("end", 2, 1)]
            assert curated["round_num"] == 2 and curated["success"] is True
            assert curated["action_args"] == {"content": posts[1]["content"], "seed_transfer": {
                "source_ordinal": 1, "twitter_post_id": 2, "twitter_trace_id": 2,
                "reddit_post_id": 3, "reddit_trace_id": 3,
            }}
            with pytest.raises(RunnerSeedError, match="native_seed_bridge_mismatch"):
                await runner.apply_delayed_seed_transfer(reddit.env, config, 2, due[0], reddit)
            assert len(reddit.calls) == 3 and reddit.refreshes == 2
            assert boundary.clock.time_step == 1 and reddit.clock.time_step == 0

    try:
        if destination == "uncertain":
            with pytest.raises(RunnerSeedError, match="native_seed_bridge_mismatch"):
                asyncio.run(run())
        else:
            asyncio.run(run())
    finally:
        reddit.db.close()


@pytest.fixture
def paired_seeds(boundary):
    reddit = Boundary()
    try:
        yield {"twitter": boundary, "reddit": reddit}, _paired_seed_boundaries(boundary, reddit)
    finally:
        reddit.db.close()


@pytest.mark.parametrize("source", ["twitter", "reddit"])
@pytest.mark.parametrize("distribution,enabled,delay,transform", [
    ("shared", True, 0, "verbatim"),
    ("source_only", True, 0, "quote"),
    ("shared", True, 1, "verbatim"),
    ("source_only", True, 1, "quote"),
    ("shared", False, 0, "quote"),
    ("source_only", False, 0, "verbatim"),
])
def test_owned_information_bridge_preserves_original_slots_and_direction(
        monkeypatch, tmp_path, paired_seeds, source, distribution, enabled, delay, transform):
    from scripts import run_parallel_simulation as runner
    from native_seed_posts import NativeSeedError as RunnerSeedError, owned_seed_bridge

    items, (platforms, profiles, results) = paired_seeds
    destination = "reddit" if source == "twitter" else "twitter"
    src, dst = items[source], items[destination]
    dst.log_path = tmp_path / 'actions.jsonl'
    # Separate the source trace ID from both post IDs, as with initial follows.
    src.db.executemany("INSERT INTO trace VALUES (?,'follow','{}')", [(0,), (1,), (0,)])
    src.db.commit()
    posts = [_post(1), _post(0, "between"), _post(1), _post(0, "last")]
    config = dict(_config(posts), information_bridge=dict(
        source=source, distribution=distribution, seed_index=2, enabled=enabled,
        delay_rounds=delay, transform=transform),
        time_config={"total_simulation_hours": 4, "minutes_per_round": 120})
    originals = [(post["poster_agent_id"], post["content"]) for post in posts]
    initial = originals if distribution == "shared" else originals[:2] + originals[3:]
    text = posts[2]["content"]
    if transform == "quote":
        text = f"[via {source} by 1]\n{text}"
    expected = initial + ([(1, text)] if enabled else [])
    decisions = []

    async def refresh():
        dst.refreshes += 1

    async def step(_actions):
        decisions.append(list(dst.calls))
        if enabled and len(decisions) == 2:
            # Like the native refresh, expose the destination post ID along
            # with an unrelated same-text post. Only the ID may be logged.
            feed = json.dumps({'posts': [{'post_id': 1, 'content': text},
                                         {'post_id': len(expected), 'content': text}]})
            dst.db.execute("INSERT INTO trace VALUES (0, 'refresh', ?)", (feed,))
            dst.db.commit()

    dst.env.platform.update_rec_table = refresh
    dst.env.step = step
    dst.log_round_start = lambda *_: None
    dst.log_round_end = lambda *_: None
    monkeypatch.setattr(runner, "get_active_agents_for_round", lambda *_args, **_kw: [(0, "decider")])
    monkeypatch.setattr(runner, "LLMAction", object, raising=False)
    monkeypatch.setattr(runner, "fetch_new_actions_from_db", lambda _path, cursor, _names, **_kw: ([], cursor))

    async def run():
        with owned_seed_bridge(config, platforms, profiles, results) as bridge:
            if delay:
                with pytest.raises(ValueError):
                    runner._validate_seed_delay(config, 1)
                config["time_config"]["total_simulation_hours"] = 2
                with pytest.raises(ValueError):
                    runner._validate_seed_delay(config, 2)
                config["time_config"]["total_simulation_hours"] = 4
                assert not src.calls and not dst.calls
            runner._validate_seed_delay(config, 2)
            await runner.apply_native_seed_posts(src.env, config, source, src)
            assert src.calls == originals
            assert all("seed_transfer" not in row["action_args"] for row in src.records)
            bridge.verify_source(results[source])
            runner._validate_seed_delay(config, 2)
            seeded = await runner.apply_native_seed_posts(dst.env, config, destination, dst)
            assert dst.calls == (initial if delay else expected)
            assert seeded.successful_count == seeded.trace_cursor == len(dst.calls)
            cursor, total = seeded.trace_cursor, seeded.successful_count
            for index in range(2):
                cursor, total, active = await runner.step_native_round(
                    destination, results[destination], config, None, dst, {}, index, 120, cursor, total, 2)
                assert active and cursor == total == len(dst.calls)
            assert decisions == [initial if delay else expected, expected]
            assert dst.calls == expected and dst.refreshes == 1 + delay
            assert items["twitter"].clock.time_step == 1 and items["reddit"].clock.time_step == 0
            transfers = [row for row in dst.records if "seed_transfer" in row["action_args"]]
            if not enabled:
                assert transfers == []
                assert not dst.log_path.exists()
                return
            assert json.loads(dst.log_path.read_text(encoding='utf-8')) == {
                'event_type': 'bridge_feed', 'agent_id': 0, 'round': 2,
                'trace_id': len(expected) + 1, 'post_id': len(expected), 'returned': True}
            record, = transfers
            assert record["round_num"] == (2 if delay else 0)
            assert record["agent_id"] == 1 and record["success"] is True
            assert record["action_args"] == {"content": text, "seed_transfer": {
                "source_ordinal": 2, "source_platform": source, "destination_platform": destination,
                "transformation": transform, f"{source}_post_id": 3, f"{source}_trace_id": 6,
                f"{destination}_post_id": len(expected), f"{destination}_trace_id": len(expected),
            }}
            with pytest.raises(RunnerSeedError, match="native_seed_bridge_mismatch"):
                await runner.apply_native_seed_posts(dst.env, config, destination, dst)
            assert dst.calls == expected

    asyncio.run(run())


@pytest.mark.parametrize("mismatch", [None, "twitter", "reddit"])
def test_reverse_source_only_empty_destination_and_exact_registration(paired_seeds, mismatch):
    from scripts import run_parallel_simulation as runner
    from native_seed_posts import NativeSeedError as RunnerSeedError, owned_seed_bridge

    items, (platforms, profiles, results) = paired_seeds
    src, dst = items["reddit"], items["twitter"]
    config = dict(_config([_post(1)]), information_bridge=dict(
        source="reddit", distribution="source_only", seed_index=0,
        enabled=mismatch is not None, delay_rounds=0, transform="quote"),
        time_config={"total_simulation_hours": 1, "minutes_per_round": 60})
    if mismatch:
        items[mismatch].db.execute("UPDATE user SET agent_id=0 WHERE user_id=1")
        items[mismatch].db.commit()

    async def run():
        with owned_seed_bridge(config, platforms, profiles, results) as bridge:
            runner._validate_seed_delay(config, 1)
            await runner.apply_native_seed_posts(src.env, config, "reddit", src)
            bridge.verify_source(results["reddit"])
            result = await runner.apply_native_seed_posts(dst.env, config, "twitter", dst)
            assert result.successful_count == result.trace_cursor == 0

    if mismatch:
        with pytest.raises(RunnerSeedError, match="native_seed_bridge_mismatch"):
            asyncio.run(run())
    else:
        asyncio.run(run())
    assert src.calls == [(1, _post(1)["content"])]
    assert dst.calls == dst.records == [] and dst.refreshes == dst.clock.time_step == 0


def test_shared_contract_is_sdk_and_factory_cold():
    # A fresh isolated interpreter blocks SDK/backend imports, then admits and
    # refuses plans. No import cache can conceal an accidental eager dependency.
    source = '''
import sys
sys.path.insert(0, sys.argv[1])
class Block:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'oasis', 'camel', 'app', 'openai'}:
            raise AssertionError('hot dependency import')
sys.meta_path.insert(0, Block())
from nexaweave_execution.native_seed_contracts import validate_native_seed_plan
assert validate_native_seed_plan({}) == ()
try:
    validate_native_seed_plan({'event_config': {'initial_posts': [{}]}})
except ValueError:
    pass
else:
    raise AssertionError('malformed plan admitted')
assert not any(n.split('.')[0] in {'oasis', 'camel', 'app', 'openai'} for n in sys.modules)
'''
    completed = subprocess.run(
        [sys.executable, "-I", "-c", source,
         str(Path(native_seed_contracts.__file__).resolve().parent.parent)],
        capture_output=True, text=True, timeout=10)
    assert completed.returncode == 0, completed.stderr
