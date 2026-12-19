"""Receipt projection and authenticated wire checks, without an engine or provider."""
from copy import deepcopy
import json

import pytest

from app.services.native_propagation_evidence import project_propagation, validate_propagation_view


def _config(**changes):
    policy = dict(enabled=True, direction="both", events=["CREATE_POST", "CREATE_COMMENT"],
                  actors=[0, 1], delay_rounds=1, max_per_round=1, max_hops=2, transform="verbatim")
    policy.update(changes)
    return dict(dynamic_bridge=policy, max_rounds=4,
                agent_configs=[dict(agent_id=i) for i in range(3)],
                time_config=dict(total_simulation_hours=4, minutes_per_round=60))


def _transfer(trace=5, **changes):
    record = dict(id=f"twitter:{trace}", root=f"twitter:{trace}", parent=None, source="twitter",
                  source_trace_id=trace, source_object_id=trace, kind="CREATE_POST", actor_id=0,
                  source_round=1, destination="reddit", due_round=2, hop=1, transform="verbatim",
                  status="queued", post_id=None, trace_id=None, delivery_round=None,
                  original="雨" * 255 + "🌐private suffix", content="雨" * 255 + "🌐private suffix")
    record.update(changes)
    return record


def test_clock_can_end_before_the_requested_horizon():
    config = _config()
    config["max_rounds"] = 7
    marker = _marker(_transfer(source_round=4, due_round=5, status="horizon"))
    view = project_propagation(config, {"twitter": [marker], "reddit": []})
    assert view["effective_rounds"] == 4
    validate_propagation_view(view, 7)
    with pytest.raises(ValueError):
        validate_propagation_view({**view, "effective_rounds": 6}, 7)


def _marker(record):
    return dict(event_type="propagation", round=record["source_round"], transfer=record)


def _action(number, kind, actor, **args):
    return dict(round=number, timestamp="2026-12-20T00:00:00", agent_id=actor,
                agent_name="private actor", action_type=kind, action_args=args,
                result=None, success=True)


def _delivery(record, post, trace):
    copy = dict(record, status="delivered", post_id=post, trace_id=trace,
                delivery_round=record["due_round"])
    row = _action(copy["delivery_round"], "CREATE_POST", copy["actor_id"],
                  content=copy["content"], propagation=copy)
    row["result"] = json.dumps(dict(success=True, post_id=post))
    return row


def _linked():
    original = _transfer()
    response = _transfer(13, id="reddit:13", source="reddit", destination="twitter",
                         kind="CREATE_COMMENT", actor_id=1, parent=original["id"], root=original["id"],
                         hop=2, source_object_id=1, source_round=2, due_round=3)
    return dict(twitter=[
        _action(1, "CREATE_POST", 0, post_id=5, content=original["original"]),
        _marker(original), dict(event_type="round_end", round=1, actions_count=1),
        dict(event_type="round_start", round=3, simulated_hour=2), _delivery(response, 6, 19),
        _action(3, "LIKE_POST", 0, post_id=6),
    ], reddit=[
        _delivery(original, 6, 10), _action(2, "LIKE_POST", 2, post_id=5),
        dict(_action(2, "LIKE_POST", 2, post_id=6), success=False),
        _action(2, "CREATE_COMMENT", 1, comment_id=1, post_id=6, content=response["original"]),
        dict(event_type="propagation_feed", round=2, trace_id=11, agent_id=2, post_ids=[6]),
        _marker(response),
    ])


def test_round_trip_lineage_feed_and_later_actions_are_distinct():
    config, logs = _config(), _linked()
    saved = deepcopy((config, logs))
    view = project_propagation(config, logs)
    assert view == project_propagation(config, dict(reversed(list(logs.items()))))
    assert view["total"] == 2 and view["omitted"] == 0
    root, reply = view["records"]
    assert root["id"] == reply["parent"] == reply["root"] == "twitter:5"
    assert [item["delivery_round"] for item in view["records"]] == [2, 3]
    assert root["post_id"] == reply["post_id"] == 6  # independent platform namespaces
    assert root["appearances"] == 1 and root["first_actor"] == 2
    assert reply["appearances"] is None and reply["first_actor"] is None
    assert root["subsequent_actions"] == reply["subsequent_actions"] == 1
    assert root["original"] == root["content"] == "雨" * 255 + "🌐"
    assert "private" not in json.dumps(view)
    validate_propagation_view(json.loads(json.dumps(view)), 4)
    view["dynamic_bridge"]["events"].clear()
    root.clear()
    assert saved == (config, logs)
    logs["reddit"][4]["post_ids"] = []
    unreturned = project_propagation(config, logs)["records"][0]
    assert unreturned["appearances"] == 0 and unreturned["first_actor"] is None


def test_disabled_and_incompatible_modes():
    empty = dict(twitter=[_action(1, "CREATE_POST", 0, post_id=5)], reddit=[])
    config = _config(enabled=False)
    view = project_propagation(config, empty)
    assert view == dict(schema_version=1, dynamic_bridge=config["dynamic_bridge"],
                        records=[], total=0, omitted=0)
    validate_propagation_view(view, 4)
    for bad in (config, _config(actors=[0]), _config(direction="twitter_to_reddit"),
                dict(_config(), twitter_to_reddit_seed_index=0), dict(_config(), information_bridge={}),
                dict(_config(), platforms=["reddit", "twitter"]), dict(_config(), max_rounds=1)):
        with pytest.raises(ValueError):
            project_propagation(bad, _linked())


def test_checkpoint_cut_is_pending_until_due_and_rejects_missing_delivery_after_cut():
    item = _transfer()
    logs = dict(twitter=[_marker(item)], reddit=[dict(event_type="round_end", round=1)])
    pending = project_propagation(_config(), logs)
    assert pending["records"][0]["status"] == "queued"
    validate_propagation_view(pending, 4)
    logs["reddit"].append(dict(event_type="round_end", round=2))
    with pytest.raises(ValueError):
        project_propagation(_config(), logs)
    logs["reddit"].insert(1, _delivery(item, 1, 10))
    assert project_propagation(_config(), logs)["records"][0]["status"] == "delivered"


def test_parent_links_supply_omitted_targets_without_counting_any_delivery_as_a_reaction():
    config, logs = _config(events=["CREATE_POST", "CREATE_COMMENT", "REPOST"]), _linked()
    echo = _transfer(14, id="reddit:14", root="twitter:5", parent="twitter:5", source="reddit",
                     destination="twitter", kind="REPOST", source_object_id=7, source_round=2,
                     due_round=3, hop=2, status="echo")
    stopped = _transfer(20, parent="reddit:13", root="twitter:5", kind="CREATE_COMMENT",
                        source_object_id=4, source_round=3, due_round=4, hop=3, status="hop_limit")
    logs["reddit"].insert(4, _action(2, "REPOST", 0, new_post_id=7))
    logs["reddit"].append(_marker(echo))
    logs["twitter"].extend([
        _action(3, "CREATE_COMMENT", 0, comment_id=4, content=stopped["original"]),
        _marker(stopped), _marker(_transfer(26, source_round=4, due_round=5, status="horizon")),
    ])
    view = project_propagation(config, logs)
    validate_propagation_view(view, 4)
    assert [item["status"] for item in view["records"]] == [
        "delivered", "delivered", "echo", "hop_limit", "horizon",
    ]
    assert [item["subsequent_actions"] for item in view["records"]] == [2, 2, 0, 0, 0]
    logs["twitter"][-3]["action_args"]["post_id"] = 5
    with pytest.raises(ValueError):
        project_propagation(config, logs)


def test_count_exclusions_and_validate_hidden_records_before_preview():
    first = _transfer()
    quota = [_transfer(i, status="quota") for i in range(6, 22)]
    late = _transfer(22, source_round=4, due_round=5, status="horizon")
    logs = dict(twitter=[_marker(row) for row in [first, *quota, late]],
                reddit=[_delivery(first, 1, 7)])
    view = project_propagation(_config(), logs)
    assert len(view["records"]) == 16 and view["total"] == 18 and view["omitted"] == 2
    assert [item["status"] for item in view["records"]] == ["delivered"] + ["quota"] * 15
    validate_propagation_view(view, 4)
    late.update(root=first["id"], parent=first["id"], hop=2)
    with pytest.raises(ValueError):
        project_propagation(_config(), logs)  # parent delivered on the other platform


def test_refuse_duplicate_or_mismatched_native_acknowledgements_and_feeds():
    for change in (dict(result='{"success":true,"post_id":true}'), dict(success=False),
                   dict(result='{"success":true,"post_id":6,"post_id":6}'), dict(agent_id=1)):
        logs = _linked()
        logs["reddit"][0].update(change)
        with pytest.raises(ValueError):
            project_propagation(_config(), logs)
    for change in (dict(post_ids=[6, 6]), dict(post_ids=[5]), dict(trace_id=10), dict(agent_id=True)):
        logs = _linked()
        logs["reddit"][4].update(change)
        with pytest.raises(ValueError):
            project_propagation(_config(), logs)
    logs = _linked()
    logs["reddit"][0]["action_args"]["propagation"]["original"] += "changed after preview"
    with pytest.raises(ValueError):
        project_propagation(_config(), logs)
    for extra in (_linked()["reddit"][0], _action(2, "DO_NOTHING", 2)):
        logs = _linked()
        logs["reddit"].insert(0, extra)
        with pytest.raises(ValueError):
            project_propagation(_config(), logs)


def test_wire_rejects_forged_fields_counts_and_ancestry():
    valid = project_propagation(_config(), _linked())
    for change in (dict(schema_version=True), dict(total=3), dict(omitted=False),
                   dict(extra=None), dict(dynamic_bridge=_config(enabled=False)["dynamic_bridge"])):
        with pytest.raises(ValueError):
            validate_propagation_view(dict(valid, **change), 4)
    for change in (dict(id="bad\n"), dict(root="other"), dict(parent="unknown"), dict(hop=1),
                   dict(source_trace_id=True), dict(actor_id=2), dict(original="a" * 257),
                   dict(first_actor=2), dict(appearances=True), dict(subsequent_actions=-1),
                   dict(delivery_round=2), dict(post_id=0), dict(status="quota"), dict(raw={})):
        view = deepcopy(valid)
        view["records"][1].update(change)
        with pytest.raises(ValueError):
            validate_propagation_view(view, 4)
