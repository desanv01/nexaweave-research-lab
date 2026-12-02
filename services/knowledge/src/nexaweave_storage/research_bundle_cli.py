"""Bounded stdin JSON export/inspect interface for trusted local files."""
from __future__ import annotations
from nexaweave_configuration import environment

import os
from pathlib import Path
import stat
import sys

from .portable_ready_bundle import export_ready_bundle, inspect_ready_bundle
from .portable_ready_material import export_ready_material, inspect_ready_material
from .research_bundle import (BundleError, MAX_ARTIFACT_BYTES, canonical, decode,
                              export_bundle, inspect_bundle)
from .validation import HEX, InvalidProject, principal_id, uuid_value

MAX_REQUEST_BYTES = 32768


def _path(value):
    if (type(value) is not str or not value or len(value) > 4096
            or not os.path.isabs(value) or os.path.normpath(value) != value
            or value.startswith(("\\\\", "//")) or ":" in os.path.splitdrive(value)[1]
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
            or any(part in (".", "..") for part in Path(value).parts)):
        raise BundleError("invalid_request")
    value.encode("utf-8")
    return Path(value)


def parse_request(raw):
    try:
        if type(raw) is not bytes or len(raw) > MAX_REQUEST_BYTES:
            raise ValueError()
        data = decode(raw)
        if type(data) is not dict:
            raise ValueError()
        operation = data.get("operation")
        if operation in ("inspect", "inspect_ready", "inspect_ready_material"):
            if set(data) not in ({"operation", "input"}, {"operation", "input", "expected_sha256"}):
                raise ValueError()
            _path(data["input"])
            if "expected_sha256" in data:
                if type(data["expected_sha256"]) is not str or not HEX.fullmatch(data["expected_sha256"]):
                    raise ValueError()
        elif operation in ("export_ready", "export_ready_material"):
            fields = {"operation", "principal", "project_id", "revision",
                      "operation_id", "plan_sha256", "artifact_sha256", "output"}
            if operation == "export_ready_material":
                fields.add("artifact_root")
            if set(data) != fields:
                raise ValueError()
            principal_id(data["principal"])
            for key in ("project_id", "operation_id"):
                if type(data[key]) is not str:
                    raise ValueError()
                uuid_value(data[key])
            if type(data["revision"]) is not int or not 1 <= data["revision"] <= 2_147_483_647:
                raise ValueError()
            for key in ("plan_sha256", "artifact_sha256"):
                if type(data[key]) is not str or not HEX.fullmatch(data[key]):
                    raise ValueError()
            _path(data["output"])
            if operation == "export_ready_material":
                _path(data["artifact_root"])
        elif operation == "export":
            fields = {"operation", "principal", "project_id", "revision", "source_revisions", "output"}
            version = 1
            if "schema_version" in data:
                version = data["schema_version"]
                if type(version) is not int or version not in (2, 3):
                    raise ValueError()
                fields.add("schema_version")
            if set(data) != fields:
                raise ValueError()
            principal_id(data["principal"])
            if type(data["project_id"]) is not str:
                raise ValueError()
            uuid_value(data["project_id"])
            if type(data["revision"]) is not int or not 1 <= data["revision"] <= 2_147_483_647:
                raise ValueError()
            selected = data["source_revisions"]
            if type(selected) is not list or not 1 <= len(selected) <= (1 if version >= 2 else 16):
                raise ValueError()
            for item in selected:
                if type(item) is not str:
                    raise ValueError()
                uuid_value(item)
            if len(set(selected)) != len(selected):
                raise ValueError()
            _path(data["output"])
        else:
            raise ValueError()
        return data
    except (ValueError, TypeError, UnicodeError, RecursionError, InvalidProject):
        raise BundleError("invalid_request") from None


def _safe(value, directory=False):
    if (stat.S_ISLNK(value.st_mode)
            or getattr(value, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
            or not (stat.S_ISDIR(value.st_mode) if directory else stat.S_ISREG(value.st_mode))):
        raise BundleError("invalid_path")


def _identity(value):
    return value.st_dev, value.st_ino


def _ancestors(path):
    values = [(parent, parent.lstat()) for parent in reversed(path.parents)]
    for _, value in values:
        _safe(value, directory=True)
    return values


def _unchanged(values):
    for path, before in values:
        after = path.lstat()
        _safe(after, directory=True)
        if _identity(before) != _identity(after):
            raise BundleError("invalid_path")


def _read(path, *, limit=MAX_ARTIFACT_BYTES, single_link=False):
    ancestors = _ancestors(path)
    before = path.lstat()
    _safe(before)
    if single_link and before.st_nlink != 1:
        raise BundleError("invalid_path")
    if before.st_size > limit:
        raise BundleError("invalid_bundle")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        _safe(opened)
        if _identity(before) != _identity(opened) or (single_link and opened.st_nlink != 1):
            raise BundleError("invalid_path")
        raw = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
        if (opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise BundleError("invalid_path")
    final = path.lstat()
    _safe(final)
    if single_link and final.st_nlink != 1:
        raise BundleError("invalid_path")
    # Windows can report different ctime semantics through path lstat and
    # descriptor fstat. Compare ctime within each API, never across them.
    if (_identity(final), final.st_size, final.st_mtime_ns, final.st_ctime_ns) != (
            _identity(before), before.st_size, before.st_mtime_ns, before.st_ctime_ns):
        raise BundleError("invalid_path")
    if (_identity(final), final.st_size, final.st_mtime_ns) != (
            _identity(opened), opened.st_size, opened.st_mtime_ns):
        raise BundleError("invalid_path")
    _unchanged(ancestors)
    return raw


def _write_new(path, raw):
    ancestors = _ancestors(path)
    created = None
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            opened = os.fstat(stream.fileno())
            created = _identity(opened)
            _safe(opened)
            _unchanged(ancestors)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        final = path.lstat()
        _safe(final)
        if _identity(final) != created or final.st_size != len(raw):
            raise BundleError("invalid_path")
        _unchanged(ancestors)
    except Exception:
        # Only remove the file we actually created, never an existing output or
        # a replacement. These checks do not promise a hostile filesystem sandbox.
        if created is not None:
            try:
                _unchanged(ancestors)
                current = path.lstat()
                _safe(current)
                if _identity(current) == created:
                    path.unlink()
            except (OSError, BundleError):
                pass
        raise


def _connection_factory():
    # Reject all libpq ambient settings, including unlisted future overrides.
    if any(key.upper().startswith("PG") for key in os.environ):
        raise BundleError("authority_unavailable")
    dsn = environment.get("NEXAWEAVE_APPSTORE_DSN")
    if not dsn:
        raise BundleError("authority_unavailable")
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    settings = conninfo_to_dict(dsn)
    if any(key in settings for key in ("service", "servicefile", "passfile")):
        raise BundleError("authority_unavailable")
    # Explicitly disable default password-file discovery. Request data cannot
    # supply a DSN, service, password file or connection option.
    def connect():
        return psycopg.connect(dsn, connect_timeout=3, passfile=os.devnull)
    return connect


def _stores():
    from .store import ProjectStore
    from .source import SourceStore

    connect = _connection_factory()
    return ProjectStore(connect), SourceStore(connect)


def _ready_stores():
    from nexaweave_execution.preparation_store import PreparationStore
    from nexaweave_knowledge.bindings import ScopeBindingStore
    from .store import ProjectStore
    from .source import SourceStore

    connect = _connection_factory()
    return PreparationStore(connect), ProjectStore(connect), SourceStore(connect), ScopeBindingStore(connect)


def _export_ready(request):
    from nexaweave_execution.preparation_contracts import PreparationAuthorityError
    from nexaweave_knowledge.operations import NotFound as ScopeNotFound, Tombstoned

    arguments = {key: request[key] for key in ("principal", "project_id", "revision",
                                              "operation_id", "plan_sha256", "artifact_sha256")}
    try:
        return export_ready_bundle(*_ready_stores(), **arguments)
    except (ScopeNotFound, Tombstoned):
        raise BundleError("bundle_denied") from None
    except PreparationAuthorityError as error:
        code = "bundle_denied" if error.code in {"conflict", "not_found"} else "authority_unavailable"
        raise BundleError(code) from None


def _export_material(request):
    configured = os.environ.get("KNOWLEDGE_PREPARATION_ARTIFACT_ROOT")
    if not configured:
        raise BundleError("authority_unavailable")
    root = _path(request["artifact_root"])
    if root != _path(configured):
        raise BundleError("bundle_denied")
    if _path(request["output"]).is_relative_to(root):
        raise BundleError("invalid_path")

    def read_files(simulation_id, manifest):
        directory = root / simulation_id
        ancestors = _ancestors(directory / manifest[0]["name"])
        blobs = {pin["name"]: _read(directory / pin["name"], limit=pin["size"], single_link=True)
                 for pin in manifest}
        _unchanged(ancestors)
        return blobs

    return export_ready_material(lambda: _export_ready(request), read_files)


def main(*, stdin=None, stdout=None):
    stdin = sys.stdin.buffer if stdin is None else stdin
    binary = stdout is None
    stdout = sys.stdout.buffer if binary else stdout
    try:
        request = parse_request(stdin.read(MAX_REQUEST_BYTES + 1))
        operation = request["operation"]
        inspectors = {"inspect": inspect_bundle, "inspect_ready": inspect_ready_bundle,
                      "inspect_ready_material": inspect_ready_material}
        if operation in inspectors:
            result = inspectors[operation](_read(_path(request["input"])), request.get("expected_sha256"))
        elif operation == "export_ready":
            raw = _export_ready(request)
            result = inspect_ready_bundle(raw)
            _write_new(_path(request["output"]), raw)
        elif operation == "export_ready_material":
            raw = _export_material(request)
            result = inspect_ready_material(raw)
            _write_new(_path(request["output"]), raw)
        else:
            project_store, source_store = _stores()
            raw = export_bundle(project_store, source_store, request["principal"],
                                request["project_id"], request["revision"], request["source_revisions"],
                                schema_version=request.get("schema_version", 1))
            result = inspect_bundle(raw)
            _write_new(_path(request["output"]), raw)
        reply, status = {"ok": True, "result": result}, 0
    except BundleError as error:
        reply, status = {"ok": False, "error": error.code}, 2
    except OSError:
        reply, status = {"ok": False, "error": "invalid_path"}, 2
    except Exception as error:
        from .store import NotFound
        code = "bundle_denied" if isinstance(error, NotFound) else "authority_unavailable"
        reply, status = {"ok": False, "error": code}, 2
    encoded = canonical(reply) + b"\n"
    stdout.write(encoded if binary else encoded.decode("utf-8"))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
