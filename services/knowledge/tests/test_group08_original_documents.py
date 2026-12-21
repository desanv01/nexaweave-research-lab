"""Exact-byte document contract, immutable retries and owned restart checks."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
from threading import Barrier
from uuid import uuid4

import pytest

from nexaweave_knowledge.source_validation import document_input
from nexaweave_storage import Conflict, InvalidProject, NotFound, SourceStore, StorageError, migrate
from nexaweave_storage.document import DOCX, decode_document, declarations
from nexaweave_storage import source as source_module
from test_document_source_integration import _package, _paragraph
from test_source_library_http_integration import _exchange, _host, _seed
from test_source_bridge_postgres import factory


def test_text_boundaries_keep_rows_and_preserve_legacy_coordinates():
    revision = uuid4()
    prefix = "林" * 10920 + "\n"
    fact = "Cancelled 120 seats and approved 15."
    text = prefix + fact + "\n" + "🪑" * 21000
    rows = declarations(revision, text, None, group_blocks=True)
    old = declarations(revision, text, None, group_blocks=True, legacy_cuts=True)
    assert old == declarations(revision, text, None)
    assert rows[0]["end"] == rows[1]["start"] == len(prefix)
    assert old[0]["end"] == old[1]["start"] == len(prefix) + 7
    assert rows[0]["evidence_id"] != old[0]["evidence_id"]
    assert fact in text[rows[1]["start"]:rows[1]["end"]]
    for parts in (rows, old):
        pieces = [text[p["start"]:p["end"]] for p in parts]
        assert "".join(pieces) == text
        assert all(0 < len(piece.encode()) <= 32768 for piece in pieces)


def _word():
    return _package(_paragraph("A😀") + "<w:tbl><w:tr><w:tc>"
        '<w:tcPr><w:gridSpan w:val="2"/><w:vMerge w:val="restart"/></w:tcPr>'
        + _paragraph("总价") + "</w:tc><w:tc><w:p/></w:tc></w:tr><w:tr><w:tc>"
        '<w:tcPr><w:gridSpan w:val="2"/><w:vMerge/></w:tcPr>'
        "<w:p/></w:tc><w:tc>" + _paragraph("€45") + "</w:tc></w:tr></w:tbl>")


def _long_word():
    return _package(_paragraph("汉😀" * 31) * 1023
                    + "<w:tbl><w:tr><w:tc>" + _paragraph("字" * 64) + "</w:tc></w:tr></w:tbl>")


def _payload(raw, media, revision=None):
    return {"schema_version": 2, "format": "docx" if media == DOCX else "text",
        "source_name": "Edition 猫", "source_revision": str(revision or uuid4()),
        "content": base64.b64encode(raw).decode("ascii"), "media_type": media,
        "input_sha256": hashlib.sha256(raw).hexdigest()}


def test_docx_map_is_codepoint_based_and_retains_empty_cells():
    text, media, blocks = decode_document(DOCX, _word())
    assert text == "A😀\n\n总价\t\n\t€45" and media == DOCX
    assert [(b["start"], b["end"]) for b in blocks] == [(0, 2), (4, 6), (7, 7), (8, 8), (9, 12)]
    assert [b["empty"] for b in blocks] == [False, False, True, True, False]
    assert [(b["table"], b["row"], b["cell"], b["grid_span"], b["vertical_merge"])
            for b in blocks[1:]] == [(0, 0, 0, 2, "restart"), (0, 0, 1, 1, None),
                                     (0, 1, 0, 2, "continue"), (0, 1, 1, 1, None)]
    revision = uuid4()
    passages = declarations(revision, text, blocks)
    assert passages == declarations(revision, text, blocks)
    assert [text[p["start"]:p["end"]] for p in passages] == ["A😀", "总价", "€45"]


def test_protected_word_groups_full_blocks_without_changing_legacy_admission():
    revision = uuid4()
    text, _, blocks = decode_document(DOCX, _long_word())
    assert len(text) == 65536 and len(blocks) == 1024
    assert blocks[-1]["kind"] == "table_cell"
    with pytest.raises(ValueError):
        declarations(revision, text, blocks)
    assert declarations(revision, text, blocks[:100], group_blocks=True) == declarations(
        revision, text, blocks[:100])
    passages = declarations(revision, text, blocks, group_blocks=True)
    assert len({p["evidence_id"] for p in passages}) == len(passages) == 8
    assert passages == declarations(revision, text, blocks, group_blocks=True)
    for i, p in enumerate(passages):
        assert p["start"] == blocks[i * 128]["start"]
        assert p["end"] == blocks[i * 128 + 127]["end"]
        assert len(text[p["start"]:p["end"]].encode()) <= 32768


@pytest.mark.parametrize("body", [_paragraph("x" * 8193) * 101,
                                  _paragraph("x") * 100 + _paragraph("😀" * 8193)],
                         ids=["too-many-groups", "oversize-single-block"])
def test_protected_word_keeps_passage_limits(body):
    text, _, blocks = decode_document(DOCX, _package(body))
    with pytest.raises(ValueError):
        declarations(uuid4(), text, blocks, group_blocks=True)


@pytest.mark.parametrize("raw,media", [
    (b"\xef\xbb\xbf", "text/plain"), (b"\xff", "text/markdown"), (b"\0", "text/plain"),
    (b"x" * 1048577, "text/plain"), (b"%PDF-1.4", DOCX), (b"x" * 2097153, DOCX),
    (_package("<w:p><w:drawing/></w:p>"), DOCX), (b"text", "application/pdf"),
], ids=["bom", "bad-utf8", "nul", "oversize-text", "not-docx", "oversize-docx", "drawing", "wrong-media"])
def test_unsupported_before_publication(raw, media):
    with pytest.raises(ValueError):
        decode_document(media, raw)


def test_strict_document_wire_and_boundary():
    raw = b"a" * 1048576
    request = _payload(raw, "text/plain")
    assert document_input(request) == raw
    assert len(declarations(request["source_revision"], raw.decode(), None)) == 32
    for change in ({"media_type": "text/html"}, {"format": "docx"}, {"schema_version": True},
                   {"content": request["content"] + "="}, {"input_sha256": "0" * 64}, {"blocks": []}):
        with pytest.raises(ValueError):
            document_input(dict(request, **change))


@pytest.mark.postgres
def test_simultaneous_retry_does_not_parse_twice_or_replace_history(factory, monkeypatch):
    scope, _, _ = _seed(factory)
    store = SourceStore(factory)
    revision, raw = uuid4(), _word()
    args = ("owner", scope.project_id, revision, "edition")
    entered = Barrier(2)
    decode = source_module.decode_document
    calls = []

    def counted(*values):
        calls.append(True)
        return decode(*values)

    def retain(_):
        entered.wait(timeout=10)
        return store.ingest_document(*args, raw, media_type=DOCX)

    monkeypatch.setattr(source_module, "decode_document", counted)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, other = pool.map(retain, range(2))
    assert first == other == SourceStore(factory).get_original(*args[:3])
    assert store.ingest_document(*args, raw, media_type=DOCX) == first
    with pytest.raises(Conflict):
        store.ingest_document(*args, _package(_paragraph("changed")), media_type=DOCX)
    with pytest.raises(NotFound):
        store.get_original("foreign", scope.project_id, revision)
    assert calls == [True]
    with factory() as conn:
        migrate(conn)
        conn.execute("UPDATE mf_app.source_binaries SET document_map = "
            "jsonb_set(document_map,'{blocks,2,cell}','10') WHERE source_revision=%s", (revision,))
    try:
        with pytest.raises(StorageError):
            store.get_original(*args[:3])
    finally:
        with factory() as conn:
            conn.execute("UPDATE mf_app.source_binaries SET document_map = "
                "jsonb_set(document_map,'{blocks,2,cell}','1') WHERE source_revision=%s", (revision,))
    assert store.get_original(*args[:3]) == first


@pytest.mark.postgres
@pytest.mark.parametrize("kind", ["pdf", "word", "text"])
def test_protected_reads_require_the_pinned_original(factory, kind):
    from contextlib import nullcontext
    from psycopg.errors import CheckViolation

    scope, _, _ = _seed(factory)
    project, revision = scope.project_id, uuid4()
    key = ("owner", project, revision)
    with factory() as conn, conn.transaction(force_rollback=True):
        store = SourceStore(lambda: nullcontext(conn))
        if kind == "pdf":
            original = store.ingest_pdf(*key, "doc", "hello",
                [{"evidence_id": str(uuid4()), "start": 0, "end": 5}], b"%PDF-1.7\nold\n%%EOF")
        elif kind == "word":
            original = store.ingest_document(*key, "doc", _word(), media_type=DOCX)
        else:
            original = store.ingest_document(*key, "doc", b"hello", media_type="text/plain")
        evidence_id = original.source.passages[0].evidence_id
        assert store.resolve_evidence("owner", project, evidence_id).source_revision == revision
        with pytest.raises(CheckViolation), conn.transaction():
            conn.execute("UPDATE mf_app.source_revisions SET original_sha256=NULL, "
                         "original_binding_sha256=NULL WHERE source_revision=%s", (revision,))
        if kind == "pdf":
            # Even internally consistent replacement bytes cannot replace the original.
            raw = b"%PDF-1.7\nnew\n%%EOF"
            conn.execute("UPDATE mf_app.source_binaries SET original_bytes=%s,sha256=%s "
                         "WHERE source_revision=%s", (raw, hashlib.sha256(raw).hexdigest(), revision))
        elif kind == "word":
            conn.execute("UPDATE mf_app.source_binaries SET binding_sha256=%s "
                         "WHERE source_revision=%s", ("0" * 64, revision))
        else:
            conn.execute("DELETE FROM mf_app.source_binaries WHERE source_revision=%s", (revision,))
        with pytest.raises(StorageError):
            store.get_source(*key)
        with pytest.raises(StorageError):
            store.get_sources("owner", project, [revision], validate_record=lambda *_: pytest.fail("exposed"))
        with pytest.raises(StorageError):
            store.resolve_evidence("owner", project, evidence_id)
        with pytest.raises(StorageError):
            store.get_original(*key)
        with pytest.raises(NotFound):
            store.get_source("foreign", project, revision)


@pytest.mark.postgres
def test_no_backfill_and_atomic_failure(factory, monkeypatch):
    scope, _, _ = _seed(factory)
    store = SourceStore(factory)
    old = ("owner", scope.project_id, uuid4())
    store.ingest_text(*old, "edition", "text")
    with pytest.raises(Conflict):
        store.ingest_document(*old, "edition", b"text", media_type="text/plain")
    with pytest.raises(NotFound):
        store.get_original(*old)
    new = ("owner", scope.project_id, uuid4())
    with pytest.raises(InvalidProject):
        store.ingest_document(*new, "edition", b"malformed", media_type=DOCX)
    insert = source_module._insert_original

    def failed(*args, **kwargs):
        insert(*args, **kwargs)
        raise RuntimeError("before commit")

    monkeypatch.setattr(source_module, "_insert_original", failed)
    with pytest.raises(RuntimeError, match="before commit"):
        store.ingest_document(*new, "edition", b"text", media_type="text/plain")
    with pytest.raises(NotFound):
        store.get_source(*new)
    with factory() as conn:
        for table in ("source_binaries", "passage_evidence"):
            assert conn.execute(f"SELECT count(*) FROM mf_app.{table} WHERE source_revision=%s",
                                (new[2],)).fetchone() == (0,)


@pytest.mark.postgres
def test_interrupted_v6_preserves_legacy_pdf_and_text_only_history(factory, monkeypatch):
    import os
    from importlib.resources import files
    from time import monotonic

    from psycopg.conninfo import conninfo_to_dict
    from nexaweave_storage import store as store_module
    from test_postgres_backup_restore import Databases
    from test_source_store_postgres import project

    # The guarded fixture admits the local DSN. Use a separate owned scratch
    # database for the old schema, never downgrade the shared fixture.
    assert not any(key.upper().startswith("PG") for key in os.environ)
    databases = Databases(conninfo_to_dict(os.environ["PROJECT_STORE_POSTGRES_TEST_DSN"]), monotonic() + 60)
    try:
        owned = databases.create("nw_w82_migration_" + uuid4().hex)
        databases.empty(owned)
        connect = databases.factory(owned)
        catalog = store_module._catalog
        with connect() as conn:
            for version, filename in enumerate((
                "0001_project_revisions.sql", "0002_source_evidence.sql", "0003_research_imports.sql",
                "0004_source_binaries.sql", "0005_legacy_reports.sql",
            ), start=1):
                sql = files("nexaweave_storage").joinpath("migrations", filename).read_text("utf-8")
                conn.execute(sql)
                conn.execute("INSERT INTO mf_app.schema_migrations VALUES (%s,%s,%s)",
                             (version, hashlib.sha256(sql.encode()).hexdigest(), catalog(conn)))
            before = catalog(conn)
        project_id, revision, legacy = project(connect), uuid4(), uuid4()
        store = SourceStore(connect)
        text = store.ingest_text("owner", project_id, legacy, "old", "A😀\r\n")
        pdf = store.ingest_text("owner", project_id, revision, "old.pdf", "original PDF")
        raw = b"%PDF-1.7\nlegacy\n%%EOF"
        with connect() as conn:
            conn.execute("INSERT INTO mf_app.source_binaries VALUES (%s,%s,1,'application/pdf',%s,%s,%s)",
                         (project_id, revision, len(raw), hashlib.sha256(raw).hexdigest(), raw))

        def interrupt_after_ddl(connection):
            current = catalog(connection)
            if current != before:
                raise RuntimeError("interrupted before migration receipt")
            return current

        with monkeypatch.context() as patch:
            patch.setattr(store_module, "_catalog", interrupt_after_ddl)
            with pytest.raises(RuntimeError, match="before migration receipt"):
                with connect() as conn:
                    migrate(conn)
        with connect() as conn:
            assert catalog(conn) == before
            assert conn.execute("SELECT max(version) FROM mf_app.schema_migrations").fetchone() == (5,)
            migrate(conn)
        with connect() as conn:
            migrate(conn)
            assert conn.execute(
                "SELECT version FROM mf_app.schema_migrations ORDER BY version"
            ).fetchall() == [(1,), (2,), (3,), (4,), (5,), (6,), (7,), (8,)]
            assert conn.execute("SELECT count(*) FROM mf_app.source_binaries").fetchone() == (1,)
        assert store.get_source("owner", project_id, legacy) == text
        with pytest.raises(NotFound):
            store.get_original("owner", project_id, legacy)
        original = store.get_original("owner", project_id, revision)
        assert original.content == raw and original.source == pdf and original.contract_version == 1
        assert original.analysis is original.blocks is None
        with connect() as conn:
            conn.execute("DELETE FROM mf_app.source_binaries WHERE source_revision=%s", (revision,))
        with pytest.raises(StorageError):
            store.get_source("owner", project_id, revision)
        assert store.get_source("owner", project_id, legacy) == text
    finally:
        failures = databases.cleanup()
        assert not failures, failures


@pytest.mark.postgres
def test_installed_document_upload_restart_and_exact_download(factory, tmp_path):
    scope, display, _ = _seed(factory)
    files = [(b"\xef\xbb\xbfline 1\r\nline 2", "text/plain"),
             ("# 价格\r\n\n* 😀".encode(), "text/markdown"), (_word(), DOCX), (_long_word(), DOCX)]
    retained = []
    route = "/api/source/retain-original/" + display
    with _host(tmp_path, scope, display) as (port, token, _):
        for raw, media in files:
            request = _payload(raw, media)
            status, _, reply = _exchange(port, "POST", route, request, token=token)
            assert status == 200
            data = reply["data"]
            assert "text" not in data and data["binary_retained"] is True
            assert data["binary"]["byte_length"] == len(raw)
            assert data["binary"]["media_type"] == media
            assert data["binary"]["sha256"] == hashlib.sha256(raw).hexdigest()
            assert data["extraction"]["blocks_persisted"] is (media == DOCX)
            retained.append((raw, data))
            if media == "text/plain":
                changed = _payload(raw[3:], media, request["source_revision"])
                assert _exchange(port, "POST", route, changed, token=token)[0] == 409
    restart = tmp_path / "restart"
    restart.mkdir()
    with _host(restart, scope, display) as (port, token, _):
        for raw, data in retained:
            suffix = display + "/" + data["source"]["source_revision"]
            for endpoint in ("original-metadata", "original"):
                path = f"/api/source/{endpoint}/{suffix}"
                assert _exchange(port, "GET", path, token="wrong")[0] == 401
                status, headers, reply = _exchange(port, "GET", path, token=token)
                assert status == 200 and headers["Cache-Control"] == "no-store"
                read = reply["data"]
                assert read["binary"] == data["binary"] and read["source"] == data["source"]
                if endpoint == "original":
                    assert base64.b64decode(read["content_base64"], validate=True) == raw
                else:
                    assert "content_base64" not in read
                if data["binary"]["media_type"] == DOCX:
                    assert read["blocks"] == data["extraction"]["blocks"]
                else:
                    assert "blocks" not in read
