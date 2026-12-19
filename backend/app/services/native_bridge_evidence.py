"""Project controlled seed transfers from two owned, ordered native journals.

The protected caller binds the config, launch and complete journals to a receipt.
Journal indexes below are zero-based positions in the supplied platform lists.
"""
import json

from nexaweave_execution.native_seed_contracts import (
    seed_bridge_config_delay, validate_native_seed_plan,
)


_PLATFORMS = ("twitter", "reddit")
_TARGETS = {
    "LIKE_POST": "post_id", "DISLIKE_POST": "post_id", "CREATE_COMMENT": "post_id",
    "QUOTE_POST": "quoted_id", "REPOST": "post_id",
}
_ID_KEYS = {"twitter_post_id", "reddit_post_id", "twitter_trace_id", "reddit_trace_id"}


def _require(condition):
    if not condition:
        raise ValueError("invalid native bridge evidence")


def _positive(value):
    return type(value) is int and 0 < value <= 2**53 - 1


def _post_id(row, actor, content):
    """Only the curated CREATE_POST has a serialized native acknowledgement."""
    result = row.get("result")
    _require(row["action_type"] == "CREATE_POST" and row["success"] is True
             and row["agent_id"] == actor and row["action_args"].get("content") == content
             and type(result) is str and len(result) <= 128)
    try:
        pairs = json.loads(result, object_pairs_hook=tuple)
        _require(type(pairs) is tuple and len(pairs) == 2)
        ack = dict(pairs)
        _require(ack.get("success") is True and _positive(ack.get("post_id")))
        return ack["post_id"]
    except (ValueError, RecursionError):
        raise ValueError("invalid native bridge evidence") from None


def _actions(rows, platform, actors, horizon):
    """Accept action lists or the same records interleaved with logger markers."""
    _require(type(rows) is list and len(rows) <= 10000)
    last = -1
    for index, row in enumerate(rows):
        _require(type(row) is dict and row.get("platform", platform) == platform)
        event = row.get("event_type")
        if "event_type" in row:
            _require("action_type" not in row and "action_args" not in row
                     and event in ("simulation_start", "simulation_end", "round_start", "round_end", "bridge_feed"))
            if event in ("simulation_start", "simulation_end"):
                _require(index == (0 if event == "simulation_start" else len(rows) - 1))
                continue
        number = row.get("round")
        _require(type(number) is int and 0 <= number <= horizon and number >= last)
        last = number
        if event == "round_end":
            last += 1
        if event is not None:
            continue
        _require(type(row.get("agent_id")) is int and 0 <= row["agent_id"] < actors
                 and type(row.get("success")) is bool and type(row.get("action_args")) is dict
                 and type(row.get("action_type")) is str and row["action_type"])
        yield index, row


def _journal(rows, platform, plan, policy, actors, horizon):
    source = platform == policy["source"]
    ordinal = policy["seed_index"]
    omitted = not source and policy["distribution"] == "source_only"
    expected = [i for i in range(len(plan)) if not (omitted and i == ordinal)]
    initial = dict(available=False if omitted else None, post_id=None, record_index=None)
    transfer = None
    previous_id = count = 0
    last_action_round = -1
    for index, row in _actions(rows, platform, actors, horizon):
        number, args = row["round"], row["action_args"]
        if "seed_transfer" in args:
            delay = policy["delay_rounds"]
            _require(not source and policy["enabled"] and transfer is None
                     and count == len(expected) and number == (delay + 1 if delay else 0)
                     and (not delay or last_action_round < number))
            seed = plan[ordinal]
            content = seed.content
            if policy["transform"] == "quote":
                content = f"[via {policy['source']} by {seed.actor_id}]\n{content}"
            post_id = _post_id(row, seed.actor_id, content)
            _require(post_id > previous_id)
            transfer = index, number, post_id, args["seed_transfer"]
            previous_id = post_id
        elif number == 0:
            if row["action_type"] == "FOLLOW":
                _require(count == 0 and transfer is None)
                continue
            _require(count < len(expected) and transfer is None)
            original = expected[count]
            seed = plan[original]
            post_id = _post_id(row, seed.actor_id, seed.content)
            _require(post_id > previous_id)
            if original == ordinal:
                initial = dict(available=True, post_id=post_id, record_index=index)
            previous_id = post_id
            count += 1
        elif row["action_type"] == "CREATE_POST" and row["success"] and "post_id" in args:
            _require(_positive(args["post_id"]) and args["post_id"] > previous_id)
            previous_id = args["post_id"]
        last_action_round = number
    _require(count == len(expected))
    return initial, transfer


def _subsequent(rows, start, post_id):
    """Count only successful, directly addressed actions on the destination copy."""
    counts = {}
    first = None
    for index in range(start + 1, len(rows)):
        row = rows[index]
        action = row.get("action_type")
        if action not in _TARGETS or not row["success"]:
            continue
        target = row["action_args"].get(_TARGETS[action])
        if action == "REPOST":
            target = row["action_args"].get("reposted_id", target)
        if target is None:
            continue
        _require(_positive(target))
        if target == post_id:
            counts[action] = counts.get(action, 0) + 1
            if first is None:
                first = dict(record_index=index, round=row["round"], agent_id=row["agent_id"],
                             action_type=action)
    return dict(count=sum(counts.values()), by_type=counts, first=first)


def project_bridge_evidence(config, actions_by_platform):
    """Project only the selected original ordinal and its separate destination copy.

    Temporal eligibility means the copy exists before that decision round.
    Only a native feed record proves an appearance. No usable trace leaves
    exposure unknown. Missing enabled delivery is unknown. Disabled is explicit.
    """
    _require(type(config) is dict and "information_bridge" in config
             and ("max_rounds" not in config or _positive(config["max_rounds"]))
             and not {"checkpoint", "checkpoint_sha256", "paired_checkpoint"} & config.keys()
             and type(actions_by_platform) is dict and set(actions_by_platform) == set(_PLATFORMS))
    if "twitter_config" in config or "reddit_config" in config:
        _require(all(type(config.get(p + "_config")) is dict for p in _PLATFORMS))
    plan = validate_native_seed_plan(config)
    # This shared check validates information_bridge, excludes legacy controls
    # and checks the actual generated clock, including for disabled policies.
    delay = seed_bridge_config_delay(config, config.get("platforms", _PLATFORMS),
                                     config.get("max_rounds"), seed_count=len(plan))
    policy = dict(config["information_bridge"])
    timing = config["time_config"]
    rounds = timing["total_simulation_hours"] * 60 // timing["minutes_per_round"]
    horizon = min(rounds, config.get("max_rounds", rounds))
    source = policy["source"]
    destination = "reddit" if source == "twitter" else "twitter"
    actors = len(config["agent_configs"])
    source_initial, _ = _journal(actions_by_platform[source], source, plan, policy, actors, horizon)
    dest_initial, transfer = _journal(actions_by_platform[destination], destination, plan,
                                      policy, actors, horizon)
    initial = {source: source_initial, destination: dest_initial}

    scheduled = (delay + 1 if delay else 0) if policy["enabled"] else None
    delivery = dict(scheduled_round=scheduled, delivered=None if policy["enabled"] else False,
                    round=None, record_index=None)
    provenance = subsequent = eligible_round = None
    if transfer is not None:
        index, number, post_id, link = transfer
        _require(type(link) is dict and set(link) == _ID_KEYS | {
            "source_ordinal", "source_platform", "destination_platform", "transformation",
        } and all(_positive(link[key]) for key in _ID_KEYS)
            and type(link["source_ordinal"]) is int and link["source_ordinal"] == policy["seed_index"]
            and link["source_platform"] == source and link["destination_platform"] == destination
            and link["transformation"] == policy["transform"]
            and link[source + "_post_id"] == initial[source]["post_id"]
            and link[destination + "_post_id"] == post_id)
        provenance = dict(link)
        delivery.update(delivered=True, round=number, record_index=index)
        eligible_round = max(1, number)
        subsequent = _subsequent(actions_by_platform[destination], index, post_id)
    _require(not any(row.get('event_type') == 'bridge_feed' for row in actions_by_platform[source]))
    exposure = None
    previous_trace = provenance[destination + '_trace_id'] if provenance else 0
    for idx, row in enumerate(actions_by_platform[destination]):
        if row.get('event_type') != 'bridge_feed':
            continue
        _require(provenance is not None and idx > delivery['record_index'] and row['round'] >= eligible_round
                 and type(row.get('returned')) is bool and _positive(row.get('trace_id'))
                 and row['trace_id'] > previous_trace and _positive(row.get('post_id'))
                 and row['post_id'] == provenance[destination + '_post_id']
                 and type(row.get('agent_id')) is int and 0 <= row['agent_id'] < actors)
        previous_trace = row['trace_id']
        if exposure is None:
            exposure = dict(refreshes=0, appearances=0, first=None)
        exposure['refreshes'] += 1
        if row['returned']:
            exposure['appearances'] += 1
            if exposure['first'] is None:
                exposure['first'] = dict(agent_id=row['agent_id'], round=row['round'],
                                         trace_id=row['trace_id'], record_index=idx)
    return dict(schema_version=1, information_bridge=policy, destination_platform=destination,
                agent_id=plan[policy["seed_index"]].actor_id, initial_availability=initial,
                provenance=provenance, delivery=delivery, eligible_from_round=eligible_round,
                observed_exposure=exposure, subsequent_actions=subsequent)
