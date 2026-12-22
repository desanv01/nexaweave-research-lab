"""Portable source revisions, including the protected binary and location contracts.

The project service authorizes and pins the source scope, creates the fresh target,
and owns the transaction. None of these functions commits or opens a connection.
"""
from datetime import datetime, timezone
from uuid import uuid4, uuid5

from .document import binding_digest, declarations, decode_document
from .pdf import PdfExtraction
from .pdf_ocr import _region, profile
from .research_bundle import canonical, _timestamp
from .source import (
    PassageRecord, _PASSAGE, _PINNED_SOURCE, _insert_original, _read_original_row,
    _validated_binary, _validated_source,
)
from .store import Conflict, StorageError
from .validation import InvalidProject, uuid_value


def _fields(value, keys):
    if type(value) is not dict or set(value) != set(keys.split()):
        raise InvalidProject()


def _pdf_analysis(source, analysis):
    """Check page order, OCR coordinates and codepoint spans without invoking OCR."""
    _fields(analysis, "page_analysis ocr_profile")
    pages = analysis["page_analysis"]
    if (type(pages) is not list or not 1 <= len(pages) <= 100
            or len(canonical(analysis)) > 256 * 1024):
        raise InvalidProject()
    passages = iter(source.passages)
    recognized = False
    end = last_page = 0
    for ordinal, page in enumerate(pages, 1):
        _fields(page, "page rotation layout kind regions")
        kind, regions = page["kind"], page["regions"]
        if (type(page["page"]) is not int or page["page"] != ordinal
                or type(page["rotation"]) is not int or page["rotation"] not in (0, 90, 180, 270)
                or page["layout"] not in ("ordered", "ordinary")
                or kind not in ("text", "mixed", "blank", "image_only")
                or type(regions) is not list or len(regions) > 8
                or bool(regions) != (kind in ("mixed", "image_only"))):
            raise InvalidProject()
        if kind == "blank":
            continue
        passage = next(passages, None)
        if passage is None or passage.page != ordinal or not passage.excerpt.strip():
            raise InvalidProject()
        # Each physical page is joined with two newlines. Empty pages may
        # additionally contribute whitespace but never introduce hidden text.
        gap = source.text[end:passage.start]
        separators = ordinal - max(1, last_page)
        if (passage.start < end or gap.strip() or gap.count("\n\n") < separators
                or (ordinal == last_page + 1 and gap != "\n\n" * separators)):
            raise InvalidProject()
        end, last_page = passage.end, ordinal
        text = passage.excerpt
        previous = 0
        ordinary = []
        for region in regions:
            _fields(region, "box crop start end")
            _region(region)
            start, stop = region["start"], region["end"]
            if (type(start) is not int or type(stop) is not int
                    or not previous <= start < stop <= len(text) or not text[start:stop].strip()):
                raise InvalidProject()
            ordinary.append(text[previous:start])
            previous = stop
            recognized = True
        ordinary.append(text[previous:])
        if regions and bool("".join(ordinary).strip()) != (kind == "mixed"):
            raise InvalidProject()
    tail = source.text[end:]
    if (not last_page or next(passages, None) is not None or tail.strip()
            or tail.count("\n\n") < len(pages) - last_page or (last_page == len(pages) and tail)):
        raise InvalidProject()
    saved = analysis["ocr_profile"]
    if recognized:
        if type(saved) is not dict or canonical(saved) != canonical(profile(saved["language"])):
            raise InvalidProject()
    elif saved is not None:
        raise InvalidProject()


def _document(doc, blobs, origin):
    _fields(doc, "project_id source_revision name text text_sha256 byte_length "
                 "codepoint_length recorded_at passages original")
    revision = uuid_value(doc["source_revision"])
    if (doc["project_id"] != str(origin) or type(doc["source_revision"]) is not str
            or type(doc["byte_length"]) is not int or type(doc["codepoint_length"]) is not int
            or type(doc["passages"]) is not list or len(doc["passages"]) > 100):
        raise InvalidProject()
    _timestamp(doc["recorded_at"])
    recorded = datetime.fromisoformat(doc["recorded_at"])
    if recorded.astimezone(timezone.utc).isoformat() != doc["recorded_at"]:
        raise InvalidProject()
    rows = []
    for passage in doc["passages"]:
        _fields(passage, "evidence_id start end page excerpt excerpt_sha256")
        if type(passage["evidence_id"]) is not str:
            raise InvalidProject()
        rows.append((uuid_value(passage["evidence_id"]), revision, origin, passage["start"],
                     passage["end"], passage["page"], passage["excerpt"], passage["excerpt_sha256"]))
    source = _validated_source(
        (origin, revision, doc["name"], doc["text"], doc["text_sha256"],
         doc["byte_length"], doc["codepoint_length"], recorded), rows)
    if (doc["text_sha256"] != source.text_sha256
            or any(row[-1] != p.excerpt_sha256 for row, p in zip(rows, source.passages, strict=True))):
        raise InvalidProject()
    original = doc["original"]
    if original is not None:
        _fields(original, "path contract_version media_type byte_length sha256 document_map binding_sha256")
        path = f"originals/{revision}"
        if original["path"] != path:
            raise InvalidProject()
        binary = _validated_binary(source, (
            original["contract_version"], original["media_type"], original["byte_length"],
            original["sha256"], blobs[path], original["document_map"], original["binding_sha256"]))
        if binary.sha256 != original["sha256"]:
            raise InvalidProject()
        if binary.contract_version == 2:
            # Independently reconstruct the main body and cells. A newly
            # calculated binding alone would accept a substituted DOCX map.
            if decode_document(binary.media_type, binary.content) != (source.text, binary.media_type, binary.blocks):
                raise InvalidProject()
        elif binary.analysis is not None:
            _pdf_analysis(source, binary.analysis)
    return source


def _validated(docs, blobs, origin_id):
    origin = uuid_value(origin_id)
    if type(docs) is not list or type(blobs) is not dict or len(docs) > 10_000:
        raise InvalidProject()
    sources = []
    seen = {origin}
    expected = set()
    try:
        for doc in docs:
            source = _document(doc, blobs, origin)
            for identifier in (source.source_revision, *(p.evidence_id for p in source.passages)):
                if identifier in seen:
                    raise InvalidProject()
                seen.add(identifier)
            if doc["original"] is not None:
                expected.add(doc["original"]["path"])
            sources.append(source)
        if {key for key in blobs if key.startswith("originals/")} != expected:
            raise InvalidProject()
    except (StorageError, ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError):
        raise InvalidProject() from None
    return sources


def validate_documents(docs, blobs, origin_id):
    """Verify each source, its exact excerpts, and the full originals/ inventory."""
    _validated(docs, blobs, origin_id)


def _revision_rows(conn, sql, params):
    # A regular cursor would buffer every retained text before the first
    # component limit could be checked. Keep this in the caller's transaction.
    with conn.cursor(name="portable_" + uuid4().hex) as cursor:
        cursor.itersize = 8
        cursor.execute(sql + " ORDER BY recorded_at,source_revision LIMIT 10001", params)
        yield from cursor


def export_documents(conn, project_id, selection=None):
    """Read only expressly selected full revisions. An empty list selects none."""
    project = uuid_value(project_id)
    sql = f"SELECT {_PINNED_SOURCE} FROM mf_app.source_revisions WHERE project_id=%s"
    params = (project,)
    if selection is not None:
        if (type(selection) is not list or len(selection) > 10_000
                or any(type(s) is not str for s in selection) or len(set(selection)) != len(selection)):
            raise InvalidProject()
        sql += " AND source_revision = ANY(%s::uuid[])"
        params += ([uuid_value(s) for s in selection],)
    docs, blobs = [], {}
    json_size, original_size = 2, 0
    for row in _revision_rows(conn, sql, params):
        if len(docs) == 10_000:
            raise InvalidProject()
        _, revision, name, text, digest, size, length, recorded, pin, binding = row
        passages = []
        for item in conn.execute(
            f"SELECT {_PASSAGE},ordinal FROM mf_app.passage_evidence "
            "WHERE project_id=%s AND source_revision=%s ORDER BY ordinal", (project, revision),
        ):
            evidence, rev, owner, start, end, page, excerpt, excerpt_digest, ordinal = item
            if (rev, owner, ordinal) != (revision, project, len(passages)):
                raise StorageError()
            passages.append({"evidence_id": str(evidence), "start": start, "end": end, "page": page,
                             "excerpt": excerpt, "excerpt_sha256": excerpt_digest})
        raw = _read_original_row(conn, project, revision)
        original = None
        if raw is not None:
            version, media, binary_size, sha, content, location, stored_binding = raw
            if (sha, stored_binding) != (pin, binding):
                raise StorageError()
            path = f"originals/{revision}"
            original = {"path": path, "contract_version": version, "media_type": media,
                        "byte_length": binary_size, "sha256": sha, "document_map": location,
                        "binding_sha256": binding}
            blobs[path] = content
            original_size += len(content)
        elif pin is not None or binding is not None:
            raise StorageError()
        docs.append({"project_id": str(project), "source_revision": str(revision), "name": name,
                     "text": text, "text_sha256": digest, "byte_length": size, "codepoint_length": length,
                     "recorded_at": recorded.astimezone(timezone.utc).isoformat(),
                     "passages": passages, "original": original})
        json_size += len(canonical(docs[-1])) + int(len(docs) > 1)
        if json_size > 256 * 1024**2 or json_size + original_size >= 1024**3:
            raise InvalidProject()
    if selection is not None and len(docs) != len(selection):
        raise InvalidProject()
    validate_documents(docs, blobs, project)
    return docs, blobs


def _mapped_passages(doc, revision):
    passages, original = doc["passages"], doc["original"]
    if original and original["contract_version"] == 2:
        blocks = original["document_map"]["blocks"]
        mapped = declarations(revision, doc["text"], blocks, group_blocks=True)
        offsets = [(p["start"], p["end"]) for p in passages]
        if offsets != [(p["start"], p["end"]) for p in mapped]:
            if blocks is not None:
                raise InvalidProject()
            mapped = declarations(revision, doc["text"], None, legacy_cuts=True)
            if offsets != [(p["start"], p["end"]) for p in mapped]:
                raise InvalidProject()
        return [p["evidence_id"] for p in mapped]
    if original and passages and all(p["page"] is not None for p in passages):
        pages = tuple({k: p[k] for k in ("start", "end", "page", "excerpt_sha256")} | {"empty": False}
                      for p in passages)
        pdf = PdfExtraction(doc["text"], pages, len(pages), 0)
        if [p["evidence_id"] for p in pdf.declarations(doc["source_revision"])] == [
                p["evidence_id"] for p in passages]:
            return [p["evidence_id"] for p in pdf.declarations(str(revision))]
    return [str(uuid5(revision, "portable-passage-v1:" + p["evidence_id"])) for p in passages]


def document_mapping(docs, target_id):
    """Derive deterministic IDs from validated documents before writing the target."""
    target = uuid_value(target_id)
    mapping = {}
    for doc in docs:
        old = doc["source_revision"]
        revision = uuid5(target, "portable-source-v1:" + old)
        mapping[old] = str(revision)
        for p, new in zip(doc["passages"], _mapped_passages(doc, revision), strict=True):
            mapping[p["evidence_id"]] = new
    if (len(set(mapping.values())) != len(mapping) or set(mapping).intersection(mapping.values())
            or str(target) in mapping or str(target) in mapping.values()):
        raise InvalidProject()
    return mapping


def restore_documents(conn, docs, blobs, origin_id, target_id):
    """Insert a complete validated set in the caller's fresh project transaction."""
    origin, target = uuid_value(origin_id), uuid_value(target_id)
    if origin == target:
        raise InvalidProject()
    sources = _validated(docs, blobs, origin)
    mapping = document_mapping(docs, target)
    if conn.execute("SELECT 1 FROM mf_app.source_revisions WHERE project_id=%s LIMIT 1",
                    (target,)).fetchone() is not None:
        raise Conflict()
    for doc, source in zip(docs, sources, strict=True):
        revision = uuid_value(mapping[doc["source_revision"]])
        conn.execute(
            "INSERT INTO mf_app.source_revisions "
            "(project_id,source_revision,name,retained_text,text_sha256,byte_length,codepoint_length,recorded_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (target, revision, source.name, source.text, source.text_sha256,
             source.byte_length, source.codepoint_length, source.recorded_at))
        passages = []
        for ordinal, p in enumerate(source.passages):
            evidence = uuid_value(mapping[str(p.evidence_id)])
            conn.execute(
                "INSERT INTO mf_app.passage_evidence "
                "(evidence_id,project_id,source_revision,ordinal,start_offset,end_offset,page,excerpt,excerpt_sha256) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (evidence, target, revision, ordinal, p.start, p.end, p.page, p.excerpt, p.excerpt_sha256))
            passages.append(PassageRecord(evidence, revision, target, p.start, p.end, p.page,
                                          p.excerpt, p.excerpt_sha256))
        binary = doc["original"]
        if binary is not None:
            media, location, digest = binary["media_type"], binary["document_map"], binary["sha256"]
            binding = None if location is None else binding_digest(
                target, revision, source.name, source.text_sha256, passages, media, digest, location)
            _insert_original(conn, target, revision, blobs[binary["path"]], digest,
                             media=media, location=location, binding=binding)
    return mapping
