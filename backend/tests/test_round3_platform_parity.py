"""R10 admission checks. No engine imports, model calls or persistent user data."""

import asyncio
from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace

import pytest

from app.config import Config
from app.services import activity_channel
from scripts import run_parallel_simulation as runner
from scripts.native_activity import _prior_views
from scripts.run_reddit_simulation import RedditSimulationRunner
from scripts.run_twitter_simulation import TwitterSimulationRunner


# The same submission must fail before the native writer on every eligible
# platform. The post and comment exist but only a different actor has seen them.
_COMMON = {
    "create_post": ("  ", "invalid_content"),
    "like_post": (17, "unseen_post"),
    "follow": (9, "missing_account"),
    "do_nothing": ("ignored?", "invalid_arguments"),
}
_CASES = {
    "twitter": {
        **_COMMON,
        "repost": (17, "unseen_post"),
        "quote_post": ((17, "No access"), "unseen_post"),
    },
    "reddit": {
        **_COMMON,
        "dislike_post": (17, "unseen_post"),
        "create_comment": ((17, "No access"), "unseen_post"),
        "like_comment": (23, "unseen_comment"),
        "dislike_comment": (23, "unseen_comment"),
        "search_posts": ("\0", "invalid_query"),
        "search_user": (None, "invalid_query"),
        "trend": (False, "invalid_arguments"),
        "refresh": (0, "invalid_arguments"),
        "mute": (1, "self_relationship"),
    },
}


@pytest.mark.parametrize("platform,solo", [
    ("twitter", TwitterSimulationRunner), ("reddit", RedditSimulationRunner),
])
def test_configured_catalog_matches_both_runners_and_negative_cases(platform, solo):
    expected = sorted(_CASES[platform])
    configured = getattr(Config, f"OASIS_{platform.upper()}_ACTIONS")
    assert sorted(configured) == sorted(name.upper() for name in expected)
    for catalog in (solo.AVAILABLE_ACTIONS, getattr(runner, platform.upper() + "_ACTIONS")):
        # Native loading replaces the import-safe strings with ActionType values.
        assert sorted(getattr(entry, "value", entry) for entry in catalog) == expected


@pytest.mark.parametrize("platform,action", [
    (platform, name) for platform, cases in _CASES.items() for name in cases
])
def test_invalid_or_unseen_request_has_a_reason_and_no_effect(monkeypatch, platform, action):
    message, reason = _CASES[platform][action]
    events, calls = [], []
    monkeypatch.setattr(activity_channel, "publish", events.append)

    async def writer(*args):
        calls.append(args)
        raise AssertionError("unexpected native dispatch")

    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE user(user_id, agent_id);
            INSERT INTO user VALUES(0,0),(1,1);
            CREATE TABLE post(post_id, user_id, original_post_id, quote_content);
            INSERT INTO post VALUES(17,0,NULL,NULL);
            CREATE TABLE comment(comment_id, user_id, post_id);
            INSERT INTO comment VALUES(23,0,17);
            CREATE TABLE trace(user_id, action, info);
            INSERT INTO trace VALUES(0,'refresh','{"posts":[{"post_id":17,"comments":[{"comment_id":23}]}]}');
            INSERT INTO trace VALUES(1,'search_posts','{"query":"query-only legacy trace"}');
        """)
        known = _prior_views(db)
        assert known[0] == {("post", 17): 1, ("comment", 23): 1}
        assert not known[1]
        env = SimpleNamespace(platform=SimpleNamespace(db=db, pl_utils=object()), _activity_known=known)
        activity = runner.RoundActivity(env, platform, 2, 60, {1: "Harbor Labs"})
        activity.selected = {1}
        before = db.total_changes
        result = asyncio.run(activity._dispatch(writer, 1, action, message))
        assert result == {"success": False, "error": reason}
        assert not calls and not activity.failure and not activity.receipts
        assert db.total_changes == before and not known[1]
        event, = events
        assert (event["platform"], event["round"], event["actor_id"]) == (platform, 2, 1)
        assert (event["kind"], event["action"], event["outcome"]) == ("action", action.upper(), "rejected")
        assert event["native_id"] is None and event["data"]["reason"] == reason


def test_restored_visibility_uses_delivered_ids_per_actor_and_latest_trace():
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE trace(user_id, action, info)")
        db.executemany("INSERT INTO trace VALUES(?,?,?)", [
            (0, "refresh", json.dumps({"posts": [{"post_id": 8, "comments": [{"comment_id": 9}]}]})),
            (1, "search_posts", json.dumps({"query": "river", "post_ids": [8], "comment_ids": []})),
            (0, "trend", json.dumps({"posts": [{"post_id": 8, "comments": []}]})),
            (1, "search_posts", json.dumps({"query": "empty", "post_ids": [], "comment_ids": []})),
            (1, "search_user", json.dumps({"user_ids": [9]})),
        ])
        assert _prior_views(db) == {
            0: {("post", 8): 3, ("comment", 9): 1},
            1: {("post", 8): 2},
        }
