"""Spawn protocol source tests; no native model or external database."""
from __future__ import annotations

import hashlib
import json
import os
import socket
import struct
import time
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

import pytest

from nexaweave_execution import native_process_driver as driver_module
from nexaweave_execution.native_owned_binding import _manifest
from nexaweave_execution.native_process_driver import NativeProcessDriver
from nexaweave_execution.native_process_worker import (MAX_MESSAGE, decode_message,
                                                     encode_message)
from nexaweave_execution.native_run_contracts import (InvalidNativeRun,
    NativeRunRequest, NativeRunUnavailable)


def request():
    return NativeRunRequest.from_wire(dict(schema_version=1, principal="owner",
        project_id=uuid4(), project_revision=1, simulation_id="sim_1",
        run_id=uuid4(), artifact_sha256="a" * 64, runtime_sha256="b" * 64,
        platforms=("twitter",), seed=7, max_rounds=1))


@dataclass
class FileSession:
    marker: str
    mode: str

    def start(self):
        if self.mode == "crash":
            os._exit(9)
        if self.mode == "checkpoint-timeout":
            from nexaweave_execution.native_process_worker import trace_stage
            # Keep the injected deadline distinctly before the process origin,
            # even with a slow spawn. Zero denotes an unset deadline.
            trace_stage("engine_import", time.monotonic() - 60)
            raise TimeoutError("private checkpoint text")
        if self.mode == "slow":
            time.sleep(5)
        Path(self.marker).write_text("started", encoding="ascii")

    def close(self):
        Path(self.marker + ".closed").write_text("closed", encoding="ascii")


@dataclass
class FileFactory:
    marker: str
    mode: str = "normal"

    def validate(self, request):
        assert request.simulation_id == "sim_1"

    def create_session(self, request):
        return FileSession(self.marker, self.mode)

    def evidence(self, request):
        return hashlib.sha256(Path(self.marker).read_bytes()).hexdigest()


@dataclass
class EnvironmentSession:
    marker: str

    def start(self):
        Path(self.marker).write_text(json.dumps({
            "secret": os.environ.get("DEEPSEEK_API_KEY"),
            "proxy": os.environ.get("HTTPS_PROXY"),
            "dotenv_disabled": os.environ.get("PYTHON_DOTENV_DISABLED")}),
            encoding="ascii")

    def close(self):
        pass


@dataclass
class EnvironmentFactory(FileFactory):
    def create_session(self, request):
        return EnvironmentSession(self.marker)


@dataclass
class ExternalSocketSession:
    marker: str

    def start(self):
        sock = socket.socket()
        sock.settimeout(0.1)
        try:
            try:
                sock.connect(("203.0.113.1", 443))
            except OSError as error:
                Path(self.marker).write_text(
                    "denied" if "external socket denied in native offline test"
                    in str(error) else "unexpected", encoding="ascii")
            else:
                Path(self.marker).write_text("unexpected", encoding="ascii")
        finally:
            sock.close()

    def close(self):
        pass


@dataclass
class ExternalSocketFactory(FileFactory):
    def create_session(self, request):
        return ExternalSocketSession(self.marker)


def adversarial_child(connection, request_bytes, attempt_text, instance_text,
                      factory, go_timeout):
    value = NativeRunRequest.from_wire(decode_message(request_bytes))
    if factory.mode == "silent-ready":
        Path(factory.marker).write_text("child-waiting", encoding="ascii")
        time.sleep(5)
        return
    if factory.mode == "malformed-ready":
        connection.send_bytes(b'{"kind":"ready"')
        return
    if factory.mode == "partial-ready":
        # Intentionally write only a declared frame prefix and body fragment.
        connection._send(struct.pack("!i", 100) + b'{"kind":')
        Path(factory.marker).write_text("partial-frame-sent", encoding="ascii")
        time.sleep(5)
        return
    base = {"run_id": str(value.run_id), "attempt_id": attempt_text,
            "instance_id": instance_text}
    connection.send_bytes(encode_message({"kind": "ready", **base,
        "request_fingerprint": value.fingerprint, "process_id": os.getpid()}))
    if not connection.poll(go_timeout):
        return
    decode_message(connection.recv_bytes(MAX_MESSAGE))
    if factory.mode.startswith("late-"):
        # The parent releases this child only after cancel's first queue read.
        deadline = time.monotonic() + 5
        while not Path(factory.marker).exists():
            if time.monotonic() >= deadline:
                os._exit(8)
            time.sleep(0.01)
        if factory.mode == "late-missing":
            return
        if factory.mode == "late-crash":
            os._exit(9)
    terminal = {"kind": "terminal", **base,
                "request_fingerprint": value.fingerprint,
                "outcome": "completed", "evidence_sha256": "d" * 64}
    if factory.mode == "late-failed":
        terminal["outcome"] = "failed"
    if factory.mode in ("wrong-terminal", "late-wrong-terminal"):
        terminal["run_id"] = str(uuid4())
    connection.send_bytes(encode_message(terminal))
    if factory.mode in ("duplicate-terminal", "late-duplicate-terminal"):
        connection.send_bytes(encode_message(terminal))
    connection.close()


def await_terminal(driver, request, attempt, child, *, seconds=5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        observation = driver.observe(request, attempt, child)
        if observation.status != "running":
            return observation
        time.sleep(0.02)
    pytest.fail("bounded native child observation timed out")


def test_spawn_ready_then_one_go_and_terminal_exit(tmp_path):
    marker = str(tmp_path / "started")
    driver = NativeProcessDriver(FileFactory(marker))
    value, attempt = request(), uuid4()
    try:
        child = driver.launch(value, attempt)
        assert child.process_id > 0 and not Path(marker).exists()
        final = await_terminal(driver, value, attempt, child)
        assert final.status == "completed" and final.receipt is not None
        assert Path(marker).read_text(encoding="ascii") == "started"
        assert Path(marker + ".closed").exists()
        assert driver.observe(value, attempt, child) == final
        with pytest.raises(InvalidNativeRun):
            driver.observe(value, uuid4(), child)
    finally:
        driver.close()
        driver.close()


def test_cancel_before_go_and_fresh_driver_cannot_adopt(tmp_path):
    marker = str(tmp_path / "not-started")
    driver = NativeProcessDriver(FileFactory(marker))
    value, attempt = request(), uuid4()
    other = NativeProcessDriver(FileFactory(marker))
    try:
        child = driver.launch(value, attempt)
        assert other.observe(value, attempt, child).status == "absent"
        result = driver.cancel(value, attempt, child)
        assert result.status == "cancelled" and result.receipt is not None
        assert driver.cancel(value, attempt, child) == result
        assert driver.observe(value, attempt, child) == result
        assert not Path(marker).exists()
    finally:
        driver.close()
        other.close()


def test_crash_has_no_terminal_proof(tmp_path):
    driver = NativeProcessDriver(FileFactory(str(tmp_path / "crash"), "crash"))
    value, attempt = request(), uuid4()
    try:
        child = driver.launch(value, attempt)
        result = await_terminal(driver, value, attempt, child)
        assert result.status == "unknown" and result.receipt is None
        # EOF may arrive before the process handle signals. Allow the actual
        # crash to finish before close collects the exit code.
        driver._owned.process.join(timeout=5)
    finally:
        assert driver.close()
    assert driver.diagnostics["exitcode"] == 9
    assert "terminal" not in driver.diagnostics["stage_ms"]


def test_child_failure_retains_exact_stage_without_disclosing_exception_or_changing_receipt(tmp_path):
    marker = tmp_path / "checkpoint"
    driver = NativeProcessDriver(FileFactory(str(marker), "checkpoint-timeout"))
    value, attempt = request(), uuid4()
    try:
        child = driver.launch(value, attempt)
        result = await_terminal(driver, value, attempt, child)
        assert result.status == "failed"
        assert result.receipt.attempt_id == attempt and result.receipt.instance_id == child.instance_id
        assert result.receipt.evidence_sha256 == hashlib.sha256(b"native-session-failed").hexdigest()
    finally:
        assert driver.close()
    diagnostic = driver.diagnostics
    assert diagnostic["failure"] == "timeout" and diagnostic["failed_stage"] == "engine_import"
    assert diagnostic["failure_remaining_ms"] == diagnostic["remaining_ms"]["engine_import"] == 0
    assert diagnostic["exitcode"] == 0 and diagnostic["dispatch"] == "sent"
    stages = diagnostic["stage_ms"]
    assert stages["ready"] <= stages["go"] <= stages["start"] <= stages["engine_import"]
    assert stages["engine_import"] <= diagnostic["failed_ms"] <= stages["close"] <= stages["terminal"]
    assert "evidence" not in stages
    assert "private checkpoint text" not in repr(diagnostic) and str(marker) not in repr(diagnostic)


def test_no_spawn_if_setup_consumed_dispatch_budget(tmp_path, monkeypatch):
    context = driver_module.multiprocessing.get_context("spawn")
    construct = context.Process
    now = time.monotonic()
    driver = NativeProcessDriver(FileFactory(str(tmp_path / "no-go")), dispatch_deadline=now + 10)
    spawned = []

    def delayed_setup(*args, **kwargs):
        process = construct(*args, **kwargs)
        monkeypatch.setattr(process, "start", lambda: spawned.append(True))
        monkeypatch.setattr(driver_module, "monotonic", lambda: now + 11)
        return process

    monkeypatch.setattr(context, "Process", delayed_setup)
    try:
        with pytest.raises(NativeRunUnavailable):
            driver.launch(request(), uuid4())
        assert not spawned
        assert driver.diagnostics["dispatch"] == "refused_before_spawn"
    finally:
        assert driver.close()


def test_dispatch_deadline_refuses_expired_spawn_and_never_sends_late_go(tmp_path, monkeypatch):
    marker = tmp_path / "no-go"
    value, attempt = request(), uuid4()
    factory = FileFactory(str(marker))
    expired = NativeProcessDriver(factory, dispatch_deadline=time.monotonic() - 1)
    with pytest.raises(NativeRunUnavailable):
        expired.launch(value, attempt)
    assert expired.diagnostics == {"dispatch": "refused_before_spawn"}
    assert expired.close()
    cutoff = time.monotonic() + 60
    driver = NativeProcessDriver(factory, dispatch_deadline=cutoff)
    try:
        child = driver.launch(value, attempt)
        real = time.monotonic
        monkeypatch.setattr(driver_module, "monotonic", lambda: real() + 61)
        result = driver.observe(value, attempt, child)
        assert result.status == "cancelled"
        assert driver.diagnostics["dispatch"] == "refused_before_go"
        assert "go" not in driver.diagnostics["stage_ms"] and not marker.exists()
    finally:
        assert driver.close()


def test_local_fence_blocks_go_after_child_attachment(tmp_path):
    marker = tmp_path / "never-started"
    driver = NativeProcessDriver(FileFactory(str(marker)))
    value, attempt = request(), uuid4()
    try:
        child = driver.launch(value, attempt)
        driver.fence_execution()
        result = driver.observe(value, attempt, child)
        assert result.status == "cancelled" and not driver._owned.sent_go
        assert driver.cancel(value, attempt, child) == result
        assert not marker.exists()
    finally:
        assert driver.close()


@pytest.mark.parametrize("mode,expected", [
    ("late-completed", "completed"), ("late-failed", "failed"),
    ("late-wrong-terminal", "unknown"), ("late-duplicate-terminal", "unknown"),
    ("late-missing", "unknown"), ("late-crash", "unknown"),
])
def test_cancel_drains_exit_between_initial_poll_and_stop(tmp_path, monkeypatch, mode, expected):
    marker = tmp_path / "finish"
    monkeypatch.setattr(driver_module, "child_main", adversarial_child)
    driver = NativeProcessDriver(FileFactory(str(marker), mode), observe_seconds=0.01)
    value, attempt = request(), uuid4()
    stop = driver._stop

    def finish_before_stop(process):
        marker.touch()
        process.join(5)
        return stop(process)

    try:
        child = driver.launch(value, attempt)
        assert driver.observe(value, attempt, child).status == "running"
        monkeypatch.setattr(driver, "_stop", finish_before_stop)
        result = driver.cancel(value, attempt, child)
        assert marker.exists() and result.status == expected
        if expected == "unknown":
            assert result.receipt is None
        else:
            assert result.receipt.evidence_sha256 == "d" * 64
        assert driver.observe(value, attempt, child) == result
        assert driver.cancel(value, attempt, child) == result
    finally:
        monkeypatch.setattr(driver, "_stop", stop)
        assert driver.close()


def test_cancel_during_owned_execution_is_bounded(tmp_path):
    marker = str(tmp_path / "slow")
    driver = NativeProcessDriver(FileFactory(marker, "slow"), grace_seconds=0.05)
    value, attempt = request(), uuid4()
    try:
        child = driver.launch(value, attempt)
        assert driver.observe(value, attempt, child).status == "running"
        result = driver.cancel(value, attempt, child)
        assert result.status == "cancelled"
        assert not Path(marker).exists()
    finally:
        driver.close()


def test_child_scrubs_secrets_and_proxy_without_mutating_parent(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "parent-only-secret")
    monkeypatch.setenv("HTTPS_PROXY", "http://parent-proxy.invalid")
    marker = str(tmp_path / "environment")
    driver = NativeProcessDriver(EnvironmentFactory(marker))
    value, attempt = request(), uuid4()
    try:
        child = driver.launch(value, attempt)
        assert await_terminal(driver, value, attempt, child).status == "completed"
        observed = json.loads(Path(marker).read_text(encoding="ascii"))
        assert observed == {"secret": None, "proxy": None, "dotenv_disabled": "1"}
        assert os.environ["DEEPSEEK_API_KEY"] == "parent-only-secret"
        assert os.environ["HTTPS_PROXY"] == "http://parent-proxy.invalid"
    finally:
        driver.close()


def test_offline_child_denies_external_socket_before_connect(tmp_path, monkeypatch):
    monkeypatch.setenv("NEXAWEAVE_NATIVE_TEST_OFFLINE", "1")
    marker = str(tmp_path / "socket")
    driver = NativeProcessDriver(ExternalSocketFactory(marker))
    value, attempt = request(), uuid4()
    try:
        child = driver.launch(value, attempt)
        assert await_terminal(driver, value, attempt, child).status == "completed"
        assert Path(marker).read_text(encoding="ascii") == "denied"
    finally:
        driver.close()


def test_control_message_rejects_duplicate_extra_and_oversized_fields():
    keys = frozenset({"kind"})
    with pytest.raises(ValueError):
        decode_message(b'{"kind":"go","kind":"cancel"}', keys)
    with pytest.raises(ValueError):
        decode_message(b'{"kind":"go","path":"secret"}', keys)
    with pytest.raises(ValueError):
        decode_message(b" " * (MAX_MESSAGE + 1), keys)


def test_manifest_hashes_exact_crlf_and_substitute_bytes(tmp_path):
    raw = b'{"value":"x"}\r\n\x1a'
    (tmp_path / "state.json").write_bytes(raw)
    expected = hashlib.sha256(json.dumps({"schema_version": 1, "files": [{
        "name": "state.json", "sha256": hashlib.sha256(raw).hexdigest(),
        "size": len(raw)}]}, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True).encode("ascii")).hexdigest()
    assert _manifest(tmp_path, ("state.json",), 1024) == expected


@pytest.mark.parametrize("mode", ["wrong-terminal", "duplicate-terminal"])
def test_invalid_or_duplicate_terminal_is_unknown(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(driver_module, "child_main", adversarial_child)
    driver = NativeProcessDriver(FileFactory(str(tmp_path / "unused"), mode))
    value, attempt = request(), uuid4()
    try:
        child = driver.launch(value, attempt)
        assert await_terminal(driver, value, attempt, child).status == "unknown"
        assert driver.observe(value, attempt, child).status == "unknown"
    finally:
        driver.close()


@pytest.mark.skipif(os.name == "nt", reason="Windows PipeConnection is message-mode")
def test_partial_ready_frame_times_out_and_close_remains_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(driver_module, "child_main", adversarial_child)
    marker = str(tmp_path / "partial")
    driver = NativeProcessDriver(FileFactory(marker, "partial-ready"),
                                 handshake_seconds=2, join_seconds=0.2)
    with pytest.raises(NativeRunUnavailable):
        driver.launch(request(), uuid4())
    assert Path(marker).read_text(encoding="ascii") == "partial-frame-sent"
    assert driver.close() is True


def test_no_ready_timeout_is_bounded_on_message_and_stream_pipes(tmp_path, monkeypatch):
    monkeypatch.setattr(driver_module, "child_main", adversarial_child)
    marker = str(tmp_path / "silent")
    # Time the silent handshake separately from cold Python imports on
    # Windows. Keep the actual reader, process and cleanup path under test.
    original_next = driver_module._FrameReader.next
    waits = []
    def after_spawn(reader, seconds):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if Path(marker).exists() and Path(marker).stat().st_size:
                break
            time.sleep(0.02)
        assert Path(marker).is_file(), "silent child did not start"
        started = time.monotonic()
        result = original_next(reader, seconds)
        waits.append((seconds, result, time.monotonic() - started))
        return result
    monkeypatch.setattr(driver_module._FrameReader, "next", after_spawn)
    driver = NativeProcessDriver(FileFactory(marker, "silent-ready"),
                                 handshake_seconds=2, join_seconds=0.2)
    with pytest.raises(NativeRunUnavailable) as error:
        driver.launch(request(), uuid4())
    assert Path(marker).read_text(encoding="ascii") == "child-waiting"
    assert "native_launch_stage=ready_timeout" in error.value.__notes__
    assert len(waits) == 1 and waits[0][:2] == (2, None) and 1.8 <= waits[0][2] < 4.5
    assert driver.close() is True


@pytest.mark.parametrize("launched", [False, True])
def test_reader_start_failure_retains_and_joins_any_started_thread(tmp_path, monkeypatch, launched):
    thread_type = driver_module.threading.Thread
    start = thread_type.start
    join = thread_type.join
    readers, joined = [], []

    def fail_start(thread):
        if thread.name != "native-owned-frame-reader":
            return start(thread)
        readers.append(thread)
        if launched:
            start(thread)
        raise RuntimeError("reader interrupted")

    def record_join(thread, timeout=None):
        if thread in readers:
            joined.append(thread)
        return join(thread, timeout)

    monkeypatch.setattr(thread_type, "start", fail_start)
    monkeypatch.setattr(thread_type, "join", record_join)
    driver = NativeProcessDriver(FileFactory(str(tmp_path / "unused")))
    with pytest.raises(NativeRunUnavailable):
        driver.launch(request(), uuid4())
    assert driver.close()
    assert len(readers) == 1 and not readers[0].is_alive()
    assert joined == (readers if launched else [])


def test_malformed_ready_message_is_rejected_on_windows_pipe(tmp_path, monkeypatch):
    monkeypatch.setattr(driver_module, "child_main", adversarial_child)
    driver = NativeProcessDriver(FileFactory(str(tmp_path / "unused"),
                                             "malformed-ready"))
    with pytest.raises(NativeRunUnavailable) as raised:
        driver.launch(request(), uuid4())
    assert raised.value.code == str(raised.value) == "native_run_unavailable"
    assert raised.value.__notes__ == ["native_launch_stage=ready_invalid_frame_or_identity"]
    assert driver.close() is True


def test_failed_cleanup_retains_owned_handle_for_close_retry(tmp_path, monkeypatch):
    driver = NativeProcessDriver(FileFactory(str(tmp_path / "unused")))
    value, attempt = request(), uuid4()
    child = driver.launch(value, attempt)
    original_stop = driver._stop
    try:
        monkeypatch.setattr(driver, "_stop", lambda _process: False)
        assert driver.close() is False
        assert driver._owned is not None and not driver._closed
    finally:
        monkeypatch.setattr(driver, "_stop", original_stop)
        assert driver.close() is True


def test_failed_launch_retains_process_when_first_stop_is_unproved(tmp_path, monkeypatch):
    monkeypatch.setattr(driver_module, "child_main", adversarial_child)
    driver = NativeProcessDriver(FileFactory(str(tmp_path / "unused"), "silent-ready"),
                                 handshake_seconds=0.1, join_seconds=0.2)
    original_stop = driver._stop
    try:
        monkeypatch.setattr(driver, "_stop", lambda _process: False)
        with pytest.raises(NativeRunUnavailable):
            driver.launch(request(), uuid4())
        assert driver._pending is not None and not driver._closed
    finally:
        monkeypatch.setattr(driver, "_stop", original_stop)
        assert driver.close() is True


def test_ready_child_without_go_exits_unknown(tmp_path):
    driver = NativeProcessDriver(FileFactory(str(tmp_path / "unused")),
                                 go_timeout_seconds=0.1)
    value, attempt = request(), uuid4()
    try:
        child = driver.launch(value, attempt)
        time.sleep(0.2)
        assert driver.observe(value, attempt, child).status == "unknown"
    finally:
        driver.close()


def test_no_ready_after_factory_binding_rejection(tmp_path):
    driver = NativeProcessDriver(FileFactory(str(tmp_path / "unused")),
                                 handshake_seconds=2)
    wrong = replace(request(), simulation_id="sim_other")
    with pytest.raises(NativeRunUnavailable):
        driver.launch(wrong, uuid4())
    assert driver.close() is True
