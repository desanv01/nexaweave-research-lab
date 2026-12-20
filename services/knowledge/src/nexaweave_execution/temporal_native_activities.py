"""Trusted native Temporal activity with retained one-shot supervisor ownership."""
from __future__ import annotations

import asyncio
import math
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from uuid import UUID

from temporalio import activity
from temporalio.exceptions import ApplicationError

from .native_run_contracts import (InvalidNativeRun, NativeRunError,
                                   NativeRunRequest, RunState, principal_id)
from .native_run_supervisor import (NativeRunSupervisor, SupervisorError,
                                    SupervisorStatus, SupervisorWaitTimeout)
from .temporal_native_contracts import qualified_receipt

_TERMINAL = frozenset({RunState.completed, RunState.failed, RunState.cancelled})
_SAFE_CODES = frozenset({"invalid_native_run", "native_run_denied", "native_run_conflict",
    "native_run_busy", "native_run_uncertain", "native_run_unavailable",
    "native_run_migration_mismatch", "native_supervisor_busy", "native_supervisor_closed",
    "native_supervisor_thread_unavailable", "native_supervisor_wait_timeout"})


class NativeActivityError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(slots=True)
class _Entry:
    run_id: UUID
    fingerprint: str
    supervisor: NativeRunSupervisor | None = None
    interview_entered: bool = False
    factory_task: asyncio.Task | None = None
    cleanup_task: asyncio.Task | None = None
    inflight: set[asyncio.Task] = field(default_factory=set)
    stop_requested: bool = False
    binding_invalid: bool = False
    cleanup_proven: bool = False
    factory_processed: bool = False
    factory_failed_without_owner: bool = False
    activity_finalized: bool = False
    offload_unproven: bool = False
    error_code: str | None = None
    retired: bool = False
    run_state: RunState | None = None
    receipt_present: bool = False
    interviews_active: int = 0

    def closed(self) -> bool:
        """Same owner proof as TemporalNativeHost.local_cleanup_state, under lock."""
        return (self.factory_processed and self.activity_finalized and not self.inflight
                and not self.offload_unproven
                and (self.cleanup_task is None or self.cleanup_task.done())
                and (self.cleanup_proven or self.factory_failed_without_owner))


@dataclass(frozen=True)
class NativeDrainResult:
    admission_closed: bool
    retained_count: int
    closed_count: int
    pending_run_ids: tuple[UUID, ...]
    complete: bool


@dataclass(frozen=True)
class LocalNativeStatus:
    run_id: UUID
    admission_spent: bool
    supervisor_present: bool
    cleanup_pending: bool
    owner_thread_alive: bool
    run_state: RunState | None
    receipt_present: bool
    inflight_calls: int
    error_code: str | None


def _finite(value: object, low: float, high: float) -> float:
    if (type(value) not in (int, float) or not low <= value <= high
            or not math.isfinite(value)):
        raise InvalidNativeRun()
    return float(value)


def _failure(error: Exception) -> ApplicationError:
    if isinstance(error, NativeActivityError):
        code = error.code
    elif isinstance(error, (NativeRunError, SupervisorError)):
        code = error.code if error.code in _SAFE_CODES else "native_execution_failed"
    else:
        code = "native_execution_failed"
    return ApplicationError(code, type=code, non_retryable=True)


class NativeExecutionActivities:
    def __init__(self, *, trusted_principal: str,
                 supervisor_factory: Callable[[NativeRunRequest], NativeRunSupervisor],
                 allow_dispatch: Callable[[], bool] | None = None,
                 max_retained: int = 32, heartbeat_seconds: float = 5.0,
                 wait_slice_seconds: float = 5.0, close_wait_seconds: float = 5.0,
                 max_lifetime_seconds: float = 3600.0):
        try:
            self.principal = principal_id(trusted_principal)
            if (not callable(supervisor_factory)
                    or allow_dispatch is not None and not callable(allow_dispatch)
                    or type(max_retained) is not int or not 1 <= max_retained <= 128):
                raise InvalidNativeRun()
            self.heartbeat_seconds = _finite(heartbeat_seconds, 0.2, 10)
            self.wait_slice_seconds = _finite(wait_slice_seconds, 0.2, 10)
            self.close_wait_seconds = _finite(close_wait_seconds, 0.2, 30)
            self.max_lifetime_seconds = _finite(max_lifetime_seconds, 30, 7000)
        except InvalidNativeRun:
            raise NativeActivityError("invalid_activity_configuration") from None
        self._factory = supervisor_factory
        self._allow = allow_dispatch
        self._max = max_retained
        self._lock = threading.Lock()
        # All spent IDs remain fenced for this host's lifetime. Only retained
        # entries may hold supervisors, activity tasks or cleanup capabilities.
        self._entries: dict[UUID, _Entry] = {}
        self._retained: dict[UUID, _Entry] = {}
        self._admission_closed = False
        self._drain_changed: asyncio.Event | None = None

    @property
    def admission_closed(self) -> bool:
        with self._lock:
            return self._admission_closed

    def _notify_drain_locked(self) -> None:
        if self._drain_changed is not None:
            self._drain_changed.set()
            self._drain_changed = None

    async def drain_retained(self, wait_seconds: float) -> NativeDrainResult:
        """Fence this activity loop permanently and wait on existing owned work."""
        deadline = time.monotonic() + _finite(wait_seconds, 0, 30)
        with self._lock:
            first_drain = not self._admission_closed
            self._admission_closed = True
            retained = tuple(self._retained.values())
            for entry in retained:
                self._stop_entry(entry)
                if first_drain and entry.supervisor is not None and not entry.binding_invalid:
                    entry.supervisor.fence_start()

        # One scheduling pass per caller. Factory callbacks own late results.
        for entry in retained:
            self._schedule_cleanup(entry, cancel=False, retry=True)

        while True:
            with self._lock:
                pending = tuple(entry.run_id for entry in retained if not entry.closed())
                remaining = deadline - time.monotonic()
                if not pending or remaining <= 0:
                    return NativeDrainResult(True, len(retained), len(retained) - len(pending),
                                             pending, not pending)
                if self._drain_changed is None:
                    self._drain_changed = asyncio.Event()
                changed = self._drain_changed
            try:
                await asyncio.wait_for(changed.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                continue

    def _admit(self, request: NativeRunRequest) -> _Entry:
        with self._lock:
            if self._admission_closed:
                raise NativeActivityError("dispatch_disabled")
            prior = self._entries.get(request.run_id)
            if prior is not None:
                raise NativeActivityError("native_run_conflict" if prior.fingerprint != request.fingerprint
                                          else "native_run_busy")
            if len(self._retained) >= self._max:
                # Recycle only on pressure. Never discard a pending, delayed
                # or mismatched owner to make room for another launch.
                for prior in tuple(self._retained.values()):
                    if not prior.binding_invalid and not prior.interviews_active and prior.closed():
                        prior.retired = True
                        prior.supervisor = None
                        prior.factory_task = prior.cleanup_task = None
                        del self._retained[prior.run_id]
                        break
            if len(self._retained) >= self._max:
                raise NativeActivityError("native_registry_full")
            entry = _Entry(request.run_id, request.fingerprint)
            self._entries[request.run_id] = self._retained[request.run_id] = entry
            return entry

    def _entry(self, request: NativeRunRequest) -> _Entry:
        with self._lock:
            entry = self._entries.get(request.run_id)
            if entry is None or entry.fingerprint != request.fingerprint:
                raise NativeActivityError("native_entry_unavailable")
            return entry

    def _track(self, entry: _Entry, task: asyncio.Task) -> asyncio.Task:
        with self._lock:
            entry.inflight.add(task)
        def finished(done: asyncio.Task) -> None:
            self._drain_task(entry, done)
            with self._lock:
                entry.inflight.discard(done)
                # Cancelling a to_thread task does not prove its worker stopped.
                entry.offload_unproven |= done.cancelled()
                self._notify_drain_locked()
        task.add_done_callback(finished)
        return task

    def _drain_task(self, entry: _Entry, done: asyncio.Task) -> None:
        try:
            error = done.exception()
        except asyncio.CancelledError:
            error = None
        if error is None or isinstance(error, SupervisorWaitTimeout):
            return
        if isinstance(error, NativeActivityError):
            code = error.code
        elif isinstance(error, (NativeRunError, SupervisorError)):
            code = error.code if error.code in _SAFE_CODES else "native_execution_failed"
        else:
            code = "native_execution_failed"
        with self._lock:
            if entry.error_code is None:
                entry.error_code = code

    @staticmethod
    def _stop_entry(entry: _Entry) -> None:
        # Call under the registry lock, before accepting the stop. This fence
        # acquires only the supervisor condition and performs no I/O.
        if entry.interview_entered and entry.supervisor is not None:
            entry.supervisor.fence_interview()
        entry.stop_requested = True

    def _accept_supervisor(self, entry: _Entry, request: NativeRunRequest,
                           value: object) -> NativeRunSupervisor:
        if not isinstance(value, NativeRunSupervisor):
            raise NativeActivityError("invalid_supervisor")
        with self._lock:
            if entry.supervisor is None:
                entry.supervisor = value
            elif entry.supervisor is not value:
                raise NativeActivityError("native_run_conflict")
            try:
                mismatch = (value.request != request
                            or value.coordinator.principal != self.principal)
            except Exception:
                mismatch = True
            if mismatch:
                self._stop_entry(entry)
                entry.binding_invalid = True
                entry.error_code = "invalid_supervisor"
            stopped = entry.stop_requested
            if self._admission_closed and not mismatch:
                value.fence_start()
        if mismatch:
            self._schedule_cleanup(entry, cancel=False)
            raise NativeActivityError("invalid_supervisor")
        if stopped:
            self._schedule_cleanup(entry, cancel=True)
        return value

    def _factory_done(self, entry: _Entry, request: NativeRunRequest,
                      task: asyncio.Task) -> None:
        failed_without_owner = not task.cancelled() and task.exception() is not None
        try:
            self._accept_supervisor(entry, request, task.result())
        except NativeActivityError as error:
            with self._lock:
                entry.error_code = error.code
        except BaseException:
            with self._lock:
                if entry.error_code is None:
                    entry.error_code = "native_execution_failed"
        finally:
            with self._lock:
                entry.factory_processed = True
                entry.factory_failed_without_owner = failed_without_owner and entry.supervisor is None
                self._notify_drain_locked()

    async def _call(self, entry: _Entry, function, *args,
                    heartbeat_task: asyncio.Task | None = None):
        task = self._track(entry, asyncio.create_task(asyncio.to_thread(function, *args)))
        if heartbeat_task is None:
            return await asyncio.shield(task)
        done, _ = await asyncio.wait((task, heartbeat_task),
                                     return_when=asyncio.FIRST_COMPLETED)
        if heartbeat_task in done:
            heartbeat_task.result()
            raise NativeActivityError("native_heartbeat_failed")
        return task.result()

    async def _heartbeat(self, request: NativeRunRequest, stop: asyncio.Event) -> None:
        while not stop.is_set():
            activity.heartbeat({"stage": "native_running", "run_id": str(request.run_id)})
            try:
                await asyncio.wait_for(stop.wait(), self.heartbeat_seconds)
            except asyncio.TimeoutError:
                pass

    async def _cleanup(self, entry: _Entry, *, cancel: bool) -> None:
        supervisor = entry.supervisor
        if supervisor is None:
            return
        if cancel:
            try:
                await self._call(entry, supervisor.request_cancel)
            except Exception:
                with self._lock:
                    if entry.error_code is None:
                        entry.error_code = "native_cleanup_pending"
        try:
            cleaned = await self._call(entry, supervisor.close, self.close_wait_seconds)
        except Exception:
            cleaned = False
        # close(True) has joined this owner. Preserve only its local summary,
        # without a store read or a second budget reconciliation.
        final = None
        if cleaned is True and not entry.binding_invalid:
            try:
                final = supervisor._snapshot(refresh=False)
            except AttributeError:
                # Activity-only supervisors may implement only the public API.
                pass
        with self._lock:
            if final is not None:
                if final.thread_alive or final.cleanup_pending:
                    cleaned = False
                else:
                    entry.run_state = final.run_state
                    entry.receipt_present = final.receipt is not None
            entry.cleanup_proven = cleaned is True
            if cleaned:
                if entry.error_code == "native_cleanup_pending":
                    entry.error_code = None
            else:
                if entry.error_code is None:
                    entry.error_code = "native_cleanup_pending"

    def _schedule_cleanup(self, entry: _Entry, *, cancel: bool, retry: bool = False) -> asyncio.Task | None:
        with self._lock:
            if cancel:
                self._stop_entry(entry)
            if entry.binding_invalid or self._admission_closed:
                # Invalid handles only close. Fenced owners persist their own intent.
                cancel = False
            prior = entry.cleanup_task
            if prior is not None and (not prior.done() or (
                    self._admission_closed and (entry.cleanup_proven or not retry))):
                return prior
            if entry.supervisor is None:
                return None
            entry.cleanup_proven = False
            task = asyncio.create_task(self._cleanup(entry, cancel=cancel))
            entry.cleanup_task = task
            task.add_done_callback(lambda done: self._cleanup_done(entry, done))
            return task

    def _cleanup_done(self, entry: _Entry, task: asyncio.Task) -> None:
        self._drain_task(entry, task)
        with self._lock:
            self._notify_drain_locked()

    @staticmethod
    def _terminal(status: SupervisorStatus, request: NativeRunRequest) -> dict[str, str] | None:
        if status.receipt is not None:
            receipt = qualified_receipt(status.receipt, request)
            if status.run_state not in _TERMINAL or receipt.outcome != status.run_state.value:
                raise NativeActivityError("invalid_receipt")
            return receipt.to_wire()
        if status.run_state in _TERMINAL:
            raise NativeActivityError("invalid_receipt")
        if status.run_state == RunState.uncertain:
            raise NativeActivityError("native_run_uncertain")
        if status.error_code is not None:
            raise NativeActivityError(status.error_code if status.error_code in _SAFE_CODES
                                      else "native_execution_failed")
        if status.phase == "stopped_before_launch":
            raise NativeActivityError("native_cancel_pending")
        return None

    @activity.defn(name="mirofish_native_run_v1")
    async def run_native(self, wire: Any) -> dict[str, Any]:
        entry: _Entry | None = None
        heartbeat_task: asyncio.Task | None = None
        stop = asyncio.Event()
        completed = False
        try:
            request = NativeRunRequest.from_wire(wire)
            if request.principal != self.principal:
                raise NativeActivityError("native_run_denied")
            try:
                allowed = self._allow is not None and self._allow() is True
            except Exception:
                allowed = False
            if not allowed:
                raise NativeActivityError("dispatch_disabled")
            entry = self._admit(request)
            heartbeat_task = asyncio.create_task(self._heartbeat(request, stop))
            factory_task = self._track(entry, asyncio.create_task(
                asyncio.to_thread(self._factory, request)))
            entry.factory_task = factory_task
            factory_task.add_done_callback(
                lambda done: self._factory_done(entry, request, done))
            supervisor = self._accept_supervisor(entry, request,
                await self._await_task(factory_task, heartbeat_task))
            with self._lock:
                stopped_before_start = entry.stop_requested
            if stopped_before_start:
                self._schedule_cleanup(entry, cancel=True)
                raise NativeActivityError("native_cancel_pending")
            deadline = time.monotonic() + self.max_lifetime_seconds
            try:
                status = await self._call(entry, supervisor.start, self.wait_slice_seconds,
                                          heartbeat_task=heartbeat_task)
            except SupervisorWaitTimeout:
                status = None
            while True:
                if heartbeat_task.done():
                    heartbeat_task.result()
                    raise NativeActivityError("native_heartbeat_failed")
                if status is not None:
                    result = self._terminal(status, request)
                    if result is not None:
                        with self._lock:
                            entry.run_state = status.run_state
                            entry.receipt_present = True
                        completed = True
                        return result
                if time.monotonic() >= deadline:
                    raise NativeActivityError("native_timeout")
                try:
                    status = await self._call(entry, supervisor.wait, self.wait_slice_seconds,
                                              heartbeat_task=heartbeat_task)
                except SupervisorWaitTimeout:
                    status = None
        except asyncio.CancelledError:
            if entry is not None:
                self._schedule_cleanup(entry, cancel=True)
            raise
        except Exception as error:
            if entry is not None:
                self._schedule_cleanup(entry, cancel=True)
            raise _failure(error) from None
        finally:
            stop.set()
            if heartbeat_task is not None:
                heartbeat_task.cancel()
                try:
                    await heartbeat_task
                except (asyncio.CancelledError, Exception):
                    pass
            if entry is not None:
                if completed:
                    self._schedule_cleanup(entry, cancel=False)
                with self._lock:
                    entry.activity_finalized = True
                    self._notify_drain_locked()

    async def _await_task(self, task: asyncio.Task, heartbeat_task: asyncio.Task):
        done, _ = await asyncio.wait((task, heartbeat_task),
                                     return_when=asyncio.FIRST_COMPLETED)
        if heartbeat_task in done:
            heartbeat_task.result()
            raise NativeActivityError("native_heartbeat_failed")
        return task.result()

    def local_interview(self, request, command, admit):
        from .native_interview_protocol import InterviewUnavailable

        if request.principal != self.principal:
            raise InterviewUnavailable()
        with self._lock:
            entry = self._entries.get(request.run_id)
            if (entry is None or entry.fingerprint != request.fingerprint
                    or entry.stop_requested or entry.binding_invalid or entry.cleanup_proven
                    or entry.supervisor is None or entry.supervisor.request != request):
                raise InterviewUnavailable()
            supervisor = entry.supervisor
            entry.interview_entered = True
            entry.interviews_active += 1
        try:
            return supervisor.interview(command, admit)
        finally:
            with self._lock:
                entry.interviews_active -= 1

    async def local_status(self, request: NativeRunRequest) -> LocalNativeStatus:
        request = NativeRunRequest.from_wire(request)
        if request.principal != self.principal:
            raise NativeActivityError("native_run_denied")
        entry = self._entry(request)
        with self._lock:
            if entry.retired:
                return LocalNativeStatus(request.run_id, True, False, False, False,
                                         entry.run_state, entry.receipt_present, 0, entry.error_code)
            supervisor = entry.supervisor
            inflight = len(entry.inflight)
            code = entry.error_code
            cleanup_task = entry.cleanup_task
            cleanup_proven = entry.cleanup_proven
            factory_task = entry.factory_task
            stopped = entry.stop_requested
            binding_invalid = entry.binding_invalid
        pending = (cleanup_task is not None or stopped) and not cleanup_proven
        if supervisor is None:
            waiting_factory = factory_task is not None and not factory_task.done()
            return LocalNativeStatus(request.run_id, True, False, waiting_factory,
                                     False,
                                     None, False, inflight, code)
        if binding_invalid:
            # A mismatched handle may only be closed through the retained
            # cleanup path. Its status API is not an authority for this request.
            return LocalNativeStatus(request.run_id, True, True, pending,
                not cleanup_proven, None, False, inflight, "invalid_supervisor")
        try:
            status = await self._call(entry, supervisor.status)
        except Exception:
            return LocalNativeStatus(request.run_id, True, True, True, True,
                                     None, False, inflight, "native_status_unavailable")
        return LocalNativeStatus(request.run_id, True, True,
            pending or status.cleanup_pending,
            status.thread_alive, status.run_state, status.receipt is not None,
            inflight, code or status.error_code)

    async def request_local_cancel(self, request: NativeRunRequest) -> LocalNativeStatus:
        request = NativeRunRequest.from_wire(request)
        if request.principal != self.principal:
            raise NativeActivityError("native_run_denied")
        entry = self._entry(request)
        with self._lock:
            self._stop_entry(entry)
            supervisor = entry.supervisor
            binding_invalid = entry.binding_invalid
        if binding_invalid:
            self._schedule_cleanup(entry, cancel=False, retry=True)
            return await self.local_status(request)
        if supervisor is not None:
            try:
                await self._call(entry, supervisor.request_cancel)
            except Exception:
                with self._lock:
                    if entry.error_code is None:
                        entry.error_code = "native_cleanup_pending"
                self._schedule_cleanup(entry, cancel=True, retry=True)
        return await self.local_status(request)

    async def retry_cleanup(self, request: NativeRunRequest) -> LocalNativeStatus:
        request = NativeRunRequest.from_wire(request)
        if request.principal != self.principal:
            raise NativeActivityError("native_run_denied")
        entry = self._entry(request)
        with self._lock:
            self._stop_entry(entry)
        task = self._schedule_cleanup(entry, cancel=False, retry=True)
        if task is not None:
            try:
                await asyncio.shield(task)
            except Exception:
                with self._lock:
                    if entry.error_code is None:
                        entry.error_code = "native_cleanup_pending"
        return await self.local_status(request)
