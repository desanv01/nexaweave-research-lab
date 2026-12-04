"""Bounded local publication of independently qualified cold READY files."""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
import hashlib
from itertools import islice
import os
from pathlib import Path
import stat
import sys
import tempfile
from uuid import UUID

from nexaweave_execution.native_owned_binding import _regular_bound_file, _safe_ancestors
from nexaweave_storage.portable_ready_material import MAX_MATERIAL_BYTES
from nexaweave_storage.portable_ready_projection import TargetReadyProjection
from nexaweave_storage.research_bundle import canonical, decode
from nexaweave_storage.research_import import MAX_PROVENANCE_BYTES

from .preparation_client import PreparationError, validate_receipt

_PLATFORMS = (["twitter"], ["reddit"], ["twitter", "reddit"])
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _candidate(projection):
    if type(projection) is not TargetReadyProjection:
        raise PreparationError("invalid_request")
    if (type(projection._provenance_json) is not bytes
            or not 0 < len(projection._provenance_json) <= MAX_PROVENANCE_BYTES
            or type(projection._receipt_json) is not bytes or not 0 < len(projection._receipt_json) <= 4096):
        raise ValueError
    provenance = projection.provenance
    version = provenance["schema_version"]
    if type(version) is not int or version not in (1, 2):
        raise ValueError
    if version == 1:
        if "source_context" in provenance:
            raise ValueError
    else:
        marker = provenance["source_context"]
        if (type(marker) is not dict or set(marker) != {"schema_version", "kind"}
                or type(marker["schema_version"]) is not int or marker["schema_version"] != 1
                or marker["kind"] != "selected_passages"):
            raise ValueError
    receipt = projection.receipt
    target = provenance["target"]
    operation = target["operation_id"]
    platforms = provenance["native_controls"]["platforms"]
    if (type(operation) is not str or str(UUID(operation)) != operation or platforms not in _PLATFORMS
            or provenance["kind"] != "mirofish_restored_ready_projection"
            or hashlib.sha256(canonical(provenance)).hexdigest() != projection.provenance_sha256
            or target["simulation_id"] != receipt["simulation_id"]
            or provenance["target_artifact_sha256"] != receipt["artifact_sha256"]):
        raise ValueError
    validate_receipt(receipt, operation, platforms)
    pins = receipt["files"]
    members = projection.files
    if (type(members) is not tuple or len(members) != len(pins)
            or sum(pin["size"] for pin in pins) > MAX_MATERIAL_BYTES):
        raise ValueError
    for member, pin in zip(members, pins):
        if type(member) is not tuple or len(member) != 2:
            raise ValueError
        name, content = member
        if (name != pin["name"] or type(content) is not bytes or len(content) != pin["size"]
                or hashlib.sha256(content).hexdigest() != pin["sha256"]):
            raise ValueError
        if name in ("state.json", "simulation_config.json"):
            value = decode(content)
            if type(value) is not dict or value.get("simulation_id") != receipt["simulation_id"]:
                raise ValueError
    return receipt


def _ordinary(details, kind):
    return (kind(details.st_mode) and bool(details.st_ino)
            and not (getattr(details, "st_file_attributes", 0) & _REPARSE_POINT))


def _directory(path):
    if not _safe_ancestors(path):
        raise ValueError
    details = path.lstat()
    if not _ordinary(details, stat.S_ISDIR):
        raise ValueError
    resolved = path.resolve(strict=True)
    if resolved != path or resolved.name != path.name:
        raise ValueError
    return details


def _same_directory(path, expected):
    if not os.path.samestat(_directory(path), expected):
        raise ValueError


def _regular(details):
    return _ordinary(details, stat.S_ISREG) and details.st_nlink == 1


def _file_stamp(details):
    return details.st_dev, details.st_ino, details.st_size, details.st_mtime_ns, details.st_ctime_ns


def _names(directory, maximum):
    with os.scandir(directory) as entries:
        return {entry.name for entry in islice(entries, maximum + 1)}


def _match_files(root, root_id, directory, directory_id, members, check):
    _same_directory(root, root_id)
    _same_directory(directory, directory_id)
    names = {name for name, _ in members}
    if _names(directory, len(names)) != names:
        raise ValueError
    observed = {}
    for name, expected in members:
        check()
        _same_directory(root, root_id)
        _same_directory(directory, directory_id)
        path = directory / name
        before = path.lstat()
        if (not _regular(before) or before.st_dev != directory_id.st_dev or before.st_size != len(expected)
                or _regular_bound_file(directory, name, len(expected)) != expected):
            raise ValueError
        after = path.lstat()
        if not _regular(after) or _file_stamp(after) != _file_stamp(before):
            raise ValueError
        observed[name] = _file_stamp(after)
    _same_snapshot(root, root_id, directory, directory_id, observed)
    return observed


def _same_snapshot(root, root_id, directory, directory_id, observed):
    _same_directory(root, root_id)
    _same_directory(directory, directory_id)
    if _names(directory, len(observed)) != observed.keys():
        raise ValueError
    for name, expected in observed.items():
        details = (directory / name).lstat()
        if not _regular(details) or _file_stamp(details) != expected:
            raise ValueError
    _same_directory(root, root_id)
    _same_directory(directory, directory_id)


def _verified_directory(root, root_id, directory, members, receipt, verify, check, *, expected=None):
    directory_id = _directory(directory)
    if directory_id.st_dev != root_id.st_dev or (expected is not None and not os.path.samestat(directory_id, expected)):
        raise ValueError
    _match_files(root, root_id, directory, directory_id, members, check)
    check()
    _same_directory(root, root_id)
    _same_directory(directory, directory_id)
    if canonical(verify(directory)) != canonical(receipt):
        raise ValueError
    observed = _match_files(root, root_id, directory, directory_id, members, check)
    return directory_id, observed


def _write_staged(path, content, written):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags, 0o600), "wb") as stream:
        opened = os.fstat(stream.fileno())
        if not _regular(opened):
            raise ValueError
        written[path.name] = opened
        if stream.write(content) != len(content):
            raise OSError("short READY write")
        stream.flush()
        if os.name == "posix":
            os.fchmod(stream.fileno(), 0o444)
        os.fsync(stream.fileno())
        after = path.lstat()
        if (not _regular(os.fstat(stream.fileno())) or not _regular(after)
                or not os.path.samestat(after, opened)):
            raise ValueError
    if os.name == "nt":
        path.chmod(0o444)


@contextmanager
def _directory_fd(path, expected):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        details = os.fstat(descriptor)
        if not _ordinary(details, stat.S_ISDIR) or not os.path.samestat(details, expected):
            raise ValueError
        yield descriptor
    finally:
        os.close(descriptor)


def _flush_directory(path, expected):
    if sys.platform == "linux":
        with _directory_fd(path, expected) as handle:
            os.fsync(handle)


def _promote(root, root_id, staging, stage_id, destination):
    _same_directory(root, root_id)
    _same_directory(staging, stage_id)
    if os.name == "nt":
        from ctypes import wintypes

        move = ctypes.WinDLL("kernel32", use_last_error=True).MoveFileExW
        move.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD)
        move.restype = wintypes.BOOL
        # WRITE_THROUGH only. No REPLACE_EXISTING or COPY_ALLOWED.
        if not move(str(staging), str(destination), 0x8):
            raise ctypes.WinError(ctypes.get_last_error())
        return
    if sys.platform == "linux":
        with _directory_fd(root, root_id) as handle:
            start = os.stat(staging.name, dir_fd=handle, follow_symlinks=False)
            if not _ordinary(start, stat.S_ISDIR) or not os.path.samestat(start, stage_id):
                raise ValueError
            rename = ctypes.CDLL(None, use_errno=True).renameat2
            rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
            rename.restype = ctypes.c_int
            if rename(handle, os.fsencode(staging.name), handle, os.fsencode(destination.name), 1) != 0:
                raise OSError(ctypes.get_errno(), "exclusive READY promotion failed")
            os.fsync(handle)
        return
    raise PreparationError("preparation_unavailable")


def _discard_owned_staging(root, root_id, directory, directory_id, written):
    """Remove only original, singly linked entries in the original temporary directory."""
    try:
        _same_directory(root, root_id)
        _same_directory(directory, directory_id)
        names = _names(directory, len(written))
        if not names <= written.keys():
            return
        for name in names:
            details = (directory / name).lstat()
            if not _regular(details) or not os.path.samestat(details, written[name]):
                return
        for name in names:
            _same_directory(root, root_id)
            _same_directory(directory, directory_id)
            path = directory / name
            details = path.lstat()
            if not _regular(details) or not os.path.samestat(details, written[name]):
                return
            if os.name == "nt":
                path.chmod(0o600)
                details = path.lstat()
                if not _regular(details) or not os.path.samestat(details, written[name]):
                    return
            path.unlink()
        _same_directory(root, root_id)
        _same_directory(directory, directory_id)
        directory.rmdir()
    except (OSError, ValueError):
        # Ambiguous paths are left for the caller's private recovery policy.
        pass


def publish_ready_artifacts(root, projection, *, verify, check, replay=False):
    """Publish while the caller holds target owner and SQL operation authority.

    The root belongs to the service. This helper never authorizes SQL READY or
    launch. An exact destination can survive a lost acknowledgement or rollback.
    """
    if (not isinstance(root, Path) or not root.is_absolute() or root.parent == root or ".." in root.parts
            or type(replay) is not bool or not callable(verify) or not callable(check)):
        raise PreparationError("invalid_request")
    if os.name == "nt" and (len(root.drive) != 2 or root.drive[1] != ":" or ":" in str(root)[2:]):
        raise PreparationError("invalid_request")
    try:
        check()
        receipt = _candidate(projection)
        members = projection.files
        root_id = _directory(root)
        destination = root / receipt["simulation_id"]
        expected = None
        try:
            destination.lstat()
        except FileNotFoundError:
            if replay:
                raise PreparationError("preparation_uncertain") from None
            check()
            _same_directory(root, root_id)
            staging = Path(tempfile.mkdtemp(prefix=".restored-ready-", dir=root))
            stage_id = _directory(staging)
            written = {}
            try:
                if stage_id.st_dev != root_id.st_dev:
                    raise ValueError
                for name, content in members:
                    check()
                    _same_directory(root, root_id)
                    _same_directory(staging, stage_id)
                    _write_staged(staging / name, content, written)
                _, staged_files = _verified_directory(
                    root, root_id, staging, members, receipt, verify, check, expected=stage_id)
                _flush_directory(staging, stage_id)
                check()
                _same_snapshot(root, root_id, staging, stage_id, staged_files)
                _promote(root, root_id, staging, stage_id, destination)
                expected = stage_id
            finally:
                _discard_owned_staging(root, root_id, staging, stage_id, written)
        final_id, final_files = _verified_directory(
            root, root_id, destination, members, receipt, verify, check, expected=expected)
        # Also make an exact orphan durable if the first publisher lost its
        # acknowledgement before the parent flush.
        _flush_directory(destination, final_id)
        _flush_directory(root, root_id)
        check()
        _same_snapshot(root, root_id, destination, final_id, final_files)
        return receipt
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        raise PreparationError("preparation_uncertain") from None
