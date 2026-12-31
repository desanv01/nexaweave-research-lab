"""One-owner spawned native child for the durable NativeRunCoordinator."""
from __future__ import annotations

import hashlib
import math
import multiprocessing
import queue
import signal
import threading
from dataclasses import dataclass
from time import monotonic
from uuid import UUID, uuid4

from .native_process_worker import (MAX_MESSAGE, child_main, decode_message,
                                    encode_message, traced_child, _FAULTS, _STAGES)
from .native_run_contracts import (InvalidNativeRun, NativeChildIdentity,
                                   NativeObservation, NativeRunReceipt, NativeRunRequest,
                                   NativeRunUnavailable, canonical_uuid, sha256)
from .native_interview_protocol import (MAX_ANSWER_BYTES, OWNER_WINDOW_SECONDS,
    InterviewUnavailable, base_fields, frame, private_text, timestamp, unframe, validate_frame)

_READY_KEYS = frozenset({"kind", "run_id", "attempt_id", "instance_id",
                         "request_fingerprint", "process_id"})
_TERMINAL_KEYS = frozenset({"kind", "run_id", "attempt_id", "instance_id",
                            "request_fingerprint", "outcome", "evidence_sha256"})


def _observation(status, receipt=None):
    return NativeObservation(status, receipt)


class _FrameReader:
    """One bounded reader per owned pipe; no blocking recv on caller threads."""

    def __init__(self, pipe):
        self.pipe = pipe
        self.events = queue.Queue(maxsize=4)
        self.overflow = False
        self.thread = threading.Thread(target=self._read, daemon=True,
                                       name="native-owned-frame-reader")

    def _push(self, event):
        try:
            self.events.put_nowait(event)
        except queue.Full:
            self.overflow = True

    def _read(self):
        try:
            while True:
                self._push(("data", self.pipe.recv_bytes(MAX_MESSAGE)))
                if self.overflow:
                    return
        except EOFError:
            self._push(("eof", None))
        except Exception:
            self._push(("error", None))

    def next(self, seconds):
        try:
            return self.events.get(timeout=seconds)
        except queue.Empty:
            return None

    def drain(self):
        values = []
        while True:
            try:
                values.append(self.events.get_nowait())
            except queue.Empty:
                return values


@dataclass
class _Owned:
    request: NativeRunRequest
    attempt: UUID
    child: NativeChildIdentity
    process: object
    pipe: object
    reader: _FrameReader
    private_pipe: object | None = None
    private_reader: _FrameReader | None = None
    sent_go: bool = False
    terminal: NativeRunReceipt | None = None
    settled: object | None = None
    invalid: bool = False
    interview_deadline: float = 0
    interview_identity: tuple | None = None
    interview_reply_seen: bool = False


class NativeProcessDriver:
    """A driver instance never adopts a saved PID or another instance's pipe."""

    def __init__(self, session_factory, *, handshake_seconds=5.0,
                 observe_seconds=0.05, grace_seconds=1.0,
                 join_seconds=1.0, go_timeout_seconds=20.0, dispatch_deadline=None):
        if dispatch_deadline is not None and (
                type(dispatch_deadline) not in (int, float) or not math.isfinite(dispatch_deadline)):
            raise InvalidNativeRun()
        if (not callable(getattr(session_factory, "validate", None))
                or not callable(getattr(session_factory, "create_session", None))
                or not callable(getattr(session_factory, "evidence", None))
                or any(type(value) not in (int, float) or not 0 < value <= 30
                       for value in (handshake_seconds, observe_seconds,
                                     grace_seconds, join_seconds, go_timeout_seconds))):
            raise InvalidNativeRun()
        self._factory = session_factory
        self._handshake = handshake_seconds
        self._observe_wait = observe_seconds
        self._grace = grace_seconds
        self._join = join_seconds
        self._go_timeout = go_timeout_seconds
        self._owned: _Owned | None = None
        self._pending = None
        self._spent = False
        self._closed = False
        self._go_fenced = threading.Event()
        self._stop_signalled = False
        self._dispatch_deadline = dispatch_deadline
        self._marks = None
        self._diagnostic = {}

    @property
    def diagnostics(self):
        """Local, non-authoritative first-entry timings. Never used to settle work."""
        result = dict(self._diagnostic)
        if self._marks is None:
            return result
        cells = tuple(self._marks)
        result["stage_ms"] = {name: value - 1 for name, value in zip(_STAGES, cells[5::2]) if value}
        result["remaining_ms"] = {name: value - 1 for name, value in zip(_STAGES, cells[6::2]) if value}
        if 0 < cells[1] <= len(_STAGES):
            result["last_stage"] = _STAGES[cells[1] - 1]
        if 0 < cells[2] < len(_FAULTS) and 0 < cells[3] <= len(_STAGES):
            result.update(failure=_FAULTS[cells[2]], failed_stage=_STAGES[cells[3] - 1],
                          failed_ms=cells[4])
            if cells[0]:
                result["failure_remaining_ms"] = max(0, cells[0] - cells[4])
        return result

    def fence_execution(self):
        """One-way local admission gate. Only the owner touches the child."""
        self._go_fenced.set()

    def _stop(self, process):
        self._stop_signalled = False
        if process is None or process.pid is None:
            return True
        process.join(0)
        if process.is_alive():
            process.terminate()
            self._stop_signalled = True
            process.join(self._join)
        if process.is_alive():
            process.kill()
            self._stop_signalled = True
            process.join(self._join)
        return not process.is_alive()

    def _release(self, process, pipe, reader, private_pipe, private_reader, *child_pipes):
        try:
            stopped = self._stop(process)
            if not stopped:
                return False
            for connection in (*child_pipes, pipe, private_pipe):
                if connection is not None:
                    connection.close()
            deadline = monotonic() + self._join
            for owned_reader in (reader, private_reader):
                if owned_reader is not None and owned_reader.thread.ident is not None:
                    owned_reader.thread.join(max(0, deadline - monotonic()))
                    owned_reader.drain()
            if any(owned_reader is not None and owned_reader.thread.is_alive()
                   for owned_reader in (reader, private_reader)):
                return False
            if process is not None and process.pid is not None:
                self._diagnostic["exitcode"] = process.exitcode
                process.close()
            return True
        except Exception:
            return False

    def launch(self, request: NativeRunRequest, attempt_id: UUID) -> NativeChildIdentity:
        request = NativeRunRequest.from_wire(request)
        attempt = canonical_uuid(attempt_id)
        if self._closed or self._spent:
            raise InvalidNativeRun()
        self._spent = True
        instance = uuid4()
        producer_instance = getattr(self._factory, "expected_producer_instance_id", None)
        if producer_instance is not None and canonical_uuid(producer_instance) == instance:
            raise InvalidNativeRun()
        parent = None
        child_pipe = None
        process = None
        reader = None
        private_parent = None
        private_child = None
        private_reader = None
        failure_stage = "spawn"
        try:
            origin = monotonic()
            if self._dispatch_deadline is not None and origin >= self._dispatch_deadline:
                failure_stage = "dispatch_budget"
                self._diagnostic["dispatch"] = "refused_before_spawn"
                raise NativeRunUnavailable()
            context = multiprocessing.get_context("spawn")
            parent, child_pipe = context.Pipe(duplex=True)
            args = (
                child_pipe, encode_message(request.to_wire()), str(attempt),
                str(instance), self._factory, self._go_timeout)
            if self._interview_enabled:
                private_parent, private_child = context.Pipe(duplex=True)
                args += (private_child,)
            actor = getattr(self, 'actor_endpoint', None)
            if actor is not None:
                args += (None, actor.open(context, attempt, instance))
            activity = getattr(self, 'activity_endpoint', None)
            if activity is not None:
                args += (None,) * (8 - len(args)) + (activity.open(context, attempt, instance),)
            self._marks = context.RawArray("q", 5 + 2 * len(_STAGES))
            process = context.Process(target=traced_child,
                                      args=(child_main, self._marks, origin, args), daemon=False)
            # Pipe setup and binding actor endpoints may consume the remaining budget.
            if self._dispatch_deadline is not None and monotonic() >= self._dispatch_deadline:
                failure_stage = "dispatch_budget"
                self._diagnostic["dispatch"] = "refused_before_spawn"
                raise NativeRunUnavailable()
            process.start()
            if activity is not None:
                activity.spawned()
            if actor is not None:
                actor.spawned()
            failure_stage = "ready_setup"
            child_pipe.close()
            if private_child is not None:
                private_child.close()
            # Retain the reader before start, including an interrupted start
            # that raises after the thread was actually launched.
            reader = _FrameReader(parent)
            reader.thread.start()
            if private_parent is not None:
                private_reader = _FrameReader(private_parent)
                private_reader.thread.start()
            failure_stage = "ready_wait"
            wait = self._handshake
            if self._dispatch_deadline is not None:
                wait = min(wait, max(0.0, self._dispatch_deadline - monotonic()))
            event = reader.next(wait)
            if event is None or event[0] != "data" or reader.overflow:
                if reader.overflow:
                    failure_stage = "ready_queue_overflow"
                elif event is None:
                    failure_stage = "ready_timeout"
                elif event[0] == "eof":
                    failure_stage = "ready_eof"
                else:
                    # Bounded recv_bytes also reports an oversized frame as a receive error.
                    failure_stage = "ready_frame_read_error"
                raise NativeRunUnavailable()
            failure_stage = "ready_invalid_frame_or_identity"
            ready = decode_message(event[1], _READY_KEYS)
            if (ready["kind"] != "ready" or ready["run_id"] != str(request.run_id)
                    or ready["attempt_id"] != str(attempt)
                    or ready["instance_id"] != str(instance)
                    or ready["request_fingerprint"] != request.fingerprint
                    or type(ready["process_id"]) is not int
                    or ready["process_id"] != process.pid):
                raise InvalidNativeRun()
            failure_stage = "ready_liveness"
            if not process.is_alive():
                raise InvalidNativeRun()
            failure_stage = "ready_drain"
            if reader.drain():
                raise InvalidNativeRun()
            failure_stage = "ready_ownership"
            fingerprint = hashlib.sha256(
                f"{request.fingerprint}:{attempt}:{instance}:{process.pid}".encode("ascii")
            ).hexdigest()
            identity = NativeChildIdentity(instance, process.pid, fingerprint)
            self._diagnostic["ready_ms"] = int((monotonic() - origin) * 1000)
            self._owned = _Owned(request, attempt, identity, process, parent, reader,
                                 private_parent, private_reader)
            return identity
        except BaseException as error:
            if parent is not None or process is not None:
                self._pending = (process, parent, reader, private_parent, private_reader,
                                 child_pipe, private_child)
            try:
                self.close()
            except Exception:
                pass
            if isinstance(error, (KeyboardInterrupt, SystemExit)):
                raise
            unavailable = NativeRunUnavailable()
            unavailable.add_note(f"native_launch_stage={failure_stage}")
            raise unavailable from None

    def _handle(self, request, attempt_id, child):
        request = NativeRunRequest.from_wire(request)
        attempt = canonical_uuid(attempt_id)
        child = NativeChildIdentity.from_wire(child)
        owned = self._owned
        if owned is None or self._closed:
            return None
        if (owned.request != request or owned.attempt != attempt
                or owned.child != child or owned.process.pid != child.process_id):
            raise InvalidNativeRun()
        return owned

    @property
    def _interview_enabled(self):
        return getattr(self._factory, 'audited_scripted_interview', None) is not None

    @property
    def interview_ready(self):
        owned = self._owned
        return bool(owned is not None and owned.private_reader is not None and not self._closed
                    and not owned.invalid and owned.terminal is None and not owned.reader.overflow
                    and not owned.private_reader.overflow
                    and owned.interview_identity is None and monotonic() < owned.interview_deadline)

    @staticmethod
    def _interview_base(owned):
        return base_fields(owned.request, owned.attempt, owned.child.instance_id)

    def send_interview(self, record, command, expires):
        owned = self._handle(record.request, record.attempt_id, record.child)
        if not self.interview_ready or owned is None or not owned.process.is_alive():
            raise InterviewUnavailable()
        expires = min(expires, owned.interview_deadline)
        if monotonic() >= expires:
            raise InterviewUnavailable()
        raw = frame({'kind': 'interview', **self._interview_base(owned),
                     'command': command, 'deadline': expires})
        # A single bounded pipe write after readiness acknowledges consumption of GO.
        # Fence the exact command before sending, including uncertain writes.
        owned.interview_identity = (command['command_id'], command['agent_id'])
        owned.private_pipe.send_bytes(raw)
        return expires

    def _interview_reply(self, owned, value):
        validate_frame(value, 'interview_reply', self._interview_base(owned),
                       {'command_id', 'agent_id', 'response'})
        if (owned.interview_reply_seen or type(value['agent_id']) is not int
                or (value['command_id'], value['agent_id']) != owned.interview_identity):
            raise ValueError
        owned.interview_reply_seen = True
        response = value['response']
        if response is not None:
            private_text(response, MAX_ANSWER_BYTES, MAX_ANSWER_BYTES)
        return response

    def finish_interview(self, record, expires):
        owned = self._handle(record.request, record.attempt_id, record.child)
        if owned is None or owned.private_reader is None:
            raise InterviewUnavailable()
        event = owned.private_reader.next(max(0, expires - monotonic()))
        if event is not None and event[0] == 'data':
            try:
                answer = self._interview_reply(owned, unframe(event[1]))
            except (ValueError, TypeError, UnicodeError):
                owned.invalid = True
            else:
                if answer is not None and monotonic() < expires and not owned.private_reader.overflow:
                    return answer
        elif event is not None and event[0] != 'eof':
            owned.invalid = True
        raise InterviewUnavailable()

    def _take_terminal(self, owned, event):
        if event is None:
            return
        if event[0] != "data" or owned.terminal is not None:
            owned.invalid = True
            return
        try:
            value = decode_message(event[1])
            if owned.private_reader is not None and owned.sent_go and value.get('kind') == 'interview_ready':
                validate_frame(value, 'interview_ready', self._interview_base(owned), {'deadline'})
                deadline = timestamp(value['deadline'])
                if owned.interview_deadline or deadline > monotonic() + OWNER_WINDOW_SECONDS:
                    raise ValueError
                owned.interview_deadline = deadline
                return
            if (set(value) != _TERMINAL_KEYS or value["kind"] != "terminal"
                    or value["run_id"] != str(owned.request.run_id)
                    or value["attempt_id"] != str(owned.attempt)
                    or value["instance_id"] != str(owned.child.instance_id)
                    or value["request_fingerprint"] != owned.request.fingerprint
                    or value["outcome"] not in ("completed", "failed")):
                raise ValueError
            owned.terminal = NativeRunReceipt.from_wire({
                "run_id": value["run_id"], "attempt_id": value["attempt_id"],
                "instance_id": value["instance_id"],
                "request_fingerprint": value["request_fingerprint"],
                "outcome": value["outcome"],
                "evidence_sha256": sha256(value["evidence_sha256"])})
        except Exception:
            owned.invalid = True

    def _drain_exited(self, owned, *, deadline=None):
        # A process can exit before its last pipe message reaches the reader
        # queue. Join both readers against one budget before interpreting EOF.
        end = monotonic() + self._join
        if deadline is not None:
            end = min(end, deadline)
        owned.reader.thread.join(max(0, end - monotonic()))
        if owned.reader.overflow or owned.reader.thread.is_alive():
            owned.invalid = True
        for event in owned.reader.drain():
            if event[0] != "eof":
                self._take_terminal(owned, event)
        if owned.private_reader is not None:
            owned.private_reader.thread.join(max(0, end - monotonic()))
            if owned.private_reader.overflow or owned.private_reader.thread.is_alive():
                owned.invalid = True
            for kind, raw in owned.private_reader.drain():
                if kind == 'eof':
                    continue
                if kind != 'data':
                    owned.invalid = True
                    break
                # Drop one late correlated reply. Any duplicate or ambiguous frame
                # prevents this child from qualifying as a completed owner.
                try:
                    self._interview_reply(owned, unframe(raw))
                except (ValueError, TypeError, UnicodeError):
                    owned.invalid = True
                    break

    def _qualified_terminal(self, owned):
        self._diagnostic["exitcode"] = owned.process.exitcode
        if owned.invalid or owned.process.exitcode != 0 or owned.terminal is None:
            owned.invalid = True
            return _observation("unknown")
        owned.settled = _observation(owned.terminal.outcome, owned.terminal)
        return owned.settled

    def observe(self, request, attempt_id, child):
        owned = self._handle(request, attempt_id, child)
        if owned is None:
            return _observation("absent")
        if owned.settled is not None:
            return owned.settled
        if owned.invalid or owned.reader.overflow:
            owned.invalid = True
            return _observation("unknown")
        if not owned.sent_go:
            # The durable cancellation read may have begun before a local
            # shutdown. Admission linearizes here, immediately before GO.
            if self._go_fenced.is_set():
                return self.cancel(request, attempt_id, child)
            if self._dispatch_deadline is not None and monotonic() >= self._dispatch_deadline:
                self._diagnostic["dispatch"] = "refused_before_go"
                return self.cancel(request, attempt_id, child)
            try:
                owned.pipe.send_bytes(encode_message({
                    "kind": "go", "run_id": str(owned.request.run_id),
                    "attempt_id": str(owned.attempt),
                    "instance_id": str(owned.child.instance_id)}))
                owned.sent_go = True
                self._diagnostic["dispatch"] = "sent"
            except Exception:
                owned.invalid = True
                return _observation("unknown")
        try:
            if owned.terminal is None:
                self._take_terminal(owned, owned.reader.next(self._observe_wait))
            if owned.invalid:
                return _observation("unknown")
            owned.process.join(self._join if owned.terminal else 0)
            if owned.process.exitcode is not None:
                self._drain_exited(owned)
                return self._qualified_terminal(owned)
            return _observation("running")
        except Exception:
            owned.invalid = True
            return _observation("unknown")

    def cancel(self, request, attempt_id, child):
        owned = self._handle(request, attempt_id, child)
        if owned is None:
            return _observation("absent")
        if owned.settled is not None:
            return owned.settled
        try:
            if owned.invalid or owned.reader.overflow:
                self._stop(owned.process)
                owned.invalid = True
                return _observation("unknown")
            if owned.sent_go and owned.terminal is None:
                self._take_terminal(owned, owned.reader.next(0))
            if owned.invalid:
                self._stop(owned.process)
                return _observation("unknown")
            if owned.terminal is not None:
                owned.process.join(self._join)
                if owned.process.exitcode is None:
                    # A terminal frame without exit proof cannot indefinitely
                    # postpone cancellation. The retained owner will close it.
                    owned.invalid = True
                    return _observation("unknown")
                self._drain_exited(owned)
                return self._qualified_terminal(owned)
            if not owned.sent_go and owned.process.is_alive():
                owned.pipe.send_bytes(encode_message({
                    "kind": "cancel", "run_id": str(owned.request.run_id),
                    "attempt_id": str(owned.attempt),
                    "instance_id": str(owned.child.instance_id)}))
                owned.process.join(self._grace)
            # Keep the existing grace + two joins contract, including any
            # post-exit drain when escalation uses the last join.
            deadline = monotonic() + 2 * self._join
            if not self._stop(owned.process):
                owned.invalid = True
                return _observation("unknown")
            self._drain_exited(owned, deadline=deadline)
            if owned.terminal is not None:
                if not owned.sent_go:
                    owned.invalid = True
                return self._qualified_terminal(owned)
            # After GO, a crash or clean exit without a receipt is ambiguous.
            # Only an observed termination can support a cancellation receipt.
            stopped_codes = {-signal.SIGTERM, -getattr(signal, "SIGKILL", signal.SIGTERM)}
            cancelled_exit = self._stop_signalled and owned.process.exitcode in stopped_codes
            unused_exit = not owned.sent_go and owned.process.exitcode == 0
            if owned.invalid or not (cancelled_exit or unused_exit):
                owned.invalid = True
                return _observation("unknown")
            evidence = hashlib.sha256(
                f"cancelled:{owned.request.fingerprint}:{owned.attempt}:"
                f"{owned.child.instance_id}".encode("ascii")).hexdigest()
            receipt = NativeRunReceipt(owned.request.run_id, owned.attempt,
                owned.child.instance_id, owned.request.fingerprint,
                "cancelled", evidence)
            owned.settled = _observation("cancelled", receipt)
            return owned.settled
        except Exception:
            owned.invalid = True
            return _observation("unknown")

    def close(self):
        if self._closed:
            return True
        actor = getattr(self, 'actor_endpoint', None)
        if actor is not None:
            actor.close()
        target = self._owned
        if target is not None:
            if not self._release(target.process, target.pipe, target.reader,
                                 target.private_pipe, target.private_reader):
                return False
            self._owned = None
        pending = self._pending
        if pending is not None:
            if not self._release(*pending):
                return False
            self._pending = None
        activity = getattr(self, 'activity_endpoint', None)
        if activity is not None and not activity.close():
            return False
        self._closed = True
        return True
