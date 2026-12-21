"""Retained UTF-8 source revisions and exact codepoint passage evidence."""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Iterator
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from nexaweave_storage.transaction_settings import apply_runtime_settings

from .original_pdf import MAX_ORIGINAL_BYTES, original_pdf_sha256
from .document import DOCX, MEDIA, binding_digest, declarations, decode_document
from .store import Conflict, NotFound, StorageError
from .validation import InvalidProject, principal_id, uuid_value


MAX_TEXT_BYTES = 1024 * 1024
MAX_EXCERPT_BYTES = 32768


@dataclass(frozen=True)
class PassageRecord:
    evidence_id: UUID
    source_revision: UUID
    project_id: UUID
    start: int
    end: int
    page: int | None
    excerpt: str
    excerpt_sha256: str


@dataclass(frozen=True)
class SourceRecord:
    project_id: UUID
    source_revision: UUID
    name: str
    text: str
    text_sha256: str
    byte_length: int
    codepoint_length: int
    recorded_at: datetime
    passages: tuple[PassageRecord, ...]


@dataclass(frozen=True)
class SourceMetadata:
    project_id: UUID
    source_revision: UUID
    name: str
    text_sha256: str
    byte_length: int
    codepoint_length: int
    recorded_at: datetime


@dataclass(frozen=True)
class SourceBinaryRecord:
    source: SourceRecord
    content: bytes
    sha256: str
    byte_length: int
    media_type: str = "application/pdf"
    contract_version: int = 1
    blocks: list | None = None
    analysis: dict | None = None


@dataclass(frozen=True)
class ResolvedEvidence:
    principal: str
    project_id: UUID
    source_revision: UUID
    evidence_id: UUID
    source_name: str
    source_sha256: str
    source_byte_length: int
    source_codepoint_length: int
    source_recorded_at: datetime
    start: int
    end: int
    offset_unit: str
    excerpt: str
    excerpt_sha256: str
    declared_page: int | None


def _source_input(name: object, text: object) -> tuple[str, str, str, int, int]:
    if type(name) is not str or not name or len(name) > 256 or "\x00" in name:
        raise InvalidProject()
    if type(text) is not str or not text or "\x00" in text:
        raise InvalidProject()
    try:
        name.encode("utf-8")
        encoded = text.encode("utf-8")
    except UnicodeError:
        raise InvalidProject() from None
    if len(encoded) > MAX_TEXT_BYTES:
        raise InvalidProject()
    return name, text, hashlib.sha256(encoded).hexdigest(), len(encoded), len(text)


def _passages_input(value: object, project: UUID, revision: UUID, text: str) -> tuple[PassageRecord, ...]:
    if type(value) not in (list, tuple) or len(value) > 100:
        raise InvalidProject()
    result = []
    seen = set()
    for item in value:
        if type(item) is not dict or set(item) not in (
                {"evidence_id", "start", "end"},
                {"evidence_id", "start", "end", "page"}):
            raise InvalidProject()
        evidence_id = uuid_value(item["evidence_id"])
        if evidence_id in seen:
            raise InvalidProject()
        seen.add(evidence_id)
        start, end = item["start"], item["end"]
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(text):
            raise InvalidProject()
        page = item.get("page")
        if page is not None and (type(page) is not int or page <= 0 or page > 2_147_483_647):
            raise InvalidProject()
        excerpt = text[start:end]
        encoded = excerpt.encode("utf-8")
        if not encoded or len(encoded) > MAX_EXCERPT_BYTES:
            raise InvalidProject()
        result.append(PassageRecord(evidence_id, revision, project, start, end,
                                    page, excerpt, hashlib.sha256(encoded).hexdigest()))
    return tuple(result)


@contextmanager
def _transaction(factory: Callable[[], psycopg.Connection]) -> Iterator[psycopg.Connection]:
    try:
        with factory() as conn:
            with conn.transaction():
                apply_runtime_settings(conn, (
                    "SET LOCAL statement_timeout = '5s'",
                    "SET LOCAL lock_timeout = '2s'",
                    "SET LOCAL idle_in_transaction_session_timeout = '10s'",
                    "SET LOCAL TIME ZONE 'UTC'",
                ))
                yield conn
    except psycopg.errors.UniqueViolation:
        raise Conflict() from None
    except psycopg.Error:
        raise StorageError() from None


_SOURCE = "project_id,source_revision,name,retained_text,text_sha256,byte_length,codepoint_length,recorded_at"
_PINNED_SOURCE = _SOURCE + ",original_sha256,original_binding_sha256"
_PASSAGE = "evidence_id,source_revision,project_id,start_offset,end_offset,page,excerpt,excerpt_sha256"


def _validated_source(row, passage_rows) -> SourceRecord:
    project, revision, name, text, digest, byte_length, codepoint_length, recorded = row
    try:
        _, _, actual, size, length = _source_input(name, text)
        if actual != digest.strip() or size != byte_length or length != codepoint_length:
            raise InvalidProject()
        passages = _passages_input([
            {"evidence_id": item[0], "start": item[3], "end": item[4], "page": item[5]}
            for item in passage_rows
        ], project, revision, text)
        if len(passages) != len(passage_rows):
            raise InvalidProject()
        for stored, validated in zip(passage_rows, passages):
            if (stored[1] != revision or stored[2] != project
                    or stored[6] != validated.excerpt
                    or stored[7].strip() != validated.excerpt_sha256):
                raise InvalidProject()
    except (InvalidProject, AttributeError, TypeError):
        raise StorageError() from None
    return SourceRecord(project, revision, name, text, actual, size, length,
                        recorded, passages)


def _validated_original(row) -> tuple[bytes, str]:
    try:
        # Portable imports support only the original PDF contract.
        version, media, size, digest, raw = row[:5]
        content = bytes(raw)
        if (type(version) is not int or version != 1
                or media != "application/pdf" or type(size) is not int
                or not 0 < size <= MAX_ORIGINAL_BYTES or len(content) != size
                or type(digest) is not str
                or original_pdf_sha256(content) != digest.strip()):
            raise ValueError()
    except (TypeError, ValueError, AttributeError):
        raise StorageError() from None
    return content, digest.strip()


def _validated_binary(source: SourceRecord, row) -> SourceBinaryRecord:
    if row is None:
        raise Conflict()
    try:
        version, media, size, digest, raw = row[:5]
        location, binding = row[5:] if len(row) != 5 else (None, None)
        if type(version) is not int or type(size) is not int or type(raw) is not bytes:
            raise ValueError
        blocks = analysis = None
        if version == 1:
            content, digest = _validated_original(row)
            if location is None and binding is None:
                return SourceBinaryRecord(source, content, digest, size)
            if set(location) != {"version", "analysis"} or type(location["analysis"]) is not dict:
                raise ValueError
            analysis = location["analysis"]
        elif version == 2:
            content = raw
            if (media not in MEDIA or len(content) != size
                    or not 0 < size <= (MAX_ORIGINAL_BYTES if media == DOCX else MAX_TEXT_BYTES)
                    or hashlib.sha256(content).hexdigest() != digest
                    or set(location) != {"version", "blocks"}):
                raise ValueError
            blocks = location["blocks"]
            if media == DOCX:
                if type(blocks) is not list:
                    raise ValueError
            elif blocks is not None or content.decode("utf-8-sig") != source.text:
                raise ValueError
            expected = declarations(source.source_revision, source.text, blocks, group_blocks=True)
            if _passages_input(expected, source.project_id, source.source_revision, source.text) != source.passages:
                # Older protected text revisions cut at the exact byte cap.
                # Verify those immutable offsets and IDs without recutting.
                if blocks is not None:
                    raise ValueError
                legacy = declarations(source.source_revision, source.text, None, legacy_cuts=True)
                if _passages_input(legacy, source.project_id, source.source_revision, source.text) != source.passages:
                    raise ValueError
        else:
            raise ValueError
        if (type(location["version"]) is not int or location["version"] != 1
                or binding != binding_digest(source.project_id, source.source_revision, source.name,
                    source.text_sha256, source.passages, media, digest, location)):
            raise ValueError
        return SourceBinaryRecord(source, content, digest, size, media, version, blocks, analysis)
    except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
        raise StorageError() from None


def _insert_original(conn, project_id, source_revision, content: bytes, digest: str,
                     *, media="application/pdf", location=None, binding=None):
    conn.execute(
        "INSERT INTO mf_app.source_binaries "
        "(project_id,source_revision,contract_version,media_type,byte_length,sha256,original_bytes,"
        "document_map,binding_sha256) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (project_id, source_revision, 1 if media == "application/pdf" else 2,
         media, len(content), digest, content, Jsonb(location) if location is not None else None, binding))


def _read_original_row(conn, project_id, source_revision, *, lock=False):
    sql = ("SELECT contract_version,media_type,byte_length,sha256,original_bytes,document_map,binding_sha256 "
           "FROM mf_app.source_binaries WHERE project_id=%s AND source_revision=%s")
    return conn.execute(sql + (" FOR UPDATE" if lock else ""),
                        (project_id, source_revision)).fetchone()


def _verified_record(conn, row, passage_rows, *, lock=False):
    """A missing binary is only legitimate for an unbound text revision."""
    source = _validated_source(row[:-2], passage_rows)
    expected_sha, expected_binding = row[-2:]
    if expected_sha is None:
        return source, None
    binary = _read_original_row(conn, source.project_id, source.source_revision, lock=lock)
    if binary is None or binary[3] != expected_sha or binary[6] != expected_binding:
        raise StorageError()
    return source, _validated_binary(source, binary)


class SourceStore:
    def __init__(self, connection_factory: Callable[[], psycopg.Connection]):
        self._factory = connection_factory

    def ingest_text(self, principal, project_id, source_revision, name, text,
                    passages=()) -> SourceRecord:
        principal, project_id, source_revision = (principal_id(principal),
            uuid_value(project_id), uuid_value(source_revision))
        name, text, digest, byte_length, codepoint_length = _source_input(name, text)
        passages = _passages_input(passages, project_id, source_revision, text)
        with _transaction(self._factory) as conn:
            if conn.execute("SELECT 1 FROM mf_app.projects WHERE principal=%s AND project_id=%s",
                            (principal, project_id)).fetchone() is None:
                raise NotFound()
            inserted = conn.execute(
                "INSERT INTO mf_app.source_revisions (source_revision,project_id,name,retained_text,text_sha256,byte_length,codepoint_length) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING source_revision",
                (source_revision, project_id, name, text, digest, byte_length, codepoint_length)).fetchone()
            if inserted:
                for ordinal, passage in enumerate(passages):
                    conn.execute("INSERT INTO mf_app.passage_evidence "
                        "(evidence_id,project_id,source_revision,ordinal,start_offset,end_offset,page,excerpt,excerpt_sha256) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                        (passage.evidence_id, project_id, source_revision, ordinal,
                         passage.start, passage.end, passage.page, passage.excerpt,
                         passage.excerpt_sha256))
            row = conn.execute("SELECT " + _SOURCE + " FROM mf_app.source_revisions "
                               "WHERE source_revision=%s FOR UPDATE", (source_revision,)).fetchone()
            if row is None or row[0] != project_id or row[2:7] != (name, text, digest, byte_length, codepoint_length):
                raise Conflict()
            passage_rows = conn.execute("SELECT " + _PASSAGE + " FROM mf_app.passage_evidence "
                "WHERE project_id=%s AND source_revision=%s ORDER BY ordinal",
                (project_id, source_revision)).fetchall()
            source = _validated_source(row, passage_rows)
            if not inserted:
                # A replay can name a revision retained by the protected path.
                source = self._read_source(conn, principal, project_id, source_revision)
            if source.passages != passages:
                raise Conflict()
            return source

    def ingest_pdf(self, principal, project_id, source_revision, name, text,
                   passages, original: bytes, *, analysis=None) -> SourceBinaryRecord:
        try:
            original_sha = original_pdf_sha256(original)
            if analysis is not None and (type(analysis) is not dict
                    or set(analysis) != {"page_analysis", "ocr_profile"}
                    or len(json.dumps(analysis, ensure_ascii=False, allow_nan=False,
                                      separators=(",", ":")).encode()) > 256 * 1024):
                raise ValueError
        except (TypeError, ValueError, RecursionError):
            raise InvalidProject() from None
        location = None if analysis is None else {"version": 1, "analysis": analysis}
        return self._ingest_binary(principal, project_id, source_revision, name, text,
                                   passages, original, original_sha, "application/pdf", location)

    def ingest_document(self, principal, project_id, source_revision, name, original: bytes,
                        *, media_type: str) -> SourceBinaryRecord:
        if (type(media_type) is not str or media_type not in MEDIA or type(original) is not bytes
                or not 0 < len(original) <= (MAX_ORIGINAL_BYTES if media_type == DOCX else MAX_TEXT_BYTES)):
            raise InvalidProject()
        return self._ingest_binary(principal, project_id, source_revision, name, None,
                                   None, original, hashlib.sha256(original).hexdigest(), media_type, None)

    def _ingest_binary(self, principal, project_id, source_revision, name, text,
                       passages, original, original_sha, media, location):
        principal, project_id, source_revision = (principal_id(principal),
            uuid_value(project_id), uuid_value(source_revision))
        with _transaction(self._factory) as conn:
            if conn.execute("SELECT 1 FROM mf_app.projects WHERE principal=%s AND project_id=%s",
                            (principal, project_id)).fetchone() is None:
                raise NotFound()
            if media in MEDIA:
                # Serialize competing retries before decoding. A lost reply can
                # be recovered from the immutable row even across parser upgrades.
                conn.execute("SELECT pg_advisory_xact_lock(%s::bigint)",
                             (int.from_bytes(source_revision.bytes[:8], "big", signed=True),))
                try:
                    previous, saved = self._read_record(conn, principal, project_id, source_revision, lock=True)
                except NotFound:
                    pass
                else:
                    if (saved is None or previous.name != name or saved.media_type != media
                            or saved.content != original or saved.sha256 != original_sha):
                        raise Conflict()
                    return saved
                # Neither the text nor the block map is supplied by the client.
                try:
                    text, _, blocks = decode_document(media, original)
                    passages = declarations(source_revision, text, blocks, group_blocks=True)
                except (TypeError, ValueError):
                    raise InvalidProject() from None
                location = {"version": 1, "blocks": blocks}
            name, text, digest, byte_length, codepoint_length = _source_input(name, text)
            passages = _passages_input(passages, project_id, source_revision, text)
            binding = None if location is None else binding_digest(
                project_id, source_revision, name, digest, passages, media, original_sha, location)
            inserted = conn.execute(
                "INSERT INTO mf_app.source_revisions (source_revision,project_id,name,retained_text,text_sha256,byte_length,codepoint_length) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING source_revision",
                (source_revision, project_id, name, text, digest, byte_length, codepoint_length)).fetchone()
            if inserted:
                for ordinal, passage in enumerate(passages):
                    conn.execute("INSERT INTO mf_app.passage_evidence "
                        "(evidence_id,project_id,source_revision,ordinal,start_offset,end_offset,page,excerpt,excerpt_sha256) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                        (passage.evidence_id, project_id, source_revision, ordinal,
                         passage.start, passage.end, passage.page, passage.excerpt,
                         passage.excerpt_sha256))
                _insert_original(conn, project_id, source_revision, original, original_sha,
                                 media=media, location=location, binding=binding)
            row = conn.execute("SELECT " + _PINNED_SOURCE + " FROM mf_app.source_revisions "
                               "WHERE source_revision=%s FOR UPDATE", (source_revision,)).fetchone()
            if row is None or row[0] != project_id or row[2:7] != (name, text, digest, byte_length, codepoint_length):
                raise Conflict()
            passage_rows = conn.execute("SELECT " + _PASSAGE + " FROM mf_app.passage_evidence "
                "WHERE project_id=%s AND source_revision=%s ORDER BY ordinal",
                (project_id, source_revision)).fetchall()
            source, result = _verified_record(conn, row, passage_rows, lock=True)
            if (source.passages != passages or result is None
                    or result.content != original or result.sha256 != original_sha
                    or result.media_type != media or row[-1] != binding):
                raise Conflict()
            return result

    def get_original(self, principal, project_id, source_revision) -> SourceBinaryRecord:
        principal, project_id, source_revision = (principal_id(principal),
            uuid_value(project_id), uuid_value(source_revision))
        with _transaction(self._factory) as conn:
            _, original = self._read_record(conn, principal, project_id, source_revision)
            if original is None:
                raise NotFound()
            return original

    def get_source(self, principal, project_id, source_revision) -> SourceRecord:
        principal, project_id, source_revision = (principal_id(principal),
            uuid_value(project_id), uuid_value(source_revision))
        with _transaction(self._factory) as conn:
            return self._read_source(conn, principal, project_id, source_revision)

    def get_sources(self, principal, project_id, source_revisions, *, validate_record) -> tuple[SourceRecord, ...]:
        """Read a bounded ordered set, with in-memory validation before retaining each record."""
        principal, project_id = principal_id(principal), uuid_value(project_id)
        if type(source_revisions) not in (list, tuple) or not 1 <= len(source_revisions) <= 100:
            raise InvalidProject()
        revisions = tuple(uuid_value(revision) for revision in source_revisions)
        if len(set(revisions)) != len(revisions):
            raise InvalidProject()
        records = []
        with _transaction(self._factory) as conn:
            for index, revision in enumerate(revisions):
                record = self._read_source(conn, principal, project_id, revision)
                validate_record(index, record)
                records.append(record)
        return tuple(records)

    @staticmethod
    def _read_source(conn, principal, project_id, source_revision) -> SourceRecord:
        return SourceStore._read_record(conn, principal, project_id, source_revision)[0]

    @staticmethod
    def _read_record(conn, principal, project_id, source_revision, *, lock=False):
        row = conn.execute("SELECT s." + _PINNED_SOURCE.replace(",", ",s.") + " FROM mf_app.source_revisions s "
            "JOIN mf_app.projects p ON p.project_id=s.project_id "
            "WHERE p.principal=%s AND s.project_id=%s AND s.source_revision=%s",
            (principal, project_id, source_revision)).fetchone()
        if row is None:
            raise NotFound()
        passages = conn.execute("SELECT " + _PASSAGE + " FROM mf_app.passage_evidence "
            "WHERE project_id=%s AND source_revision=%s ORDER BY ordinal",
            (project_id, source_revision)).fetchall()
        return _verified_record(conn, row, passages, lock=lock)

    def list_sources(self, principal, project_id, limit=50) -> list[SourceMetadata]:
        principal, project_id = principal_id(principal), uuid_value(project_id)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise InvalidProject()
        with _transaction(self._factory) as conn:
            if conn.execute("SELECT 1 FROM mf_app.projects WHERE principal=%s AND project_id=%s",
                            (principal, project_id)).fetchone() is None:
                raise NotFound()
            rows = conn.execute("SELECT " + _PINNED_SOURCE + " FROM mf_app.source_revisions s "
                "WHERE s.project_id=%s ORDER BY s.recorded_at DESC,s.source_revision LIMIT %s",
                (project_id, limit)).fetchall()
            result = []
            for row in rows:
                passages = conn.execute("SELECT " + _PASSAGE + " FROM mf_app.passage_evidence "
                    "WHERE project_id=%s AND source_revision=%s ORDER BY ordinal",
                    (project_id, row[1])).fetchall()
                item, _ = _verified_record(conn, row, passages)
                result.append(SourceMetadata(item.project_id, item.source_revision, item.name,
                    item.text_sha256, item.byte_length, item.codepoint_length, item.recorded_at))
            return result

    def resolve_evidence(self, principal, project_id, evidence_id) -> ResolvedEvidence:
        principal, project_id, evidence_id = (principal_id(principal),
            uuid_value(project_id), uuid_value(evidence_id))
        with _transaction(self._factory) as conn:
            row = conn.execute("SELECT s." + _PINNED_SOURCE.replace(",", ",s.") + " FROM mf_app.passage_evidence e "
                "JOIN mf_app.source_revisions s ON s.project_id=e.project_id AND s.source_revision=e.source_revision "
                "JOIN mf_app.projects p ON p.project_id=s.project_id "
                "WHERE p.principal=%s AND e.project_id=%s AND e.evidence_id=%s",
                (principal, project_id, evidence_id)).fetchone()
            if row is None:
                raise NotFound()
            passages = conn.execute("SELECT " + _PASSAGE + " FROM mf_app.passage_evidence "
                "WHERE project_id=%s AND source_revision=%s ORDER BY ordinal",
                (project_id, row[1])).fetchall()
            source, _ = _verified_record(conn, row, passages)
            passage = next((item for item in source.passages if item.evidence_id == evidence_id), None)
            if passage is None:
                raise StorageError()
            return ResolvedEvidence(principal, project_id, source.source_revision, evidence_id,
                source.name, source.text_sha256, source.byte_length, source.codepoint_length,
                source.recorded_at, passage.start, passage.end, "unicode_codepoint",
                passage.excerpt, passage.excerpt_sha256, passage.page)
