"""Controlled-transfer projection from PlatformActionLogger-shaped records."""
import json

import pytest

from app.services.native_bridge_evidence import project_bridge_evidence


_TEXT = "Private seed 雨\nsecond line"


def _config(**changes):
    policy = dict(source="reddit", distribution="source_only", enabled=True,
                  seed_index=1, delay_rounds=1, transform="quote")
    policy.update(changes)
    # Identical text and author on either side of the selected ordinal.
    return dict(information_bridge=policy, agent_configs=[dict(agent_id=0), dict(agent_id=1)],
                event_config=dict(initial_posts=[dict(poster_agent_id=1, content=_TEXT)
                                                 for _ in range(3)]),
                time_config=dict(total_simulation_hours=2, minutes_per_round=60))


def _action(number, kind, **args):
    return dict(round=number, timestamp="2026-12-20T10:00:00", agent_id=0,
                agent_name="private name", action_type=kind, action_args=args,
                result=None, success=True)


def _seed(post_id, number=0, content=_TEXT, **args):
    row = _action(number, "CREATE_POST", content=content, **args)
    row.update(agent_id=1, result=json.dumps(dict(success=True, post_id=post_id)))
    return row


def _reverse():
    link = dict(source_ordinal=1, reddit_post_id=8, twitter_post_id=4,
                reddit_trace_id=17, twitter_trace_id=33, transformation="quote",
                source_platform="reddit", destination_platform="twitter")
    return dict(reddit=[_seed(7), _seed(8), _seed(9)], twitter=[
        _action(0, "FOLLOW", followee_id=1), _seed(1), _seed(2),
        _action(1, "CREATE_POST", post_id=3, content=_TEXT),
        dict(round=1, event_type="round_end", actions_count=1),
        dict(round=2, event_type="round_start", simulated_hour=1),
        _seed(4, 2, "[via reddit by 1]\n" + _TEXT, seed_transfer=link),
    ])


def test_reverse_delayed_quote_tracks_only_the_destination_copy():
    config, journals = _config(), _reverse()
    journals["twitter"].extend([
        _action(2, "LIKE_POST", post_id=2, post_content=_TEXT),
        _action(2, "REPOST", new_post_id=4),
        dict(_action(2, "LIKE_POST", post_id=4), success=False),
        _action(2, "QUOTE_POST", quoted_id=4, new_post_id=6),
        _action(2, "LIKE_POST", post_id=4),
    ])
    original = json.dumps([config, journals])
    result = project_bridge_evidence(config, journals)
    assert result["initial_availability"] == {
        "twitter": dict(available=False, post_id=None, record_index=None),
        "reddit": dict(available=True, post_id=8, record_index=1),
    }
    assert result["agent_id"] == 1 and result["destination_platform"] == "twitter"
    assert result["provenance"] == journals["twitter"][6]["action_args"]["seed_transfer"]
    assert result["delivery"] == dict(scheduled_round=2, delivered=True, round=2, record_index=6)
    assert result["eligible_from_round"] == 2 and result["observed_exposure"] is None
    assert result["subsequent_actions"] == dict(
        count=2, by_type={"QUOTE_POST": 1, "LIKE_POST": 1},
        first=dict(record_index=10, round=2, agent_id=0, action_type="QUOTE_POST"))
    assert "private" not in json.dumps(result).lower()
    assert json.dumps([config, journals]) == original
    result["provenance"].clear()
    result["information_bridge"].clear()
    assert json.dumps([config, journals]) == original


def test_feed_appearance_is_specific_to_the_delivered_identity():
    config, journals = _config(), _reverse()
    rows = journals["twitter"]
    rows.append(dict(event_type="bridge_feed", agent_id=0, trace_id=34, round=2, post_id=4, returned=False))
    assert project_bridge_evidence(config, journals)["observed_exposure"] == dict(
        refreshes=1, appearances=0, first=None)
    rows.append(dict(event_type="bridge_feed", agent_id=1, trace_id=35, round=2, post_id=4, returned=True))
    assert project_bridge_evidence(config, journals)["observed_exposure"] == dict(
        refreshes=2, appearances=1, first=dict(agent_id=1, trace_id=35, record_index=8, round=2))
    rows[-1]["post_id"] = 2
    with pytest.raises(ValueError):
        project_bridge_evidence(config, journals)


def test_shared_immediate_delivery_does_not_prove_exposure():
    config = _config(source="twitter", distribution="shared", delay_rounds=0, transform="verbatim")
    link = dict(source_ordinal=1, twitter_post_id=2, reddit_post_id=4,
                twitter_trace_id=6, reddit_trace_id=11, transformation="verbatim",
                source_platform="twitter", destination_platform="reddit")
    journals = {p: [_seed(1), _seed(2), _seed(3)] for p in ("twitter", "reddit")}
    journals["reddit"].extend([_seed(4, seed_transfer=link), _action(1, "LIKE_POST", post_id=2)])
    result = project_bridge_evidence(config, journals)
    assert result["initial_availability"]["reddit"]["post_id"] == 2
    assert result["delivery"]["round"] == 0 and result["eligible_from_round"] == 1
    assert result["observed_exposure"] is None
    assert result["subsequent_actions"] == dict(count=0, by_type={}, first=None)


def test_missing_receipt_is_unknown_and_disabled_still_omits_only_selected_seed():
    journals = _reverse()
    journals["twitter"].pop()
    unknown = project_bridge_evidence(_config(), journals)
    assert unknown["delivery"]["delivered"] is None
    disabled = project_bridge_evidence(_config(enabled=False, delay_rounds=0), journals)
    assert disabled["delivery"]["delivered"] is False
    assert disabled["initial_availability"]["twitter"]["available"] is False
    for result in (unknown, disabled):
        assert result["provenance"] is None and result["eligible_from_round"] is None
        assert result["observed_exposure"] is None and result["subsequent_actions"] is None


def test_refuse_unbound_or_conflicting_evidence():
    for change in (dict(source_ordinal=True), dict(reddit_post_id=7), dict(twitter_post_id=2),
                   dict(reddit_trace_id=False), dict(twitter_trace_id=0), dict(extra="private"),
                   dict(source_platform="twitter"), dict(transformation="verbatim")):
        journals = _reverse()
        journals["twitter"][-1]["action_args"]["seed_transfer"].update(change)
        with pytest.raises(ValueError, match="^invalid native bridge evidence$"):
            project_bridge_evidence(_config(), journals)
    for change in (dict(agent_id=0), dict(round=1), dict(success=False),
                   dict(result='{"post_id":4,"post_id":4,"success":true}')):
        journals = _reverse()
        journals["twitter"][-1].update(change)
        with pytest.raises(ValueError):
            project_bridge_evidence(_config(), journals)
    for config in (_config(delay_rounds=2), _config(enabled=False, delay_rounds=0),
                   dict(_config(), twitter_to_reddit_seed_index=1), dict(_config(), max_rounds=1)):
        with pytest.raises(ValueError):
            project_bridge_evidence(config, _reverse())
    for extra in (_reverse()["twitter"][-1], _action(2, "DO_NOTHING")):
        journals = _reverse()
        journals["twitter"].insert(-1, extra)
        with pytest.raises(ValueError):
            project_bridge_evidence(_config(), journals)
    journals = _reverse()
    journals["twitter"][-1]["action_args"]["content"] = _TEXT
    with pytest.raises(ValueError):
        project_bridge_evidence(_config(), journals)
