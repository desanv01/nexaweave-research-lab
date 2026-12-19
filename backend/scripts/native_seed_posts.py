"""Execute admitted seeds through the owned native agent/platform API.

No SDK import or SQLite connection creation occurs here. The caller supplies
its reset environment; evidence reads use that platform's existing connection.
"""
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
import json
from dataclasses import dataclass

from nexaweave_execution.native_seed_contracts import (
    BRIDGE_FIELDS, INFORMATION_BRIDGE, SEED_BRIDGE_DELAY, NativeSeedPost, information_bridge_option,
    seed_bridge_config_delay, seed_bridge_delay, seed_bridge_index, validate_native_seed_plan)


class NativeSeedError(RuntimeError):
    """Fixed, safe code; native exception/response text stays out of diagnostics."""


@dataclass(frozen=True)
class NativeSeedResult:
    successful_count: int
    trace_cursor: int


@dataclass(frozen=True)
class _SeedTransfer:
    ordinal: int
    post: NativeSeedPost
    post_id: int
    trace_id: int


@dataclass(frozen=True)
class _BridgePolicy:
    seed_index: int
    delay_rounds: int
    source: str = "twitter"
    distribution: str = "shared"
    enabled: bool = True
    transform: str = "verbatim"
    legacy: bool = False

    @property
    def destination(self):
        return "reddit" if self.source == "twitter" else "twitter"

    def delivery_post(self, post):
        if self.transform == "quote":
            return NativeSeedPost(post.actor_id, f"[via {self.source} by {post.actor_id}]\n{post.content}")
        return post

    def evidence(self, transfer, post_id, trace_id):
        ids = {self.source: (transfer.post_id, transfer.trace_id), self.destination: (post_id, trace_id)}
        record = dict(source_ordinal=transfer.ordinal,
                      twitter_post_id=ids["twitter"][0], twitter_trace_id=ids["twitter"][1],
                      reddit_post_id=ids["reddit"][0], reddit_trace_id=ids["reddit"][1])
        if not self.legacy:
            record.update(source_platform=self.source, destination_platform=self.destination,
                          transformation=self.transform)
        return record


def _bridge_policy(config, platforms, seed_count, max_rounds=None):
    value = information_bridge_option(config, platforms, seed_count, max_rounds=max_rounds)
    if value is not None:
        return _BridgePolicy(**value)
    index = seed_bridge_index(config, platforms, seed_count)
    if index is None:
        return None
    delay = seed_bridge_delay(config, platforms, max_rounds=max_rounds)
    return _BridgePolicy(index, delay, legacy=True)


class _OwnedSeedBridge:
    def __init__(self, policy, config, plan, profiles, results):
        self.policy, self.config, self.plan = policy, config, plan
        self.profiles, self.results = profiles, results
        self.task = asyncio.current_task()
        self.source_cursor = None
        self.pending = None
        self.source_verified = False
        self.delivered_post = None
        self.horizon = None
        self.destination_seeded = False
        self.completed = False

    def require_owner(self, config, plan, platform, env, action_logger):
        result = self.results.get(platform)
        if (asyncio.current_task() is not self.task or config is not self.config or plan != self.plan
                or _bridge_policy(config, ('twitter', 'reddit'), len(plan), self.horizon) != self.policy
                or ((self.policy.delay_rounds or not self.policy.legacy) and self.horizon is None)
                or result is None or result.env is not env or result.agent_graph is not env.agent_graph
                or action_logger is None):
            raise NativeSeedError('native_seed_bridge_mismatch')

    def check_actor(self, env, platform, post):
        agent = env.agent_graph.get_agent(post.actor_id)
        username = self.profiles[platform][post.actor_id]['username']
        registered = env.platform.db.execute(
            'SELECT agent_id, name FROM user WHERE user_id = ?', (post.actor_id,),
        ).fetchone()
        if (type(agent.social_agent_id) is not int or agent.social_agent_id != post.actor_id
                or agent.user_info.name != username or registered != (post.actor_id, username)):
            raise NativeSeedError('native_seed_bridge_mismatch')

    def verify_source(self, result):
        transfer = self.pending
        if (asyncio.current_task() is not self.task or result is not self.results.get(self.policy.source)
                or type(transfer) is not _SeedTransfer
                or self.source_verified or self.source_cursor is None):
            raise NativeSeedError('native_seed_bridge_mismatch')
        env = result.env
        self.check_actor(env, self.policy.source, transfer.post)
        db = env.platform.db
        trace = db.execute(
            "SELECT rowid, user_id, info FROM trace WHERE rowid > ? AND rowid <= ? "
            "AND action = 'create_post' ORDER BY rowid LIMIT 1 OFFSET ?",
            (self.source_cursor, transfer.trace_id, transfer.ordinal),
        ).fetchone()
        if (_committed_post(db, transfer.post, transfer.post_id, trace) != transfer.trace_id
                or transfer.ordinal != self.policy.seed_index or transfer.post != self.plan[transfer.ordinal]):
            raise NativeSeedError('native_seed_bridge_mismatch')
        self.source_verified = True

    def destination(self, env):
        transfer = self.pending
        if (not self.source_verified or type(transfer) is not _SeedTransfer or self.completed
                or env.platform.db is self.results[self.policy.source].env.platform.db):
            raise NativeSeedError('native_seed_bridge_mismatch')
        self.check_actor(env, self.policy.destination, transfer.post)
        return transfer


_SEED_BRIDGE = ContextVar('owned_native_seed_bridge', default=None)


@contextmanager
def owned_seed_bridge(config, platforms, profiles, results):
    if not any(field in config for field in BRIDGE_FIELDS):
        yield None
        return
    plan = validate_native_seed_plan(config)
    policy = _bridge_policy(config, platforms, len(plan))
    bridge = _OwnedSeedBridge(policy, config, plan, profiles, results)
    token = _SEED_BRIDGE.set(bridge)
    try:
        yield bridge
        if not bridge.completed:
            raise NativeSeedError('native_seed_bridge_mismatch')
    finally:
        bridge.pending = None
        _SEED_BRIDGE.reset(token)


def validate_seed_bridge_horizon(config, effective_rounds):
    """Bind the actual capped horizon before either platform emits a seed."""
    bridge = _SEED_BRIDGE.get()
    if (bridge is None or bridge.config is not config or bridge.task is not asyncio.current_task()
            or type(effective_rounds) is not int
            or _bridge_policy(config, ('twitter', 'reddit'), len(bridge.plan), effective_rounds) != bridge.policy
            or (bridge.policy.legacy and not bridge.policy.delay_rounds)
            or bridge.horizon not in (None, effective_rounds)):
        raise NativeSeedError('native_seed_bridge_mismatch')
    bridge.horizon = effective_rounds


def validate_information_bridge_clock(config, max_rounds):
    """Check both raw clock values before the runner computes its capped horizon."""
    seed_bridge_config_delay(config, ("twitter", "reddit"), max_rounds)


def delayed_seed_destination(config, platform):
    """Route only the destination's rounds through the owned transfer boundary."""
    if INFORMATION_BRIDGE not in config:
        return platform == "reddit" and SEED_BRIDGE_DELAY in config
    bridge = _SEED_BRIDGE.get()
    if bridge is None or config is not bridge.config or bridge.policy.legacy:
        raise NativeSeedError('native_seed_bridge_mismatch')
    return bridge.policy.delay_rounds > 0 and platform == bridge.policy.destination


def native_trace_cursor(env):
    return env.platform.db.execute(
        "SELECT COALESCE(MAX(rowid), 0) FROM trace").fetchone()[0]


def _committed_post(db, post, post_id, trace):
    row = db.execute('SELECT user_id, content FROM post WHERE post_id = ?', (post_id,)).fetchone()
    if db.in_transaction or trace is None or row != (post.actor_id, post.content):
        raise NativeSeedError('native_seed_outcome_uncertain')
    trace_id, actor_id, info = trace
    info = json.loads(info)
    if (type(trace_id) is not int or trace_id <= 0 or actor_id != post.actor_id
            or type(info) is not dict or type(info.get('post_id')) is not int
            or info['post_id'] != post_id or info.get('content') != post.content):
        raise NativeSeedError('native_seed_outcome_uncertain')
    return trace_id


def _seed_actor(env, post):
    actor = env.agent_graph.get_agent(post.actor_id)
    if (type(actor.social_agent_id) is not int or actor.social_agent_id != post.actor_id
            or not callable(actor.perform_action_by_data)):
        raise NativeSeedError("native_seed_actor_mismatch")
    return actor


async def _commit_seed(env, post, actor, logger, names, *, round_num=0, bridge=None, transfer=None):
    db = env.platform.db
    before_trace = native_trace_cursor(env)
    before_post = db.execute("SELECT COALESCE(MAX(post_id), 0) FROM post").fetchone()[0]
    if transfer is not None:
        bridge.pending = None  # Consume before the effect, including unknown outcomes.
    response = await actor.perform_action_by_data("create_post", content=post.content)
    name = (names or {}).get(post.actor_id, f"Agent_{post.actor_id}") if logger is not None else None
    if type(response) is dict and response.get("success") is False:
        if logger is not None:
            logger.log_action(round_num=round_num, agent_id=post.actor_id, agent_name=name,
                action_type="CREATE_POST", action_args={"content": post.content},
                result="native_seed_response_failed", success=False)
        raise NativeSeedError("native_seed_response_failed")
    if (type(response) is not dict or set(response) != {"success", "post_id"}
            or response["success"] is not True or type(response["post_id"]) is not int
            or response["post_id"] <= max(0, before_post)):
        raise NativeSeedError("native_seed_outcome_uncertain")
    post_id = response["post_id"]
    traces = db.execute(
        "SELECT rowid, user_id, info FROM trace "
        "WHERE rowid > ? AND action = ? ORDER BY rowid LIMIT 2",
        (before_trace, "create_post")).fetchall()
    if len(traces) != 1:
        raise NativeSeedError("native_seed_outcome_uncertain")
    trace_id = _committed_post(db, post, post_id, traces[0])
    if round_num and db.execute("SELECT count(*) FROM trace WHERE rowid > ?", (before_trace,)).fetchone()[0] != 1:
        raise NativeSeedError("native_seed_outcome_uncertain")
    if logger is not None:
        args = {"content": post.content}
        if transfer is not None:
            args['seed_transfer'] = bridge.policy.evidence(transfer, post_id, trace_id)
        logger.log_action(round_num=round_num, agent_id=post.actor_id, agent_name=name,
            action_type="CREATE_POST", action_args=args, result=json.dumps(response), success=True)
    if transfer is not None:
        bridge.delivered_post = post_id
        bridge.completed = True
    return post_id, trace_id


def bind_transfer_target(env, action):
    """Restore response targets omitted by the compact native trace projection.

    A response still counts when its actor or event type is excluded from
    forwarding. Use the committed object's owner and link, never its text.
    """
    kind = action['action_type']
    if kind not in ('CREATE_COMMENT', 'REPOST'):
        return
    args = action['action_args']
    if kind == 'CREATE_COMMENT':
        oid = args.get('comment_id')
        query = 'SELECT user_id, post_id FROM comment WHERE comment_id = ?'
        field = 'post_id'
    else:
        oid = args.get('new_post_id')
        query = 'SELECT user_id, original_post_id FROM post WHERE post_id = ?'
        field = 'reposted_id'
    if type(oid) is not int or oid < 1:
        raise NativeSeedError('native_response_target_mismatch')
    row = env.platform.db.execute(query, (oid,)).fetchone()
    if (not row or row[0] != action['agent_id'] or type(row[1]) is not int or row[1] < 1
            or (field in args and (type(args[field]) is not int or args[field] != row[1]))):
        raise NativeSeedError('native_response_target_mismatch')
    args[field] = row[1]


def record_bridge_feeds(env, platform, round_num, cursor, logger):
    """Keep only the transferred ID and the actor/trace of each returned feed.

    The native refresh trace contains the complete feed, including unrelated
    posts. Never copy feed text into the journal. A successful feed response
    establishes availability to the actor, not attention or influence.
    """
    bridge = _SEED_BRIDGE.get()
    if (bridge is None or bridge.policy.legacy or bridge.delivered_post is None
            or platform != bridge.policy.destination):
        return
    if (bridge.task is not asyncio.current_task() or bridge.results[platform].env is not env
            or logger is None or not bridge.completed):
        raise NativeSeedError('native_seed_bridge_mismatch')
    rows = env.platform.db.execute(
        "SELECT rowid, user_id, info FROM trace WHERE rowid > ? AND action='refresh' ORDER BY rowid",
        (cursor,))
    with open(logger.log_path, 'a', encoding='utf-8') as stream:
        for trace, actor, raw in rows:
            payload = json.loads(raw)
            posts = payload.get('posts')
            if (type(posts) is not list or not posts
                    or any(type(item) is not dict or type(item.get('post_id')) is not int for item in posts)):
                continue  # Unrecognized trace shape does not establish absence.
            stream.write(json.dumps(dict(event_type='bridge_feed', round=round_num, agent_id=actor,
                trace_id=trace, post_id=bridge.delivered_post,
                returned=any(row['post_id'] == bridge.delivered_post for row in posts))) + '\n')


async def apply_delayed_seed_transfer(env, config, round_num, prior_cursor, action_logger, agent_names=None):
    """Consume a verified pending transfer at its one admitted destination boundary."""
    try:
        bridge = _SEED_BRIDGE.get()
        if (bridge is None or not bridge.policy.delay_rounds or not bridge.policy.enabled
                or env.platform_type.value != bridge.policy.destination):
            raise NativeSeedError('native_seed_bridge_mismatch')
        bridge.require_owner(config, validate_native_seed_plan(config), bridge.policy.destination, env, action_logger)
        due = bridge.policy.delay_rounds + 1
        if (not bridge.destination_seeded or not bridge.source_verified
                or (round_num > due and not bridge.completed)):
            raise NativeSeedError('native_seed_bridge_mismatch')
        if round_num != due:
            return NativeSeedResult(0, prior_cursor)
        if native_trace_cursor(env) != prior_cursor:
            raise NativeSeedError('native_seed_bridge_mismatch')
        transfer = bridge.destination(env)
        post = bridge.policy.delivery_post(transfer.post)
        actor = _seed_actor(env, post)
        await env.platform.update_rec_table()
        if native_trace_cursor(env) != prior_cursor:
            raise NativeSeedError('native_seed_bridge_mismatch')
        _, trace_id = await _commit_seed(env, post, actor, action_logger, agent_names,
                                        round_num=round_num, bridge=bridge, transfer=transfer)
        return NativeSeedResult(1, trace_id)
    except (asyncio.CancelledError, NativeSeedError):
        raise
    except Exception:
        raise NativeSeedError("native_seed_outcome_uncertain") from None


async def apply_native_seed_posts(env, config, platform, action_logger=None,
                                  agent_names=None):
    """Apply each seed once, in source order, then advance Twitter once.

    Success requires the exact native response plus a new committed post and
    matching trace beyond the pre-action cursor. Partial/unknown effects are
    retained and never retried. Only declared response failure gets a failure
    action record; unknown outcomes get no invented outcome record.
    """
    plan = validate_native_seed_plan(config)
    try:
        actual_platform = env.platform_type.value
        if platform not in ("twitter", "reddit") or actual_platform != platform:
            raise NativeSeedError("native_seed_platform_mismatch")
        bridge = _SEED_BRIDGE.get()
        transfer = None
        if bridge is not None:
            bridge.require_owner(config, plan, platform, env, action_logger)
            policy = bridge.policy
            if platform == policy.destination:
                if bridge.destination_seeded:
                    raise NativeSeedError('native_seed_bridge_mismatch')
                selected = bridge.destination(env)
                if policy.distribution == "source_only":
                    plan = plan[:policy.seed_index] + plan[policy.seed_index + 1:]
                if policy.enabled and not policy.delay_rounds:
                    transfer = selected
                    plan += (policy.delivery_post(transfer.post),)
                bridge.destination_seeded = True
            elif bridge.source_cursor is not None:
                raise NativeSeedError('native_seed_bridge_mismatch')
            else:
                bridge.source_cursor = native_trace_cursor(env)
        elif any(field in config for field in BRIDGE_FIELDS):
            raise NativeSeedError('native_seed_bridge_mismatch')
        # Resolve the entire plan before refresh or the first seed effect.
        actors = [_seed_actor(env, post) for post in plan]
        cursor = native_trace_cursor(env)
        if plan:
            await env.platform.update_rec_table()
        successful = 0
        for ordinal, (post, actor) in enumerate(zip(plan, actors)):
            post_id, trace_id = await _commit_seed(env, post, actor, action_logger, agent_names,
                bridge=bridge, transfer=transfer if ordinal == len(plan) - 1 else None)
            if bridge is not None and platform == policy.source and ordinal == policy.seed_index:
                bridge.pending = _SeedTransfer(ordinal, post, post_id, trace_id)
            successful += 1
        if plan and platform == "twitter":
            env.platform.sandbox_clock.time_step += 1
        if bridge is not None and platform == policy.destination and not policy.enabled:
            bridge.pending = None
            bridge.completed = True
        return NativeSeedResult(successful, native_trace_cursor(env) if plan else cursor)
    except asyncio.CancelledError:
        raise
    except NativeSeedError:
        raise
    except Exception:
        raise NativeSeedError("native_seed_outcome_uncertain") from None
