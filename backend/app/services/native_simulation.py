"""Trusted, owned in-process lifecycle for prepared native OASIS simulations.

This module does not select a provider or construct a model. Callers supply
CAMEL-compatible model objects under a separate, approved budget policy.
"""

from __future__ import annotations

import asyncio
from contextlib import ExitStack, asynccontextmanager, contextmanager
import csv
from datetime import datetime
import hashlib
from importlib.metadata import version
import json
import math
import os
import random
import sqlite3
import stat
import time
import uuid
from pathlib import Path
from threading import current_thread

from .knowledge_report_tools import NeutralCapabilityError
from .native_controls import parse_execution_controls
from .native_reddit_profiles import (build_reddit_agent_graph,
                                     validate_reddit_profile)
from .native_startup_diagnostic import observe_startup
from .zep_tools import AgentInterview, InterviewResult


def _bounded_json(path: Path):
    if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
        raise NeutralCapabilityError("invalid_request")
    with path.open(encoding="utf-8") as stream:
        return json.load(stream)


def _read_runner_config(path: Path):
    if not path.is_file():
        raise NeutralCapabilityError("invalid_request")
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        if not 1 <= before.st_size <= 2 * 1024 * 1024:
            raise NeutralCapabilityError("invalid_request")
        raw = stream.read(before.st_size)
        after = os.fstat(stream.fileno())
        if (len(raw) != before.st_size or after.st_size != before.st_size
                or after.st_mtime_ns != before.st_mtime_ns):
            raise NeutralCapabilityError("invalid_request")
    digest = hashlib.sha256(raw).hexdigest()
    return json.loads(raw.decode("utf-8")), digest


_CHILD_DATABASE_LIMIT = 64 * 1024 * 1024
_CHILD_DATABASE_CHUNK = 64 * 1024


def _child_deadline(deadline):
    if time.monotonic() >= deadline:
        raise NeutralCapabilityError("invalid_request")


def _child_stat(path):
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise NeutralCapabilityError("invalid_request")
    return info


def _child_no_sidecars(path):
    for suffix in ("-journal", "-wal", "-shm"):
        try:
            path.with_name(path.name + suffix).lstat()
        except FileNotFoundError:
            continue
        raise NeutralCapabilityError("invalid_request")


def _child_file_identity(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise NeutralCapabilityError("invalid_request")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _verify_child_database(child_dir, database_bytes, database_sha256, deadline):
    from .native_recording_contracts import HEX

    if (type(database_bytes) is not int or not 1 <= database_bytes <= _CHILD_DATABASE_LIMIT
            or type(database_sha256) is not str or not HEX.fullmatch(database_sha256)
            or type(deadline) not in (int, float)):
        raise NeutralCapabilityError("invalid_request")
    try:
        if not math.isfinite(deadline):
            raise NeutralCapabilityError("invalid_request")
        _child_deadline(deadline)
        directory = Path(child_dir)
        if not directory.is_absolute() or directory.resolve(strict=True) != directory:
            raise NeutralCapabilityError("invalid_request")
        for ancestor in (*directory.parents, directory):
            _child_deadline(deadline)
            if not stat.S_ISDIR(_child_stat(ancestor).st_mode):
                raise NeutralCapabilityError("invalid_request")
        path = directory / "native.sqlite3"
        _child_no_sidecars(path)
        identity = _child_file_identity(_child_stat(path))
        if identity[2] != database_bytes:
            raise NeutralCapabilityError("invalid_request")

        digest = hashlib.sha256()
        remaining = database_bytes
        with path.open("rb") as stream:
            opened = _child_file_identity(os.fstat(stream.fileno()))
            # Windows path and descriptor stat expose different ctime semantics.
            common_fields = 4 if os.name == "nt" else 5
            if opened[:common_fields] != identity[:common_fields]:
                raise NeutralCapabilityError("invalid_request")
            while remaining:
                _child_deadline(deadline)
                chunk = stream.read(min(remaining, _CHILD_DATABASE_CHUNK))
                if not chunk:
                    raise NeutralCapabilityError("invalid_request")
                # A closed WAL database can have no sidecars before SQLite opens it.
                if remaining == database_bytes and (
                        len(chunk) < 100 or not chunk.startswith(b"SQLite format 3\x00")
                        or chunk[18:20] != b"\x01\x01"):
                    raise NeutralCapabilityError("invalid_request")
                remaining -= len(chunk)
                digest.update(chunk)
            _child_deadline(deadline)
            extra = stream.read(1)
            descriptor_after = _child_file_identity(os.fstat(stream.fileno()))
            path_after = _child_file_identity(_child_stat(path))
            if (extra or descriptor_after != opened or path_after != identity
                    or descriptor_after[:common_fields] != path_after[:common_fields]
                    or digest.hexdigest() != database_sha256):
                raise NeutralCapabilityError("invalid_request")
        _child_no_sidecars(path)
        _child_deadline(deadline)
    except (OSError, RuntimeError, TypeError, ValueError, OverflowError):
        raise NeutralCapabilityError("invalid_request") from None
    return path, identity


def _bind_prestart_twitter_child(path, identity, clock, start_time, deadline, handles):
    from oasis.clock.clock import Clock
    from oasis.social_platform.channel import Channel
    from oasis.social_platform.platform import Platform
    from oasis.social_platform.platform_utils import PlatformUtils
    from oasis.social_platform.typing import RecsysType

    if type(clock) is not Clock or type(start_time) is not datetime:
        raise NeutralCapabilityError("invalid_request")

    _child_deadline(deadline)
    _child_no_sidecars(path)
    if _child_file_identity(_child_stat(path)) != identity:
        raise NeutralCapabilityError("invalid_request")
    connection = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0)
    handles.callback(connection.close)
    cursor = connection.cursor()
    handles.callback(cursor.close)
    main = cursor.execute("PRAGMA database_list").fetchall()
    if (len(main) != 1 or main[0][1] != "main" or not main[0][2]
            or Path(main[0][2]).resolve(strict=True) != path
            or cursor.connection is not connection or connection.in_transaction):
        raise NeutralCapabilityError("internal_error")
    cursor.execute("PRAGMA synchronous = OFF")
    cursor.execute("PRAGMA query_only = ON")
    if (cursor.execute("PRAGMA synchronous").fetchone() != (0,)
            or cursor.execute("PRAGMA query_only").fetchone() != (1,)):
        raise NeutralCapabilityError("internal_error")

    class PrestartTwitterPlatform(Platform):
        """Pinned native behavior bound to handles owned by this context."""

        def __init__(self):
            self.db_path = str(path)
            self.db = connection
            self.db_cursor = cursor
            self.sandbox_clock = clock
            self.start_time = start_time
            self.channel = Channel()
            self.show_score = False
            self.allow_self_rating = True
            self.recsys_type = RecsysType.RANDOM
            self.refresh_rec_post_count = 2
            self.max_rec_post_len = 2
            self.following_post_count = 3
            self.rec_prob = 0.7
            self.use_openai_embedding = False
            self.trend_num_days = 7
            self.trend_top_k = 1
            self.report_threshold = 2
            self.pl_utils = PlatformUtils(
                connection, cursor, start_time, clock, self.show_score,
                self.recsys_type, self.report_threshold,
            )

    platform = PrestartTwitterPlatform()
    utils = platform.pl_utils
    if (platform.db is not connection or platform.db_cursor is not cursor
            or utils.db is not connection or utils.db_cursor is not cursor
            or utils.sandbox_clock is not clock or utils.start_time is not start_time
            or utils.recsys_type is not platform.recsys_type
            or utils.show_score is not platform.show_score
            or utils.report_threshold != platform.report_threshold or connection.in_transaction):
        raise NeutralCapabilityError("internal_error")
    if _child_file_identity(_child_stat(path)) != identity:
        raise NeutralCapabilityError("invalid_request")
    _child_no_sidecars(path)
    _child_deadline(deadline)
    return platform


@contextmanager
def _open_bound_twitter_child(child_dir, *, database_bytes, database_sha256,
                              clock, start_time, deadline_monotonic):
    path, identity = _verify_child_database(
        child_dir, database_bytes, database_sha256, deadline_monotonic,
    )
    handles = ExitStack()
    try:
        try:
            if version("camel-oasis") != "0.2.5":
                raise NeutralCapabilityError("internal_error")
            platform = _bind_prestart_twitter_child(
                path, identity, clock, start_time, deadline_monotonic, handles,
            )
        except NeutralCapabilityError:
            raise
        except Exception:
            raise NeutralCapabilityError("internal_error") from None
        yield platform, handles
    except BaseException:
        try:
            handles.close()
        except Exception:
            pass
        raise
    else:
        try:
            handles.close()
        except Exception:
            raise NeutralCapabilityError("internal_error") from None


@contextmanager
def open_prestart_twitter_child(child_dir, *, database_bytes, database_sha256,
                                clock, start_time, deadline_monotonic):
    """Bind a private existing checkpoint copy for pre-start, SELECT-only use."""
    with _open_bound_twitter_child(
        child_dir, database_bytes=database_bytes, database_sha256=database_sha256,
        clock=clock, start_time=start_time, deadline_monotonic=deadline_monotonic,
    ) as (platform, _):
        yield platform


def _exit_only_child_channel():
    from oasis import ActionType
    from oasis.social_platform.channel import Channel

    class ExitOnlyChildChannel(Channel):
        """Allow the pinned native writer to receive only its owned EXIT."""

        def __init__(self):
            super().__init__()
            self._exit_request = None
            self.exit_received = False

        async def write_to_receive_queue(self, action_info):
            if (self._exit_request is not None or type(action_info) is not tuple
                    or len(action_info) != 3 or action_info[0] is not None
                    or action_info[1] is not None or action_info[2] is not ActionType.EXIT):
                raise NeutralCapabilityError("internal_error")
            self._exit_request = action_info
            return await super().write_to_receive_queue(action_info)

        async def receive_from(self):
            message_id, action_info = await super().receive_from()
            if (self._exit_request is None or action_info is not self._exit_request
                    or self.exit_received):
                raise NeutralCapabilityError("internal_error")
            self.exit_received = True
            return message_id, action_info

    return ExitOnlyChildChannel()


def _child_writer_closed_normally(writer_task, channel):
    if writer_task.cancelled():
        return False
    return writer_task.exception() is None and channel.exit_received


def _release_terminal_child_writer(writer_task, channel, handles):
    if _child_writer_closed_normally(writer_task, channel):
        handles.pop_all()
    else:
        handles.close()


async def _cancel_child_writer(writer_task, channel, handles, deadline):
    writer_task.cancel()
    try:
        if not writer_task.done():
            remaining = deadline - time.monotonic()
            if remaining > 0:
                await asyncio.wait((writer_task,), timeout=remaining)
    finally:
        if writer_task.done():
            if _child_writer_closed_normally(writer_task, channel):
                handles.pop_all()
        else:
            retained = handles.pop_all()

            def release_when_terminal(task):
                try:
                    _release_terminal_child_writer(task, channel, retained)
                except Exception:
                    task.get_loop().call_exception_handler({
                        "message": "Native child handle cleanup failed",
                        "exception": NeutralCapabilityError("internal_error"),
                    })

            writer_task.add_done_callback(release_when_terminal)


async def _stop_staged_twitter_writer(channel, writer_task, handles, deadline):
    try:
        from oasis import ActionType

        remaining = deadline - time.monotonic()
        if writer_task.done() or remaining <= 0:
            raise NeutralCapabilityError("internal_error")
        async with asyncio.timeout(remaining):
            await channel.write_to_receive_queue((None, None, ActionType.EXIT))
            await asyncio.shield(writer_task)
        if not _child_writer_closed_normally(writer_task, channel):
            raise NeutralCapabilityError("internal_error")
        # The pinned EXIT branch closed both handles before returning.
        handles.pop_all()
        if time.monotonic() >= deadline:
            raise NeutralCapabilityError("internal_error")
    except BaseException as error:
        try:
            await _cancel_child_writer(writer_task, channel, handles, deadline)
        except asyncio.CancelledError:
            pass  # The completion callback still owns the retained handles.
        if not isinstance(error, Exception):
            raise
        raise NeutralCapabilityError("internal_error") from None


@asynccontextmanager
async def open_staged_twitter_child_writer(child_dir, *, database_bytes, database_sha256,
                                           clock, start_time, deadline_monotonic):
    """Give a verified, independently staged child to one native writer."""
    with _open_bound_twitter_child(
        child_dir, database_bytes=database_bytes, database_sha256=database_sha256,
        clock=clock, start_time=start_time, deadline_monotonic=deadline_monotonic,
    ) as (platform, handles):
        connection, cursor = platform.db, platform.db_cursor
        utils = platform.pl_utils
        try:
            _child_deadline(deadline_monotonic)
            if (connection.in_transaction or cursor.connection is not connection
                    or utils.db is not connection or utils.db_cursor is not cursor
                    or utils.sandbox_clock is not clock or platform.sandbox_clock is not clock
                    or cursor.execute("PRAGMA query_only").fetchone() != (1,)):
                raise NeutralCapabilityError("internal_error")
            cursor.execute("PRAGMA query_only = OFF")
            if (cursor.execute("PRAGMA query_only").fetchone() != (0,)
                    or connection.in_transaction):
                raise NeutralCapabilityError("internal_error")
            _child_deadline(deadline_monotonic)
        except sqlite3.Error:
            raise NeutralCapabilityError("internal_error") from None

        channel = _exit_only_child_channel()
        platform.channel = channel
        writer_task = asyncio.create_task(platform.running())
        try:
            await asyncio.sleep(0)
            if writer_task.done():
                writer_task.result()
                raise NeutralCapabilityError("internal_error")
            _child_deadline(deadline_monotonic)
        except BaseException:
            try:
                await _cancel_child_writer(writer_task, channel, handles, deadline_monotonic)
            except asyncio.CancelledError:
                pass  # Preserve the startup failure after ownership transfer.
            raise

        try:
            yield platform, writer_task
        except BaseException:
            try:
                await _stop_staged_twitter_writer(
                    channel, writer_task, handles, deadline_monotonic,
                )
            except BaseException:
                # A failed shutdown must not replace the caller's exception.
                pass
            raise
        else:
            await _stop_staged_twitter_writer(channel, writer_task, handles, deadline_monotonic)


class NativeSimulationSession:
    """Own one event loop and all real native environments until close()."""

    _claim_name = ".native_prepared_start_claim"

    def __init__(self, simulation_dir, *, graph_id, simulation_id, models,
                 seed: int, max_rounds: int, timeout_seconds: float = 120.0,
                 round_capture=None):
        if (type(graph_id) is not str or not graph_id or type(simulation_id) is not str
                or not simulation_id or type(seed) is not int
                or type(max_rounds) is not int or not 1 <= max_rounds <= 24
                or type(timeout_seconds) not in (int, float)
                or not 1 <= timeout_seconds <= 600 or type(models) is not dict):
            raise NeutralCapabilityError("invalid_request")
        try:
            self.simulation_dir = Path(simulation_dir).resolve(strict=True)
            if not self.simulation_dir.is_dir():
                raise ValueError
        except (OSError, ValueError, TypeError):
            raise NeutralCapabilityError("invalid_request") from None
        self.graph_id = graph_id
        self.simulation_id = simulation_id
        self.seed = seed
        self.max_rounds = max_rounds
        self.timeout_seconds = timeout_seconds
        self._results = {}
        self.dynamic_bridge = None
        self._reddit_graph = None
        self._reddit_actions = None
        self._runner = None
        self._closed = False
        self._started = False
        self.startup_failure = None
        self._models = dict(models)
        self._controls = None
        self._control_network = {}
        self._round_capture = None
        self._runner_config_sha256 = None
        include_runner_state = (type(round_capture) is dict
                                and round_capture.get("include_runner_state") is True)
        self._config, self._agents, self._profiles, self._platforms = self._preflight(
            include_runner_state=include_runner_state)
        if set(self._models) != set(self._platforms) or any(
                model is None or not callable(getattr(model, "run", None))
                for model in self._models.values()):
            # CAMEL BaseModelBackend.run is the native agent's synchronous seam.
            raise NeutralCapabilityError("invalid_request")
        if round_capture is not None:
            from .native_recording_contracts import RecordingAnchors
            from .native_round_capture import NativeRoundCapture
            if (type(round_capture) is not dict
                    or not 2 <= len(round_capture) <= 7
                    or not {"destination", "anchors"} <= round_capture.keys()
                    or set(round_capture) - {"destination", "anchors", "include_memory",
                                             "include_runner_state", "include_engine_clock",
                                             "include_recommendation_state", "include_topology"}
                    or type(round_capture.get("include_memory", False)) is not bool
                    or type(round_capture.get("include_runner_state", False)) is not bool
                    or type(round_capture.get("include_engine_clock", False)) is not bool
                    or type(round_capture.get("include_recommendation_state", False)) is not bool
                    or type(round_capture.get("include_topology", False)) is not bool
                    or type(round_capture["anchors"]) is not RecordingAnchors
                    or round_capture["anchors"].graph_id != self.graph_id
                    or round_capture["anchors"].simulation_id != self.simulation_id
                    or self._platforms != ("twitter",) or self.max_rounds != 1):
                raise NeutralCapabilityError("invalid_request")
            include_memory = round_capture.get("include_memory", False)
            include_topology = round_capture.get("include_topology", False)
            if include_topology and not include_memory:
                raise NeutralCapabilityError("invalid_request")
            if include_memory and not 1 <= len(self._agents) <= 128:
                raise NeutralCapabilityError("invalid_request")
            self._round_capture = NativeRoundCapture(
                simulation_dir=self.simulation_dir,
                destination=round_capture["destination"],
                anchors=round_capture["anchors"],
                include_memory=include_memory,
                prepared_agent_ids=tuple(self._agents) if include_memory else None,
                runner_config_sha256=self._runner_config_sha256,
                include_engine_clock=round_capture.get("include_engine_clock", False),
                include_recommendation_state=round_capture.get("include_recommendation_state", False),
                include_topology=include_topology)

    def _preflight(self, *, include_runner_state=False):
        try:
            root = self.simulation_dir
            if self._native_output_exists():
                raise ValueError
            state = _bounded_json(root / "state.json")
            config_path = root / "simulation_config.json"
            if include_runner_state:
                config, self._runner_config_sha256 = _read_runner_config(config_path)
            else:
                config = _bounded_json(config_path)
            grounding = _bounded_json(root / "source_grounding.json")
            if (type(state) is not dict or type(config) is not dict
                    or type(grounding) is not dict
                    or state.get("status") != "ready"
                    or state.get("simulation_id") != self.simulation_id
                    or state.get("graph_id") != self.graph_id
                    or config.get("simulation_id") != self.simulation_id
                    or config.get("graph_id") != self.graph_id
                    or type(config.get("agent_configs")) is not list
                    or not 1 <= len(config["agent_configs"]) <= 500):
                raise ValueError
            clock = config.get("time_config")
            if (type(clock) is not dict
                    or type(clock.get("total_simulation_hours")) is not int
                    or not 1 <= clock["total_simulation_hours"] <= 168
                    or type(clock.get("minutes_per_round")) is not int
                    or not 1 <= clock["minutes_per_round"] <= 1440
                    or state.get("profiles_generated") is not True
                    or state.get("config_generated") is not True):
                raise ValueError
            agents = {}
            for index, item in enumerate(config["agent_configs"]):
                if (type(item) is not dict or item.get("agent_id") != index
                        or type(item.get("entity_uuid")) is not str
                        or item["entity_uuid"] not in grounding
                        or type(grounding[item["entity_uuid"]]) is not dict
                        or grounding[item["entity_uuid"]].get("source_entity_uuid")
                        != item["entity_uuid"]
                        or type(item.get("entity_name")) is not str
                        or type(item.get("entity_type")) is not str):
                    raise ValueError
                agents[index] = item
            if len(grounding) != len(agents):
                raise ValueError
            platforms = tuple(platform for platform in ("twitter", "reddit")
                              if state.get(f"enable_{platform}") is True)
            if (not platforms or any(
                    type(state.get(f"enable_{p}")) is not bool
                    or (type(config.get(f"{p}_config")) is dict)
                    != state[f"enable_{p}"] for p in ("twitter", "reddit"))):
                raise ValueError
            profiles = {}
            if "twitter" in platforms:
                path = root / "twitter_profiles.csv"
                if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
                    raise ValueError
                with path.open(newline="", encoding="utf-8") as stream:
                    rows = list(csv.DictReader(stream))
                if (len(rows) != len(agents) or any(
                        row.get("user_id") != str(index) or
                        row.get("name") != agents[index]["entity_name"]
                        for index, row in enumerate(rows))):
                    raise ValueError
                profiles["twitter"] = rows
            if "reddit" in platforms:
                rows = _bounded_json(root / "reddit_profiles.json")
                if type(rows) is not list or len(rows) != len(agents):
                    raise ValueError
                for index, row in enumerate(rows):
                    validate_reddit_profile(row, index,
                                            agents[index]["entity_name"])
                profiles["reddit"] = rows
            self._controls = parse_execution_controls(config, platforms, agents)
            from nexaweave_execution.native_seed_contracts import (
                seed_bridge_config_delay, seed_bridge_index, validate_native_seed_plan)
            seed_count = len(validate_native_seed_plan(config))
            seed_bridge_index(config, platforms, seed_count)
            seed_bridge_config_delay(config, platforms, self.max_rounds, seed_count=seed_count)
            if 'dynamic_bridge' in config:
                from nexaweave_execution.dynamic_bridge_contract import dynamic_bridge
                from nexaweave_execution.native_seed_contracts import BRIDGE_FIELDS
                if set(BRIDGE_FIELDS).intersection(config):
                    raise ValueError("ambiguous bridge policy")
                dynamic_bridge(config['dynamic_bridge'], platforms, max_rounds=self.max_rounds,
                               actor_count=len(agents), config=config)
            return config, agents, profiles, platforms
        except (OSError, ValueError, TypeError, KeyError, UnicodeError,
                RecursionError, OverflowError,
                json.JSONDecodeError, NeutralCapabilityError):
            raise NeutralCapabilityError("invalid_request") from None

    def _native_output_exists(self):
        return any(os.path.lexists(self.simulation_dir / name) for name in (
            self._claim_name, "twitter_simulation.db", "reddit_simulation.db",
            "native_effective_controls.json"))

    def _claim_fresh_start(self):
        # This bridge is a one-shot runner. Keep the exclusive claim even after
        # failure: an uncertain native side effect must never be reset by retry.
        self.startup_stage = 'preexisting_output'
        if self._native_output_exists():
            raise NeutralCapabilityError("invalid_request")
        try:
            self.startup_stage = 'exclusive_claim'
            descriptor = os.open(self.simulation_dir / self._claim_name,
                                 os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except OSError:
            raise NeutralCapabilityError("invalid_request") from None
        else:
            os.close(descriptor)
        if any(os.path.lexists(self.simulation_dir / name) for name in (
                "twitter_simulation.db", "reddit_simulation.db")):
            raise NeutralCapabilityError("invalid_request")

    def model_for(self, platform):
        return self._models[platform]

    def reddit_agent_graph(self, available_actions):
        if (self._reddit_graph is None
                or tuple(available_actions) != self._reddit_actions):
            raise NeutralCapabilityError("invalid_request")
        return self._reddit_graph

    def platform_for(self, platform, db_path, oasis):
        from oasis.social_platform.platform import Platform
        from .native_reply_channel import NativeReplyChannel, reddit_platform

        kwargs = (self._controls.platform_kwargs(platform)
                  if self._controls is not None else None)
        if kwargs is None:
            if platform == "reddit":
                return reddit_platform(db_path)
            # Keep the local random recommender instead of downloading TWHIN.
            kwargs = dict(recsys_type="random", refresh_rec_post_count=2,
                          max_rec_post_len=2, following_post_count=3, use_openai_embedding=False)
        if self._round_capture is not None:
            # Capture requires an exact unmodified upstream Channel delegate.
            return self._round_capture.wrap_platform(Platform(db_path=db_path, **kwargs))
        return Platform(db_path=db_path, channel=NativeReplyChannel(), **kwargs)

    def schedule_for(self, agent_config, simulated_minutes, current_hour):
        if self._controls is None:
            return (current_hour,
                    agent_config.get("active_hours", list(range(8, 23))),
                    agent_config.get("activity_level", 0.5))
        return self._controls.schedule(agent_config, simulated_minutes, current_hour)

    def initial_trace_cursor(self, env):
        # Initial follow/seed traces belong to initialization even when optional
        # controls are absent or empty; never replay them as autonomous actions.
        return env.platform.db.execute("SELECT COALESCE(MAX(rowid), 0) FROM trace").fetchone()[0]

    async def apply_initial_network(self, platform, env, action_logger, agent_names):
        if self._controls is None:
            return 0
        from oasis import ActionType
        attempts = self._control_network.setdefault(platform, [])
        # Registration is complete. Require the native signup mapping rather
        # than assuming nonexistent IDs can be passed to Platform.follow.
        rows = env.platform.db.execute("SELECT agent_id, user_id FROM user").fetchall()
        if (len(rows) != len(self._agents)
                or dict(rows) != {agent_id: agent_id for agent_id in self._agents}):
            raise NeutralCapabilityError("internal_error")
        for follower, followee in self._controls.edges(platform):
            attempt = {"follower_agent_id": follower, "followee_agent_id": followee,
                       "status": "uncertain"}
            attempts.append(attempt)
            agent = env.agent_graph.get_agent(follower)
            response = await agent.perform_action_by_data(
                ActionType.FOLLOW, followee_id=followee)
            if (type(response) is not dict or set(response) != {"success", "follow_id"}
                    or response["success"] is not True
                    or type(response["follow_id"]) is not int or response["follow_id"] < 1):
                raise NeutralCapabilityError("internal_error")
            attempt.update(status="applied", follow_id=response["follow_id"])
            agent.perform_agent_graph_action("follow", {"followee_id": followee})
            if action_logger:
                action_logger.log_action(
                    round_num=0, agent_id=follower,
                    agent_name=agent_names[follower], action_type="FOLLOW",
                    action_args={"followee_id": followee},
                    result=json.dumps(response), success=True)
        return len(attempts)

    def _write_controls_diagnostic(self, completed):
        if self._controls is None:
            return
        record = self._controls.diagnostic(self._platforms)
        for setting in record["agent_activity"]:
            agent_config = self._agents[setting["agent_id"]]
            if setting["active_hours"] is None:
                setting["active_hours"] = agent_config.get("active_hours", list(range(8, 23)))
            if setting["activity_probability"] is None:
                setting["activity_probability"] = agent_config.get("activity_level", 0.5)
        record.update(execution_status="completed" if completed else "failed",
                      initial_network=self._control_network)
        # Exclusive creation: an old diagnostic is never reset/replaced.
        with (self.simulation_dir / "native_effective_controls.json").open(
                "x", encoding="utf-8") as stream:
            json.dump(record, stream, allow_nan=False, sort_keys=True)

    def adopt(self, platform, result):
        self._results[platform] = result
        if self._config.get('feed_policy_version') == 1:
            from .feed_policy import ranker
            native = result.env.platform
            native.rank_activity = ranker(native, self._config, platform, self._agents)
        if self._round_capture is not None:
            if platform != "twitter":
                raise NeutralCapabilityError("invalid_request")
            self._round_capture.adopt(result.env)

    def begin_capture_round(self, result, round_num, active_agents, prior_cursor):
        if self._round_capture is not None:
            if self._results.get("twitter") is not result:
                raise NeutralCapabilityError("invalid_request")
            self._round_capture.begin_round(result.env, round_num,
                                            active_agents, prior_cursor,
                                            deadline_monotonic=self._start_deadline)

    def check_capture_projection(self, result, round_num):
        if self._round_capture is not None:
            if self._results.get("twitter") is not result:
                raise NeutralCapabilityError("invalid_request")
            return self._round_capture.check_projection(
                result.env, round_num, deadline_monotonic=self._start_deadline)

    @property
    def planned_round_limit(self):
        # A one-round capture seals the start of a longer run. Its opening
        # event must match the uninterrupted prefix used for continuation.
        return None if self.runner_state_enabled else self.max_rounds

    @property
    def runner_state_enabled(self):
        return self._round_capture is not None and self._runner_config_sha256 is not None

    async def capture_completed_round(self, result, round_num, cursor,
                                      log_path, agent_names, *, runner_position=None):
        if self._round_capture is not None:
            if self._results.get("twitter") is not result:
                raise NeutralCapabilityError("invalid_request")
            await self._round_capture.capture(
                result.env, round_num, cursor, log_path, agent_names,
                deadline_monotonic=self._start_deadline, runner_position=runner_position)

    @property
    def round_capture_receipt(self):
        if not self._started or self._round_capture is None:
            return None
        receipt = self._round_capture.receipt
        return None if receipt is None else json.loads(json.dumps(receipt))

    async def _start_async(self):
        from nexaweave_execution.native_process_worker import trace_stage
        from scripts import run_parallel_simulation as native
        from native_seed_posts import owned_seed_bridge
        previous_random_state = random.getstate()
        completed = False
        try:
            self.startup_stage = 'engine_import'
            trace_stage("engine_import", self._start_deadline)
            native._load_native_engine()
            trace_stage("graph")
            logs = native.SimulationLogManager(str(self.simulation_dir))
            random.seed(self.seed)
            # Fail adapter construction before either native platform task
            # starts, under the same seed and RNG restoration as native rounds.
            if "reddit" in self._platforms:
                self.startup_stage = 'reddit_graph'
                self._reddit_actions = tuple(native.REDDIT_ACTIONS)
                self._reddit_graph = build_reddit_agent_graph(
                    self._profiles["reddit"], self._models["reddit"],
                    list(self._reddit_actions))
            async def start_platform(platform):
                operation = (native.run_twitter_simulation if platform == "twitter"
                             else native.run_reddit_simulation)
                logger = (logs.get_twitter_logger() if platform == "twitter" else logs.get_reddit_logger())
                self.startup_stage = 'platform_' + platform
                trace_stage("round")
                result = await observe_startup(self, operation, platform, self._config,
                                               str(self.simulation_dir), logger, logs, self.max_rounds,
                                               native_dependencies=self)
                if result.env is None or result.agent_graph is None:
                    raise NeutralCapabilityError("report_context_unavailable")
                return result

            if 'dynamic_bridge' in self._config:
                # Disabled controls use exactly the same interleaved platform
                # order and RNG sequence up to the first treatment effect.
                from .native_dynamic_bridge import DynamicBridge
                from .native_paired_rounds import PairedRoundCoordinator
                self.dynamic_bridge = DynamicBridge(self._config, self._profiles, self.simulation_dir,
                                                    max_rounds=self.max_rounds)
                self.paired_rounds = PairedRoundCoordinator()
                await self.paired_rounds.run(start_platform)
                completed = True
                return

            with owned_seed_bridge(self._config, self._platforms, self._profiles, self._results) as bridge:
                # Keep the canonical platform order in every request and receipt.
                # Execute the source first so a destination cannot consume an
                # unverified native identity, including on the reverse route.
                source = self._config.get("information_bridge", {}).get("source", "twitter")
                for platform in sorted(self._platforms, key=lambda name: name != source):
                    result = await start_platform(platform)
                    if bridge is not None and platform == source:
                        bridge.verify_source(result)
            completed = True
        finally:
            random.setstate(previous_random_state)
            self._write_controls_diagnostic(completed)

    def start(self):
        from nexaweave_execution.native_process_worker import trace_failure
        if self._closed or self._started:
            raise NeutralCapabilityError("invalid_request")
        self._claim_fresh_start()
        self._runner = asyncio.Runner()
        self._owner_thread = current_thread()
        try:
            self._start_deadline = time.monotonic() + self.timeout_seconds
            self._runner.run(asyncio.wait_for(self._start_async(), self.timeout_seconds))
            self.startup_stage = 'completed'
            self._started = True
            return self
        except BaseException as error:
            trace_failure(error)
            try:
                self.close()
            except Exception:
                pass
            if isinstance(error, (KeyboardInterrupt, SystemExit,
                                  asyncio.CancelledError)):
                raise
            if isinstance(error, NeutralCapabilityError):
                raise NeutralCapabilityError(error.code) from None
            raise NeutralCapabilityError("internal_error") from None

    def _trace_id(self, platform, agent_id):
        path = self.simulation_dir / f"{platform}_simulation.db"
        with sqlite3.connect(path) as connection:
            row = connection.execute(
                "SELECT MAX(rowid) FROM trace WHERE action = ? AND user_id = ?",
                ("interview", agent_id)).fetchone()
        return row[0] or 0

    async def _interview_async(self, platform, agent_id, prompt):
        from scripts import run_parallel_simulation as native
        handler = native.ParallelIPCHandler(
            str(self.simulation_dir),
            twitter_env=self._results.get("twitter", None).env if "twitter" in self._results else None,
            twitter_agent_graph=(self._results["twitter"].agent_graph
                                 if "twitter" in self._results else None),
            reddit_env=self._results.get("reddit", None).env if "reddit" in self._results else None,
            reddit_agent_graph=(self._results["reddit"].agent_graph
                                if "reddit" in self._results else None),
        )
        before = self._trace_id(platform, agent_id)
        result = await handler._interview_single_platform(agent_id, prompt, platform)
        after = self._trace_id(platform, agent_id)
        if (type(result) is not dict or "error" in result or after <= before
                or result.get("agent_id") != agent_id
                or result.get("platform") != platform
                or type(result.get("response")) is not str
                or not result["response"].strip()):
            raise NeutralCapabilityError("interview_unavailable")
        return result

    def interview(self, *, platform, agent_id, prompt):
        if (not self._started or self._closed or platform not in self._platforms
                or type(agent_id) is not int or agent_id not in self._agents
                or type(prompt) is not str or not 1 <= len(prompt.strip()) <= 400):
            raise NeutralCapabilityError("invalid_request")
        try:
            return self._runner.run(asyncio.wait_for(
                self._interview_async(platform, agent_id, prompt),
                self.timeout_seconds))
        except NeutralCapabilityError:
            raise
        except Exception:
            raise NeutralCapabilityError("interview_unavailable") from None

    def transient_interview(self, *, platform, agent_id, prompt):
        """Answer once through the live actor's audited scripted model."""
        if (not self._started or self._closed or current_thread() is not self._owner_thread
                or platform != "twitter" or platform not in self._platforms
                or type(agent_id) is not int or agent_id not in self._agents
                or type(prompt) is not str or not 1 <= len(prompt) <= 400
                or not prompt.strip() or "\x00" in prompt):
            raise NeutralCapabilityError("invalid_request")
        try:
            from .native_launch_models import run_transient_twitter_interview
            actor = self._results[platform].agent_graph.get_agent(agent_id)
            answer = run_transient_twitter_interview(
                self._runner, self._models[platform], actor, agent_id, prompt, self._start_deadline,
            )
        except (Exception, asyncio.CancelledError):
            raise NeutralCapabilityError("interview_unavailable") from None
        return {"platform": platform, "agent_id": agent_id, "response": answer}

    def batch_interview(self, *, platform, agent_ids, prompt):
        if (type(agent_ids) is not list or not 1 <= len(agent_ids) <= 10
                or any(type(agent_id) is not int for agent_id in agent_ids)
                or len(set(agent_ids)) != len(agent_ids)):
            raise NeutralCapabilityError("invalid_request")
        if (not self._started or self._closed or platform not in self._platforms
                or any(agent_id not in self._agents for agent_id in agent_ids)
                or type(prompt) is not str or not 1 <= len(prompt.strip()) <= 4096):
            raise NeutralCapabilityError("invalid_request")
        try:
            return self._runner.run(asyncio.wait_for(
                self._batch_interview_async(platform, agent_ids, prompt),
                self.timeout_seconds))
        except NeutralCapabilityError:
            raise NeutralCapabilityError("interview_unavailable") from None
        except Exception:
            raise NeutralCapabilityError("interview_unavailable") from None

    async def _batch_interview_async(self, platform, agent_ids, prompt):
        from scripts import run_parallel_simulation as native
        handler = native.ParallelIPCHandler(
            str(self.simulation_dir),
            twitter_env=self._results["twitter"].env if "twitter" in self._results else None,
            twitter_agent_graph=(self._results["twitter"].agent_graph
                                 if "twitter" in self._results else None),
            reddit_env=self._results["reddit"].env if "reddit" in self._results else None,
            reddit_agent_graph=(self._results["reddit"].agent_graph
                                if "reddit" in self._results else None),
        )
        before = {agent_id: self._trace_id(platform, agent_id) for agent_id in agent_ids}
        command_id = str(uuid.uuid4())
        response_path = self.simulation_dir / "ipc_responses" / f"{command_id}.json"
        try:
            completed = await handler.handle_batch_interview(
                command_id, [{"agent_id": agent_id, "prompt": prompt,
                              "platform": platform} for agent_id in agent_ids],
                platform=platform)
            response = _bounded_json(response_path)
            if (completed is not True or type(response) is not dict
                    or response.get("command_id") != command_id
                    or response.get("status") != "completed"
                    or type(response.get("result")) is not dict
                    or response["result"].get("interviews_count") != len(agent_ids)
                    or type(response["result"].get("results")) is not dict):
                raise NeutralCapabilityError("interview_unavailable")
            native_results = response["result"]["results"]
            if set(native_results) != {f"{platform}_{agent_id}" for agent_id in agent_ids}:
                raise NeutralCapabilityError("interview_unavailable")
            output = []
            for agent_id in agent_ids:
                result = native_results.get(f"{platform}_{agent_id}")
                if (type(result) is not dict
                        or result.get("platform") != platform
                        or result.get("agent_id") != agent_id
                        or type(result.get("response")) is not str
                        or not result["response"].strip()
                        or self._trace_id(platform, agent_id) <= before[agent_id]):
                    raise NeutralCapabilityError("interview_unavailable")
                output.append(result)
            return output
        finally:
            response_path.unlink(missing_ok=True)

    def report_interview_capability(self, *, graph_id, simulation_id,
                                    platform, agent_ids):
        """Bind a report tool to an exact prepared platform and agent cohort."""
        if graph_id != self.graph_id:
            raise NeutralCapabilityError("graph_mismatch")
        if simulation_id != self.simulation_id:
            raise NeutralCapabilityError("simulation_mismatch")
        if (not self._started or self._closed
                or platform not in self._platforms or type(agent_ids) is not list
                or not agent_ids or len(agent_ids) > 10
                or any(type(agent_id) is not int or agent_id not in self._agents
                       for agent_id in agent_ids)
                or len(set(agent_ids)) != len(agent_ids)):
            raise NeutralCapabilityError("invalid_request")
        bound_ids = tuple(agent_ids)

        def capability(*, simulation_id, interview_requirement,
                       simulation_requirement="", max_agents=5,
                       custom_questions=None):
            if simulation_id != self.simulation_id or not self._started or self._closed:
                raise NeutralCapabilityError("simulation_mismatch")
            if (type(interview_requirement) is not str
                    or not 1 <= len(interview_requirement.strip()) <= 400
                    or type(simulation_requirement) is not str
                    or len(simulation_requirement) > 4000
                    or type(max_agents) is not int or not 1 <= max_agents <= 10
                    or (custom_questions is not None and (
                        type(custom_questions) is not list
                        or len(custom_questions) > 10
                        or any(type(item) is not str
                               or not 1 <= len(item.strip()) <= 400
                               for item in custom_questions)))):
                raise NeutralCapabilityError("invalid_request")
            questions = list(custom_questions) if custom_questions else [interview_requirement]
            question = (questions[0] if len(questions) == 1 else
                        "\n".join(f"{index}. {item}" for index, item in
                                  enumerate(questions, start=1)))
            if len(question) > 4096:
                raise NeutralCapabilityError("invalid_request")
            ids = list(bound_ids[:max_agents])
            native_results = self.batch_interview(platform=platform,
                                                  agent_ids=ids, prompt=question)
            interviews = []
            selected = []
            for agent_id, native_result in zip(ids, native_results):
                config = self._agents[agent_id]
                profile = self._profiles[platform][agent_id]
                selected.append({"agent_id": agent_id, "platform": platform,
                                 "entity_uuid": config["entity_uuid"]})
                interviews.append(AgentInterview(
                    agent_name=config["entity_name"],
                    agent_role=config["entity_type"],
                    agent_bio=profile.get("bio", profile.get("description", "")),
                    question=question, response=native_result["response"]))
            return InterviewResult(
                interview_topic=interview_requirement,
                interview_questions=questions, selected_agents=selected,
                interviews=interviews, total_agents=len(bound_ids),
                interviewed_count=len(interviews))
        return capability

    async def _close_async(self):
        failed = False
        if self._round_capture is not None:
            self._round_capture.prepare_close()
        for platform in reversed(self._platforms):
            result = self._results.get(platform)
            if result is not None and result.env is not None:
                try:
                    if hasattr(result.env, "platform_task"):
                        await asyncio.wait_for(result.env.close(), self.timeout_seconds)
                    else:
                        result.env.platform.db_cursor.close()
                        result.env.platform.db.close()
                except Exception:
                    failed = True
                    try:
                        result.env.platform.db_cursor.close()
                        result.env.platform.db.close()
                    except Exception:
                        pass
        self._results.clear()
        self._reddit_graph = None
        self._reddit_actions = None
        if failed:
            raise NeutralCapabilityError("internal_error")

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            if self._runner is not None:
                self._runner.run(self._close_async())
        except Exception:
            raise NeutralCapabilityError("internal_error") from None
        finally:
            if self._runner is not None:
                self._runner.close()

    def __enter__(self):
        return self.start()

    def __exit__(self, _type, _value, _traceback):
        self.close()
