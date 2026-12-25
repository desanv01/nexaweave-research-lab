"""Round-local OASIS instrumentation for the common native runner.

The installed platform has one SQLite writer. Its dispatcher introspects the
argument count of bound methods. Install wrappers on that instance only while
the runner owns the round. Leave the channel, checkpoint guards, agent memory,
SDK installation and trace schema untouched.
"""
from collections import Counter
from contextlib import ExitStack, contextmanager
from hashlib import sha256
import json
from string import Template
from types import MethodType

from app.services import activity_channel


_READS = {"refresh", "trend", "search_posts", "search_user"}
_NO_ARGS = {"do_nothing", "refresh", "trend"}
_VOTES = {
    "like_post": ("post", "like", "num_likes"),
    "dislike_post": ("post", "dislike", "num_dislikes"),
    "like_comment": ("comment", "comment_like", "num_likes"),
    "dislike_comment": ("comment", "comment_dislike", "num_dislikes"),
}
_TARGETS = {
    "follow": "followee_id", "mute": "mutee_id",
    "like_comment": "comment_id", "dislike_comment": "comment_id",
    "like_post": "post_id", "dislike_post": "post_id",
    "create_comment": "post_id", "repost": "post_id", "quote_post": "post_id",
}


def _require(condition):
    if not condition:
        raise ValueError("native evidence mismatch")


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":")).encode()).hexdigest()


def _bounded(data):
    # Only values selected by the call sites below. No raw request, prompt,
    # response, profile, memory text or native exception enters the channel.
    result = {}
    for key, value in data.items():
        if type(value) is str and len(value) > 2048:
            result[key] = value[:2048]
            result[key + "_sha256"] = _digest(value)
            result[key + "_truncated"] = True
        elif type(value) is list and len(value) > 128:
            result[key] = value[:128]
            result[key + "_sha256"] = _digest(value)
            result[key + "_count"] = len(value)
        else:
            result[key] = value
    if len(json.dumps(result, ensure_ascii=False).encode()) > 30000:
        raise ValueError("native activity oversized")
    return result


@contextmanager
def _replace(owner, name, replacement):
    # Restore even an existing instance override, including V2's guarded step.
    saved = vars(owner).get(name)
    inherited = name not in vars(owner)
    setattr(owner, name, replacement)
    try:
        yield
    finally:
        if inherited:
            delattr(owner, name)
        else:
            setattr(owner, name, saved)


def _ids(db, sql, actor):
    return [row[0] for row in db.execute(sql, (actor,))]


def _text(value):
    return (type(value) is str and value.strip() and "\0" not in value
            and not any(0xD800 <= ord(ch) <= 0xDFFF for ch in value))


def _request(action, message, data):
    """Validate shape before SQLite can coerce a boolean, float or string ID."""
    if action in _NO_ARGS:
        return None if message is None else "invalid_arguments"
    if action in ("quote_post", "create_comment"):
        if type(message) not in (list, tuple) or len(message) != 2:
            return "invalid_arguments"
        message, text = message
        if not _text(text):
            return "invalid_content"
        data["content"] = text
    if action in _TARGETS:
        if type(message) is not int or not 0 <= message < 2**53:
            return "invalid_target"
        target = _TARGETS[action]
        data[target] = message
        if target in ("comment_id", "post_id"):
            data["requested_" + target] = message
    else:
        key = "content" if action == "create_post" else "query"
        if not _text(message):
            return "invalid_" + key
        data[key] = message
    return None


def _resolve(db, actor, action, data, known):
    """Only same-platform public accounts and known (or own) objects."""
    if action in ("follow", "mute"):
        target = data[_TARGETS[action]]
        if actor == target:
            return "self_relationship"
        if not db.execute("SELECT 1 FROM user WHERE user_id=? AND agent_id=?", (target, target)).fetchone():
            return "missing_account"
        if action == "follow":
            data["counter_before"] = db.execute(
                "SELECT num_followings FROM user WHERE user_id=?", (actor,)).fetchone()[0]
            data["followers_before"] = db.execute(
                "SELECT num_followers FROM user WHERE user_id=?", (target,)).fetchone()[0]
    if "comment_id" in data:
        row = db.execute("SELECT user_id, post_id FROM comment WHERE comment_id=?",
                         (data["comment_id"],)).fetchone()
        if not row:
            return "missing_comment"
        if row[0] != actor and ("comment", data["comment_id"]) not in known:
            return "unseen_comment"
        if row[0] != actor:
            data["visibility_trace_id"] = known["comment", data["comment_id"]]
        data.update(post_id=row[1], comment_author_id=row[0])
    elif "post_id" in data:
        target = data["post_id"]
        row = db.execute("SELECT user_id, original_post_id, quote_content FROM post WHERE post_id=?",
                         (target,)).fetchone()
        if not row:
            return "missing_post"
        if row[0] != actor and ("post", target) not in known:
            return "unseen_post"
        if row[0] != actor:
            data["visibility_trace_id"] = known["post", target]
        if row[1] is not None and (row[2] is None or action == "quote_post"):
            data["post_id"] = row[1]
        owner = db.execute("SELECT user_id FROM post WHERE post_id=?", (data["post_id"],)).fetchone()
        if not owner:
            return "missing_original"
        data["post_author_id"] = owner[0]
    if action in _VOTES:
        table, _, counter = _VOTES[action]
        data["counter_before"] = db.execute(
            f"SELECT {counter} FROM {table} WHERE {table}_id=?", (data[table + "_id"],)).fetchone()[0]
    if action in ("quote_post", "repost"):
        data["counter_before"] = db.execute(
            "SELECT num_shares FROM post WHERE post_id=?", (data["post_id"],)).fetchone()[0]
    return None


def _effect(db, actor, action, data, result, trace):
    """Read the changed object and counters before releasing the transaction."""
    if action == "create_post":
        post = result["post_id"]
        _require(trace == {"post_id": post, "content": data["content"]})
        _require(db.execute("SELECT user_id, content FROM post WHERE post_id=?", (post,)).fetchone()
                 == (actor, data["content"]))
        data["post_id"] = post
    elif action == "create_comment":
        comment = result["comment_id"]
        _require(trace == {"comment_id": comment, "content": data["content"]})
        _require(db.execute("SELECT user_id, content, post_id FROM comment WHERE comment_id=?",
                            (comment,)).fetchone() == (actor, data["content"], data["post_id"]))
        data["comment_id"] = comment
    elif action in ("repost", "quote_post"):
        post = result["post_id"]
        key = "reposted_id" if action == "repost" else "quoted_id"
        _require(trace == {"new_post_id": post, key: data["requested_post_id"]})
        _require(db.execute("SELECT user_id, original_post_id, quote_content FROM post WHERE post_id=?",
                            (post,)).fetchone() == (actor, data["post_id"], data.get("content")))
        data.update(trace, original_post_id=data["post_id"])
        data["counter_after"] = db.execute(
            "SELECT num_shares FROM post WHERE post_id=?", (data["post_id"],)).fetchone()[0]
    elif action in _VOTES:
        table, vote, counter = _VOTES[action]
        field = table + "_id"
        key = vote + "_id"
        _require(trace == {field: data[field], key: result[key]})
        _require(db.execute(f"SELECT user_id, {field} FROM '{vote}' WHERE {key}=?",
                            (result[key],)).fetchone() == (actor, data[field]))
        data[key] = result[key]
        data["counter_after"] = db.execute(
            f"SELECT {counter} FROM {table} WHERE {field}=?", (data[field],)).fetchone()[0]
    elif action == "follow":
        _require(trace == {"follow_id": result["follow_id"]})
        _require(db.execute("SELECT follower_id, followee_id FROM follow WHERE follow_id=?",
                            (result["follow_id"],)).fetchone() == (actor, data["followee_id"]))
        data.update(trace)
        data["counter_after"] = db.execute(
            "SELECT num_followings FROM user WHERE user_id=?", (actor,)).fetchone()[0]
        data["followers_after"] = db.execute(
            "SELECT num_followers FROM user WHERE user_id=?", (data["followee_id"],)).fetchone()[0]
        if "followers_before" in data:
            _require(data["followers_after"] == data["followers_before"] + 1)
    elif action == "mute":
        _require(trace == {"mutee_id": data["mutee_id"]})
        _require(db.execute("SELECT muter_id, mutee_id FROM mute WHERE mute_id=?",
                            (result["mute_id"],)).fetchone() == (actor, data["mutee_id"]))
        data.update(mute_id=result["mute_id"], muter_id=actor)
    else:
        _require(action == "do_nothing" and trace == {})
    if "counter_before" in data:
        _require(data["counter_after"] == data["counter_before"] + 1)


def _observed(action, result, trace, data):
    if action.startswith("search_"):
        _require(trace == {"query": data["query"]})
        data["search_policy"] = "literal_public_v1"
    if action == "search_user":
        data["user_ids"] = [item["user_id"] for item in result.get("users", [])]
        return
    posts = result.get("posts", [])
    if action in ("refresh", "trend") and posts:
        _require(trace == {"posts": posts})
    data["post_ids"] = [post["post_id"] for post in posts]
    data["comment_ids"] = [item["comment_id"] for post in posts for item in post["comments"]]
    data["author_ids"] = [post["user_id"] for post in posts]
    data["scores"] = [post.get("score", post.get("num_likes")) for post in posts]
    data["shares"] = [post.get("num_shares") for post in posts]
    data["feed_sha256"] = _digest(posts)
    data["comment_scores"] = [item.get("score", item.get("num_likes"))
                              for post in posts for item in post["comments"]]


def _remember(known, data, trace):
    for kind in ("post", "comment"):
        for item in data.get(kind + "_ids", ()):
            known[kind, item] = trace


def _prior_views(db):
    # A V5 continuation owns a verified SQLite prefix. Restore only ordered
    # references to delivered objects. Old query-only rows prove no exposure.
    known = {}
    for trace, actor, raw in db.execute(
            "SELECT rowid,user_id,info FROM trace WHERE action IN "
            "('refresh','trend','search_posts') ORDER BY rowid"):
        info = json.loads(raw)
        if "posts" in info:
            posts = info["posts"]
            info = dict(post_ids=[p["post_id"] for p in posts],
                        comment_ids=[c["comment_id"] for p in posts for c in p["comments"]])
        _remember(known.setdefault(actor, {}), info, trace)
    return known


def _network(db, actor):
    """Bind the account counters to the same owned database and directed edges."""
    counters = db.execute("SELECT num_followers,num_followings FROM user "
                          "WHERE user_id=? AND agent_id=?", (actor, actor)).fetchone()
    incoming = _ids(db, "SELECT follower_id FROM follow WHERE followee_id=? ORDER BY follow_id", actor)
    outgoing = _ids(db, "SELECT followee_id FROM follow WHERE follower_id=? ORDER BY follow_id", actor)
    _require(counters == (len(incoming), len(outgoing))
             and len(incoming) == len(set(incoming)) and len(outgoing) == len(set(outgoing))
             and actor not in incoming and actor not in outgoing)
    return dict(num_followers=counters[0], num_followings=counters[1],
                follower_ids=incoming, followed_ids=outgoing)


def _prepare_read(platform, action, actor, data):
    if action == "trend":
        data.update(window_days=platform.trend_num_days, top_k=platform.trend_top_k)
    if action != "refresh":
        return
    db = platform.db
    data.update(_network(db, actor))
    data.update(
        feed_policy="personalized_mute_v1",
        recommendation_ids=_ids(db, "SELECT post_id FROM rec WHERE user_id=?", actor),
        muted_ids=_ids(db, "SELECT mutee_id FROM mute WHERE muter_id=?", actor),
        recommendation_limit=platform.refresh_rec_post_count,
        buffer_size=platform.max_rec_post_len,
    )
    if platform.recsys_type.value != "reddit":
        data["following_limit"] = platform.following_post_count
        data["following_post_ids"] = [row[0] for row in db.execute(
            "SELECT p.post_id FROM post p JOIN follow f ON p.user_id=f.followee_id "
            "WHERE f.follower_id=? ORDER BY p.num_likes DESC LIMIT ?",
            (actor, platform.following_post_count))]


@contextmanager
def _native_call(platform, action, data, actor):
    """Defer OASIS's statement-by-statement commits until effect validation.

    The locked SDK's platform actions execute synchronously inside its single
    writer task. No other agent can interleave an action in this transaction.
    """
    db, utils = platform.db, platform.pl_utils
    execute, render = utils._execute_db_command, utils._add_comments_to_posts

    def statement(command, args=(), commit=False):
        if action.startswith("search_") and "LIKE ?" in command:
            # Treat the user's % and _ literally, retaining parameter binding.
            command = command.replace("LIKE ?", "LIKE ? ESCAPE '!'")
            query = data["query"].replace("!", "!!").replace("%", "!%").replace("_", "!_")
            args = ("%" + query + "%",) * len(args)
        return execute(command, args, commit=False)

    def delivered(rows):
        muted = set(data["muted_ids"]) if action == "refresh" else set()
        if muted:
            rows = [row for row in rows if row[1] not in muted]
        if action == "refresh" and callable(getattr(platform, "rank_activity", None)):
            eligible = Counter(rows)
            rows = platform.rank_activity(rows, data, actor)
            _require(Counter(rows) == eligible)
        # The pinned renderer leaves num_reports uninitialized for a leading
        # quote. Supply the source row to the renderer only, never to the feed.
        if rows and rows[0][4] is not None:
            first = db.execute(
                "SELECT post_id,user_id,original_post_id,content,quote_content,"
                "created_at,num_likes,num_dislikes,num_shares FROM post WHERE post_id=?",
                (rows[0][2],)).fetchone()
            rows = [first, *rows]
            posts = render(rows)[1:]
        else:
            posts = render(rows)
        if muted:
            for item in posts:
                item["comments"] = [comment for comment in item["comments"]
                                    if comment["user_id"] not in muted]
        return posts

    _require(not db.in_transaction)
    with _replace(utils, "_execute_db_command", statement), _replace(utils, "_add_comments_to_posts", delivered):
        db.execute("BEGIN")
        try:
            yield
        finally:
            if db.in_transaction:
                db.rollback()


class RoundActivity:
    def __init__(self, env, platform, number, minutes, names):
        self.env, self.platform = env, platform
        self.number, self.minutes, self.names = number, minutes, names
        self.receipts = {}
        self.calls = Counter()
        self.automatic = set()
        self.networks = {}
        self.failure = False
        self.native = hasattr(env.platform, "pl_utils")

    def emit(self, kind, outcome, actor=None, action="", native_id=None, **data):
        if actor is not None and actor in self.names:
            data["actor_name"] = self.names[actor][:160]
        event = dict(platform=self.platform, round=self.number, actor_id=actor,
                     kind=kind, action=action, outcome=outcome, native_id=native_id,
                     simulated_minutes=self.minutes, data=_bounded(data))
        activity_channel.publish(event)
        if native_id is not None:
            self.receipts[native_id] = event

    def start(self):
        details = {"global_hour": (self.minutes // 60) % 24}
        if self.native and self.platform == "twitter":
            details["native_clock"] = str(self.env.platform.sandbox_clock.get_time_step())
        self.emit("round_start", "started", **details)
        if self.number == 0 and self.native:
            db = self.env.platform.db
            rows = db.execute("SELECT t.rowid,t.user_id,t.created_at,u.agent_id FROM trace t "
                              "LEFT JOIN user u ON t.user_id=u.user_id WHERE t.action='sign_up' ORDER BY t.rowid")
            found = set()
            for trace, actor, stamp, agent in rows:
                _require(actor == agent and actor not in found)
                found.add(actor)
                self.emit("diagnostic", "observed", actor, native_id=trace,
                          reason="signup", native_clock=str(stamp), user_id=actor)
            _require(found == {item for item, _ in self.env.agent_graph.get_agents()})

    def finish(self):
        self.emit("round_end", "completed", action_count=sum(self.calls.values()))

    @contextmanager
    def deliveries(self, logger):
        """Use the accepted native logger's acknowledgments at the point of effect.

        Preserve the exact logger object for bridge ownership and resume checks.
        """
        if not self.native or logger is None:
            yield
            return
        original = logger.log_action

        def logged(**entry):
            original(**entry)
            actor, action, args = entry["agent_id"], entry["action_type"], entry["action_args"]
            kind = ("initial_follow" if action == "FOLLOW" else
                    "transfer" if "propagation" in args or "seed_transfer" in args else "seed")
            if not entry["success"]:
                self.emit(kind, "failed", actor, action, reason="native_rejection")
                return
            reply = json.loads(entry["result"])
            db = self.env.platform.db
            trace, owner, operation, stamp, raw = db.execute(
                "SELECT rowid,user_id,action,created_at,info FROM trace ORDER BY rowid DESC LIMIT 1").fetchone()
            _require(owner == actor and operation.upper() == action and trace not in self.receipts)
            data = dict(native_clock=str(stamp))
            if action == "FOLLOW":
                data["followee_id"] = args["followee_id"]
            else:
                data["content"] = args["content"]
            _effect(db, actor, operation, data, reply, json.loads(raw))
            if "propagation" in args:
                receipt = args["propagation"]
                data.update(source_platform=receipt["source"], source_trace_id=receipt["source_trace_id"],
                            source_object_id=receipt["source_object_id"], source_action=receipt["kind"],
                            hop=receipt["hop"], source_round=receipt["source_round"],
                            transform=receipt["transform"], transfer_id=receipt["id"])
            elif "seed_transfer" in args:
                receipt = args["seed_transfer"]
                source = receipt.get("source_platform", "twitter")
                data.update(source_platform=source, source_trace_id=receipt[source + "_trace_id"],
                            source_post_id=receipt[source + "_post_id"], source_ordinal=receipt["source_ordinal"],
                            transform=receipt.get("transformation", "verbatim"))
            self.emit(kind, "committed", actor, action, trace, **data)

        with _replace(logger, "log_action", logged):
            yield

    def _method(self, action):
        original = getattr(self.env.platform, action)

        async def invoke(platform, agent_id, message):
            return await self._dispatch(original, agent_id, action, message)

        async def simple(platform, agent_id):
            return await self._dispatch(original, agent_id, action, None)

        return MethodType(simple if action in _NO_ARGS else invoke, self.env.platform)

    async def _dispatch(self, original, actor, action, message):
        # Never strand a channel consumer by raising out of Platform.running().
        # A failed evidence write poisons the round and stops further mutation.
        if self.failure:
            return {"success": False, "error": "native activity unavailable"}
        automatic = action == "refresh" and actor in self.automatic
        kind = "exposure" if automatic else "action"
        data = dict(origin="automatic" if automatic else "explicit")
        if not automatic:
            self.calls[actor] += 1
            data["call_index"] = self.calls[actor]
        try:
            result, outcome, trace = await self._perform(original, actor, action, message, data)
        except Exception:
            self.failure = True
            result = {"success": False, "error": "unverified native outcome"}
            outcome, trace, data = "uncertain", None, {"reason": "effect_unverified"}
        try:
            self.emit(kind, outcome, actor, action.upper(), trace, **data)
        except Exception:
            self.failure = True
        return result

    async def _perform(self, original, actor, action, message, data):
        platform = self.env.platform
        db = platform.db
        _require(actor in self.selected and type(actor) is int and
                 db.execute("SELECT agent_id FROM user WHERE user_id=?", (actor,)).fetchone() == (actor,))
        known = self.env._activity_known.setdefault(actor, {})
        reason = _request(action, message, data) or _resolve(db, actor, action, data, known)
        if reason:
            data["reason"] = reason
            return {"success": False, "error": reason}, "rejected", None

        _prepare_read(platform, action, actor, data)
        if action == "refresh" and actor in self.automatic:
            # A queued refresh can follow another actor's concurrent follow.
            # Retain the exact snapshot used in the text as well as the live
            # relationship state at delivery.
            snapshot = self.networks[actor]
            data.update(context_num_followers=snapshot["num_followers"],
                        context_num_followings=snapshot["num_followings"])
        before = db.execute("SELECT COALESCE(MAX(rowid),0) FROM trace").fetchone()[0]
        with _native_call(platform, action, data, actor):
            result = await original(actor) if action in _NO_ARGS else await original(actor, message)
            _require(type(result) is dict and type(result.get("success")) is bool)
            if action == "refresh" and result.get("posts") == []:
                # Nothing survived personalized filtering. Do not persist a
                # fictitious native refresh or an unfiltered feed.
                db.rollback()
                result = {"success": False, "message": "No posts found."}
            empty = (action in _READS and not result["success"] and
                     result.get("message", "").startswith("No "))
            if not result["success"] and not empty:
                error = result.get("error", "")
                if "already exists" in error or "not allowed" in error:
                    data["reason"] = "duplicate" if "already exists" in error else "self_rating"
                    return result, "rejected", None
                data["reason"] = "native_failure"
                return {"success": False, "error": "native_failure"}, "failed", None
            rows = db.execute("SELECT rowid,user_id,action,created_at,info FROM trace WHERE rowid>?",
                              (before,)).fetchall()
            if empty and action in ("trend", "refresh"):
                _require(not rows)
                trace, info = None, {}
            else:
                _require(len(rows) == 1)
                trace, owner, operation, stamp, raw = rows[0]
                _require(owner == actor and operation == action)
                data["native_clock"] = str(stamp)
                info = json.loads(raw)
            if action in _READS:
                _observed(action, result, info, data)
                outcome = "empty" if empty else "observed"
                if action.startswith("search_"):
                    # The SDK writes a query-only trace even on empty results.
                    # Preserve it and bind IDs in the same transaction.
                    info.update({key: data[key] for key in ("post_ids", "comment_ids", "user_ids")
                                 if key in data})
                    info["outcome"] = outcome
                    db.execute("UPDATE trace SET info=? WHERE rowid=?", (json.dumps(info), trace))
            else:
                _effect(db, actor, action, data, result, info)
                outcome = "abstained" if action == "do_nothing" else "committed"
            db.commit()
        if action in _READS:
            _remember(known, data, trace)
        if action == "follow":
            graph = self.env.agent_graph
            graph.add_edge(actor, data["followee_id"])
            _require((actor, data["followee_id"]) in graph.get_edges())
        return result, outcome, trace

    def _bind_network(self, stack, actor, environment):
        # The installed environment consults a process-wide DB and omits both
        # substitutions in its template. Use one snapshot per actor turn,
        # retaining its posts/groups renderer and the native prompt ordering.
        def count(field):
            if actor not in self.networks:
                self.networks[actor] = _network(self.env.platform.db, actor)
            return self.networks[actor][field]

        async def followers():
            number = count("num_followers")
            return f"I have {number} follower{'s' if number != 1 else ''}."

        async def follows():
            number = count("num_followings")
            return f"I follow {number} account{'s' if number != 1 else ''}."

        template = Template("$followers_env\n$follows_env\n" + environment.env_template.template)
        stack.enter_context(_replace(environment, "get_followers_env", followers))
        stack.enter_context(_replace(environment, "get_follows_env", follows))
        stack.enter_context(_replace(environment, "env_template", template))

    def _automatic_feed(self, actor, original):
        async def context():
            self.automatic.add(actor)
            try:
                return await original()
            finally:
                self.automatic.remove(actor)
        return context

    def _tool(self, actor, original, allowed):
        async def invoke(request):
            before = self.calls[actor]
            action = request.tool_name
            try:
                record = await original(request)
                # CAMEL converts a tool exception to an error string. Keep a
                # verified native effect and flag the separate reply failure.
                if before != self.calls[actor] and type(record.result) is not dict:
                    self.emit("diagnostic", "uncertain", actor,
                              action.upper() if action in allowed else "",
                              call_index=self.calls[actor], reason="reply_unconfirmed")
                return record
            finally:
                if before == self.calls[actor]:
                    # CAMEL can reject arguments before SocialAction invokes
                    # the writer. Retain the rejected attempt.
                    self.calls[actor] += 1
                    selected = action in allowed
                    self.emit("action" if selected else "diagnostic", "rejected", actor,
                              action.upper() if selected else "", call_index=self.calls[actor],
                              reason="invalid_arguments" if selected else "unsupported_tool")
        return invoke

    async def step(self, actions, catalog):
        if not self.native:
            await self.env.step(actions)
            return
        self.selected = {agent.social_agent_id for agent in actions}
        original = self.env._perform_llm_action
        allowed = {item.value for item in catalog}
        if not hasattr(self.env, "_activity_known"):
            self.env._activity_known = _prior_views(self.env.platform.db)

        # OASIS discards CAMEL's response when the tool list is empty.
        # Keep only a bounded reason from this turn, never the prompt.
        terminated = {}

        def observed_step(actor, step):
            async def call(*args, **kwargs):
                reply = await step(*args, **kwargs)
                if getattr(reply, "terminated", False):
                    reasons = reply.info.get("termination_reasons", [])
                    terminated[actor] = ("context_limit" if reasons == ["max_tokens_exceeded"]
                                         else "turn_terminated")
                return reply
            return call

        async def observe(agent):
            actor = agent.social_agent_id
            try:
                response = await original(agent)
            except BaseException:
                self.emit("diagnostic", "uncertain", actor, reason="interrupted_turn")
                raise
            if isinstance(response, BaseException):
                self.emit("diagnostic", "failed", actor, reason="model_error")
            elif actor in terminated:
                self.emit("diagnostic", "failed", actor, reason=terminated[actor])
            elif not self.calls[actor]:
                self.emit("diagnostic", "observed", actor, reason="no_tool_call")
            return response

        with ExitStack() as stack:
            for agent in actions:
                actor = agent.social_agent_id
                _require(self.env.agent_graph.get_agent(actor) is agent and
                         agent.env.action.agent_id == actor and
                         agent.env.action.channel is self.env.channel and
                         {tool.func.__name__ for tool in agent.action_tools} == allowed)
                self._bind_network(stack, actor, agent.env)
                stack.enter_context(_replace(agent, "astep", observed_step(actor, agent.astep)))
                stack.enter_context(_replace(agent.env, "get_posts_env",
                                             self._automatic_feed(actor, agent.env.get_posts_env)))
                stack.enter_context(_replace(agent, "_aexecute_tool",
                                             self._tool(actor, agent._aexecute_tool, allowed)))
            for action in allowed | {"refresh"}:
                stack.enter_context(_replace(self.env.platform, action, self._method(action)))
            stack.enter_context(_replace(self.env, "_perform_llm_action", observe))
            await self.env.step(actions)
        if self.failure:
            raise RuntimeError("native activity unavailable")
