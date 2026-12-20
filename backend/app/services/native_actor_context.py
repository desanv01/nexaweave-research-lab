"""Freeze only knowledge available to one OASIS actor at a held boundary."""

from datetime import datetime
import json

from .native_actor_trace import digest
from .native_recording_contracts import strict_json


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"),
                          allow_nan=False).encode("utf-8"))


def _clip(value, limit, omissions, key):
    if type(value) is not str or not value.strip():
        raise ValueError("missing actor text")
    raw = value.encode("utf-8")
    if len(raw) <= limit:
        return value
    omissions[key] = omissions.get(key, 0) + 1
    return raw[:limit].decode("utf-8", errors="ignore")


def _recent(records, limit, omissions, key):
    recent = []
    for record in reversed(records):
        cost = _size(record) + 1
        if cost > limit:
            break
        recent.append(record)
        limit -= cost
    omissions[key] = len(records) - len(recent)
    return recent[::-1]


def _actions(db, actor, platform, cursor, clock, omissions):
    # No joins to other users, posts, recommendations or the bridge journal.
    # An entry here shows an action on the account, not what the actor read.
    rows = db.execute(
        "SELECT rowid,action,created_at,CASE WHEN action IN ('create_post','create_comment') "
        "AND length(CAST(info AS blob))<=65536 THEN info END FROM trace "
        "WHERE user_id=? AND rowid<=? AND action<>'sign_up' ORDER BY rowid DESC LIMIT 33",
        (actor, cursor),
    ).fetchall()
    if len(rows) > 32:
        omissions["earlier_actions"] = True
    result = []
    for row, action, stamp, raw in reversed(rows[:32]):
        if type(action) is not str or not action.isidentifier() or len(action) > 64:
            raise ValueError("invalid actor event")
        if platform == "twitter":
            if type(stamp) is not int or not 0 <= stamp <= clock["tick"]:
                raise ValueError("invalid actor step")
        elif (type(stamp) is not str or len(stamp) > 64
              or datetime.fromisoformat(stamp) > datetime.fromisoformat(clock["at"])):
            raise ValueError("invalid actor time")
        event = {"row": row, "action": action, "at": stamp}
        if action in ("create_post", "create_comment"):
            if raw is None:
                omissions["oversized_action"] = True
            else:
                details = strict_json(raw, 65536)
                if type(details) is not dict:
                    raise ValueError("invalid actor event data")
                for key in ("post_id", "comment_id"):
                    if type(details.get(key)) is int:
                        event[key] = details[key]
                if details.get("content"):
                    event["content"] = _clip(details["content"], 512, omissions, "clipped_actions")
        result.append(event)
    return _recent(result, 1650, omissions, "omitted_actions")


def _memory(owner, budget, omissions):
    from .native_checkpoint_memory import capture_native_memory

    frame = capture_native_memory(owner.memory, expected_agent_id=owner.camel_id, budget=budget)
    records = json.loads(frame)["records"]
    turns = []
    for record in records:
        role = record["role_at_backend"]
        message = record["message"]
        # Never forward system instructions, tool metadata or tool arguments.
        # User messages are the saved observations supplied by the environment.
        if (role in ("user", "assistant") and message["__class__"] == "BaseMessage"
                and message["content"].strip()):
            turns.append({"role": role, "text": _clip(message["content"], 1200, omissions,
                                                       "clipped_memory")})
    omissions["excluded_memory_records"] = len(records) - len(turns)
    return _recent(turns, 1750, omissions, "omitted_memory")


def freeze_platform(*, platform, config, profiles, graph, expected_graph, channel,
                    db, clock, completed, cursor, deadline, signup_only=False):
    """Validate the dense mapping before projecting per-actor data."""
    from .native_checkpoint_memory import NativeMemoryCaptureBudget, resolve_native_memory_cohort
    from .native_recording_contracts import MAX_JSON

    agents = config["agent_configs"]
    ids = tuple(range(len(agents)))
    if (not 1 <= len(agents) <= 500 or len(profiles) != len(agents)
            or type(cursor) is not int or cursor < len(agents)
            or db.in_transaction or db.execute("SELECT MAX(rowid) FROM trace").fetchone() != (cursor,)
            or db.execute("SELECT user_id, agent_id, name FROM user ORDER BY user_id LIMIT 501").fetchall()
            != [(i, i, profiles[i]["username"]) for i in ids]
            or db.execute("SELECT 1 FROM trace WHERE action='interview' LIMIT 1").fetchone()):
        raise ValueError("invalid native actor cut")
    owners = resolve_native_memory_cohort(graph, expected_graph, channel, ids, deadline)
    budget = NativeMemoryCaptureBudget(max_bytes=MAX_JSON, deadline_monotonic=deadline)
    entities = set()
    snapshots = []
    for owner in owners:
        budget.check()
        index = owner.platform_id
        actor, profile = agents[index], profiles[index]
        name, entity = actor["entity_name"], actor["entity_uuid"]
        native = owner.agent.user_info
        twitter = platform == "twitter"
        bio, persona = (("description", "user_char") if twitter else ("bio", "persona"))
        if (type(actor["agent_id"]) is not int or actor["agent_id"] != index
                or type(name) is not str or not name.strip() or len(name) > 256
                or type(entity) is not str or not entity or len(entity) > 128 or entity in entities
                or profile["user_id"] != (str(index) if twitter else index)
                or profile["name"] != name or native.name != profile["username"]
                or native.description != profile[bio]
                or native.profile["other_info"]["user_profile"] != profile[persona]):
            raise ValueError("invalid native actor identity")
        entities.add(entity)
        identity = dict(platform=platform, agent_id=index, entity_id=entity, name=name)
        omissions = {"recommendations_excluded": True}
        context = dict(identity, round=completed, clock=clock, omissions=omissions,
                       persona=_clip(profile[persona], 900, omissions, "clipped_profile"),
                       bio=_clip(profile[bio], 350, omissions, "clipped_profile"),
                       account_actions=_actions(db, index, platform, cursor, clock, omissions))
        if signup_only:
            # V4 authenticates the preset signup + seed prefix and no LLM turns.
            context["memory"] = []
            omissions["memory"] = "no_conversation_at_seed_cut"
        else:
            context["memory"] = _memory(owner, budget, omissions)
        if _size(context) > 6144:
            raise ValueError("actor context too large")
        snapshots.append((identity, context, dict(native_cursor=cursor, clock=clock,
                                                   profile_sha256=digest(profile),
                                                   actor_context_sha256=digest(context))))
    return snapshots
