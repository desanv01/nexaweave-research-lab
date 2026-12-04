"""Versioned retained-source data artifacts; inspection never dispatches metadata."""
from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timezone

from .original_pdf import MAX_ORIGINAL_BYTES, original_pdf_sha256
from .validation import InvalidProject, HEX, canonical_payload, principal_id, uuid_value

MAX_ARTIFACT_BYTES = 12 * 1024 * 1024
MAX_TEXT_BYTES = 1024 * 1024
MAX_TOTAL_TEXT_BYTES = 8 * 1024 * 1024
WARNING = "private_retained_text_and_snapshot_metadata_not_secret_scanned"
PDF_WARNING = "private_original_pdf_retained_text_and_snapshot_metadata_not_secret_scanned"


class BundleError(ValueError):
    def __init__(self, code="invalid_bundle"):
        self.code = code
        super().__init__(code)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _fields(value, fields):
    if type(value) is not dict or set(value) != set(fields.split()):
        raise BundleError()


def _uuid(value):
    if type(value) is not str:
        raise BundleError()
    return str(uuid_value(value))


def _int(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise BundleError()


def _digest(value, data):
    if type(value) is not str or not HEX.fullmatch(value) or value != hashlib.sha256(data).hexdigest():
        raise BundleError()


def _timestamp(value):
    if type(value) is not str or len(value) > 64:
        raise BundleError()
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise BundleError()
    # Check UTC conversion too: offsets must not overflow the calendar.
    parsed.astimezone(timezone.utc)
    if parsed.isoformat() != value:
        raise BundleError()


def _tree(value, depth=0):
    if depth > 32:
        raise BundleError()
    if type(value) is dict:
        if len(value) > 1000:
            raise BundleError()
        for key, item in value.items():
            if type(key) is not str or len(key) > 256:
                raise BundleError()
            key.encode("utf-8")
            _tree(item, depth + 1)
    elif type(value) is list:
        if len(value) > 1000:
            raise BundleError()
        for item in value:
            _tree(item, depth + 1)
    elif type(value) is str:
        if len(value.encode("utf-8")) > MAX_TEXT_BYTES:
            raise BundleError()
    elif value is None or type(value) is bool:
        pass
    elif type(value) is int:
        if abs(value) > 1_000_000_000_000:
            raise BundleError()
    elif type(value) is float:
        import math
        if not math.isfinite(value) or abs(value) > 1_000_000_000_000:
            raise BundleError()
    else:
        raise BundleError()


def decode(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise BundleError()
            result[key] = value
        return result
    def constant(_):
        raise BundleError()
    try:
        if type(raw) is not bytes or len(raw) > MAX_ARTIFACT_BYTES:
            raise BundleError()
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant)
        _tree(value)
        return value
    except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        raise BundleError() from None


def _evidence_links(project, source):
    revision = source["source_revision"]
    references = {item["evidence_id"] for item in project["evidence"]
                  if item["source_revision"] == revision}
    return [{"source_revision": revision, "evidence_id": passage["evidence_id"],
             "text_sha256": source["text_sha256"], "excerpt_sha256": passage["excerpt_sha256"]}
            for passage in source["passages"] if passage["evidence_id"] in references]


def _evidence_link(project, source):
    linked = _evidence_links(project, source)
    if len(linked) != 1:
        raise BundleError()
    return linked[0]


def _original_pdf(value, source_revision):
    _fields(value, "source_revision media_type byte_length sha256 content_base64")
    if value["source_revision"] != source_revision or value["media_type"] != "application/pdf":
        raise BundleError()
    size = value["byte_length"]
    _int(size, 1, MAX_ORIGINAL_BYTES)
    encoded_size = 4 * ((size + 2) // 3)
    chunks = value["content_base64"]
    if type(chunks) is not list or len(chunks) != (encoded_size + MAX_TEXT_BYTES - 1) // MAX_TEXT_BYTES:
        raise BundleError()
    for index, chunk in enumerate(chunks):
        expected = min(MAX_TEXT_BYTES, encoded_size - index * MAX_TEXT_BYTES)
        if type(chunk) is not str or len(chunk) != expected or not chunk.isascii():
            raise BundleError()
    encoded = "".join(chunks).encode("ascii")
    content = base64.b64decode(encoded, validate=True)
    if (len(content) != size or base64.b64encode(content) != encoded
            or original_pdf_sha256(content) != value["sha256"]):
        raise BundleError()
    return content


def _pack_original(original, source_revision):
    encoded = base64.b64encode(original.content).decode("ascii")
    return {"source_revision": source_revision, "media_type": original.media_type,
            "byte_length": original.byte_length, "sha256": original.sha256,
            "content_base64": [encoded[i:i + MAX_TEXT_BYTES] for i in range(0, len(encoded), MAX_TEXT_BYTES)]}


def _validate(value):
    _fields(value, "schema_version kind payload payload_sha256")
    version = value["schema_version"]
    if type(version) is not int or version not in (1, 2, 3, 4) or value["kind"] != "mirofish_retained_sources":
        raise BundleError()
    payload = value["payload"]
    if type(payload) is not dict:
        raise BundleError()
    fields = "scope project sources"
    if version in (2, 3):
        fields += " evidence_link"
    if version == 4:
        fields += " evidence_links"
    has_original = version == 3 or (version == 4 and "original_pdf" in payload)
    if has_original:
        fields += " original_pdf"
    _fields(payload, fields)
    if payload["scope"] != "selected_sources_only":
        raise BundleError()
    project = payload["project"]
    _fields(project, "workspace_id project_id display_id revision snapshot evidence digest")
    _uuid(project["workspace_id"])
    project_id = _uuid(project["project_id"])
    _int(project["revision"], 1, 2_147_483_647)
    _, _, digest = canonical_payload(project["snapshot"], project["evidence"], project["display_id"])
    if project["digest"] != digest:
        raise BundleError()
    sources = payload["sources"]
    if type(sources) is not list or not 1 <= len(sources) <= (1 if version >= 2 else 16):
        raise BundleError()
    seen_sources, seen_evidence = set(), set()
    # Project evidence is inert reference metadata, validated independently by
    # canonical_payload. References may name an included retained passage.
    # Only actual retained passage records must be globally unique here.
    total, passage_count = 0, 0
    for source in sources:
        _fields(source, "project_id source_revision name text text_sha256 byte_length codepoint_length recorded_at passages")
        revision = _uuid(source["source_revision"])
        if revision in seen_sources or _uuid(source["project_id"]) != project_id:
            raise BundleError()
        seen_sources.add(revision)
        name, text = source["name"], source["text"]
        if type(name) is not str or not name or len(name) > 256 or "\x00" in name:
            raise BundleError()
        name.encode("utf-8")
        if type(text) is not str or not text or "\x00" in text:
            raise BundleError()
        encoded = text.encode("utf-8")
        if len(encoded) > MAX_TEXT_BYTES:
            raise BundleError()
        total += len(encoded)
        if total > MAX_TOTAL_TEXT_BYTES:
            raise BundleError()
        _int(source["byte_length"], len(encoded), len(encoded))
        _int(source["codepoint_length"], len(text), len(text))
        _digest(source["text_sha256"], encoded)
        _timestamp(source["recorded_at"])
        passages = source["passages"]
        if type(passages) is not list or len(passages) > 100:
            raise BundleError()
        for passage in passages:
            _fields(passage, "evidence_id source_revision project_id start end page excerpt excerpt_sha256")
            evidence = _uuid(passage["evidence_id"])
            if (evidence in seen_evidence or _uuid(passage["source_revision"]) != revision
                    or _uuid(passage["project_id"]) != project_id):
                raise BundleError()
            seen_evidence.add(evidence)
            _int(passage["start"], 0, len(text) - 1)
            _int(passage["end"], passage["start"] + 1, len(text))
            if passage["page"] is not None:
                _int(passage["page"], 1, 2_147_483_647)
            excerpt = text[passage["start"]:passage["end"]]
            if type(passage["excerpt"]) is not str or passage["excerpt"] != excerpt:
                raise BundleError()
            excerpt_bytes = excerpt.encode("utf-8")
            if len(excerpt_bytes) > 32768:
                raise BundleError()
            _digest(passage["excerpt_sha256"], excerpt_bytes)
            passage_count += 1
    if version in (2, 3) and payload["evidence_link"] != _evidence_link(project, sources[0]):
        raise BundleError()
    if version == 4:
        links = _evidence_links(project, sources[0])
        if not links or payload["evidence_links"] != links:
            raise BundleError()
    original = _original_pdf(payload["original_pdf"], sources[0]["source_revision"]) if has_original else None
    _digest(value["payload_sha256"], canonical(payload))
    summary = {"schema_version": version, "scope": payload["scope"],
            "project_id": project_id, "project_revision": project["revision"],
            "source_count": len(sources), "passage_count": passage_count,
            "text_byte_length": total, "payload_sha256": value["payload_sha256"],
            "warning": PDF_WARNING if original is not None else WARNING,
            "original_binaries_included": original is not None,
            "publisher_authenticated": False}
    return summary, original


def _read_bundle(raw, expected_sha256=None):
    try:
        value = decode(raw)
        if expected_sha256 is not None:
            _digest(expected_sha256, raw)
        summary, original = _validate(value)
        if summary["schema_version"] == 4 and canonical(value) != raw:
            raise BundleError()
        summary.update(artifact_sha256=hashlib.sha256(raw).hexdigest(), artifact_byte_length=len(raw))
        return value["payload"], summary, original
    except (InvalidProject, ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        raise BundleError() from None


def inspect_bundle(raw, expected_sha256=None):
    _, summary, _ = _read_bundle(raw, expected_sha256)
    return summary


def export_bundle(project_store, source_store, principal, project_id, revision, source_revisions, *,
                  schema_version=1, include_original=False):
    """Stores resolve persisted ownership for every read before any file creation."""
    try:
        principal = principal_id(principal)
        project_id = _uuid(project_id)
        _int(revision, 1, 2_147_483_647)
        if (type(schema_version) is not int or schema_version not in (1, 2, 3, 4)
                or type(include_original) is not bool or (include_original and schema_version != 4)):
            raise BundleError("invalid_request")
        if type(source_revisions) is not list or not 1 <= len(source_revisions) <= (1 if schema_version >= 2 else 16):
            raise BundleError("invalid_request")
        selected = [_uuid(item) for item in source_revisions]
        if len(set(selected)) != len(selected):
            raise BundleError("invalid_request")
        project = project_store.get(principal, project_id, revision)
        if str(project.project_id) != project_id or project.revision != revision or project.principal != principal:
            raise BundleError()
        sources = []
        original = None
        total_text_bytes = 0
        # Selection is a set; canonical order makes caller ordering irrelevant.
        for selected_revision in sorted(selected):
            if schema_version == 3 or include_original:
                original = source_store.get_original(principal, project_id, selected_revision)
                source = original.source
            else:
                source = source_store.get_source(principal, project_id, selected_revision)
            # Count actual retained UTF-8 bytes, not caller/stored length claims.
            # Stop before another source read or assembling this source's data.
            total_text_bytes += len(source.text.encode("utf-8"))
            if total_text_bytes > MAX_TOTAL_TEXT_BYTES:
                raise BundleError()
            if str(source.source_revision) != selected_revision:
                raise BundleError()
            passages = [{"evidence_id": str(p.evidence_id), "source_revision": str(p.source_revision),
                         "project_id": str(p.project_id), "start": p.start, "end": p.end,
                         "page": p.page, "excerpt": p.excerpt, "excerpt_sha256": p.excerpt_sha256}
                        for p in source.passages]
            sources.append({"project_id": str(source.project_id), "source_revision": str(source.source_revision),
                            "name": source.name, "text": source.text, "text_sha256": source.text_sha256,
                            "byte_length": source.byte_length, "codepoint_length": source.codepoint_length,
                            "recorded_at": source.recorded_at.isoformat(), "passages": passages})
        payload = {"scope": "selected_sources_only", "project": {
            "workspace_id": str(project.workspace_id), "project_id": str(project.project_id),
            "display_id": project.display_id, "revision": project.revision,
            "snapshot": project.snapshot, "evidence": list(project.evidence), "digest": project.digest},
            "sources": sources}
        if schema_version in (2, 3):
            payload["evidence_link"] = _evidence_link(payload["project"], sources[0])
        if schema_version == 4:
            payload["evidence_links"] = _evidence_links(payload["project"], sources[0])
        if original is not None:
            payload["original_pdf"] = _pack_original(original, selected[0])
        raw = canonical({"schema_version": schema_version, "kind": "mirofish_retained_sources", "payload": payload,
                         "payload_sha256": hashlib.sha256(canonical(payload)).hexdigest()})
        inspect_bundle(raw)
        return raw
    except InvalidProject:
        raise BundleError("invalid_request") from None
