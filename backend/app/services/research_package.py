"""Private, deterministic research interchange. Inspection never opens a store."""
from __future__ import annotations

import hashlib
import io
import json
import re
import stat
import struct
import zipfile
from uuid import UUID

MAX_SIZE = 1024 ** 3
MAX_ENTRY = 256 * 1024 ** 2
MAX_COUNT = 10000
MAX_MANIFEST = 8 * 1024 ** 2
PIN = re.compile(r"[a-f0-9]{64}")
_PATH = re.compile(r"(?:history|originals)/[a-zA-Z0-9_-]{1,128}(?:/[a-zA-Z0-9_-]{1,128})*")
_SECTIONS = ("project", "documents", "graphs", "history", "legacy")
_SECRET = re.compile(r"(?i)(?:-----BEGIN [^\r\n]*PRIVATE KEY|(?:postgres(?:ql)?|https?|bolt)://[^/\s]+@|"
                     r"\bbearer\s+[a-z0-9_.+/=-]{12,}|\bsk-[a-z0-9_-]{16,}|"
                     r"(?:api[_-]?key|password|access[_-]?token|client[_-]?secret)\s*[:=]\s*\S+)")


def require(ok):
    if not ok:
        raise ValueError("invalid_bundle")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def decode(raw):
    data = json.loads(raw.decode("utf-8"))
    # Reject duplicates, non-finite values, Unicode ambiguities and trailing data.
    require(encode(data) == raw)
    return data


def safe(value, depth=0):
    require(depth <= 64)
    if isinstance(value, dict):
        for key, item in value.items():
            token = re.sub("[^a-z]", "", key.lower())
            require(token not in {"password", "apikey", "llmapikey", "privatekey", "clientsecret",
                                  "accesskey", "bearertoken", "accesstoken", "refreshtoken", "dsn",
                                  "cookie", "authorizationheader", "secretkey"})
            safe(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            safe(item, depth + 1)
    elif isinstance(value, str):
        require(not _SECRET.search(value))


def validate(data, blobs):
    from nexaweave_storage.portable_documents import validate_documents
    from nexaweave_storage.portable_legacy import validate_legacy, legacy_files
    from nexaweave_storage.validation import canonical_payload
    from .portable_history import validate_history
    from .transfer_graph import validate_graphs
    require(type(data) is dict and set(data) == set(_SECTIONS))
    project = data["project"]
    require(set(project) == {"project_id", "workspace_id", "revision", "display_id", "revisions",
                             "scope", "omissions"})
    for key in ("project_id", "workspace_id"):
        require(str(UUID(project[key])) == project[key])
    origin = UUID(project["project_id"])
    require(type(project["revision"]) is int and project["revision"] > 0)
    require(project["scope"] in ("full", "limited") and type(project["omissions"]) is list)
    docs = data["documents"]
    require(type(docs) is list and type(data["graphs"]) is list and type(data["history"]) is dict
            and type(data["legacy"]) is list and type(project["revisions"]) is list)
    validate_documents(docs, blobs, origin)
    if project["scope"] == "limited":
        require(docs and not any((project["revisions"], data["graphs"], data["history"], data["legacy"])))
        require(project["display_id"] == "collection" and project["omissions"] == ["outside_selection"])
    else:
        require(len(project["revisions"]) == project["revision"])
        for n, row in enumerate(project["revisions"], 1):
            require(set(row) == {"revision", "snapshot", "evidence", "digest", "created_at"}
                    and type(row["revision"]) is int and row["revision"] == n)
            require(canonical_payload(row["snapshot"], row["evidence"], project["display_id"])[2] == row["digest"])
        validate_history(data["history"], blobs, origin, docs)
        if data["history"]:
            parent = data["history"]["origin"][0]
            require(parent["workspace_id"] == project["workspace_id"]
                    and parent["project_revision"] == project["revision"])
        else:
            require(bool(data["legacy"]) and "historical_records_only" in project["omissions"])
        pairs = {p["evidence_id"]:(d["source_revision"],p["excerpt_sha256"],len(p["excerpt"].encode()))
                 for d in docs for p in d["passages"]}
        for revision in project["revisions"]:
            for item in revision["evidence"]:
                if not data["history"]:
                    # Original object metadata can describe a file that never
                    # travelled. Retain the bytes without granting a new link.
                    require("historical_references_unverified" in project["omissions"])
                    continue
                require(pairs.get(item["evidence_id"]) ==
                        (item["source_revision"],item["sha256"],item["byte_length"]))
        if data["history"]:
            require(any(g["scope"]["layer"] == "source" for g in data["graphs"]))
            require(not any(r["kind"] in ("project","retained") for r in data["legacy"]))
        else:
            require(not data["graphs"] and sum(r["kind"] in ("project","retained")
                                                for r in data["legacy"]) == 1)
        validate_graphs(data["graphs"], project, docs, data["history"])
        validate_legacy(data["legacy"])
        simulation_ids = {r["identity"] for r in data["legacy"] if r["kind"] in ("twitter","reddit","paired")}
        for record in data["legacy"]:
            meta = record["metadata"]
            if record["kind"] in ("twitter","reddit","paired"):
                require(meta["project_id"] == project["display_id"]
                        and meta["graph_id"] == project["revisions"][-1]["snapshot"]["graph_id"])
            if record["kind"] == "report":
                require((not simulation_ids or meta["simulation_id"] in simulation_ids) and
                        meta["graph_id"] and meta["graph_id"] == project["revisions"][-1]["snapshot"]["graph_id"])
            if record["kind"] == "project":
                require(not docs and project["revision"] == 1 and meta["display_id"] == project["display_id"]
                        and meta["digest"] == project["revisions"][-1]["digest"])
                if meta["format"] == "nexaweave_project":
                    require(all(meta[k] == project[k] for k in ("project_id","workspace_id")))
            if record["kind"] == "retained":
                from nexaweave_storage.portable_legacy import retained_documents
                root = meta["project"]
                require(project["revision"] == 1 and all(root[k] == project[k] for k in
                        ("project_id","workspace_id","display_id")) and root["digest"] == project["revisions"][0]["digest"])
                require(retained_documents(record) == (docs,blobs))
            for name, raw in legacy_files(record).items():
                if name.lower().endswith((".json", ".csv", ".md", ".txt")):
                    safe(raw.decode("utf-8-sig"))
                    if name.endswith(".json"):
                        safe(json.loads(raw))
    safe(data)
    names = {d["original"]["path"] for d in docs if d["original"]}
    names.update(row["blob"] for row in data["history"].get("archives", []))
    require(names == set(blobs))
    for name, raw in blobs.items():
        require(_PATH.fullmatch(name) and len(name) <= 400 and type(raw) is bytes and len(raw) <= MAX_ENTRY)
        if b"\x00" not in raw:
            safe(raw.decode("utf-8", "ignore"))


def _header(name):
    info = zipfile.ZipInfo(name)
    info.create_system = 3
    info.external_attr = (stat.S_IFREG | 0o600) << 16
    return info


def pack(data, blobs):
    validate(data, blobs)
    entries = {**{k + ".json": encode(data[k]) for k in _SECTIONS}, **blobs}
    require(len(entries) < MAX_COUNT and len(set(k.casefold() for k in entries)) == len(entries))
    require(all(len(v) <= MAX_ENTRY for v in entries.values()) and sum(map(len, entries.values())) < MAX_SIZE)
    inventory = [{"name": name, "size": len(raw), "sha256": sha(raw), "version": 1}
                 for name, raw in sorted(entries.items())]
    manifest = encode({"kind": "nexaweave_project", "version": 1, "minimum_reader": 1,
                       "entries": inventory, "inventory_sha256": sha(encode(inventory))})
    require(len(manifest) <= MAX_MANIFEST)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", allowZip64=False) as z:
        z.writestr(_header("manifest.json"), manifest)
        for item in inventory:
            z.writestr(_header(item["name"]), entries[item["name"]])
    require(output.tell() <= MAX_SIZE)
    return output.getvalue()


def _omission_groups(history):
    """Project already-validated V1 history into display-only identifiers.

    Up to 100,000 omissions fit the inspection response limit by sharing
    repeated labels. Keep every occurrence, even if short IDs collide.
    """
    groups = {}
    for row in history["omissions"]:
        key = row["table"], row["state"], row["reason"]
        owner = row["owner_id"]
        groups.setdefault(key, []).append(owner[:8] + owner[-4:])
    return [dict(table=table, state=state, reason=reason, short_ids=ids)
            for (table, state, reason), ids in groups.items()]


def unpack(raw, expected=None):
    """Only the canonical stored ZIP grammar is allowed. Never extract a path."""
    require(type(raw) is bytes and 22 < len(raw) <= MAX_SIZE)
    digest = sha(raw)
    require(expected is None or expected == digest)
    try:
        magic, disk, start, n, count, size, offset, comment = struct.unpack("<4s4H2IH", raw[-22:])
        require(magic == b"PK\x05\x06" and disk == start == comment == 0 and 1 <= n == count <= MAX_COUNT
                and offset + size == len(raw) - 22 and size <= count * 512)
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            members = z.infolist()
            require(len(members) == count and members[0].filename == "manifest.json"
                    and members[0].file_size <= MAX_MANIFEST and z.start_dir == offset)
            pos = 0
            seen = set()
            for item in members:
                name = item.filename
                require(name == item.orig_filename and name.casefold() not in seen and len(name) <= 400
                        and (name == "manifest.json" or name in {s + ".json" for s in _SECTIONS}
                             or _PATH.fullmatch(name)))
                seen.add(name.casefold())
                require(item.header_offset == pos and not item.extra and not item.comment
                        and item.compress_type == zipfile.ZIP_STORED and not item.flag_bits
                        and item.compress_size == item.file_size <= MAX_ENTRY
                        and item.external_attr == _header(name).external_attr and item.create_system == 3)
                header = item.FileHeader(False)
                require(raw[pos:pos+len(header)] == header)
                pos += len(header) + item.file_size
            require(pos == offset)
            manifest = decode(z.read(members[0]))
            inventory = manifest["entries"]
            require(type(inventory) is list and len(inventory) + 1 == count and
                    encode(manifest) == encode({"kind":"nexaweave_project", "version":1, "minimum_reader":1,
                                                "entries":inventory, "inventory_sha256":sha(encode(inventory))}))
            data, blobs = {}, {}
            previous = ""
            for item, spec in zip(members[1:], inventory):
                name = item.filename
                content = z.read(item)
                require(name > previous and encode(spec) == encode({"name":name, "size":len(content),
                                                                    "sha256":sha(content), "version":1}))
                previous = name
                if name.endswith(".json"):
                    data[name[:-5]] = decode(content)
                else:
                    blobs[name] = content
            require(set(data) == set(_SECTIONS))
            validate(data, blobs)
        summary = {"sha256": digest, "version": 1, "scope": data["project"]["scope"],
                   "documents": len(data["documents"]), "graphs": len(data["graphs"]),
                   "history": sum(len(v) for v in data["history"].values() if type(v) is list),
                   "bytes": len(raw), "omissions": data["project"]["omissions"]}
        # Only validated history carries the recomputed omissions inventory.
        # Legacy and document-only bundles do not establish an empty list.
        if data["history"]:
            groups = _omission_groups(data["history"])
            # An older broad warning may describe losses outside this
            # inventory. Do not turn it into a contradictory zero count.
            if groups or "incomplete_history" not in summary["omissions"]:
                summary["omission_groups"] = groups
        return data, blobs, summary
    except (zipfile.BadZipFile, UnicodeError, KeyError, ValueError, OverflowError, TypeError,
            AttributeError, IndexError, RecursionError, struct.error) as exc:
        raise ValueError("invalid_bundle") from exc
