"""Question-only access to a retained native owner or authenticated private cut."""

from copy import deepcopy
from datetime import datetime
from threading import current_thread
from time import monotonic
from uuid import UUID

from .native_actor_context import freeze_platform
from .native_actor_trace import ActorTrace, digest
from .native_recording_contracts import strict_json


class _Boundary:
    def __init__(self, snapshots, completed, source, *, guard=None, child_id=None, owner=None):
        if owner is not None and (
                type(owner) is not dict or set(owner) != {"run_id", "instance_id", "attempt_id"}
                or any(type(value) is not str or str(UUID(value)) != value for value in owner.values())
                or child_id is not None and owner["run_id"] != child_id):
            raise ValueError("invalid native actor owner")
        self._identity = deepcopy(owner)
        self._pending = None
        self._commands = set()
        self._owner = current_thread()
        self._guard = guard
        self._records = {}
        self._source = source
        self._child_id = child_id
        for identity, context, proof in snapshots:
            key = (identity["platform"], identity["agent_id"])
            if key in self._records:
                raise ValueError("duplicate actor slot")
            self._records[key] = (identity, context, proof)
        if not self._records:
            raise ValueError("empty actor boundary")
        self._description = dict(round=completed, roster=[row[0] for row in snapshots],
                                 context_sha256=digest([source, completed, snapshots]))
        self._trace = ActorTrace()

    def _check(self):
        if self._owner is not current_thread() or self._trace is None:
            raise ValueError("inactive actor boundary")
        if self._guard:
            self._guard()

    def describe(self):
        self._check()
        return deepcopy(self._description)

    def _slot(self, platform, agent_id):
        self._check()
        if (type(platform) is not str or type(agent_id) is not int
                or (platform, agent_id) not in self._records):
            raise ValueError("unknown actor slot")
        return self._records[platform, agent_id]

    def snapshot(self, platform, agent_id):
        """Copy a frozen review input without reserving an interaction position."""
        return deepcopy(self._slot(platform, agent_id)[1])

    def context(self, platform, agent_id, command_id=None):
        context = self._slot(platform, agent_id)[1]
        if command_id is not None:
            if (type(command_id) is not str or str(UUID(command_id)) != command_id
                    or command_id in self._commands):
                raise ValueError("duplicate or invalid actor command")
            self._commands.add(command_id)
        # The private loop is serialized. A later dispatch fences a missing reply.
        self._pending = (platform, agent_id, command_id, self._trace.position())
        return deepcopy(context)

    def record(self, platform, agent_id, command_id, prompt_sha256, answer):
        identity, _, proof = self._slot(platform, agent_id)
        pending = self._pending
        if (pending is None or pending[:2] != (platform, agent_id)
                or pending[2] != command_id and (pending[2] is not None or self._identity is not None)):
            raise ValueError("unbound actor response")
        self._pending = None
        evidence = dict(self._source, **identity, **proof, owner=self._identity, round=self._description["round"],
                        context_sha256=self._description["context_sha256"], child_id=self._child_id)
        return self._trace.append(evidence, command_id, prompt_sha256, answer, pending[3])

    def close(self):
        if self._trace is not None:
            self._trace.close()
            self._trace = self._guard = None
            self._records.clear()
            self._commands.clear()
            self._pending = None


def _completed(session, platform, deadline):
    from .native_twitter_restore import _read_lineage_input

    path = session.simulation_dir / platform / "actions.jsonl"
    raw, _, _ = _read_lineage_input(path, 8 * 1024 * 1024, deadline)
    lines = raw.rstrip(b"\r\n").rsplit(b"\n", 2)
    end = strict_json(lines[-1], 8192)
    last = strict_json(lines[-2], 8192)
    completed = end.get("total_rounds")
    if (end.get("event_type") != "simulation_end" or end.get("platform") != platform
            or type(completed) is not int or not 1 <= completed <= session.max_rounds
            or last.get("event_type") != "round_end" or type(last.get("round")) is not int
            or last["round"] != completed):
        raise ValueError("unfinished native round")
    return completed


def _clock(platform, owner):
    clock = owner.sandbox_clock
    if platform == "twitter":
        tick = clock.time_step
        if type(tick) is not int or tick < 0 or clock.get_time_step() != str(tick):
            raise ValueError("invalid Twitter clock")
        return dict(kind="twitter_step", tick=tick)
    from .native_paired_simulation import _PairedClock

    if type(clock) is _PairedClock:
        at = clock.time_transfer(None, owner.start_time)
        return dict(kind="reddit_round", tick=clock.time_step, at=at.isoformat())
    # The ordinary elapsed clock continues while the owner is retained. Only
    # the final recorded platform timestamp is reproducible at this boundary.
    at, = owner.db.execute("SELECT MAX(created_at) FROM trace").fetchone()
    return dict(kind="reddit_last_event", at=datetime.fromisoformat(at).isoformat())


def _version(session):
    if (not session._started or session._closed or session._owner_thread is not current_thread()
            or session._runner.get_loop().is_running() or set(session._results) != set(session._platforms)):
        raise ValueError("inactive native owner")
    state = []
    for platform in session._platforms:
        result = session._results[platform]
        env = result.env
        db = env.platform.db
        channel = getattr(env.channel, "_delegate", env.channel)
        if (env.platform_task.done() or db.in_transaction or not channel.receive_queue.empty()
                or env.platform_type.value != platform or env.agent_graph is not result.agent_graph
                or env.platform.channel is not env.channel):
            raise ValueError("busy native owner")
        state.append((id(env), id(db), db.total_changes, db.execute("PRAGMA data_version").fetchone(),
                      db.execute("SELECT MAX(rowid) FROM trace").fetchone()[0],
                      _clock(platform, env.platform)))
    return state


def live_boundary(session, *, owner=None):
    """Caller owns both the serialized native command loop and session.close()."""
    from .native_simulation import NativeSimulationSession

    if not isinstance(session, NativeSimulationSession):
        session = getattr(session, "_session", None)
    if not isinstance(session, NativeSimulationSession):
        raise ValueError("native owner unavailable")
    version = _version(session)

    def guard():
        if _version(session) != version:
            raise ValueError("stale native boundary")

    deadline = monotonic() + session.timeout_seconds
    rounds = {_completed(session, name, deadline) for name in session._platforms}
    if len(rounds) != 1:
        raise ValueError("inconsistent native round")
    completed, = rounds
    snapshots = []
    for platform, (_, _, _, _, cursor, clock) in zip(session._platforms, version, strict=True):
        result = session._results[platform]
        env = result.env
        snapshots.extend(freeze_platform(
            platform=platform, config=session._config, profiles=session._profiles[platform],
            graph=env.agent_graph, expected_graph=result.agent_graph, channel=env.channel,
            db=env.platform.db, clock=clock, completed=completed, cursor=cursor, deadline=deadline,
        ))
    guard()
    source = dict(mode="live", simulation_id=session.simulation_id, graph_id=session.graph_id)
    return _Boundary(snapshots, completed, source, guard=guard, owner=owner)


def restored_boundary(factory, request, *, owner=None):
    """Use a fresh process and an unused output path. Never claim a continuation."""
    from .native_actor_restore import restore_cut

    snapshots, completed = restore_cut(factory, request)
    source = dict(mode="restored", simulation_id=request.simulation_id, graph_id=factory.prepared.graph_id,
                  producer_run_id=str(request.source_run_id), checkpoint_sha256=request.checkpoint_sha256)
    return _Boundary(snapshots, completed, source, child_id=str(request.run_id), owner=owner)
