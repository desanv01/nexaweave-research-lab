"""Per-launch, redacted events. Never log service responses, paths or credentials."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import re
import threading
import time


_current = ContextVar("personal_progress", default=None)
_journal = ContextVar("personal_journal", default=None)
_REASONS = {"busy", "evidence_unavailable", "ledger_unavailable", "transport_timeout",
            "transport_unavailable", "access_denied_project", "directory_changed", "installation_changed",
            "binding_changed", "allowance_invalid", "listener_busy", "listener_inventory",
            "shutdown_unconfirmed", "child_running", "process_inventory", "operations_pending", "stale_project", "temporal_busy",
            "temporal_integrity", "asset", "source_changed", "runtime_changed", "already_running",
            "installation_mismatch", "damaged_installation", "unsafe_entry", "entry_changed",
            "changed_during_read", "changed_on_open", "directory_identity_changed"}


class Trace:
    def __init__(self, notify):
        self.notify = notify
        self.started = time.monotonic()
        self.last = None
        self.lock = threading.Lock()

    def emit(self, stage, state, *, reason=None, port=None, pid=None, container=None, fields=(), directory_ref=None,
             duration_ms=None):
        with self.lock:
            row = dict(stage=stage, state=state, elapsed_ms=int((time.monotonic() - self.started) * 1000),
                       last_success=self.last)
            if state == "ok":
                self.last = stage
            if duration_ms is not None:
                row["duration_ms"] = duration_ms
            if reason is not None:
                row["reason"] = reason if reason in _REASONS else "unconfirmed"
            if type(port) is int and 0 < port < 65536:
                row["port"] = port
            if type(pid) is int and pid > 0:
                row["pid"] = pid
            if isinstance(container, str) and re.fullmatch("[a-f0-9]{64}", container):
                row["container"] = container[:12]
            if isinstance(directory_ref, str) and re.fullmatch("[0-9a-f]{16}", directory_ref):
                row["directory_ref"] = directory_ref
            if fields:
                row["fields"] = sorted(set(fields) & {"device", "inode", "size", "mtime_ns",
                                                        "ctime_ns", "mode", "links", "paths"})
            try:
                self.notify("progress", json.dumps(row, separators=(",", ":")))
            except Exception:
                # An unavailable observer must never skip a teardown or unlock a writer.
                pass


@contextmanager
def tracing(notify):
    trace = _current.get() or Trace(notify)
    token = _current.set(trace)
    try:
        yield trace
    finally:
        _current.reset(token)


def current():
    return _current.get()


def event(name, state, **details):
    if trace := current():
        trace.emit(name, state, **details)


@contextmanager
def recording(save):
    """Defer journal failures until all independent shutdown attempts finish."""
    errors = []

    def persist(name, state):
        try:
            save(name, state)
        except Exception:
            errors.append(name)

    token = _journal.set(persist)
    try:
        yield
        if errors:
            raise RuntimeError("cleanup_unconfirmed_journal")
    finally:
        _journal.reset(token)


@contextmanager
def stage(name, *, durable=True):
    started = time.monotonic()
    journal = _journal.get() if durable else None
    if journal:
        journal(name, "begin")
    event(name, "begin")
    try:
        yield
    except BaseException as error:
        if journal:
            journal(name, "failed")
        event(name, "failed", reason=str(error), fields=getattr(error, "fields", ()),
              duration_ms=int((time.monotonic() - started) * 1000))
        raise
    else:
        if journal:
            journal(name, "ok")
        event(name, "ok", duration_ms=int((time.monotonic() - started) * 1000))
