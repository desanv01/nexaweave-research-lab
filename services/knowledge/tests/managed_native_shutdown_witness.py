"""One installed managed-launcher witness with a real held native child.

Import this module by name from the pinned fixture path so the spawned
native child can resolve its test-only session factory.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from hashlib import sha256
from multiprocessing import active_children
import os
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

from nexaweave_execution.native_process_driver import NativeProcessDriver
from nexaweave_execution.native_run_contracts import NativeRunDenied, NativeRunReceipt, NativeRunRequest, RunState
from nexaweave_execution.native_run_coordinator import NativeRunCoordinator
from nexaweave_execution.native_run_store import NativeRunStore
from nexaweave_execution.native_run_supervisor import NativeRunSupervisor
from nexaweave_execution.temporal_native_host import NativeTemporalHostError, TemporalNativeHost


@dataclass(frozen=True)
class _HeldSession:
    directory: Path

    def start(self):
        with (self.directory / "started").open("x", encoding="ascii", newline="\n") as marker:
            marker.write(str(os.getpid()) + "\n")
        deadline = monotonic() + 40
        while not (self.directory / "release").exists():
            if monotonic() >= deadline:
                raise TimeoutError("native_shutdown_gate_timeout")
            sleep(0.05)
        with (self.directory / "finished").open("x", encoding="ascii", newline="\n") as marker:
            marker.write("finished\n")

    def close(self):
        pass


@dataclass(frozen=True)
class _HeldFactory:
    request: NativeRunRequest
    directory: Path

    def validate(self, request):
        if request != self.request:
            raise NativeRunDenied()

    def create_session(self, request):
        self.validate(request)
        return _HeldSession(self.directory)

    def evidence(self, request):
        self.validate(request)
        with (self.directory / "finished").open("rb") as marker:
            finished = marker.read(10)
        if finished != b"finished\n":
            raise RuntimeError("native_shutdown_gate_completion_invalid")
        return sha256(finished).hexdigest()


class ManagedNativeShutdownWitness:
    """Use a preexisting owned project and a fresh private marker directory."""

    def __init__(self, connect, directory, *, project_id, project_revision=1, principal="owner"):
        directory = Path(directory)
        if not directory.is_absolute() or directory.parent.resolve(strict=True) / directory.name != directory:
            raise ValueError("native_shutdown_fixture_directory_invalid")
        directory.mkdir(mode=0o700)
        self.directory = directory
        self.store = NativeRunStore(connect)
        run_id = uuid4()
        self.request = NativeRunRequest.from_wire(dict(
            schema_version=1, principal=principal, project_id=project_id, project_revision=project_revision,
            simulation_id="sim_" + run_id.hex, run_id=run_id, artifact_sha256="a" * 64, runtime_sha256="b" * 64,
            platforms=("twitter",), seed=7, max_rounds=1,
        ))
        self._allow = False
        self._host = None
        self._supervisor = None
        self._driver = None
        self._running = None
        self._owned = None

    def allow_dispatch(self):
        return self._allow

    def supervisor_factory(self, request):
        if not self._allow or request != self.request or self._supervisor is not None:
            raise NativeRunDenied()
        driver = NativeProcessDriver(_HeldFactory(request, self.directory),
            observe_seconds=0.02, grace_seconds=0.1, join_seconds=0.2, go_timeout_seconds=30)
        coordinator = NativeRunCoordinator(request.principal, self.store, driver,
            dispatch_allowed=lambda selected: selected == self.request, lease_seconds=20)
        supervisor = NativeRunSupervisor(request, coordinator, poll_seconds=0.1, call_budget_seconds=5)
        self._driver, self._supervisor = driver, supervisor
        return supervisor

    def _require_held(self):
        assert not os.path.lexists(self.directory / "release"), "native completion gate released"
        assert not os.path.lexists(self.directory / "finished"), "native child completed"

    def _read_run(self):
        return self.store.get(self.request.principal, self.request.run_id)

    async def start(self, host):
        """Run on the launcher's worker loop before the managed listener opens."""
        assert isinstance(host, TemporalNativeHost) and self._host is None
        assert host._principal == self.request.principal and host._allow == self.allow_dispatch
        assert host._activities._factory == self.supervisor_factory and not host._activities.admission_closed
        self._host = host
        self._require_held()
        self._allow = True
        try:
            deadline = monotonic() + 12
            ref = await asyncio.wait_for(host.start(self.request.to_wire()), 8)
            assert ref.native_run_id == str(self.request.run_id)
            while True:
                try:
                    with (self.directory / "started").open("rb") as marker:
                        started = marker.read(17)
                except FileNotFoundError:
                    started = b""
                if started.endswith(b"\n"):
                    break
                if monotonic() >= deadline:
                    raise RuntimeError("native_shutdown_child_start_timeout")
                await asyncio.sleep(0.02)
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise RuntimeError("native_shutdown_child_start_timeout")
            running = await asyncio.wait_for(asyncio.to_thread(self._read_run), min(remaining, 3))
            assert running.request == self.request and running.fingerprint == self.request.fingerprint
            assert running.state is RunState.running and running.child is not None and running.receipt is None
            assert running.attempt_id is not None and running.owner_id is not None and running.lease_until is not None
            assert not running.cancel_requested
            assert self._driver is not None and self._supervisor is not None
            owned = self._driver._owned
            assert owned is not None and owned.sent_go and owned.terminal is None
            assert owned.request == self.request and owned.attempt == running.attempt_id and owned.child == running.child
            assert started == (str(running.child.process_id) + "\n").encode("ascii")
            assert owned.process.pid == running.child.process_id and owned.process.is_alive()
            assert not owned.pipe.closed and owned.reader.thread.is_alive()
            self._require_held()
            self._running, self._owned = running, owned
        finally:
            self._allow = False

    async def verify_drained(self, host, drained):
        """Check the result of the launcher's actual drain before worker exit."""
        running, owned = self._running, self._owned
        assert host is self._host and running is not None and owned is not None
        assert drained.complete and drained.admission_closed and host._activities.admission_closed
        assert drained.retained_count == drained.closed_count == 1 and drained.pending_run_ids == ()
        driver = self._driver
        assert driver._closed and driver._owned is None and driver._pending is None
        assert owned.process._closed and owned.pipe.closed and not owned.reader.thread.is_alive()
        assert running.child.process_id not in {child.pid for child in active_children()}
        self._require_held()

        row = await asyncio.wait_for(asyncio.to_thread(self._read_run), 3)
        evidence = sha256(
            f"cancelled:{self.request.fingerprint}:{running.attempt_id}:{running.child.instance_id}".encode("ascii")
        ).hexdigest()
        receipt = NativeRunReceipt(self.request.run_id, running.attempt_id, running.child.instance_id,
                                   self.request.fingerprint, "cancelled", evidence)
        assert row.request == self.request and row.fingerprint == self.request.fingerprint
        assert (row.attempt_id, row.owner_id, row.child) == (running.attempt_id, running.owner_id, running.child)
        assert row.state is RunState.cancelled and row.cancel_requested and row.lease_until is None
        assert row.receipt == receipt

        # The private callback admits this probe so only the drained host's
        # permanent admission fence can explain dispatch_disabled.
        self._allow = True
        try:
            try:
                await asyncio.wait_for(host.start(self.request.to_wire()), 1)
            except NativeTemporalHostError as error:
                assert error.code == "dispatch_disabled"
            else:
                raise RuntimeError("drained_native_host_admitted_start")
        finally:
            self._allow = False
        self._require_held()
