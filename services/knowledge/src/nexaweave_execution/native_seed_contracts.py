"""SDK-cold seed admission shared by owned binding and legacy native runners.

This boundary uses only the standard library. It does not load a backend,
engine, provider, model factory or database. Returned tuples snapshot the plan.
"""
from dataclasses import dataclass


SEED_BRIDGE_INDEX = "twitter_to_reddit_seed_index"
SEED_BRIDGE_DELAY = "twitter_to_reddit_seed_delay_rounds"
INFORMATION_BRIDGE = "information_bridge"
BRIDGE_FIELDS = (SEED_BRIDGE_INDEX, SEED_BRIDGE_DELAY, INFORMATION_BRIDGE)


def information_bridge(value, platforms, seed_count=None, *, max_rounds=None):
    """Validate one original seed ordinal and detach its paired transfer policy."""
    if (type(value) is not dict or set(value) != {
            "source", "distribution", "seed_index", "enabled", "delay_rounds", "transform"}
            or type(platforms) not in (list, tuple) or tuple(platforms) != ("twitter", "reddit")):
        raise ValueError("invalid information bridge")
    index, delay = value["seed_index"], value["delay_rounds"]
    if (type(value["source"]) is not str or value["source"] not in ("twitter", "reddit")
            or type(value["distribution"]) is not str or value["distribution"] not in ("shared", "source_only")
            or type(value["transform"]) is not str or value["transform"] not in ("verbatim", "quote")
            or type(value["enabled"]) is not bool
            or type(index) is not int or index < 0
            or (seed_count is not None and (type(seed_count) is not int or index >= seed_count))
            or type(delay) is not int or not 0 <= delay <= 23
            or (not value["enabled"] and delay != 0)
            or (max_rounds is not None and (type(max_rounds) is not int or delay >= max_rounds))):
        raise ValueError("invalid information bridge")
    return dict(value)


def information_bridge_option(value, platforms, seed_count=None, *, max_rounds=None):
    """Keep omission distinct from an explicit disabled distribution policy."""
    if INFORMATION_BRIDGE not in value:
        return None
    if (SEED_BRIDGE_INDEX in value or SEED_BRIDGE_DELAY in value
            or "reddit_checkpoint" in value or "reddit_checkpoint_comment" in value):
        raise ValueError("incompatible information bridge controls")
    return information_bridge(value[INFORMATION_BRIDGE], platforms, seed_count, max_rounds=max_rounds)


def seed_bridge_index(value, platforms, seed_count=None):
    """Read the optional zero-based ordinal, without supplying a default."""
    if SEED_BRIDGE_INDEX not in value:
        if SEED_BRIDGE_DELAY in value:
            raise ValueError("seed delay requires a Twitter to Reddit seed index")
        return None
    index = value[SEED_BRIDGE_INDEX]
    if (type(index) is not int or index < 0 or tuple(platforms) != ("twitter", "reddit")
            or (seed_count is not None and index >= seed_count)):
        raise ValueError("invalid Twitter to Reddit seed index")
    return index


def seed_bridge_delay(value, platforms, *, max_rounds=None):
    """Return completed destination rounds before a transfer. Absence means round zero."""
    if SEED_BRIDGE_DELAY not in value:
        return 0
    delay = value[SEED_BRIDGE_DELAY]
    if (seed_bridge_index(value, platforms) is None
            or type(delay) is not int or not 1 <= delay <= 23
            or (max_rounds is not None and (type(max_rounds) is not int or delay >= max_rounds))):
        raise ValueError("invalid Twitter to Reddit seed delay")
    return delay


def bridge_clock_rounds(config):
    """Whole decision rounds available on the native simulation clock."""
    time = config.get("time_config")
    if type(time) is not dict:
        raise ValueError("invalid delayed seed transfer clock")
    hours, minutes = time.get("total_simulation_hours"), time.get("minutes_per_round")
    if (type(hours) is not int or not 1 <= hours <= 168
            or type(minutes) is not int or not 1 <= minutes <= 1440):
        raise ValueError("seed delay exceeds the configured clock")
    return hours * 60 // minutes


def seed_bridge_config_delay(config, platforms, max_rounds, *, seed_count=None):
    """Bind a delayed transfer to both the configured clock and the launch limit."""
    policy = information_bridge_option(config, platforms, seed_count, max_rounds=max_rounds)
    delay = (policy["delay_rounds"] if policy is not None
             else seed_bridge_delay(config, platforms, max_rounds=max_rounds))
    if (delay or policy is not None) and delay >= bridge_clock_rounds(config):
        raise ValueError("seed delay exceeds the configured clock")
    return delay


def validate_bridge_binding(options, config):
    """Check published controls against the plan and the actual generated seeds."""
    if not any(key in options or key in config for key in BRIDGE_FIELDS):
        return
    platforms, rounds = options["platforms"], options["max_rounds"]
    count = len(validate_native_seed_plan(config))
    policy = information_bridge_option(options, platforms, count, max_rounds=rounds)
    delay = seed_bridge_config_delay(config, platforms, rounds, seed_count=count)
    if (policy != config.get(INFORMATION_BRIDGE)
            or seed_bridge_index(options, platforms, count) != seed_bridge_index(config, platforms, count)
            or (policy is None and seed_bridge_delay(options, platforms, max_rounds=rounds) != delay)):
        raise ValueError("changed seed transfer controls")


@dataclass(frozen=True)
class NativeSeedPost:
    actor_id: int
    content: str


def validate_native_seed_plan(config):
    """Validate the whole batch, preserving exact scalar text and source order.

    Empty/absent seeds do not impose richer actor requirements on minimal
    owned bindings. Nonempty seeds require contiguous, nonboolean actor IDs
    from the admitted configuration. Existing artifact limits bound the batch.
    """
    def refuse():
        raise ValueError("invalid native seed plan")

    if type(config) is not dict:
        refuse()
    if "event_config" not in config:
        return ()
    event = config["event_config"]
    if type(event) is not dict:
        refuse()
    posts = event.get("initial_posts", [])
    if type(posts) is not list:
        refuse()
    if not posts:
        return ()
    actors = config.get("agent_configs")
    if type(actors) is not list or not 1 <= len(actors) <= 500:
        refuse()
    for index, actor in enumerate(actors):
        if (type(actor) is not dict or type(actor.get("agent_id")) is not int
                or actor["agent_id"] != index):
            refuse()
    result = []
    for post in posts:
        if (type(post) is not dict
                or type(post.get("poster_agent_id")) is not int
                or not 0 <= post["poster_agent_id"] < len(actors)
                or type(post.get("content")) is not str):
            refuse()
        try:
            post["content"].encode("utf-8", errors="strict")
        except UnicodeError:
            refuse()
        result.append(NativeSeedPost(post["poster_agent_id"], post["content"]))
    return tuple(result)
