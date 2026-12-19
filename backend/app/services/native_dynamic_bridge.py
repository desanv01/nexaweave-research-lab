"""Deterministic propagation at the owned paired runner's common round cuts."""
import asyncio
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re

from nexaweave_execution.dynamic_bridge_contract import configured_dynamic_bridge
from nexaweave_execution.native_seed_contracts import bridge_clock_rounds


_PLATFORMS = ("twitter", "reddit")
_OTHER = {"twitter": "reddit", "reddit": "twitter"}
_MAX_ID = 2**53 - 1
_LINE_BYTES = 8192
_PHRASES = {
    "in order to": "to", "due to the fact that": "because",
    "at this point in time": "now", "for the purpose of": "for",
}
_PHRASE = re.compile(r"\b(?:" + "|".join(_PHRASES) + r")\b", re.IGNORECASE | re.ASCII)


def _require(condition):
    if not condition:
        raise ValueError("invalid native propagation state")


def _number(value, low=1, high=_MAX_ID):
    _require(type(value) is int and low <= value <= high)
    return value


def _text(value):
    _require(type(value) is str and len(value) <= 8192 and len(value.encode("utf-8")) <= 8192)
    return value


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _substitute(match):
    phrase = match.group()
    replacement = _PHRASES[phrase.lower()]
    return replacement.capitalize() if phrase[0].isupper() else replacement


def transform_content(transform, source, actor, original):
    """Use only the committed text. Mark generated framing separately from the actor."""
    _text(original)
    if transform == "verbatim":
        return original
    if transform == "quote":
        return f"[via {source} by {actor}]\n{original}"
    if transform == "summary":
        end = re.search(r"[。！？]+|[.!?]+(?=\s|$)", original)
        return original[:end.end()] if end else original
    if transform == "paraphrase":
        return "[Rule-based paraphrase]\n" + _PHRASE.sub(_substitute, original)
    if transform == "commentary":
        return (f"[Simulated commentary on {source} actor {actor}] "
                "How might this message be received here?\n" + original)
    raise ValueError("invalid propagation transform")


def _unique(pairs):
    data = dict(pairs)
    _require(len(data) == len(pairs))
    return data


def _info(raw):
    payload = json.loads(raw, object_pairs_hook=_unique)
    _require(type(payload) is dict)
    return payload


def _post(db, post_id):
    row = db.execute("SELECT user_id, content, original_post_id, quote_content "
                     "FROM post WHERE post_id = ?", (_number(post_id),)).fetchone()
    _require(row is not None)
    _number(row[0], 0)
    return row


def _source(db, kind, actor, info):
    """Return the new object ID, linked native post (if any), and authored text."""
    if kind == "CREATE_COMMENT":
        # Native comment traces omit post_id. The committed comment owns the link.
        oid = _number(info.get("comment_id"))
        row = db.execute("SELECT user_id, post_id, content FROM comment WHERE comment_id = ?",
                         (oid,)).fetchone()
        _require(row is not None and row[0] == actor and row[2] == info.get("content"))
        target = _number(row[1])
        _post(db, target)
        _require("post_id" not in info or _number(info["post_id"]) == target)
        return oid, target, _text(row[2])
    if kind == "CREATE_POST":
        oid = _number(info.get("post_id"))
        content = _text(info.get("content"))
        _require(_post(db, oid) == (actor, content, None, None))
        return oid, None, content

    oid = _number(info.get("new_post_id"))
    target = _number(info.get("quoted_id" if kind == "QUOTE_POST" else "reposted_id"))
    user, content, link, quote = _post(db, oid)
    _require(user == actor and target < oid)
    _, body, parent, annotation = _post(db, target)
    # OASIS flattens a repost of a repost, and a quote of either derivative.
    # Keep the actual trigger from the trace even when the stored link is flat.
    flattened = parent is not None and (annotation is None or kind == "QUOTE_POST")
    expected = parent if flattened else target
    _require(_number(link) == expected and link < oid)
    if flattened:
        _require(link < target)
        _, body, _, annotation = _post(db, link)
    if kind == "QUOTE_POST":
        _require(content == _text(body))
        return oid, target, _text(quote)
    # The installed schema defaults the repost's own content to the empty string.
    _require(kind == "REPOST" and content in ("", None) and quote is None)
    # A second repost of the same delivery is still an echo. Follow its
    # verified native link instead of treating the intermediate share as new.
    return oid, link, _text(annotation if annotation is not None else body)


def _cursor(db):
    _require(not db.in_transaction)
    return db.execute("SELECT COALESCE(MAX(rowid), 0) FROM trace").fetchone()[0]


def _verify_delivery(db, event, post, trace):
    row = db.execute("SELECT user_id, action, info FROM trace WHERE rowid = ?", (trace,)).fetchone()
    _require(row is not None and row[:2] == (event["actor_id"], "create_post"))
    info = _info(row[2])
    _require(set(info) == {"post_id", "content"} and _number(info["post_id"]) == post
             and info["content"] == event["content"]
             and _post(db, post) == (event["actor_id"], event["content"], None, None))


def _marker(logger, entry):
    line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
    _require(len(line.encode("utf-8")) + 2 <= _LINE_BYTES)
    with open(logger.log_path, "a", encoding="utf-8") as stream:
        stream.write(line + "\n")


class DynamicBridge:
    """One session, two ordered writers. No independent database or model client."""

    def __init__(self, config, profiles, simulation_dir, *, snapshot=None, completed_round=0,
                 max_rounds=None):
        clock = bridge_clock_rounds(config)
        limit = config.get("max_rounds", min(24, clock)) if max_rounds is None else max_rounds
        self._policy = configured_dynamic_bridge(config, config.get("platforms", _PLATFORMS), limit)
        _require(self._policy is not None and set(profiles) == set(_PLATFORMS))
        self._horizon = min(clock, limit)
        self._count = len(config["agent_configs"])
        self._names = {}
        for platform in _PLATFORMS:
            _require(len(profiles[platform]) == self._count)
            self._names[platform] = tuple(_text(row["username"]) for row in profiles[platform])
        self._root = Path(simulation_dir).resolve()
        self._owners = {}
        self._queue = {}
        self._delivered = {p: {} for p in _PLATFORMS}
        self._seen = set()
        self._turns = []
        self._pending = []
        self._active = None
        self._failed = False
        _number(completed_round, 0, self._horizon)
        _require((snapshot is None) == (completed_round == 0))
        if snapshot is not None:
            self._restore(snapshot, completed_round)

    def _actor(self, platform, result, actor_id):
        actor_id = _number(actor_id, 0, self._count - 1)
        actor = result.agent_graph.get_agent(actor_id)
        name = self._names[platform][actor_id]
        registered = result.env.platform.db.execute(
            "SELECT agent_id, name FROM user WHERE user_id = ?", (actor_id,)).fetchone()
        _require(registered == (actor_id, name) and actor.user_info.name == name
                 and _number(actor.social_agent_id, 0) == actor_id)
        return actor

    def _eligible(self, platform, kind, actor):
        policy = self._policy
        return (policy["enabled"] and policy["direction"] in ("both", platform + "_to_" + _OTHER[platform])
                and kind in policy["events"] and (policy["actors"] is None or actor in policy["actors"]))

    def _record(self, platform, number, event, queued):
        trace, kind, actor, oid, target, original = event
        _number(trace)
        _number(actor, 0, self._count - 1)
        _number(oid)
        _require(self._eligible(platform, kind, actor))
        if kind == "CREATE_POST":
            _require(target is None)
        else:
            _number(target)
        key = (platform, kind == "CREATE_COMMENT", oid)
        _require(key not in self._seen)
        self._seen.add(key)
        ident = _digest([platform, trace, kind, oid, target])
        parent = self._delivered[platform].get(target)
        hop = 1 if parent is None else parent["hop"] + 1
        policy = self._policy
        due = number + policy["delay_rounds"]
        if hop > policy["max_hops"]:
            status = "hop_limit"
        elif parent is not None and kind == "REPOST":
            status = "echo"
        elif due > self._horizon:
            status = "horizon"
        elif queued >= policy["max_per_round"]:
            status = "quota"
        else:
            status = "queued"
        content = transform_content(policy["transform"], platform, actor, original)
        return dict(id=ident, root=parent["root"] if parent else ident,
                    parent=parent["id"] if parent else None, source=platform, source_trace_id=trace,
                    source_object_id=oid, kind=kind, actor_id=actor, source_round=number,
                    destination=_OTHER[platform], due_round=due, hop=hop, transform=policy["transform"],
                    status=status, post_id=None, trace_id=None, delivery_round=None,
                    original=original, content=_text(content))

    def _arrival(self, event, post, trace):
        dest = event["destination"]
        key = (dest, False, _number(post))
        _require(key not in self._seen)
        self._seen.add(key)
        receipt = dict(event, post_id=post, trace_id=_number(trace), status="delivered",
                       delivery_round=event["due_round"])
        self._delivered[dest][post] = receipt
        return receipt

    async def _send(self, event, result, cursor, logger, names):
        platform, actor_id = event["destination"], event["actor_id"]
        actor = self._actor(platform, result, actor_id)
        db = result.env.platform.db
        previous = db.execute("SELECT COALESCE(MAX(post_id), 0) FROM post").fetchone()[0]
        name = (names or {}).get(actor_id, f"Agent_{actor_id}")
        # Bound the full logger line before making a possibly irreversible write.
        preview = dict(event, post_id=_MAX_ID, trace_id=_MAX_ID, status="delivered",
                       delivery_round=event["due_round"])
        args = dict(content=event["content"], propagation=preview)
        _require(len(json.dumps([args, name], ensure_ascii=False).encode("utf-8")) + 320 <= _LINE_BYTES)
        _require(_cursor(db) == cursor)
        try:
            reply = await actor.perform_action_by_data("create_post", content=event["content"])
        except Exception:
            raise ValueError("unconfirmed native propagation write") from None
        _require(type(reply) is dict and set(reply) == {"success", "post_id"} and reply["success"] is True)
        post = _number(reply["post_id"], previous + 1)
        trace = _cursor(db)
        _require(trace == cursor + 1 and db.execute(
            "SELECT post_id FROM post WHERE post_id > ? LIMIT 2", (previous,)).fetchall() == [(post,)])
        _verify_delivery(db, event, post, trace)
        receipt = self._arrival(event, post, trace)
        logger.log_action(round_num=event["due_round"], agent_id=actor_id, agent_name=name,
                          action_type="CREATE_POST", action_args=dict(content=event["content"], propagation=receipt),
                          result=json.dumps(reply), success=True)
        return [event["id"], post, trace]

    async def before_round(self, platform, result, round_num, cursor, action_logger, agent_names):
        # Poison on entry, including cancellation and ambiguous native outcomes.
        # Only the exact matching after_round can release the next turn.
        _require(not self._failed and self._active is None)
        self._failed = True
        _require(platform == _PLATFORMS[len(self._turns) % 2]
                 and _number(round_num, 1, self._horizon) == 1 + len(self._turns) // 2)
        env = result.env
        db = env.platform.db
        path = Path(action_logger.log_path)
        _require(env.platform_type.value == platform and result.agent_graph is env.agent_graph
                 and path.resolve() == self._root / platform / "actions.jsonl"
                 and _cursor(db) == _number(cursor, 0))
        owner = self._owners.get(platform)
        if owner is None:
            _require(all(other[1] is not db for other in self._owners.values()))
            self._owners[platform] = (result, db, action_logger)
            if round_num > 1:
                self._verify_history(platform, result)
        else:
            _require(owner[0] is result and owner[1] is db and owner[2] is action_logger)
        if round_num > 1:
            _require(self._turns[-2]["end"] == cursor)
        turn = dict(start=cursor, arrivals=[], events=[])
        for event in self._queue.pop((platform, round_num), ()):
            delivery = await self._send(event, result, cursor, action_logger, agent_names)
            turn["arrivals"].append(delivery)
            cursor = delivery[2]
        self._active = (platform, round_num, cursor, turn, asyncio.current_task())
        self._failed = False
        return cursor, len(turn["arrivals"])

    def _scan(self, platform, result, number, prior, end, logger=None):
        if not self._policy["enabled"]:
            return []
        db = result.env.platform.db
        events = []
        rows = db.execute("SELECT rowid, user_id, action, info FROM trace "
                          "WHERE rowid > ? AND rowid <= ? ORDER BY rowid", (prior, end))
        for trace, actor, action, raw in rows:
            if action == "refresh" and logger is not None and self._delivered[platform]:
                posts = _info(raw).get("posts")
                _require(type(posts) is list and posts)
                _require(all(type(item) is dict for item in posts))
                ids = {_number(item.get("post_id")) for item in posts}
                self._actor(platform, result, actor)
                _marker(logger, dict(event_type="propagation_feed", round=number, agent_id=actor,
                                     trace_id=trace, post_ids=sorted(ids.intersection(self._delivered[platform]))))
            kind = action.upper()
            if self._eligible(platform, kind, actor):
                self._actor(platform, result, actor)
                events.append([trace, kind, actor, *_source(db, kind, actor, _info(raw))])
        return events

    def _finish(self, platform, number, turn, logger=None):
        queued = 0
        previous = turn["start"] + len(turn["arrivals"])
        for event in turn["events"]:
            _require(type(event) is list and len(event) == 6 and previous < _number(event[0]) <= turn["end"])
            previous = event[0]
            record = self._record(platform, number, event, queued)
            if logger is not None:
                _marker(logger, dict(event_type="propagation", round=number, transfer=record))
            if record["status"] == "queued":
                self._pending.append(record)
                queued += 1
        self._turns.append(turn)
        if platform == "reddit":
            for event in self._pending:
                self._queue.setdefault((event["destination"], event["due_round"]), []).append(event)
            self._pending.clear()

    def after_round(self, platform, result, round_num, prior_cursor, cursor, action_logger):
        _require(not self._failed and self._active is not None)
        self._failed = True
        source, number, prior, turn, task = self._active
        owner, db, logger = self._owners[source]
        _require(platform == source and _number(round_num) == number and task is asyncio.current_task()
                 and result is owner and db is result.env.platform.db and action_logger is logger
                 and _number(prior_cursor, 0) == prior and _number(cursor, prior) == _cursor(db))
        turn["end"] = cursor
        turn["events"] = self._scan(platform, result, number, prior, cursor, logger)
        self._finish(platform, number, turn, logger)
        self._active = None
        self._failed = False

    def snapshot(self):
        """The ordered input cuts reconstruct seen objects, deliveries, and hop ancestry."""
        _require(not self._failed and self._active is None and not self._pending and len(self._turns) % 2 == 0)
        state = dict(schema_version=1, policy=self._policy, horizon=self._horizon,
                     completed_round=len(self._turns) // 2, turns=self._turns,
                     queue=[event for key in sorted(self._queue) for event in self._queue[key]])
        return deepcopy(dict(state, sha256=_digest(state)))

    def _restore(self, snapshot, completed):
        # The enclosing V5 bundle authenticates these cuts. Replay only their
        # deterministic state transitions, never the native calls or log writes.
        _require(type(snapshot) is dict and type(snapshot.get("turns")) is list
                 and len(snapshot["turns"]) == completed * 2)
        for index, turn in enumerate(deepcopy(snapshot["turns"])):
            platform, number = _PLATFORMS[index % 2], index // 2 + 1
            _require(type(turn) is dict and set(turn) == {"start", "end", "events", "arrivals"}
                     and type(turn["events"]) is list and type(turn["arrivals"]) is list)
            cursor = _number(turn["start"], 0)
            _require(number == 1 or cursor == self._turns[-2]["end"])
            due = self._queue.pop((platform, number), [])
            _require(len(due) == len(turn["arrivals"]))
            for event, receipt in zip(due, turn["arrivals"]):
                _require(type(receipt) is list and len(receipt) == 3 and receipt[0] == event["id"]
                         and _number(receipt[2]) == cursor + 1)
                self._arrival(event, receipt[1], receipt[2])
                cursor += 1
            _number(turn["end"], cursor)
            self._finish(platform, number, turn)
        _require(_digest(self.snapshot()) == _digest(snapshot))

    def _verify_history(self, platform, result):
        """Rebind the restored cut to this platform's authenticated live owner."""
        db = result.env.platform.db
        for number, turn in enumerate(self._turns[_PLATFORMS.index(platform)::2], 1):
            for ident, post, trace in turn["arrivals"]:
                event = self._delivered[platform][post]
                _require(event["id"] == ident)
                self._actor(platform, result, event["actor_id"])
                _verify_delivery(db, event, post, trace)
            prior = turn["start"] + len(turn["arrivals"])
            _require(self._scan(platform, result, number, prior, turn["end"]) == turn["events"])

    def validate_restored(self, results):
        """Check both opened V5 stores before the coordinator grants either writer a turn."""
        _require(not self._failed and not self._owners and self._turns and set(results) == set(_PLATFORMS))
        self._failed = True
        _require(results["twitter"].env.platform.db is not results["reddit"].env.platform.db)
        for index, platform in enumerate(_PLATFORMS):
            result = results[platform]
            _require(result.env.platform_type.value == platform and result.agent_graph is result.env.agent_graph
                     and _cursor(result.env.platform.db) == self._turns[index - 2]["end"])
            self._verify_history(platform, result)
        self._failed = False
