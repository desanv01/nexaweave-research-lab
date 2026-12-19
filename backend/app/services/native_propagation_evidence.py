"""Receipt-bound projection of bidirectional native propagation journals."""
from collections import Counter
import re

from nexaweave_execution.dynamic_bridge_contract import configured_dynamic_bridge, dynamic_bridge
from nexaweave_execution.native_seed_contracts import bridge_clock_rounds

from .native_bridge_evidence import _post_id
from .native_dynamic_bridge import transform_content


_PLATFORMS = ("twitter", "reddit")
_LIMIT = 16
_JOURNAL_LIMIT = 10000
_MAX_ID = 2**53 - 1
_TRANSFER = set(
    "id root parent source source_trace_id source_object_id kind actor_id source_round "
    "destination due_round hop transform status post_id trace_id delivery_round original content".split()
)
_OBSERVATIONS = {"appearances", "first_actor", "subsequent_actions"}
_PENDING = ("queued", "horizon", "quota", "hop_limit", "echo")
_TARGET = {"LIKE_POST": "post_id", "DISLIKE_POST": "post_id", "CREATE_COMMENT": "post_id",
           "QUOTE_POST": "quoted_id", "REPOST": "reposted_id"}
_OBJECT = {"CREATE_POST": "post_id", "CREATE_COMMENT": "comment_id",
           "QUOTE_POST": "new_post_id", "REPOST": "new_post_id"}


def _require(ok):
    if not ok:
        raise ValueError("invalid native propagation evidence")


def _integer(value, low=1, high=_MAX_ID):
    _require(type(value) is int and low <= value <= high)


def _fields(value, names):
    _require(type(value) is dict and value.keys() == names)


def _check_record(item, policy, rounds, actors, *, view):
    _fields(item, _TRANSFER | _OBSERVATIONS if view else _TRANSFER)
    for key in ("id", "root", "parent"):
        if key == "parent" and item[key] is None:
            continue
        _require(type(item[key]) is str and re.fullmatch(r"[!-~]{1,256}", item[key]))
    for key in ("original", "content"):
        text = item[key]
        _require(type(text) is str and len(text) <= (256 if view else 8192))
        _require(len(text.encode("utf-8", "strict")) <= 8192)
    source, destination = item["source"], item["destination"]
    _require(policy["enabled"] and source in _PLATFORMS and destination in _PLATFORMS
             and source != destination and policy["direction"] in ("both", source + "_to_" + destination)
             and item["kind"] in policy["events"] and item["transform"] == policy["transform"])
    _integer(item["actor_id"], 0, actors - 1)
    _require(policy["actors"] is None or item["actor_id"] in policy["actors"])
    # A clipped original may end mid-phrase. Verify complete transformations
    # in the journal, and only reproducible previews on the response boundary.
    if not view or len(item["original"]) < 256 or item["transform"] == "verbatim":
        transformed = transform_content(item["transform"], source, item["actor_id"], item["original"])
        _require(item["content"] == (transformed[:256] if view else transformed))
    _integer(item["source_trace_id"])
    _integer(item["source_object_id"])
    _integer(item["source_round"], 1, rounds)
    due = item["source_round"] + policy["delay_rounds"]
    _integer(item["due_round"], due, due)
    _integer(item["hop"], 1, policy["max_hops"] + 1)
    status = item["status"]
    _require(status in _PENDING or status == "delivered")
    _require(item["parent"] is None or item["kind"] != "CREATE_POST")
    if item["hop"] > policy["max_hops"]:
        _require(status == "hop_limit")
    elif item["parent"] is not None and item["kind"] == "REPOST":
        _require(status == "echo")
    elif due > rounds:
        _require(status == "horizon")
    else:
        _require(status in ("queued", "delivered", "quota"))
    if status == "delivered":
        _integer(item["post_id"])
        _integer(item["trace_id"])
        _integer(item["delivery_round"], due, due)
    else:
        _require(all(item[key] is None for key in ("post_id", "trace_id", "delivery_round")))
    if view:
        _integer(item["subsequent_actions"], 0, _JOURNAL_LIMIT)
        if status != "delivered":
            _require(item["appearances"] is None and item["subsequent_actions"] == 0)
        if item["appearances"] is not None:
            _integer(item["appearances"], 0, _JOURNAL_LIMIT)
        if item["appearances"]:
            _integer(item["first_actor"], 0, actors - 1)
        else:
            _require(item["first_actor"] is None)


def _order(item):
    return item["source_round"], _PLATFORMS.index(item["source"]), item["source_trace_id"]


def _check_links(records, policy):
    """Positive delay keeps the entire ancestry of any displayed item in the prefix."""
    seen, traces, posts = {}, set(), set()
    scheduled, children = Counter(), Counter()
    previous = None
    for item in records:
        key = _order(item)
        _require(previous is None or previous < key)
        previous = key
        source, dest = item["source"], item["destination"]
        trace = source, item["source_trace_id"]
        _require(item["id"] not in seen and trace not in traces)
        traces.add(trace)
        post = source, item["kind"] == "CREATE_COMMENT", item["source_object_id"]
        _require(post not in posts)
        posts.add(post)
        if item["parent"] is None:
            _require(item["root"] == item["id"] and item["hop"] == 1)
        else:
            parent = seen.get(item["parent"])
            _require(parent is not None and parent["status"] == "delivered"
                     and parent["destination"] == source and parent["root"] == item["root"]
                     and parent["hop"] + 1 == item["hop"]
                     and parent["delivery_round"] <= item["source_round"]
                     and parent["trace_id"] < item["source_trace_id"])
            children[parent["id"]] += 1
            _require(parent["subsequent_actions"] >= children[parent["id"]])
        slot = source, item["source_round"]
        if item["status"] == "quota":
            _require(scheduled[slot] == policy["max_per_round"])
        elif item["status"] in ("queued", "delivered"):
            scheduled[slot] += 1
            _require(scheduled[slot] <= policy["max_per_round"])
        if item["status"] == "delivered":
            trace, post = (dest, item["trace_id"]), (dest, False, item["post_id"])
            _require(trace not in traces and post not in posts)
            traces.add(trace)
            posts.add(post)
        seen[item["id"]] = item


def validate_propagation_view(view, max_rounds):
    """Reject malformed or internally inconsistent host DTOs without coercion."""
    _integer(max_rounds, 2, 24)
    keys = {"schema_version", "dynamic_bridge", "records", "total", "omitted"}
    if type(view) is dict and 'effective_rounds' in view:
        keys.add('effective_rounds')
        _integer(view['effective_rounds'], 2, max_rounds - 1)
        max_rounds = view['effective_rounds']
    _fields(view, keys)
    _integer(view["schema_version"], 1, 1)
    policy = dynamic_bridge(view["dynamic_bridge"], _PLATFORMS, max_rounds=max_rounds)
    records, total = view["records"], view["total"]
    _integer(total, 0, 2 * _JOURNAL_LIMIT)
    _require(type(records) is list and len(records) == min(total, _LIMIT))
    _integer(view["omitted"], total - len(records), total - len(records))
    for item in records:
        _check_record(item, policy, max_rounds, 500, view=True)
    _check_links(records, policy)


def _journal(rows, platform, policy, rounds, actors, sources, deliveries):
    """Resolve feed and reaction targets by local post ID, after acknowledgement only."""
    _require(type(rows) is list and len(rows) <= _JOURNAL_LIMIT)
    local, authored, feed_traces = {}, {}, set()
    last_round = last_decision = last_feed = completed = 0
    last_trace = last_source = 0
    for index, row in enumerate(rows):
        _require(type(row) is dict and row.get("platform", platform) == platform)
        event = row.get("event_type")
        if "event_type" in row:
            _require("action_type" not in row and "action_args" not in row and event in (
                "simulation_start", "simulation_end", "round_start", "round_end",
                "propagation", "propagation_feed"))
            if event in ("simulation_start", "simulation_end"):
                _require(index == (0 if event == "simulation_start" else len(rows) - 1))
                if event == "simulation_end":
                    completed = rounds
                continue
        number = row.get("round")
        _integer(number, last_round, rounds)
        last_round = number
        if event == "round_start":
            continue
        if event == "round_end":
            last_round += 1
            completed = number
            continue
        if event == "propagation":
            _fields(row, {"event_type", "round", "transfer"})
            item = row["transfer"]
            _check_record(item, policy, rounds, actors, view=False)
            _require(item["source"] == platform and item["source_round"] == number
                     and item["source_trace_id"] > last_source and item["source_trace_id"] not in feed_traces
                     and item["status"] in _PENDING and item["id"] not in sources)
            last_source = item["source_trace_id"]
            # The native trace projector omits post_id for some comments and
            # reposted_id for reposts. The verified parent supplies that link.
            action = authored.get((item["kind"], item["source_object_id"]))
            target = None
            if action is not None:
                _require(action["round"] == number and action["agent_id"] == item["actor_id"])
                args = action["action_args"]
                if item["kind"] in ("CREATE_POST", "CREATE_COMMENT"):
                    _require(args.get("content") == item["original"])
                elif item["kind"] == "QUOTE_POST" and "quote_content" in args:
                    _require(args["quote_content"] == item["original"])
                if item["kind"] in _TARGET:
                    target = args.get(_TARGET[item["kind"]])
            if item["parent"] is not None:
                parent = deliveries.get(item["parent"])
                _require(parent is not None and parent["destination"] == platform)
                if target is None:
                    parent["subsequent_actions"] += 1
                else:
                    _require(parent["post_id"] == target)
            elif target is not None:
                _require(target not in local)
            sources[item["id"]] = item
            last_decision = number
            continue
        _integer(row.get("agent_id"), 0, actors - 1)
        if event == "propagation_feed":
            _fields(row, {"event_type", "round", "trace_id", "agent_id", "post_ids"})
            _require(policy["enabled"] and local and number > 0 and type(row["post_ids"]) is list)
            _integer(row["trace_id"], max(last_trace, last_source) + 1)
            last_trace = row["trace_id"]
            feed_traces.add(last_trace)
            last_feed = last_decision = number
            seen = set()
            for post_id in row["post_ids"]:
                _integer(post_id)
                _require(post_id in local and post_id not in seen)
                seen.add(post_id)
                item = local[post_id]
                if item["first_actor"] is None:
                    item["first_actor"] = row["agent_id"]
                item["appearances"] = (item["appearances"] or 0) + 1
            continue
        args, kind = row.get("action_args"), row.get("action_type")
        _require(type(kind) is str and kind and type(args) is dict and "seed_transfer" not in args
                 and type(row.get("success")) is bool)
        if "propagation" in args:
            _fields(args, {"content", "propagation"})
            item = args["propagation"]
            _check_record(item, policy, rounds, actors, view=False)
            _require(item["status"] == "delivered" and item["destination"] == platform
                     and item["delivery_round"] == number and last_decision < number
                     and item["trace_id"] > max(last_trace, last_source) and item["id"] not in deliveries
                     and item["post_id"] not in local
                     and _post_id(row, item["actor_id"], item["content"]) == item["post_id"])
            last_trace = item["trace_id"]
            delivered = dict(item, appearances=None, first_actor=None, subsequent_actions=0)
            deliveries[item["id"]] = local[item["post_id"]] = delivered
            continue
        last_decision = number
        if number and row["success"] and kind in _OBJECT and _OBJECT[kind] in args:
            obj = args[_OBJECT[kind]]
            _integer(obj)
            _require((kind, obj) not in authored)
            authored[kind, obj] = row
        if row["success"] and kind in _TARGET:
            target = args.get(_TARGET[kind])
            if target is not None:
                _integer(target)
                if target in local:
                    local[target]["subsequent_actions"] += 1
    for item in local.values():
        if item["appearances"] is None and last_feed >= item["delivery_round"]:
            item["appearances"] = 0
    return max(completed, last_decision)


def project_propagation(config, actions_by_platform):
    """Join every scheduling marker to its optional destination and bound only the preview."""
    _require(type(config) is dict and "dynamic_bridge" in config)
    _fields(actions_by_platform, set(_PLATFORMS))
    clock = bridge_clock_rounds(config)
    maximum = config.get("max_rounds", min(clock, 24))
    policy = configured_dynamic_bridge(config, config.get("platforms", _PLATFORMS), maximum)
    rounds = min(maximum, clock)
    actors = len(config["agent_configs"])
    sources, deliveries, reached = {}, {}, {}
    for platform in _PLATFORMS:
        reached[platform] = _journal(actions_by_platform[platform], platform, policy, rounds,
                                     actors, sources, deliveries)
    records = []
    for source in sorted(sources.values(), key=_order):
        item = deliveries.pop(source["id"], None)
        if item is not None:
            _require(source["status"] == "queued")
            expected = dict(source, status="delivered", post_id=item["post_id"],
                            trace_id=item["trace_id"], delivery_round=item["delivery_round"])
            _require(all(item[k] == value for k, value in expected.items()))
        else:
            _require(source["status"] != "queued" or source["due_round"] > reached[source["destination"]])
            item = dict(source, appearances=None, first_actor=None, subsequent_actions=0)
        records.append(item)
    _require(not deliveries)
    _check_links(records, policy)
    preview = [dict(item, original=item["original"][:256], content=item["content"][:256])
               for item in records[:_LIMIT]]
    timing = {'effective_rounds': rounds} if rounds < maximum else {}
    return dict(**timing, schema_version=1, dynamic_bridge=policy, records=preview,
                total=len(records), omitted=len(records) - len(preview))
