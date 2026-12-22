"""Read inert historical records. Ownership and publication belong to the project service.

Only fixed writer layouts are admitted. Paths and remote identifiers inside a
snapshot are historical text, never instructions to open a file or a connection.
"""
import base64
import csv
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO, StringIO
import json
import math
import os
import re
import stat
import struct
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4
from zipfile import BadZipFile, ZIP_STORED, ZipFile, ZipInfo

from .legacy_report import (
    MARKDOWN_LIMIT, META_LIMIT, _invalid_constant, _pairs, _validate_pair, _verified,
)
from .portable_documents import validate_documents
from .research_bundle import MAX_ARTIFACT_BYTES, _read_bundle, canonical
from .store import Conflict, StorageError
from .validation import MAX_BYTES, InvalidProject, display_id, principal_id, strict_json, uuid_value

_CONFIG = "simulation_config.json"
_TWITTER = "twitter_profiles.csv"
_REDDIT = "reddit_profiles.json"
_NAMES = {
    "project": ("project.json",),
    "retained": ("bundle.json",),
    "report": ("meta.json", "full_report.md"),
    "twitter": (_CONFIG, _TWITTER),
    "reddit": (_CONFIG, _REDDIT),
    "paired": (_CONFIG, _TWITTER, _REDDIT),
}
_LIMIT = {
    "project.json": MAX_BYTES + 16384, "bundle.json": MAX_ARTIFACT_BYTES,
    "meta.json": META_LIMIT, "full_report.md": MARKDOWN_LIMIT,
    _CONFIG: 2 * MAX_BYTES, _TWITTER: 2 * MAX_BYTES, _REDDIT: 2 * MAX_BYTES,
}
_SETTINGS = {
    "simulation_id", "project_id", "graph_id", "simulation_requirement", "time_config",
    "agent_configs", "event_config", "twitter_config", "reddit_config", "llm_model",
    "llm_base_url", "generated_at", "generation_reasoning",
}
_REDDIT_FIELDS = {
    "user_id", "username", "name", "bio", "persona", "karma", "created_at", "age",
    "gender", "mbti", "country", "profession", "interested_topics",
}
_SECRET_FIELD = re.compile(
    r"(?:api[_-]?key|password|passwd|secret|authorization|access[_-]?token|refresh[_-]?token|"
    r"cookie|credentials?|private[_-]?key|connection[_-]?string|dsn)$", re.I)
_SECRET_TEXT = re.compile(
    r"(?:\bBearer\s+\S+|-----BEGIN [A-Z ]*PRIVATE KEY-----|\bsk-[a-z0-9_-]{16,}|"
    r"\b(?:https?|postgres(?:ql)?|neo4j|bolt)://[^\s/?#]*@|"
    r"\b(?:api[_-]?key|password|access[_-]?token|authorization|cookie)\s*[:=]\s*\S+)", re.I)


def _screen(value, depth=0):
    """Refuse recognized credential material and non-JSON data without disclosing it."""
    if depth > 32:
        raise InvalidProject()
    if type(value) is dict:
        for key, child in value.items():
            if len(key) > 256 or _SECRET_FIELD.search(key):
                raise InvalidProject()
            _screen(key, depth + 1)
            _screen(child, depth + 1)
    elif type(value) is list:
        for child in value:
            _screen(child, depth + 1)
    elif type(value) is str:
        value.encode("utf-8")
        if "\x00" in value or _SECRET_TEXT.search(value):
            raise InvalidProject()
    elif type(value) is float and not math.isfinite(value):
        raise InvalidProject()


def _json(raw):
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_invalid_constant)
    _screen(value)
    return value


def _archive(names, files):
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_STORED, allowZip64=False) as archive:
        for name in names:
            item = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            item.create_system = 3
            item.external_attr = (stat.S_IFREG | 0o600) << 16
            archive.writestr(item, files[name])
    return buffer.getvalue()


def _unpack(names, raw):
    if type(raw) is not bytes or not 22 < len(raw) <= sum(_LIMIT[n] for n in names) + 1024:
        raise InvalidProject()
    magic, disk, start, n, count, size, offset, comment = struct.unpack("<4s4H2IH", raw[-22:])
    if (magic != b"PK\x05\x06" or disk or start or comment or n != count or count != len(names)
            or size != sum(46 + len(name) for name in names) or offset + size != len(raw) - 22):
        raise InvalidProject()
    with ZipFile(BytesIO(raw), "r") as archive:
        members = archive.infolist()
        if tuple(m.filename for m in members) != names:
            raise InvalidProject()
        files = {}
        for member in members:
            if (member.compress_type != ZIP_STORED or member.flag_bits
                    or not 0 < member.file_size == member.compress_size <= _LIMIT[member.filename]):
                raise InvalidProject()
            files[member.filename] = archive.read(member)
    # Also reject inconsistent local headers, links, trailing data and ZIP comments.
    if _archive(names, files) != raw:
        raise InvalidProject()
    return files


def _project(raw):
    from .__main__ import _import_payload

    value = strict_json(raw)
    _screen(value)
    envelope = "schema_version" in value
    if envelope:
        args = SimpleNamespace(principal=principal_id(value["principal"]),
                               workspace_id=str(uuid_value(value["workspace_id"])),
                               project_id=str(uuid_value(value["project_id"])),
                               display_id=display_id(value["display_id"]))
        metadata = {"format": "nexaweave_project", **vars(args)}
    else:
        args = SimpleNamespace(display_id=display_id(value["project_id"]))
        metadata = {"format": "mirofish_project", "display_id": args.display_id}
    snapshot, evidence = _import_payload(value, args)
    digest = sha256(canonical({"snapshot": snapshot, "evidence": evidence})).hexdigest()
    metadata.update(snapshot=snapshot, evidence=evidence, digest=digest)
    return args.display_id, metadata, ["originals_unavailable", "remote_references_inert"]


def _report(files):
    meta, markdown = files["meta.json"], files["full_report.md"]
    record = _json(meta)
    identity = display_id(record["report_id"])
    _validate_pair(identity, meta, markdown)
    _screen(markdown.decode("utf-8"))
    metadata = {key: record[key] for key in ("report_id", "simulation_id", "graph_id", "status")}
    return identity, metadata, ["references_unverified"]


def _twitter_rows(raw):
    text = raw.decode("utf-8")
    _screen(text)
    rows = csv.reader(StringIO(text, newline=""), strict=True)
    if next(rows, None) != ["user_id", "name", "username", "user_char", "description"]:
        raise InvalidProject()
    actors = []
    for index, row in enumerate(rows):
        if len(row) != 5 or row[0] != str(index) or not row[2].strip():
            raise InvalidProject()
        actors.append(row[2])
    return actors


def _reddit_rows(raw):
    rows = _json(raw)
    if type(rows) is not list:
        raise InvalidProject()
    actors = []
    for index, row in enumerate(rows):
        if (type(row) is not dict or set(row) - _REDDIT_FIELDS
                or type(row.get("user_id")) is not int or row["user_id"] != index
                or any(type(row.get(k)) is not str for k in ("username", "name", "bio", "persona"))
                or not row["username"].strip()):
            raise InvalidProject()
        # The inherited writer allowed blank display names, bios and personas.
        actors.append(row["username"])
    return actors


def _simulation(files):
    settings = _json(files[_CONFIG])
    if type(settings) is not dict or set(settings) - _SETTINGS:
        raise InvalidProject()
    for key in ("simulation_requirement", "llm_model", "llm_base_url", "generated_at", "generation_reasoning"):
        if key in settings and type(settings[key]) is not str:
            raise InvalidProject()
    for key in ("time_config", "event_config"):
        if key in settings and type(settings[key]) is not dict:
            raise InvalidProject()
    simulation = settings["simulation_id"]
    if not re.fullmatch(r"sim_[0-9a-f]{12}", simulation):
        raise InvalidProject()
    project = display_id(settings["project_id"])
    graph = settings["graph_id"]
    if type(graph) is not str or not graph.strip():
        raise InvalidProject()
    if settings.get("llm_base_url"):
        endpoint = urlsplit(settings["llm_base_url"])
        if (endpoint.scheme not in ("http", "https") or not endpoint.hostname
                or endpoint.username is not None or endpoint.query or endpoint.fragment):
            raise InvalidProject()
    actors = None
    platforms = []
    for name, platform, reader in ((_TWITTER, "twitter", _twitter_rows), (_REDDIT, "reddit", _reddit_rows)):
        if name not in files:
            continue
        config = settings[f"{platform}_config"]
        if (type(config) is not dict or set(config) - {
                "platform", "recency_weight", "popularity_weight", "relevance_weight",
                "viral_threshold", "echo_chamber_strength"}
                or config.get("platform", "twitter") != platform):
            raise InvalidProject()
        current = reader(files[name])
        if not current or (actors is not None and actors != current):
            raise InvalidProject()
        actors = current
        platforms.append(platform)
    if "agent_configs" in settings:
        ordered = settings["agent_configs"]
        if (type(ordered) is not list or len(ordered) != len(actors)
                or any(type(row) is not dict or type(row.get("agent_id")) is not int
                       or row["agent_id"] != index for index, row in enumerate(ordered))):
            raise InvalidProject()
    elif len(platforms) > 1:
        raise InvalidProject()
    metadata = {"simulation_id": simulation, "project_id": project, "graph_id": graph,
                "actor_count": len(actors), "platforms": platforms}
    return simulation, metadata, ["historical_inputs_only", "remote_references_inert"]


def legacy_import(kind, files):
    """Validate a fixed file set and keep the original byte streams, including CRLF."""
    try:
        names = _NAMES[kind]
        if type(files) is not dict:
            raise InvalidProject()
        if kind in ("report", "twitter", "reddit") and set(files) == {kind + ".zip"}:
            files = _unpack(names, files[kind + ".zip"])
        if (set(files) != set(names) or any(type(files[n]) is not bytes
                or not 0 < len(files[n]) <= _LIMIT[n] for n in names)):
            raise InvalidProject()
        version = 1
        if kind == "project":
            identity, metadata, warnings = _project(files["project.json"])
        elif kind == "report":
            identity, metadata, warnings = _report(files)
        elif kind == "retained":
            payload, summary, original = _read_bundle(files["bundle.json"])
            _screen(payload["project"])
            _screen(payload["sources"])
            identity, version = summary["project_id"], summary["schema_version"]
            metadata = {**summary, "project": payload["project"]}
            warnings = ["selected_sources_only"]
            if version == 1:
                warnings.append("revision_link_unavailable")
            if version == 4:
                warnings.append("selected_context_required")
            if original is None:
                warnings.append("originals_unavailable")
        else:
            identity, metadata, warnings = _simulation(files)
        hashes = {n: sha256(files[n]).hexdigest() for n in names}
        return {"kind": kind, "version": version, "identity": identity, "sha256": hashes,
                "files": {n: base64.b64encode(files[n]).decode("ascii") for n in names},
                "metadata": metadata, "warnings": warnings}
    except (BadZipFile, csv.Error, ValueError, TypeError, KeyError, AttributeError,
            RecursionError, OverflowError, OSError, NotImplementedError):
        raise InvalidProject() from None


def legacy_files(record):
    """Verify the entire derived view against the raw bytes before use."""
    try:
        names = _NAMES[record["kind"]]
        encoded = record["files"]
        if (type(encoded) is not dict or set(encoded) != set(names)
                or any(type(encoded[n]) is not str or len(encoded[n]) > 4 * ((_LIMIT[n] + 2) // 3)
                       for n in names)):
            raise InvalidProject()
        files = {n: base64.b64decode(encoded[n], validate=True) for n in names}
        if canonical(legacy_import(record["kind"], files)) != canonical(record):
            raise InvalidProject()
        return files
    except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
        raise InvalidProject() from None


def legacy_archive(record):
    """Reproduce the historical operator's exact, uncompressed archive."""
    files = legacy_files(record)
    if record["kind"] not in ("report", "twitter", "reddit"):
        raise InvalidProject()
    return _archive(_NAMES[record["kind"]], files)


def retained_documents(record):
    """Map older retained v1–4 into the project reader without inferring new links."""
    files = legacy_files(record)
    if record["kind"] != "retained":
        raise InvalidProject()
    payload, summary, raw = _read_bundle(files["bundle.json"])
    docs, blobs = payload["sources"], {}
    for doc in docs:
        doc["recorded_at"] = datetime.fromisoformat(doc["recorded_at"]).astimezone(timezone.utc).isoformat()
        for passage in doc["passages"]:
            del passage["source_revision"], passage["project_id"]
        doc["original"] = None
        if raw is not None:
            path = "originals/" + doc["source_revision"]
            doc["original"] = {"path": path, "contract_version": 1, "media_type": "application/pdf",
                               "sha256": sha256(raw).hexdigest(), "byte_length": len(raw),
                               "document_map": None, "binding_sha256": None}
            blobs[path] = raw
    validate_documents(docs, blobs, summary["project_id"])
    return docs, blobs


def validate_legacy(records):
    if type(records) is not list or len(records) > 10_000:
        raise InvalidProject()
    seen = set()
    for record in records:
        legacy_files(record)
        key = (record["kind"], record["identity"])
        if key in seen:
            raise InvalidProject()
        seen.add(key)


def _reports(conn, project_id):
    with conn.cursor(name="reports_" + uuid4().hex) as cursor:
        cursor.itersize = 4
        cursor.execute(
            "SELECT legacy_report_id,meta_bytes,meta_sha256,markdown_bytes,markdown_sha256 "
            "FROM mf_app.legacy_reports WHERE project_id=%s ORDER BY legacy_report_id LIMIT 10001",
            (uuid_value(project_id),))
        yield from cursor


def export_legacy(conn, project_id):
    """Export authorized database report pairs. Other records live in the package journal."""
    records = []
    size = 2
    for key, *row in _reports(conn, project_id):
        meta, _, markdown, _ = _verified(row)
        record = legacy_import("report", {"meta.json": meta, "full_report.md": markdown})
        if record["identity"] != key:
            raise StorageError()
        size += len(canonical(record)) + int(bool(records))
        if size > 256 * 1024**2 or len(records) == 10_000:
            raise InvalidProject()
        records.append(record)
    return records


def restore_legacy(conn, records, target_id):
    """Re-register completed reports in the caller's transaction without replacing bytes."""
    target = uuid_value(target_id)
    validate_legacy(records)
    for record in records:
        if record["kind"] != "report":
            continue
        files = legacy_files(record)
        key = record["identity"]
        meta, markdown = files["meta.json"], files["full_report.md"]
        expected = (meta, sha256(meta).hexdigest(), markdown, sha256(markdown).hexdigest())
        conn.execute(
            "INSERT INTO mf_app.legacy_reports "
            "(project_id,legacy_report_id,meta_bytes,meta_sha256,markdown_bytes,markdown_sha256) "
            "VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (project_id,legacy_report_id) DO NOTHING",
            (target, key, *expected))
        row = conn.execute(
            "SELECT meta_bytes,meta_sha256,markdown_bytes,markdown_sha256 FROM mf_app.legacy_reports "
            "WHERE project_id=%s AND legacy_report_id=%s FOR UPDATE", (target, key)).fetchone()
        if row is None or _verified(row) != expected:
            raise Conflict()


def _write_member(path, raw, custody, written):
    from .research_bundle_cli import _identity, _safe, _unchanged

    flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL
             | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))
    _unchanged(custody)
    with os.fdopen(os.open(path, flags, 0o600), "wb") as stream:
        opened = os.fstat(stream.fileno())
        _safe(opened)
        written[path] = _identity(opened)
        _unchanged(custody)
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def write_legacy_files(record, output_directory):
    """Materialize an explicitly requested copy in a new private directory only."""
    from .research_bundle_cli import _ancestors, _identity, _path, _read, _safe, _unchanged

    files = legacy_files(record)
    output = _path(os.fspath(output_directory))
    parents = _ancestors(output)
    _unchanged(parents)
    output.mkdir(mode=0o700)
    created = output.lstat()
    _safe(created, directory=True)
    custody = [*parents, (output, created)]
    written = {}
    try:
        for name, raw in files.items():
            _write_member(output / name, raw, custody, written)
        for path, identity in written.items():
            if (_read(path, limit=_LIMIT[path.name], single_link=True) != files[path.name]
                    or _identity(path.lstat()) != identity):
                raise InvalidProject()
        _unchanged(custody)
    except BaseException:
        for path, identity in written.items():
            try:
                _unchanged(custody)
                current = path.lstat()
                _safe(current)
                if _identity(current) == identity:
                    path.unlink()
            except (OSError, ValueError):
                pass
        try:
            _unchanged(custody)
            output.rmdir()
        except (OSError, ValueError):
            pass
        raise
