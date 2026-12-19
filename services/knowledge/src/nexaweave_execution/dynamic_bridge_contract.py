"""Pure admission of live propagation for paired native simulations."""

from .native_seed_contracts import BRIDGE_FIELDS, bridge_clock_rounds


DYNAMIC_BRIDGE = "dynamic_bridge"
TRANSFER_FIELDS = (*BRIDGE_FIELDS, DYNAMIC_BRIDGE)
_EVENTS = ("CREATE_POST", "CREATE_COMMENT", "QUOTE_POST", "REPOST")
_DIRECTIONS = ("both", "twitter_to_reddit", "reddit_to_twitter")
_TRANSFORMS = ("verbatim", "quote", "summary", "paraphrase", "commentary")
_FIELDS = {"enabled", "direction", "events", "actors", "delay_rounds", "max_per_round",
           "max_hops", "transform"}
_INCOMPATIBLE = {*BRIDGE_FIELDS, "reddit_checkpoint", "reddit_checkpoint_comment"}


def dynamic_bridge(value, platforms, *, max_rounds, actor_count=None, config=None):
    """Return a detached policy. Disabled experiments retain all admission checks."""
    if (type(value) is not dict or set(value) != _FIELDS
            or type(platforms) not in (list, tuple) or tuple(platforms) != ("twitter", "reddit")
            or type(max_rounds) is not int or not 2 <= max_rounds <= 24
            or type(value["enabled"]) is not bool
            or type(value["direction"]) is not str or value["direction"] not in _DIRECTIONS
            or type(value["transform"]) is not str or value["transform"] not in _TRANSFORMS):
        raise ValueError("invalid dynamic bridge")
    for key in ("max_per_round", "max_hops"):
        if type(value[key]) is not int or not 1 <= value[key] <= 8:
            raise ValueError("invalid dynamic bridge limit")
    delay = value["delay_rounds"]
    if type(delay) is not int or not 1 <= delay < max_rounds:
        raise ValueError("invalid dynamic bridge delay")
    if config is not None:
        if (type(config) is not dict or _INCOMPATIBLE.intersection(config)
                or delay >= bridge_clock_rounds(config)):
            raise ValueError("incompatible dynamic bridge configuration")

    events = value["events"]
    if (type(events) is not list or not 1 <= len(events) <= len(_EVENTS)
            or any(type(event) is not str for event in events)
            or events != [event for event in _EVENTS if event in events]):
        raise ValueError("invalid dynamic bridge event order")
    # Without a frozen roster (e.g. an observation DTO), use the native actor ceiling.
    limit = 500 if actor_count is None else actor_count
    if type(limit) is not int or not 1 <= limit <= 500:
        raise ValueError("invalid dynamic bridge actor count")
    actors = value["actors"]
    if actors is not None:
        if (type(actors) is not list or not 1 <= len(actors) <= limit
                or any(type(actor) is not int or not 0 <= actor < limit for actor in actors)
                or actors != sorted(set(actors))):
            raise ValueError("invalid dynamic bridge actor selection")
    return dict(value, events=list(events), actors=None if actors is None else list(actors))


def dynamic_bridge_option(options, actor_count):
    if DYNAMIC_BRIDGE not in options:
        return None
    if _INCOMPATIBLE.intersection(options):
        raise ValueError("incompatible dynamic bridge options")
    return dynamic_bridge(options[DYNAMIC_BRIDGE], options["platforms"],
                          max_rounds=options["max_rounds"], actor_count=actor_count)


def configured_dynamic_bridge(config, platforms, max_rounds):
    """Verify actual roster ordinals even when the generated seed batch is empty."""
    if DYNAMIC_BRIDGE not in config:
        return None
    actors = config.get("agent_configs")
    if (type(actors) is not list or not 1 <= len(actors) <= 500
            or any(type(row) is not dict or type(row.get("agent_id")) is not int
                   or row["agent_id"] != index for index, row in enumerate(actors))):
        raise ValueError("invalid dynamic bridge roster")
    return dynamic_bridge(config[DYNAMIC_BRIDGE], platforms, max_rounds=max_rounds,
                          actor_count=len(actors), config=config)


def validate_dynamic_bridge_binding(options, config):
    if DYNAMIC_BRIDGE not in options and DYNAMIC_BRIDGE not in config:
        return
    actual = configured_dynamic_bridge(config, options["platforms"], options["max_rounds"])
    if actual is None or actual != dynamic_bridge_option(options, len(config["agent_configs"])):
        raise ValueError("changed dynamic bridge policy")
