"""Frozen preparation controls for the paired native checkpoint profile."""

from .native_seed_contracts import BRIDGE_FIELDS, bridge_clock_rounds


PAIRED_CHECKPOINT_ROUND = "paired_checkpoint_round"
_INCOMPATIBLE = {*BRIDGE_FIELDS, "execution_controls", "reddit_checkpoint", "reddit_checkpoint_comment"}


def paired_checkpoint_round(config, max_rounds):
    """Read the planned upper bound without adding a field to legacy files."""
    if (type(config) is not dict or _INCOMPATIBLE.intersection(config)
            or type(max_rounds) is not int or not 2 <= max_rounds <= 24):
        raise ValueError("invalid paired checkpoint profile")
    cut = config.get(PAIRED_CHECKPOINT_ROUND, 1)
    if type(cut) is not int or not 1 <= cut < max_rounds:
        raise ValueError("invalid paired checkpoint round")
    return cut


def paired_checkpoint_option(options, actor_count=None):
    """Check the requested ceiling and, once selected, the actual paired roster."""
    if PAIRED_CHECKPOINT_ROUND not in options:
        return None
    maximum = options.get("max_agents")
    if (options.get("platforms") != ["twitter", "reddit"]
            or type(maximum) is not int or not 2 <= maximum <= 8
            or (actor_count is not None and (type(actor_count) is not int or not 2 <= actor_count <= maximum))):
        raise ValueError("invalid paired checkpoint selection")
    return paired_checkpoint_round(options, options.get("max_rounds"))


def configured_paired_checkpoint_round(config, platforms, max_rounds):
    """Ordinary preparations without an explicit cut keep their existing limits."""
    if PAIRED_CHECKPOINT_ROUND not in config:
        return None
    cut = paired_checkpoint_round(config, max_rounds)
    actors = config.get("agent_configs")
    if (type(platforms) not in (list, tuple) or tuple(platforms) != ("twitter", "reddit")
            or type(actors) is not list or not 2 <= len(actors) <= 8
            or any(type(row) is not dict or type(row.get("agent_id")) is not int
                   or row["agent_id"] != index for index, row in enumerate(actors))
            or max_rounds > bridge_clock_rounds(config)):
        raise ValueError("invalid prepared paired checkpoint")
    return cut


def validate_paired_checkpoint_binding(options, config):
    if PAIRED_CHECKPOINT_ROUND not in options and PAIRED_CHECKPOINT_ROUND not in config:
        return
    actual = configured_paired_checkpoint_round(config, options["platforms"], options["max_rounds"])
    if actual is None or actual != paired_checkpoint_option(options, len(config["agent_configs"])):
        raise ValueError("changed paired checkpoint round")
