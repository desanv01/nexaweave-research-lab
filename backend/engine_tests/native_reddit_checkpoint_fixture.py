"""Spawn three independently owned native Reddit lanes for one existing node."""

import asyncio
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from multiprocessing import active_children
from pathlib import Path
import sqlite3
import sys
from time import monotonic
from uuid import uuid4


_DB = "native.sqlite3"
_MANIFEST = "reddit-checkpoint.json"
_PROOF = "observation.json"
_COMMENT = "Synthetic comment on the retained seed post"
_NAMES = ("state.json", "simulation_config.json", "source_grounding.json", "reddit_profiles.json")
_EPOCH = "2026-01-01T00:00:00"
_SIGNUP_TICK = "2026-01-01 00:00:00"
_SEED_TICK = "2026-01-01 00:01:00"
_COMMENT_TICK = "2026-01-01 00:02:00"


def _json(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")


# Resolve against the installed producer. Fixed source line numbers become
# incorrect as soon as imports or validation are added above this coroutine.
_CONTROL_ANCHORS = (
    ("import oasis", "engine_import"),
    ("from scripts.native_seed_posts import", "seed_import"),
    ("_remaining(deadline)", "post_import_deadline"),
    ("root, config, config_digest,", "prepared_inputs"),
    ("producer = _new_native_directory(", "private_directory"),
    ("graph = _agent_graph(", "agent_graph"),
    ("_remaining(deadline)", "pre_database_deadline"),
    ("producer.mkdir(", "directory_create"),
    ("_write_new(path,", "database_create"),
    ("platform = reddit_platform(", "platform_construct"),
    ("env = oasis.make(", "platform_construct"),
    ("database_path=str(path)", "platform_construct"),
    ("_install_clock(", "clock_install"),
    ("env.platform.db.set_progress_handler(", "sqlite_progress"),
    ("async with asyncio.timeout(", "reset_timeout_scope"),
    ("await env.reset(", "reset_signup"),
    ("await _idle(", "first_idle"),
    ("seeded = await apply_native_seed_posts(", "seed"),
    ("await _idle(", "seed_idle"),
    ("cursor = _prefix(", "prefix"),
    ('raise ValueError("invalid Reddit seed acknowledgement', "seed_ack"),
    ("result = await _advance(", "advance"),
    ("await _close(", "writer_close"),
    ("platform.db.close(", "database_close"),
    ("raw, artifact = _owned_database(", "capture"),
)


def _control_sites(code):
    import inspect

    lines, first = inspect.getsourcelines(code)
    sites = {}
    start = 0
    for prefix, label in _CONTROL_ANCHORS:
        for index in range(start, len(lines)):
            if lines[index].strip().startswith(prefix):
                sites[first + index] = label
                start = index + 1
                break
        else:
            raise AssertionError("Reddit control diagnostic anchor changed: " + label)
    return sites


@contextmanager
def _control_timing(code, deadline, timings):
    # Local line events for one owned child only. No prompts, paths or
    # exception strings. Do not displace an existing profiler or debugger.
    sites = _control_sites(code)
    monitor = getattr(sys, "monitoring", None)
    if monitor is None or monitor.get_tool(3) is not None:
        yield
        return

    def entered(_code, line):
        label = sites.get(line)
        if label is not None and label not in timings:
            timings[label] = min(120000, max(0, int((monotonic() - (deadline - 25)) * 1000)))

    monitor.use_tool_id(3, "reddit-control-timing")
    try:
        monitor.register_callback(3, monitor.events.LINE, entered)
        monitor.set_local_events(3, code, monitor.events.LINE)
        yield
    finally:
        monitor.set_local_events(3, code, 0)
        monitor.register_callback(3, monitor.events.LINE, None)
        monitor.free_tool_id(3)


_CONTROL_ERROR_KINDS = {
    TimeoutError: "timeout", asyncio.CancelledError: "cancelled", OSError: "os",
    FileNotFoundError: "os", PermissionError: "os", sqlite3.OperationalError: "sqlite_operation",
    sqlite3.DatabaseError: "sqlite", sqlite3.IntegrityError: "sqlite_integrity", ValueError: "value",
    TypeError: "type", KeyError: "key", AttributeError: "attribute", AssertionError: "assertion",
    RuntimeError: "runtime", ImportError: "import", ModuleNotFoundError: "import",
}


def _control_cause(error, source, boundary):
    database = getattr(sys.modules.get("oasis.social_platform.database"), "__file__", None)
    site = boundary
    trace = error.__traceback__
    for _ in range(32):
        if trace is None:
            break
        code = trace.tb_frame.f_code
        line = trace.tb_lineno
        if code.co_filename == source and code.co_name == "produce_reddit_checkpoint":
            site = _control_sites(code).get(line, "control_coroutine")
        elif code.co_filename == source and code.co_name == "_remaining" and site == "reset_timeout_scope":
            site = "reset_deadline"
        elif code.co_filename == database and code.co_name == "create_db":
            site = "sqlite_connect" if line == 94 else "sqlite_schema" if 95 <= line <= 201 else "sqlite_other"
        trace = trace.tb_next
    return {"site": site, "kind": _CONTROL_ERROR_KINDS.get(type(error), "other")}


def _emit_control_failure(error, boundary, source=None, deadline=None, timings=None):
    try:
        result = {"failure": _control_cause(error, source, boundary)}
        cause = error.__cause__ or error.__context__
        if cause is not None and cause is not error:
            result["cause"] = _control_cause(cause, source, boundary)
        if deadline is not None:
            now = monotonic()
            result["phase_start_ms"] = timings or {}
            result["deadline_elapsed"] = now >= deadline
            result["elapsed_ms"] = int(min(25, max(0, now - (deadline - 25))) * 1000)
        print("NEXAWEAVE_REDDIT_CONTROL_CAUSE " + _json(result).decode("ascii"), file=sys.stderr, flush=True)
    except Exception:
        # The fixture must re-raise the original child failure.
        pass


def _model():
    from test_native_prepared_workflow import _offline_model

    model = _offline_model()

    def unexpected(_tools):
        raise AssertionError("Reddit elapsed command must use no model calls")

    model._response = unexpected
    return {"reddit": model}


@dataclass(frozen=True)
class _Factory:
    """No backend/engine import during spawn or the owned ready handshake."""

    prepared: object
    fingerprint: str
    role: str
    output: str
    checkpoint: str = ""
    producer_request: object = None
    producer_pid: int = 0
    checkpoint_digest: str = ""

    def validate(self, request):
        self.prepared.validate(request)
        if request.fingerprint != self.fingerprint:
            raise ValueError("unexpected Reddit fixture owner")

    def create_session(self, request):
        return _Session(self, request)

    def evidence(self, request):
        try:
            self.validate(request)
            path = Path(self.checkpoint) / _MANIFEST if self.role == "producer" else Path(self.output) / _PROOF
            return sha256(_read(path, 7200)).hexdigest()
        except Exception as error:
            if self.role == "control":
                _emit_control_failure(error, "terminal_evidence")
            raise


@dataclass(frozen=True)
class _Session:
    factory: _Factory
    request: object

    def start(self):
        job = self.factory
        deadline = source = None
        timings = {}
        boundary = "checkpoint_import"
        try:
            from app.services.native_reddit_checkpoint import produce_reddit_checkpoint, restore_reddit_checkpoint

            deadline = monotonic() + 25
            source = produce_reddit_checkpoint.__code__.co_filename
            boundary = "control_coroutine"
            if job.role == "restore":
                proof = asyncio.run(restore_reddit_checkpoint(
                    job.prepared, self.request, producer_request=job.producer_request,
                    producer_pid=job.producer_pid, expected_digest=job.checkpoint_digest,
                    checkpoint_dir=job.checkpoint, child_dir=job.output, deadline=deadline,
                ))
            else:
                timing = (_control_timing(produce_reddit_checkpoint.__code__, deadline, timings)
                          if job.role == "control" else nullcontext())
                with timing:
                    proof = asyncio.run(produce_reddit_checkpoint(
                        job.prepared, self.request, job.output, checkpoint_dir=job.checkpoint or None, deadline=deadline,
                    ))
                if job.role == "producer":
                    assert proof == job.evidence(self.request)
                    return
            boundary = "proof_write"
            data = _json(proof)
            assert len(data) <= 7200
            with (Path(job.output) / _PROOF).open("xb") as output:
                assert output.write(data) == len(data)
        except Exception as error:
            if job.role == "control":
                _emit_control_failure(error, boundary, source, deadline, timings)
            raise

    def close(self):
        # The native coroutine closes the writer and its connection before
        # returning evidence. asyncio.run has closed its event loop.
        pass


def _read(path, limit):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    assert 1 <= len(data) <= limit
    return data


def _pin(path):
    data = _read(path, 4 * 1024 * 1024)
    return {"bytes": len(data), "sha256": sha256(data).hexdigest()}


def _owner(request):
    return {"graph_id": "graph-fixture", "request": request.to_wire(),
            "request_fingerprint": request.fingerprint}


def _rows(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
        assert db.execute("PRAGMA quick_check(1)").fetchone() == ("ok",)
        users = db.execute(
            "SELECT user_id, agent_id, name, created_at FROM user ORDER BY user_id"
        ).fetchall()
        posts = db.execute(
            "SELECT post_id, user_id, content, created_at FROM post ORDER BY post_id"
        ).fetchall()
        comments = db.execute(
            "SELECT comment_id, post_id, user_id, content, created_at FROM comment ORDER BY comment_id"
        ).fetchall()
        trace = [(cursor, actor, action, json.loads(info), tick) for cursor, actor, action, info, tick
                 in db.execute("SELECT rowid, user_id, action, info, created_at FROM trace ORDER BY rowid")]
        recs = db.execute("SELECT user_id, post_id FROM rec ORDER BY user_id, post_id").fetchall()
        return users, posts, comments, trace, recs


def assert_fresh_reddit_continuation(tmp_path, *, outer_deadline=None):
    from app.services.native_owned_session import NativeOwnedSessionFactory, _manifest
    from native_twitter_fresh_fixture import _run_child
    from nexaweave_execution.native_run_contracts import NativeRunRequest
    from test_native_prepared_workflow import _prepared
    from test_owned_native_process import terminal

    private = tmp_path / "reddit-elapsed"
    private.mkdir(mode=0o700)
    prepared_root = _prepared(private)
    state_path = prepared_root / "state.json"
    state = json.loads(_read(state_path, 7200))
    state_path.write_bytes(_json({**state, "enable_twitter": False}))
    config_path = prepared_root / "simulation_config.json"
    config = json.loads(_read(config_path, 7200))
    del config["twitter_config"]
    config["reddit_checkpoint_comment"] = _COMMENT
    config_path.write_bytes(_json(config))
    originals = {path: _pin(path) for path in (prepared_root / name for name in (*_NAMES, "twitter_profiles.csv"))}
    binding = _manifest(prepared_root, _NAMES, 2 * 1024 * 1024)
    request = NativeRunRequest.from_wire({
        "schema_version": 1, "principal": "owner", "project_id": uuid4(), "project_revision": 1,
        "simulation_id": "sim-fixture", "run_id": uuid4(), "artifact_sha256": binding,
        "runtime_sha256": "b" * 64, "platforms": ("reddit",), "seed": 7, "max_rounds": 1,
    })
    prepared = NativeOwnedSessionFactory(
        str(prepared_root), "graph-fixture", request.simulation_id, request.principal,
        str(request.project_id), request.project_revision, request.platforms, request.seed,
        request.max_rounds, request.runtime_sha256, _model,
    )
    producer, checkpoint, child, control = (private / name for name in ("producer", "cut", "child", "control"))
    deadline = monotonic() + 120
    if outer_deadline is not None:
        deadline = min(deadline, outer_deadline)
    prior_instances = set()
    producer_identity, checkpoint_sha = _run_child(
        _Factory(prepared, request.fingerprint, "producer", str(producer), str(checkpoint)),
        request, terminal, deadline, prior_instances,
    )
    producer_pid = producer_identity.process_id
    raw = _read(checkpoint / _MANIFEST, 7200)
    manifest = json.loads(raw)
    assert raw == _json(manifest) and sha256(raw).hexdigest() == checkpoint_sha
    assert manifest == {
        "version": 1, "platform": "reddit", "owner": _owner(request), "producer_pid": producer_pid,
        "config_sha256": originals[config_path]["sha256"], "database": _pin(producer / _DB),
        "trace_cursor": 3, "clock": {"epoch": _EPOCH, "elapsed_seconds": 60}, "actor_ids": [0, 1],
        "next_command": {"actor_id": 1, "post_id": 1, "action": "create_comment"},
    }
    original = {path: _pin(path) for path in (producer / _DB, checkpoint / _DB, checkpoint / _MANIFEST)}
    assert original[producer / _DB] == original[checkpoint / _DB]
    before = _rows(checkpoint / _DB)
    assert _rows(producer / _DB) == before
    users, posts, comments, prefix, recs = before
    assert users == [(0, 0, "actor0", _SIGNUP_TICK), (1, 1, "actor1", _SIGNUP_TICK)]
    assert posts == [(1, 0, "Synthetic initial event", _SEED_TICK)]
    assert comments == recs == []
    assert [(rowid, actor, action, tick) for rowid, actor, action, _, tick in prefix] == [
        (1, 0, "sign_up", _SIGNUP_TICK), (2, 1, "sign_up", _SIGNUP_TICK), (3, 0, "create_post", _SEED_TICK),
    ]
    assert prefix[-1][3] == {"content": "Synthetic initial event", "post_id": 1}

    control_request = replace(request, run_id=uuid4())
    control_driver = None
    failed_terminal = None

    def fixed_label(value, allowed):
        return next((label for label in allowed if value == label), "unexpected")

    def observe_control(driver, owner, attempt, child_identity, cutoff):
        nonlocal control_driver, failed_terminal
        observed = terminal(driver, owner, attempt, child_identity, cutoff)
        receipt = observed.receipt
        if observed.status != "completed" or receipt is None:
            control_driver = driver
            failed_terminal = {
                "status": fixed_label(observed.status, (
                    "absent", "running", "completed", "failed", "cancelled", "unknown",
                )),
                "receipt_present": receipt is not None,
                "receipt_outcome": "absent" if receipt is None else fixed_label(
                    receipt.outcome, ("completed", "failed", "cancelled", "unknown"),
                ),
            }
        return observed

    try:
        control_identity, control_sha = _run_child(
            _Factory(prepared, control_request.fingerprint, "control", str(control)),
            control_request, observe_control, deadline, prior_instances,
        )
    except AssertionError as error:
        if failed_terminal is not None:
            # Inspect the original close result after the helper has unwound.
            fields = dict(failed_terminal, ordinary_close_finished=control_driver._closed is True)
            BaseException.add_note(error, "NEXAWEAVE_REDDIT_CONTROL_TERMINAL " + _json(fields).decode("ascii"))
        raise
    child_request = replace(request, run_id=uuid4())
    restored_identity, child_sha = _run_child(
        _Factory(prepared, child_request.fingerprint, "restore", str(child), str(checkpoint),
                 request, producer_pid, checkpoint_sha),
        child_request, terminal, deadline, prior_instances,
    )
    for path, identity, owner, evidence in (
            (control, control_identity, control_request, control_sha),
            (child, restored_identity, child_request, child_sha)):
        raw = _read(path / _PROOF, 7200)
        proof = json.loads(raw)
        assert raw == _json(proof) and sha256(raw).hexdigest() == evidence
        expected = {
            "pid": identity.process_id, "owner": _owner(owner), "database": _pin(path / _DB),
            "step": {"trace_cursor": 4, "actor_id": 1, "post_id": 1, "comment_id": 1,
                     "clock": {"epoch": _EPOCH, "elapsed_seconds": 120}},
        }
        if path == child:
            expected.update(producer_run_id=str(request.run_id), checkpoint_sha256=checkpoint_sha)
        assert proof == expected
    final = _rows(child / _DB)
    assert final == _rows(control / _DB)
    assert final[:2] == (users, posts)
    assert final[2] == [(1, 1, 1, _COMMENT, _COMMENT_TICK)]
    assert final[3] == prefix + [(4, 1, "create_comment", {"comment_id": 1, "content": _COMMENT}, _COMMENT_TICK)]
    assert final[4] == [(0, 1), (1, 1)]
    assert {path: _pin(path) for path in original} == original
    assert {path: _pin(path) for path in originals} == originals
    roots = (producer, checkpoint, child, control)
    for index, path in enumerate(roots):
        others = roots[index + 1:]
        assert all(not (path / _DB).samefile(other / _DB) for other in others)
    assert {path.name for path in producer.iterdir()} == {_DB}
    assert {path.name for path in checkpoint.iterdir()} == {_DB, _MANIFEST}
    for path in (child, control):
        assert {file.name for file in path.iterdir()} == {_DB, _PROOF}
    pids = {identity.process_id for identity in (producer_identity, control_identity, restored_identity)}
    assert not pids & {process.pid for process in active_children()}
    assert monotonic() < deadline
