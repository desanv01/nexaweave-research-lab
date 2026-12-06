"""SDK-cold seed admission shared by owned binding and legacy native runners.

This boundary uses only the standard library. It does not load a backend,
engine, provider, model factory or database. Returned tuples snapshot the plan.
"""
from dataclasses import dataclass


SEED_BRIDGE_INDEX = "twitter_to_reddit_seed_index"
SEED_BRIDGE_DELAY = "twitter_to_reddit_seed_delay_rounds"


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


def seed_bridge_config_delay(config, platforms, max_rounds):
    """Bind a delayed transfer to both the configured clock and the launch limit."""
    delay = seed_bridge_delay(config, platforms, max_rounds=max_rounds)
    if delay:
        time = config.get("time_config")
        if type(time) is not dict:
            raise ValueError("invalid delayed seed transfer clock")
        hours, minutes = time.get("total_simulation_hours"), time.get("minutes_per_round")
        if (type(hours) is not int or not 1 <= hours <= 168
                or type(minutes) is not int or not 1 <= minutes <= 1440
                or delay >= hours * 60 // minutes):
            raise ValueError("seed delay exceeds the configured clock")
    return delay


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
