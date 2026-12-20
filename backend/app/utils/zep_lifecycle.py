"""Legacy graph gates shared by cooperating HTTP workers on one storage root.

The gate serializes admission with destructive actions. A reader keeps a
separate kernel lock after leaving the gate, including across thread handoff.
A crash releases the descriptor, so a stale marker cannot block future work.
"""

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import threading
from uuid import uuid4

from .safe_paths import ensure_directory, safe_path

_guard = threading.Lock()
_gates = {}
_held = threading.local()
_readers = {}
_MARKER = re.compile(r"reader_[0-9a-f]{32}\.lease\Z")


def _directory(graph_id):
    from ..models.project import ProjectManager
    if not isinstance(graph_id, str) or not graph_id:
        raise ValueError("graph_id is required for lifecycle locking")
    key = hashlib.sha256(graph_id.encode()).hexdigest()
    return ensure_directory(ProjectManager.PROJECTS_DIR, "_graph_locks", "cloud_" + key)


def _lock(stream, *, wait):
    stream.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))


@contextmanager
def graph_lifecycle_lock(graph_id):
    directory = _directory(graph_id)
    with _guard:
        gate = _gates.setdefault(directory, threading.RLock())
    with gate:
        active = _held.__dict__.setdefault("active", set())
        if directory in active:
            yield directory
            return
        with open(safe_path(directory, "gate.lock"), "a+b") as handle:
            _lock(handle, wait=True)
            active.add(directory)
            try:
                yield directory
            finally:
                active.remove(directory)


def register_graph_reader(graph_id, reader_id):
    if not isinstance(reader_id, str) or not reader_id:
        raise ValueError("reader_id is required for lifecycle locking")
    with graph_lifecycle_lock(graph_id) as directory:
        readers = _readers.setdefault(directory, {})
        if reader_id in readers:
            raise RuntimeError("Graph reader is already active")
        marker = safe_path(directory, "reader_" + uuid4().hex + ".lease")
        handle = open(marker, "x+b")
        try:
            _lock(handle, wait=False)
            readers[reader_id] = handle
        except BaseException:
            handle.close()
            os.unlink(marker)
            raise


def unregister_graph_reader(graph_id, reader_id):
    with graph_lifecycle_lock(graph_id) as directory:
        readers = _readers.get(directory, {})
        handle = readers.pop(reader_id, None)
        if handle is None:
            return
        handle.close()
        Path(handle.name).unlink(missing_ok=True)
        if not readers:
            _readers.pop(directory, None)


def get_graph_readers(graph_id):
    with graph_lifecycle_lock(graph_id) as directory:
        readers = _readers.get(directory, {})
        local = {handle.name for handle in readers.values()}
        result = list(readers)
        for name in os.listdir(directory):
            if not _MARKER.fullmatch(name):
                continue
            marker = safe_path(directory, name)
            if marker in local:
                continue
            # Access failures and competing locks are both reasons to hold.
            # Only a successful exclusive probe proves the owner has left.
            try:
                with open(marker, "r+b") as handle:
                    _lock(handle, wait=False)
            except OSError:
                result.append("other-worker")
            else:
                os.unlink(marker)
        return sorted(result)
