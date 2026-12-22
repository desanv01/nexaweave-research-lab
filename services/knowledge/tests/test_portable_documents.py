"""Document integrity, remapping and fresh-store transaction tests."""
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import pytest

from nexaweave_storage import Conflict, InvalidProject, NotFound, ProjectStore, SourceStore
from nexaweave_storage.document import DOCX, binding_digest, declarations
from nexaweave_storage.pdf_ocr import profile
from nexaweave_storage.portable_documents import (
    document_mapping, export_documents, restore_documents, validate_documents,
)
from test_document_source_integration import _package, _paragraph
from test_project_store import snapshot
from test_project_store_postgres import factory


def _text_document(origin, *, legacy=False):
    revision = uuid4()
    text = "東" * 10920 + "\nEvening 32 😀\r\n"
    digest = sha256(text.encode()).hexdigest()
    raw = b"\xef\xbb\xbf" + text.encode()
    location = {"version": 1, "blocks": None}
    passages = declarations(revision, text, None, group_blocks=True, legacy_cuts=legacy)
    for p in passages:
        excerpt = text[p["start"]:p["end"]]
        p.update(page=None, excerpt=excerpt, excerpt_sha256=sha256(excerpt.encode()).hexdigest())
    path = f"originals/{revision}"
    sha = sha256(raw).hexdigest()
    binding = binding_digest(origin, revision, "East", digest,
                             [SimpleNamespace(**p) for p in passages], "text/plain", sha, location)
    doc = {"project_id": str(origin), "source_revision": str(revision), "name": "East",
           "text": text, "text_sha256": digest, "byte_length": len(text.encode()),
           "codepoint_length": len(text), "recorded_at": "2026-06-12T00:00:00+00:00", "passages": passages,
           "original": {"path": path, "contract_version": 2, "media_type": "text/plain",
                        "sha256": sha, "byte_length": len(raw),
                        "document_map": location, "binding_sha256": binding}}
    return doc, {path: raw}


@pytest.mark.parametrize("legacy", [True, False])
def test_rederive_target_passages_without_recutting_text(legacy):
    origin, target = uuid4(), uuid4()
    doc, blobs = _text_document(origin, legacy=legacy)
    validate_documents([doc], blobs, origin)
    mapping = document_mapping([doc], target)
    assert mapping == document_mapping([doc], target)
    assert mapping != document_mapping([doc], uuid4())
    assert not set(mapping).intersection(mapping.values())
    expected = declarations(mapping[doc["source_revision"]], doc["text"], None,
                            group_blocks=True, legacy_cuts=legacy)
    assert [mapping[p["evidence_id"]] for p in doc["passages"]] == [p["evidence_id"] for p in expected]


def test_fail_before_any_insert_on_bad_scope_or_binding():
    origin, target = uuid4(), uuid4()
    doc, blobs = _text_document(origin)
    for change in (
        lambda d: d.update(project_id=str(target)),
        lambda d: d.update(recorded_at="2026-06-12"),
        lambda d: d.update(text=d["text"][:-1]),
        lambda d: d.update(text_sha256=d["text_sha256"] + " "),
        lambda d: d["passages"][0].update(start=False),
        lambda d: d["passages"][0].update(excerpt="wrong"),
        lambda d: d["passages"][1].update(evidence_id=d["passages"][0]["evidence_id"]),
        lambda d: d["original"].update(binding_sha256=None),
        lambda d: d["original"].update(path="../outside"),
        lambda d: d["original"].update(contract_version=True),
    ):
        altered = deepcopy(doc)
        change(altered)
        with pytest.raises(InvalidProject):
            restore_documents(None, [altered], blobs, origin, target)
    for invalid in ({}, {**blobs, "originals/extra": b"x"}, {doc["original"]["path"]: b"wrong"}):
        with pytest.raises(InvalidProject):
            validate_documents([doc], invalid, origin)
    with pytest.raises(InvalidProject):
        validate_documents([doc, doc], blobs, origin)


def _analysis():
    return {"ocr_profile": profile("eng"), "page_analysis": [
        {"page": 1, "kind": "blank", "layout": "ordinary", "rotation": 0, "regions": []},
        {"page": 2, "kind": "mixed", "layout": "ordered", "rotation": 90,
         "regions": [{"box": [8, 10, 100, 30], "crop": [0, 0, 80, 20], "start": 5, "end": 7}]},
    ]}


@pytest.mark.postgres
def test_multisource_isolation_interrupt_rollback_cold_read_and_reexport(factory):
    origin, target = uuid4(), uuid4()
    for owner, project in (("owner", origin), ("receiver", target)):
        ProjectStore(factory).create(owner, uuid4(), project, "proj_1", snapshot())
    store = SourceStore(factory)
    docx = _package(_paragraph("East 😀") + "<w:tbl><w:tr><w:tc>" + _paragraph("32")
                    + "</w:tc><w:tc><w:p/></w:tc></w:tr></w:tbl>")
    word = store.ingest_document("owner", origin, uuid4(), "table.docx", docx, media_type=DOCX)
    txt = store.ingest_document("owner", origin, uuid4(), "announcement.txt",
                                b"\xef\xbb\xbf40\r\n", media_type="text/plain")
    store.ingest_document("owner", origin, uuid4(), "private.md", b"canary", media_type="text/markdown")
    pdf = store.ingest_pdf("owner", origin, uuid4(), "corrected.pdf", "\n\nEast 32",
                           [{"evidence_id": str(uuid4()), "start": 2, "end": 9, "page": 2}],
                           b"%PDF-1.4\n% synthetic storage fixture\n%%EOF\n", analysis=_analysis())
    store.ingest_text("owner", origin, uuid4(), "older", "No binary")
    with factory() as conn:
        docs, blobs = export_documents(conn, origin)
        assert len(docs) == 5 and len(blobs) == 4
        selected = [str(s.source.source_revision) for s in (word, txt, pdf)]
        limited, allowed = export_documents(conn, origin, selected)
        assert len(limited) == len(allowed) == 3
        assert all("canary" not in d["text"] for d in limited)
        assert export_documents(conn, origin, []) == ([], {})
        with pytest.raises(InvalidProject):
            export_documents(conn, origin, [str(uuid4())])
        with pytest.raises(InvalidProject):
            export_documents(conn, origin, selected * 2)
    # Stop after writes, before the caller can publish or commit.
    with pytest.raises(InterruptedError):
        with factory() as conn:
            restore_documents(conn, docs, blobs, origin, target)
            raise InterruptedError()
    with factory() as conn:
        assert export_documents(conn, target) == ([], {})
        mapping = restore_documents(conn, docs, blobs, origin, target)
        assert mapping == document_mapping(docs, target)
    with factory() as conn:
        second, restored = export_documents(conn, target)
        assert len(second) == 5 and sorted(restored.values()) == sorted(blobs.values())
        with pytest.raises(Conflict):
            restore_documents(conn, docs, blobs, origin, target)
    cold = SourceStore(factory)
    for saved in (word, txt, pdf):
        revision = mapping[str(saved.source.source_revision)]
        copy = cold.get_original("receiver", target, revision)
        assert (copy.content, copy.blocks, copy.analysis) == (saved.content, saved.blocks, saved.analysis)
        assert copy.source.recorded_at == saved.source.recorded_at
        for p in saved.source.passages:
            evidence = mapping[str(p.evidence_id)]
            resolved = cold.resolve_evidence("receiver", target, evidence)
            assert str(resolved.source_revision) == revision
            assert (resolved.start, resolved.end, resolved.excerpt, resolved.declared_page) == (
                p.start, p.end, p.excerpt, p.page)
            with pytest.raises(NotFound):
                cold.resolve_evidence("owner", target, evidence)
    # A package author can recalculate outer hashes. Recheck the OCR map itself.
    altered = deepcopy(docs)
    d = next(d for d in altered if d["name"] == "corrected.pdf")
    binary = d["original"]
    binary["document_map"]["analysis"]["page_analysis"][1]["regions"][0]["end"] = 8
    binary["binding_sha256"] = binding_digest(origin, d["source_revision"], d["name"], d["text_sha256"],
        pdf.source.passages, binary["media_type"], binary["sha256"], binary["document_map"])
    with pytest.raises(InvalidProject):
        validate_documents(altered, blobs, origin)
