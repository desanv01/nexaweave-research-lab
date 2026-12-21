"""Bound, single-turn changes to an authenticated checkpoint suffix."""

from nexaweave_execution.native_run_contracts import ReplaceCommenterV1, WithholdTurnV1

from .activity_channel import publish


def _record(change, platform, number, minutes, before, after, reason):
    event = dict(
        kind="diagnostic", outcome="observed", platform=platform, round=number,
        actor_id=change.actor_id, action="", native_id=None, simulated_minutes=minutes,
        data=dict(intervention=change.to_wire(), reason=reason,
                  status="applied" if before != after else "not_applied",
                  natural_selection=before, effective_selection=after),
    )
    publish(event)
    return event


def reddit_commenter(change, original, size):
    """Keep the original next_command intact while validating the requested override."""
    if change is None:
        return original
    if (type(change) is not ReplaceCommenterV1 or type(change.actor_id) is not int
            or not 0 <= change.actor_id < size or change.actor_id == original):
        raise ValueError("invalid replacement Reddit commenter")
    change.to_wire()
    return change.actor_id


def record_commenter(change, original, effective, minutes):
    return _record(change, "reddit", 1, minutes, [original], [effective], "commenter_replaced")


class WithheldTurn:
    """Consume the conditional exclusion at the actual cut + 1, even on an empty turn."""

    def __init__(self, change, actors, completed):
        if (type(change) is not WithholdTurnV1 or type(change.actor_id) is not int
                or change.actor_id not in actors or change.platform not in ("twitter", "reddit")
                or type(change.round) is not int or change.round != completed + 1):
            raise ValueError("invalid paired turn intervention")
        change.to_wire()
        self.change = change
        self.actors = actors
        self.event = None

    def select(self, platform, number, minutes, active):
        change = self.change
        if (platform, number) != (change.platform, change.round):
            return active
        if self.event is not None:
            raise ValueError("duplicate paired intervention")
        before = [actor for actor, _ in active]
        if (any(type(actor) is not int or actor not in self.actors for actor in before)
                or len(set(before)) != len(before)):
            raise ValueError("invalid natural selection")
        effective = [pair for pair in active if pair[0] != change.actor_id]
        after = [actor for actor, _ in effective]
        self.event = _record(change, platform, number, minutes, before, after,
                             "turn_withheld" if change.actor_id in before else "not_selected")
        return effective
