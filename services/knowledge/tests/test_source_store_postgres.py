"""Disposable PostgreSQL qualification for source revision and evidence flow."""

import hashlib
import json
import os
from importlib.resources import files
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb

from nexaweave_storage import (Conflict, MigrationMismatch, NotFound, ProjectStore,
                              SourceStore, StorageError, migrate)
from nexaweave_storage.__main__ import main as cli_main
from nexaweave_storage.store import _catalog
from nexaweave_storage.validation import canonical_payload
import nexaweave_storage.store as store_module
from test_project_store import snapshot

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def factory():
    if os.getenv("PROJECT_STORE_POSTGRES_INTEGRATION") != "1":
        pytest.skip("disposable PostgreSQL integration disabled")
    dsn = os.getenv("PROJECT_STORE_POSTGRES_TEST_DSN")
    if not dsn or any(os.getenv(key) for key in ("PGHOST", "PGHOSTADDR", "PGPORT", "PGDATABASE", "PGUSER", "PGPASSWORD", "PGSERVICE", "PGSERVICEFILE", "PGPASSFILE")):
        pytest.fail("approved fixture DSN required")
    settings = conninfo_to_dict(dsn)
    if (settings.get("host") != "127.0.0.1" or settings.get("port") != "15432"
            or settings.get("dbname") != "mirofish_operations_test"
            or settings.get("user") != "mirofish_fixture" or not settings.get("password")
            or set(settings) - {"host", "port", "dbname", "user", "password", "connect_timeout"}):
        pytest.fail("not the approved disposable fixture")
    def connect():
        return psycopg.connect(dsn, connect_timeout=3)
    with connect() as connection:
        migrate(connection)
        migrate(connection)
    return connect


def project(factory, principal="owner"):
    project_id = uuid4()
    ProjectStore(factory).create(principal, uuid4(), project_id, "proj_1", snapshot())
    return project_id


def test_source_restart_idempotence_resolution_and_isolation(factory):
    project_id, revision, evidence = project(factory), uuid4(), uuid4()
    text = "\ufeffA😀\r\n猫"
    declaration = [{"evidence_id": str(evidence), "start": 2, "end": 6, "page": 3}]
    store = SourceStore(factory)
    first = store.ingest_text("owner", project_id, revision, "upload", text, declaration)
    assert store.ingest_text("owner", project_id, revision, "upload", text, declaration) == first
    assert SourceStore(factory).get_source("owner", project_id, revision) == first
    assert len(store.list_sources("owner", project_id)) == 1
    resolved = store.resolve_evidence("owner", project_id, evidence)
    assert resolved.excerpt == "😀\r\n猫" and resolved.offset_unit == "unicode_codepoint"
    assert resolved.source_sha256 == hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert resolved.declared_page == 3 and resolved.source_recorded_at == first.recorded_at
    with pytest.raises(NotFound):
        store.get_source("other", project_id, revision)
    with pytest.raises(NotFound):
        store.resolve_evidence("other", project_id, evidence)
    with pytest.raises(NotFound):
        store.resolve_evidence("owner", project(factory), evidence)
    with pytest.raises(NotFound):
        store.list_sources("other", project_id)
    with pytest.raises(Conflict):
        store.ingest_text("owner", project_id, revision, "changed", text, declaration)
    with pytest.raises(Conflict):
        store.ingest_text("owner", project_id, revision, "upload", text, [])
    with pytest.raises(Conflict):
        store.ingest_text("owner", project(factory), uuid4(), "other", "text",
                          [{"evidence_id": str(evidence), "start": 0, "end": 1}])


def test_atomic_failed_passage_and_concurrent_revision_conflict(factory):
    owner_project = project(factory)
    revision, evidence = uuid4(), uuid4()
    SourceStore(factory).ingest_text("owner", owner_project, uuid4(), "seed", "X",
        [{"evidence_id": str(evidence), "start": 0, "end": 1}])
    with pytest.raises(Conflict):
        SourceStore(factory).ingest_text("owner", owner_project, revision, "new", "Y",
            [{"evidence_id": str(evidence), "start": 0, "end": 1}])
    with pytest.raises(NotFound):
        SourceStore(factory).get_source("owner", owner_project, revision)
    barrier = Barrier(2)
    race_revision = uuid4()
    def ingest(name):
        barrier.wait(timeout=5)
        return SourceStore(factory).ingest_text("owner", owner_project, race_revision, name, "same")
    winners, conflicts = [], 0
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(ingest, name) for name in ("A", "B")]
        for future in futures:
            try:
                winners.append(future.result(timeout=10))
            except Conflict:
                conflicts += 1
    assert len(winners) == conflicts == 1
    assert SourceStore(factory).get_source("owner", owner_project, race_revision) == winners[0]


def test_stored_corruption_denied(factory):
    owner_project, revision, evidence = project(factory), uuid4(), uuid4()
    SourceStore(factory).ingest_text("owner", owner_project, revision, "name", "猫 A",
        [{"evidence_id": str(evidence), "start": 0, "end": 1}])
    with factory() as conn:
        conn.execute("UPDATE mf_app.passage_evidence SET excerpt='wrong' WHERE evidence_id=%s", (evidence,))
    try:
        with pytest.raises(StorageError):
            SourceStore(factory).resolve_evidence("owner", owner_project, evidence)
    finally:
        with factory() as conn:
            conn.execute("UPDATE mf_app.passage_evidence SET excerpt='猫' WHERE evidence_id=%s", (evidence,))


def test_v1_upgrade_preserves_rows_and_rolls_back_failed_v2(factory, monkeypatch):
    # Only the disposable fixture is touched. The outer transaction always rolls back.
    class RollbackFixture(Exception):
        pass
    with factory() as conn:
        with pytest.raises(RollbackFixture):
            with conn.transaction():
                conn.execute("DROP SCHEMA mf_app CASCADE")
                sql1 = files("nexaweave_storage").joinpath("migrations", "0001_project_revisions.sql").read_text("utf-8")
                conn.execute(sql1)
                conn.execute("INSERT INTO mf_app.schema_migrations VALUES (1,%s,%s)",
                             (hashlib.sha256(sql1.encode("utf-8")).hexdigest(), _catalog(conn)))
                owner_project, workspace = uuid4(), uuid4()
                snap, evidence, digest = canonical_payload(snapshot(), [], "proj_1")
                conn.execute("INSERT INTO mf_app.projects (project_id,principal,workspace_id,display_id,current_revision) VALUES (%s,'owner',%s,'proj_1',1)",
                             (owner_project, workspace))
                conn.execute("INSERT INTO mf_app.project_revisions (project_id,revision,snapshot,evidence,digest) VALUES (%s,1,%s,%s,%s)",
                             (owner_project, Jsonb(snap), Jsonb(evidence), digest))
                original_catalog = store_module._catalog
                def fail_after_ddl(connection):
                    if connection.execute("SELECT to_regclass('mf_app.source_revisions')").fetchone()[0] is not None:
                        raise MigrationMismatch()
                    return original_catalog(connection)
                monkeypatch.setattr(store_module, "_catalog", fail_after_ddl)
                with pytest.raises(MigrationMismatch):
                    migrate(conn)
                monkeypatch.setattr(store_module, "_catalog", original_catalog)
                assert conn.execute("SELECT to_regclass('mf_app.source_revisions')").fetchone()[0] is None
                assert conn.execute("SELECT version FROM mf_app.schema_migrations").fetchall() == [(1,)]
                migrate(conn)
                migrate(conn)
                assert conn.execute("SELECT version FROM mf_app.schema_migrations ORDER BY version").fetchall() == [(1,), (2,), (3,), (4,), (5,), (6,), (7,), (8,)]
                assert conn.execute("SELECT count(*) FROM mf_app.projects WHERE project_id=%s", (owner_project,)).fetchone()[0] == 1
                conn.execute("ALTER TABLE mf_app.source_revisions ADD COLUMN rogue integer")
                with pytest.raises(MigrationMismatch):
                    migrate(conn)
                raise RollbackFixture()


def test_fresh_v4_install_and_sql_checksum_denial(factory):
    class RollbackFixture(Exception):
        pass
    with factory() as conn:
        with pytest.raises(RollbackFixture):
            with conn.transaction():
                conn.execute("DROP SCHEMA mf_app CASCADE")
                migrate(conn)
                assert conn.execute("SELECT version FROM mf_app.schema_migrations ORDER BY version").fetchall() == [(1,), (2,), (3,), (4,), (5,), (6,), (7,), (8,)]
                assert conn.execute("SELECT to_regclass('mf_app.passage_evidence')").fetchone()[0] is not None
                assert conn.execute("""
                    SELECT fk.confdeltype = 'r'
                    FROM pg_catalog.pg_constraint AS fk
                    JOIN pg_catalog.pg_attribute AS source_column
                      ON source_column.attrelid = fk.conrelid AND source_column.attname = 'project_id'
                    JOIN pg_catalog.pg_attribute AS project_column
                      ON project_column.attrelid = fk.confrelid AND project_column.attname = 'project_id'
                    WHERE fk.contype = 'f'
                      AND fk.conrelid = 'mf_app.legacy_reports'::regclass
                      AND fk.confrelid = 'mf_app.projects'::regclass
                      AND fk.conkey = ARRAY[source_column.attnum]
                      AND fk.confkey = ARRAY[project_column.attnum]
                """).fetchall() == [(True,)]
                conn.execute("UPDATE mf_app.schema_migrations SET sql_sha256=%s WHERE version=1", ("0" * 64,))
                with pytest.raises(MigrationMismatch):
                    migrate(conn)
                raise RollbackFixture()


def test_v3_catalog_upgrades_additively_to_v4_without_rewriting_sources(factory, monkeypatch):
    from time import monotonic
    from test_postgres_backup_restore import Databases

    # The existing factory admits the disposable DSN. This case never resets
    # its shared database. Databases also pins the scratch database's OID.
    assert not any(key.upper().startswith("PG") for key in os.environ)
    settings = conninfo_to_dict(os.environ["PROJECT_STORE_POSTGRES_TEST_DSN"])
    databases = Databases(settings, monotonic() + 60)
    table = "SELECT to_regclass('mf_app.source_binaries')"
    ledger = "SELECT version,sql_sha256,catalog_sha256 FROM mf_app.schema_migrations ORDER BY version"
    retained = (
        "SELECT source_revision,project_id,name,convert_to(retained_text,'UTF8'),"
        "text_sha256,byte_length,codepoint_length,recorded_at FROM mf_app.source_revisions"
    )
    project_rows = "SELECT project_id,principal,workspace_id,display_id,current_revision FROM mf_app.projects"
    revision_rows = "SELECT project_id,revision,snapshot,evidence,digest FROM mf_app.project_revisions"

    try:
        owned = databases.create("nw_w82_migration_" + uuid4().hex)
        databases.empty(owned)
        connect_owned = databases.factory(owned)
        name, oid = owned["name"], owned["oid"]
        with connect_owned() as conn:
            for version, filename in ((1, "0001_project_revisions.sql"),
                                      (2, "0002_source_evidence.sql"),
                                      (3, "0003_research_imports.sql")):
                ddl = files("nexaweave_storage").joinpath("migrations", filename).read_text("utf-8")
                conn.execute(ddl)
                conn.execute("INSERT INTO mf_app.schema_migrations VALUES (%s,%s,%s)",
                             (version, hashlib.sha256(ddl.encode("utf-8")).hexdigest(), _catalog(conn)))
            owner_project, revision, workspace = uuid4(), uuid4(), uuid4()
            snap, evidence, digest = canonical_payload(snapshot(), [], "proj_1")
            conn.execute("INSERT INTO mf_app.projects (project_id,principal,workspace_id,display_id,current_revision) VALUES (%s,'owner',%s,'proj_1',1)",
                         (owner_project, workspace))
            conn.execute("INSERT INTO mf_app.project_revisions (project_id,revision,snapshot,evidence,digest) VALUES (%s,1,%s,%s,%s)",
                         (owner_project, Jsonb(snap), Jsonb(evidence), digest))
            text = "\ufefflegacy 猫😀\r\n"
            raw = text.encode("utf-8")
            source_digest = hashlib.sha256(raw).hexdigest()
            conn.execute("INSERT INTO mf_app.source_revisions (source_revision,project_id,name,retained_text,text_sha256,byte_length,codepoint_length) VALUES (%s,%s,'old.pdf',%s,%s,%s,%s)",
                         (revision, owner_project, text, source_digest, len(raw), len(text)))
            # Observation 1: committed v3 state, before any interruption.
            before_catalog = _catalog(conn)
            before_ledger = conn.execute(ledger).fetchall()
            assert [row[0] for row in before_ledger] == [1, 2, 3]
            assert before_ledger[-1][2] == before_catalog
            before_project = conn.execute(project_rows).fetchall()
            before_revisions = conn.execute(revision_rows).fetchall()
            before_source = conn.execute(retained).fetchall()
            assert len(before_source) == 1 and before_source[0][:-1] == (
                revision, owner_project, "old.pdf", raw, source_digest, len(raw), len(text),
            )
        # The v3 ledger, catalog, project and source are now committed.

        with connect_owned() as migrating, connect_owned() as control:
            migrating.autocommit = True
            control.autocommit = True
            control.execute("SET statement_timeout = '4s'")
            target = migrating.execute(
                "SELECT pid,backend_start FROM pg_catalog.pg_stat_activity "
                "WHERE pid=pg_catalog.pg_backend_pid() AND datid=%s AND datname=%s "
                "AND usename='mirofish_fixture' AND backend_type='client backend'", (oid, name),
            ).fetchone()
            assert target is not None
            pid, started = target
            assert pid == migrating.info.backend_pid and pid > 0 and pid != control.info.backend_pid
            assert started is not None
            session_filter = """
                FROM pg_catalog.pg_stat_activity AS a
                JOIN pg_catalog.pg_database AS d ON d.oid=a.datid
                JOIN pg_catalog.pg_roles AS r ON r.oid=a.usesysid AND r.oid=d.datdba
                WHERE a.pid=%s AND a.backend_start=%s AND a.pid<>pg_catalog.pg_backend_pid()
                  AND a.datid=%s AND a.datname=%s AND a.datname=d.datname
                  AND d.datname=current_database() AND a.usename=r.rolname
                  AND r.rolname='mirofish_fixture' AND current_user=r.rolname AND session_user=r.rolname
                  AND a.backend_type='client backend' AND a.state='idle in transaction'
            """
            identity = (pid, started, oid, name)
            terminated = False

            def interrupt_after_v4_ddl(connection):
                nonlocal terminated
                assert connection is migrating
                visible = connection.execute(table).fetchone()
                assert visible is not None
                if visible == (None,):
                    return _catalog(connection)
                assert not terminated and connection.execute(ledger).fetchall() == before_ledger
                assert control.execute(table).fetchone() == (None,)
                assert control.execute(ledger).fetchall() == before_ledger
                assert control.execute("SELECT a.pid,a.backend_start " + session_filter,
                                       identity).fetchall() == [target]
                # Repeat every identity predicate in the only signal statement.
                outcome = control.execute("SELECT pg_catalog.pg_terminate_backend(a.pid,2000) "
                                          + session_filter, identity).fetchall()
                assert outcome == [(True,)]
                terminated = True
                assert control.execute("SELECT 1 FROM pg_catalog.pg_stat_activity WHERE pid=%s AND backend_start=%s",
                                       target).fetchone() is None
                # Let the installed migration observe the real connection loss.
                return _catalog(connection)

            with monkeypatch.context() as patch:
                patch.setattr(store_module, "_catalog", interrupt_after_v4_ddl)
                with pytest.raises(MigrationMismatch):
                    migrate(migrating)
            assert terminated and migrating.broken

        # Observation 2: the interrupted v4 DDL and marker rolled back; the
        # committed v3 ledger, catalog, project, revisions and source survive
        # on a new connection.
        with connect_owned() as reopened:
            reopened.autocommit = True
            assert reopened.execute(table).fetchone() == (None,)
            assert _catalog(reopened) == before_catalog
            assert reopened.execute(ledger).fetchall() == before_ledger
            assert reopened.execute(project_rows).fetchall() == before_project
            assert reopened.execute(revision_rows).fetchall() == before_revisions
            assert reopened.execute(retained).fetchall() == before_source

            # Observation 3: v4 retry succeeds and v5 follows; retained v3 rows
            # are untouched and a second migrate() accepts the same state.
            migrate(reopened)
            upgraded = reopened.execute(ledger).fetchall()
            assert [row[0] for row in upgraded] == [1, 2, 3, 4, 5, 6, 7, 8]
            assert upgraded[:3] == before_ledger
            v4_ddl = files("nexaweave_storage").joinpath("migrations", "0004_source_binaries.sql").read_text("utf-8")
            assert upgraded[3][:2] == (4, hashlib.sha256(v4_ddl.encode("utf-8")).hexdigest())
            assert upgraded[3][2] != before_catalog
            assert _catalog(reopened) == upgraded[-1][2]
            assert reopened.execute("SELECT count(*) FROM mf_app.source_binaries").fetchone() == (0,)
            assert reopened.execute(retained).fetchall() == before_source
            assert reopened.execute(project_rows).fetchall() == before_project
            assert reopened.execute(revision_rows).fetchall() == before_revisions
            migrate(reopened)
            assert reopened.execute(ledger).fetchall() == upgraded
            assert _catalog(reopened) == upgraded[-1][2]
            assert reopened.execute(project_rows).fetchall() == before_project
            assert reopened.execute(revision_rows).fetchall() == before_revisions
            assert reopened.execute(retained).fetchall() == before_source
            assert reopened.execute("SELECT count(*) FROM mf_app.source_binaries").fetchone() == (0,)
    finally:
        failures = databases.cleanup()
        assert not failures, failures


def test_cli_unicode_import_resolve_and_exclusive_output(factory, tmp_path, monkeypatch, capsys):
    owner_project, revision, evidence = project(factory), uuid4(), uuid4()
    monkeypatch.setenv("NEXAWEAVE_APPSTORE_DSN", os.environ["PROJECT_STORE_POSTGRES_TEST_DSN"])
    text_path = tmp_path / "source.txt"
    text_path.write_bytes("A😀猫\r\n".encode("utf-8"))
    passages_path = tmp_path / "passages.json"
    passages_path.write_text(json.dumps([{"evidence_id": str(evidence), "start": 1,
                                          "end": 3, "page": 9}]), encoding="utf-8")
    common = ["--principal", "owner", "--project-id", str(owner_project)]
    assert cli_main(["import-source", *common, "--source-revision", str(revision),
                     "--name", "extract", "--input", str(text_path),
                     "--passages", str(passages_path)]) == 0
    imported = json.loads(capsys.readouterr().out)
    assert imported["passages"][0]["excerpt"] == "😀猫"
    assert cli_main(["resolve-evidence", *common, "--evidence-id", str(evidence)]) == 0
    citation = json.loads(capsys.readouterr().out)
    assert citation["excerpt"] == "😀猫" and citation["start"] == 1 and citation["end"] == 3
    assert citation["original_document_verified"] is False
    output = tmp_path / "citation.json"
    assert cli_main(["resolve-evidence", *common, "--evidence-id", str(evidence),
                     "--output", str(output)]) == 0
    original = output.read_bytes()
    assert cli_main(["resolve-evidence", *common, "--evidence-id", str(evidence),
                     "--output", str(output)]) == 2
    assert output.read_bytes() == original
    assert capsys.readouterr().err == "storage_error\n"


def test_owned_legacy_report_cli_export_and_reregister(factory, tmp_path, monkeypatch, capsys):
    from zipfile import ZIP_STORED, ZipFile

    from nexaweave_execution.operator_bootstrap import main as operator_main

    dsn = os.environ["PROJECT_STORE_POSTGRES_TEST_DSN"]
    pg = conninfo_to_dict(dsn)
    monkeypatch.setenv("NEXAWEAVE_APPSTORE_DSN", dsn)
    authority = ["--database", pg["dbname"], "--owner-role", pg["user"]]
    owner = "owner"
    workspace, origin, target = uuid4(), uuid4(), uuid4()
    projects = ProjectStore(factory)
    projects.create(owner, workspace, origin, "proj_legacy_origin", dict(snapshot(), project_id="proj_legacy_origin"))
    projects.create(owner, workspace, target, "proj_legacy_target", dict(snapshot(), project_id="proj_legacy_target"))
    report = "report_legacy_exact"
    markdown = "# 原本 😀\r\n\r\nLine two 雪.\r\n".encode("utf-8")
    meta = (json.dumps(dict(
        report_id=report, simulation_id="sim_legacy_fixture", graph_id="historical_graph",
        simulation_requirement="Preserved requirement 猫", status="completed", outline=None,
        markdown_content=markdown.decode("utf-8").replace("\r\n", "\n"),
        created_at="2026-01-01T00:00:00", completed_at="2026-01-01T00:01:00", error=None,
    ), ensure_ascii=False, indent=2).replace("\n", "\r\n") + "\r\n").encode("utf-8")
    originals = {"meta.json": meta, "full_report.md": markdown}
    digest = hashlib.sha256
    component_pins = {"meta_sha256": digest(meta).hexdigest(), "markdown_sha256": digest(markdown).hexdigest()}

    def operation(command, project_id, *args, principal=owner):
        return operator_main([command, *authority, "--principal", principal, "--workspace-id", str(workspace),
                              "--project-id", str(project_id), "--legacy-report-id", report, *args])

    source = tmp_path / "original"
    source.mkdir()
    for name, content in originals.items():
        (source / name).write_bytes(content)
    assert operation("register-legacy-report", origin, "--input-dir", str(source)) == 0
    registered = capsys.readouterr()
    assert registered.err == ""
    assert json.loads(registered.out) == {
        "schema_version": 1, "status": "registered", "legacy_report_id": report, **component_pins,
    }

    output = tmp_path / "legacy-report.zip"
    assert operation("export-legacy-report", origin, "--output", str(output)) == 0
    exported = capsys.readouterr()
    raw = output.read_bytes()
    assert exported.err == "" and json.loads(exported.out) == {
        "schema_version": 1, "status": "exported", "legacy_report_id": report,
        "archive_sha256": digest(raw).hexdigest(), **component_pins,
    }
    recovered = tmp_path / "recovered"
    recovered.mkdir()
    with ZipFile(output) as archive:
        assert archive.namelist() == list(originals)
        for member in archive.infolist():
            assert member.compress_type == ZIP_STORED and member.date_time == (1980, 1, 1, 0, 0, 0)
            assert member.create_system == 3 and member.external_attr >> 16 == 0o100600
            data = archive.read(member)
            assert data == originals[member.filename]
            (recovered / member.filename).write_bytes(data)
    assert operation("register-legacy-report", target, "--input-dir", str(recovered)) == 0
    assert capsys.readouterr() == registered
    replay = tmp_path / "reregistered.zip"
    assert operation("export-legacy-report", target, "--output", str(replay)) == 0
    assert capsys.readouterr() == exported and replay.read_bytes() == raw

    foreign = tmp_path / "foreign.zip"
    assert operation("export-legacy-report", origin, "--output", str(foreign), principal="foreign") == 2
    assert not foreign.exists()
    assert capsys.readouterr() == ("", "operator_bootstrap_refused\n")
    assert operation("export-legacy-report", origin, "--output", str(output)) == 2
    assert output.read_bytes() == raw
    assert capsys.readouterr() == ("", "operator_bootstrap_refused\n")
