"""Read the authenticated checkpoint cut without requesting a native turn."""

import asyncio
from contextlib import closing
import csv
from dataclasses import replace
from datetime import datetime
from functools import partial
import io
import os
from pathlib import Path
import random
import sqlite3
from time import monotonic
from types import SimpleNamespace

from .native_actor_context import freeze_platform


class _NoGeneration:
    async def complete(self, *_args, **_kwargs):
        raise ValueError("no model traffic during actor restore")


def restore_cut(factory, request):
    from nexaweave_execution.native_paired_checkpoint_binding import NativePairedCheckpointFactory
    from nexaweave_execution.native_reddit_checkpoint_binding import NativeRedditCheckpointFactory
    from nexaweave_execution.native_run_contracts import NativeRunRequest
    from nexaweave_execution.native_twitter_checkpoint_binding import NativeRestoredTwitterFactory
    from .native_launch_models import BoundedNativeModelFactory

    versions = {NativeRestoredTwitterFactory: 2, NativeRedditCheckpointFactory: 4,
                NativePairedCheckpointFactory: 5}
    if (type(request) is not NativeRunRequest or NativeRunRequest.from_wire(request) != request
            or versions.get(type(factory)) != request.schema_version
            or request.source_run_id == request.run_id or request.intervention is not None
            or os.environ.get("OASIS_DB_PATH")):
        raise ValueError("unsupported actor restore")
    deadline = monotonic() + factory.prepared.timeout_seconds
    factory.validate(request)
    producer_pid = (factory.expected_producer_pid if request.schema_version == 2
                    else factory.producer_record.child.process_id)
    if producer_pid == os.getpid() or monotonic() >= deadline:
        raise ValueError("invalid restore owner")
    models = factory.prepared.model_factory
    if type(models) is BoundedNativeModelFactory and models.mode in ("hosted", "local"):
        # Recreate the same token counters and memory limits without a sender.
        prepared = replace(factory.prepared, model_factory=partial(models, channel=_NoGeneration()))
        factory = replace(factory, prepared=prepared)
    rng = random.getstate()
    try:
        restore = {2: _twitter, 4: _reddit, 5: _paired}[request.schema_version]
        result = asyncio.run(restore(factory, request, deadline))
        factory.prepared._validate_prepared_files(request)
        if monotonic() >= deadline:
            raise TimeoutError("actor restore expired")
        return result
    finally:
        random.setstate(rng)


async def _twitter(factory, request, deadline):
    from oasis.clock.clock import Clock
    from scripts import run_parallel_simulation as native

    from . import native_twitter_restore as twitter
    from .native_recordings import _round_inventory, _restore_twitter_round_recording_memory_with_runner
    from .native_simulation import open_prestart_twitter_child
    from .native_twitter_child_graph import _rebuild_twitter_round_child_graph

    root, checkpoint, child, lineage = factory._checked_restore(request)
    anchors, names, bindings, position = twitter._checked_twitter_lineage(lineage)
    prepared, actual_names, config, settings, profiles, size = twitter._prepared_twitter_lineage(
        root, anchors, deadline)
    if prepared != lineage["prepared"] or actual_names != names or os.path.lexists(child):
        raise ValueError("changed Twitter preparation")
    inventory = _round_inventory(checkpoint, deadline)
    contexts, model = twitter._fresh_twitter_models(factory.prepared.model_factory, bindings, deadline)
    manifest, runner, _, memories = _restore_twitter_round_recording_memory_with_runner(
        checkpoint, expected_manifest_sha256=lineage["manifest_sha256"], expected_anchors=anchors,
        deadline_monotonic=deadline, expected_memory_bindings=bindings, expected_memory_contexts=contexts,
        expected_runner=(position[1], position[2], position[4], bytes.fromhex(prepared["config_sha256"])),
    )
    if runner[0] != position or _round_inventory(checkpoint, deadline) != inventory:
        raise ValueError("changed Twitter runner")
    _, seeds, _, tick, completed, _ = twitter._restore_schedule(manifest, runner, settings, deadline)
    native._load_native_engine()
    graph = await _rebuild_twitter_round_child_graph(
        profiles, expected_profile_sha256=prepared["profile_sha256"], expected_owner_names=names,
        memory_bindings=bindings, restored_memories=memories, expected_topology=manifest["topology"],
        model=model, available_actions=tuple(native.TWITTER_ACTIONS), deadline_monotonic=deadline,
    )
    producer = twitter._stage_twitter_artifacts(root, checkpoint, child, manifest, inventory, size, deadline)
    clock = Clock()
    clock.time_step = tick
    with open_prestart_twitter_child(
            child, database_bytes=manifest["database_bytes"], database_sha256=manifest["database_sha256"],
            clock=clock, start_time=datetime.now(), deadline_monotonic=deadline) as platform:
        platform.db.execute("PRAGMA trusted_schema=OFF")
        twitter._bound_restore_tables(platform, manifest, seeds, deadline)
        rows = list(csv.DictReader(io.StringIO(profiles.decode("utf-8"), newline=""), strict=True))
        snapshots = freeze_platform(
            platform="twitter", config=config, profiles=rows, graph=graph, expected_graph=graph,
            channel=twitter._owned_graph_channel(graph), db=platform.db, completed=completed,
            cursor=manifest["cursor"], clock=dict(kind="twitter_step", tick=tick), deadline=deadline,
        )
    if (_round_inventory(checkpoint, deadline) != inventory
            or twitter._retained_twitter_inventory(root, deadline) != producer):
        raise ValueError("changed Twitter checkpoint")
    return snapshots, completed


async def _reddit(factory, request, deadline):
    from oasis.social_agent.agents_generator import connect_platform_channel
    from oasis.social_platform.channel import Channel

    from . import native_reddit_checkpoint as reddit
    from .native_simulation import _verify_child_database

    base = factory.check_request(request)
    prepared, producer = factory.prepared, factory.producer_record
    root, config, checksum, profiles, seed, actor, _ = reddit._inputs(prepared, base, deadline)
    checkpoint = reddit._root(factory.checkpoint_dir)
    child = reddit._new_native_directory(factory.output_dir)
    reddit._disjoint_native_paths(root, checkpoint, child)
    manifest, clock, raw = reddit._restore_manifest(
        checkpoint, request.checkpoint_sha256, producer.child.process_id,
        reddit._scope(prepared, producer.request), checksum, profiles, actor, deadline,
    )
    graph = reddit._agent_graph(prepared, profiles)
    channel = Channel()
    connect_platform_channel(channel=channel, agent_graph=graph)
    child.mkdir(mode=0o700)
    reddit._write_new(child / reddit._DATABASE, raw, deadline)
    artifact = manifest["database"]
    path, identity = _verify_child_database(child, artifact["bytes"], artifact["sha256"], deadline)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
        db.set_progress_handler(lambda: monotonic() >= deadline, 1000)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        reddit._bound_schema(db, deadline)
        cursor = reddit._prefix(db, profiles, seed, clock, deadline)
        if cursor != manifest["trace_cursor"]:
            raise ValueError("changed Reddit checkpoint")
        at = clock.time_transfer(None, clock.epoch)
        snapshots = freeze_platform(
            platform="reddit", config=config, profiles=profiles, graph=graph, expected_graph=graph,
            channel=channel, db=db, completed=0, cursor=cursor, deadline=deadline, signup_only=True,
            clock=dict(kind="reddit_elapsed", at=at.isoformat(), **clock.wire()),
        )
    if _verify_child_database(child, artifact["bytes"], artifact["sha256"], deadline) != (path, identity):
        raise ValueError("changed Reddit copy")
    return snapshots, 0


async def _paired(factory, request, deadline):
    from nexaweave_execution.native_owned_binding import _INPUT_LIMIT, _regular_bound_file
    from scripts import run_parallel_simulation as native

    from . import native_paired_simulation as paired
    from .native_actor_boundary import _clock
    from .native_paired_checkpoint_bundle import PREPARED_FILES

    prepared = factory.prepared
    output = Path(factory.output_dir)
    output.mkdir(mode=0o700)
    for name in PREPARED_FILES:
        paired._write_new(output / name, _regular_bound_file(prepared._root(), name, _INPUT_LIMIT))
    replace(prepared, simulation_dir=str(output)).validate(factory.check_request(request))
    session = paired.NativePairedCheckpointSession(
        output, graph_id=prepared.graph_id, simulation_id=prepared.simulation_id,
        seed=prepared.seed, max_rounds=prepared.max_rounds, models=prepared.model_factory(),
        timeout_seconds=prepared.timeout_seconds, runtime_sha256=prepared.runtime_sha256,
        scope=factory._scope(request, for_child=True),
        restore=(factory.checkpoint_dir, request.checkpoint_sha256),
    )
    completed, state, members = paired.load_paired_checkpoint(
        factory.checkpoint_dir, expected_digest=request.checkpoint_sha256,
        expected_anchors=session._anchors, deadline=deadline,
    )
    bridge = "dynamic_bridge" in session._anchors
    keys = {"random", "platforms"} | ({"dynamic_bridge"} if bridge else set())
    if (not 1 <= completed <= session._planned_cut or set(state) != keys
            or set(state["platforms"]) != set(paired.PLATFORMS)):
        raise ValueError("invalid paired checkpoint")
    # Validate, but never install or advance, the saved simulation RNG.
    paired._read_rng(state["random"])
    memory_bytes = 0
    for platform in paired.PLATFORMS:
        saved = state["platforms"][platform]
        paired._valid_round_state(saved, completed, platform, session._seeded_twitter, session._actor_ids)
        for item in saved["memory"]:
            memory_bytes += len(item["frame"].encode("utf-8"))
            if memory_bytes > paired._MEMORY_LIMIT:
                raise ValueError("oversized paired actor memory")
        paired._check_log_cut(members[platform + ".jsonl"], completed)
    native._load_native_engine()
    session._start_deadline = deadline
    session._reddit_graph = paired.build_reddit_agent_graph(
        session._profiles["reddit"], session._models["reddit"], list(native.REDDIT_ACTIONS))
    try:
        # Reuse the actual V5 graph, memory, topology and clock installation.
        # No coordinator, schedule, bridge dispatch or platform turn is started.
        for platform in paired.PLATFORMS:
            logger = SimpleNamespace(log_path=output / (platform + ".jsonl"))
            await session._open_restored(native, platform, state["platforms"][platform], members, logger)
        if bridge:
            from .native_dynamic_bridge import DynamicBridge

            saved = state["dynamic_bridge"]
            expected = paired._canonical(saved, deadline)
            hydrated = DynamicBridge(session._config, session._profiles, output,
                                     snapshot=saved, completed_round=completed, max_rounds=session.max_rounds)
            if paired._canonical(hydrated.snapshot(), deadline) != expected:
                raise ValueError("changed paired bridge")
            hydrated.validate_restored(session._results)
        snapshots = []
        for platform in paired.PLATFORMS:
            result = session._results[platform]
            env = result.env
            await paired._idle(env.platform)
            snapshots.extend(freeze_platform(
                platform=platform, config=session._config, profiles=session._profiles[platform],
                graph=env.agent_graph, expected_graph=result.agent_graph, channel=env.channel,
                db=env.platform.db, clock=_clock(platform, env.platform), completed=completed,
                cursor=state["platforms"][platform]["cursor"], deadline=deadline,
            ))
        return snapshots, completed
    finally:
        await session._close_async()
