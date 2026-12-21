"""Receipt replay, concurrent heads and scope loss on the disposable project fixture."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest

from nexaweave_knowledge.bindings import ScopeBindingStore
from nexaweave_knowledge.contracts import KnowledgeScope, Layer
from nexaweave_knowledge.operations import Ledger, migrate as migrate_knowledge
from nexaweave_storage import ProjectStore
from nexaweave_storage.report_reviews import ReviewConflict, ReviewStore, ReviewUnavailable
from test_project_store import snapshot
from test_project_store_postgres import factory


TARGET, CLAIM = "a" * 64, "b" * 64
BINDING = {"text": "Five confirmed. 五", "occurrence": 1, "references": [{"page": 4}]}
PLAN = {"kind": "report", "plan_sha256": "c" * 64, "inputs": {"shift_count": 8}}
REVISION = dict(PLAN, kind="revision")


def uid():
    return str(uuid4())


def judgment(**updates):
    return dict(dict(intent_id=uid(), target_key=TARGET, claim_id=CLAIM, binding=BINDING,
                     verdict="supported", reason="Roster, table 2", expected=None), **updates)


def test_reject_malformed_intents_before_opening_storage():
    store = ReviewStore(lambda: pytest.fail("invalid input opened storage"))
    valid = dict(principal="owner", project_revision=1, project_id=uid(),
                 workspace_id=uid(), graph_id=uid(), display_graph_id="graph")
    for change in (dict(verdict="entailed"), dict(binding={}), dict(reason=" "),
                   dict(intent_id="no"), dict(expected=False), dict(claim_id="X" * 64),
                   dict(binding={"occurrence": float("nan")}), dict(binding={0: "unstable"})):
        with pytest.raises(ReviewUnavailable):
            store.save(valid, **judgment(**change))
    for request in ({"kind": "revision"}, dict(PLAN, plan_sha256=""), dict(PLAN, kind=None)):
        with pytest.raises(ReviewUnavailable):
            store.reserve(valid, uid(), request, uid())
    with pytest.raises(ReviewUnavailable):
        store.get(dict(valid, project_revision=True), uid())
    with pytest.raises(ReviewUnavailable):
        store.finish(valid, uid(), "reserved", {})


@pytest.fixture
def scope(factory):
    with factory() as conn:
        migrate_knowledge(conn)
    graph = KnowledgeScope(workspace_id=uuid4(), project_id=uuid4(), graph_id=uuid4(), layer=Layer.source)
    display = "graph_" + uuid4().hex
    ProjectStore(factory).create("owner", graph.workspace_id, graph.project_id, "proj_1",
                                 dict(snapshot(), graph_id=display))
    ScopeBindingStore(factory).bind("owner", display, graph)
    return dict(principal="owner", project_id=str(graph.project_id), workspace_id=str(graph.workspace_id),
                graph_id=str(graph.graph_id), display_graph_id=display, project_revision=1)


def race(call):
    barrier = Barrier(2)

    def invoke(index):
        barrier.wait(timeout=5)
        try:
            return call(index)
        except ReviewConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(invoke, range(2), timeout=15))


@pytest.mark.postgres
def test_reassessment_serializes_heads_and_old_retries(factory, scope):
    store = ReviewStore(factory)
    initial = judgment()
    first = store.save(scope, **initial)
    assert first["assessor"] == first["principal"] == scope["principal"]
    assert len(first["receipt_sha256"]) == 64 and first["recorded_at"].endswith("+00:00")
    assert ReviewStore(factory).save(scope, **initial) == first
    for change in (dict(reason="changed"), dict(binding=dict(BINDING, occurrence=True)),
                   dict(verdict="contradicted"), dict(claim_id="d" * 64), dict(target_key="d" * 64)):
        with pytest.raises(ReviewConflict):
            store.save(scope, **dict(initial, **change))
    proposals = [judgment(verdict=verdict, expected=first["intent_id"], reason="Correction")
                 for verdict in ("contradicted", "insufficient")]
    results = race(lambda index: ReviewStore(factory).save(scope, **proposals[index]))
    assert results.count(None) == 1
    winner = next(row for row in results if row)
    second_claim = store.save(scope, **judgment(claim_id="d" * 64))
    assert store.history(scope, TARGET) == [first, winner, second_claim]
    assert store.history(scope, "e" * 64) == []
    assert store.save(scope, **initial) == first
    assert store.save(scope, **proposals[results.index(winner)]) == winner
    with pytest.raises(ReviewConflict):
        store.save(scope, **judgment(expected=second_claim["intent_id"]))
    with pytest.raises(ReviewConflict):
        store.save(scope, **judgment())
    with factory() as conn, pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
        conn.execute("UPDATE mf_app.report_assessments SET reason='changed' WHERE intent_id=%s",
                     (first["intent_id"],))


@pytest.mark.postgres
def test_generation_one_dispatch_and_revision_chain(factory, scope):
    store, key = ReviewStore(factory), uid()
    both = race(lambda _: ReviewStore(factory).reserve(scope, key, PLAN, None))
    assert sorted(created for created, _ in both) == [False, True]
    assert both[0][1] == both[1][1] == store.get(scope, key)
    assert both[0][1]["status"] == "reserved"
    with pytest.raises(ReviewConflict):
        store.reserve(scope, key, dict(PLAN, plan_sha256="d" * 64), None)
    with pytest.raises(ReviewConflict):
        store.reserve(scope, uid(), REVISION, key)
    with pytest.raises(ReviewConflict):
        store.reserve(scope, uid(), REVISION, None)
    with pytest.raises(ReviewUnavailable):
        store.reserve(scope, uid(), REVISION, uid())
    report = {"text": "Five of eight", "fraction": 0.625}
    original = store.finish(scope, key, "completed", report)
    report["text"] = "changed"
    assert original["result"]["text"] == "Five of eight"
    assert store.finish(scope, key, "completed", original["result"]) == original
    assert ReviewStore(factory).reserve(scope, key, PLAN, None) == (False, original)
    with pytest.raises(ReviewConflict):
        store.finish(scope, key, "completed", report)
    children = race(lambda _: ReviewStore(factory).reserve(scope, uid(), REVISION, key))
    assert children.count(None) == 1
    child = next(row for row in children if row)[1]
    assert child["parent_id"] == key
    updated = store.finish(scope, child["operation_id"], "completed", report)
    assert store.get(scope, key) == original and store.get(scope, child["operation_id"]) == updated
    recent = store.recent(scope)
    assert [entry["operation_id"] for entry in recent] == [child["operation_id"], key]
    assert all(set(entry) == {"operation_id", "parent_id", "status", "kind", "recorded_at"}
               for entry in recent)
    with factory() as conn, pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
        conn.execute("DELETE FROM mf_app.report_review_results WHERE operation_id=%s", (key,))


@pytest.mark.postgres
@pytest.mark.parametrize("status", ["refused", "uncertain"])
def test_terminal_attempt_cannot_be_reissued_or_promoted(factory, scope, status):
    store, key = ReviewStore(factory), uid()
    assert store.get(scope, key) is None
    store.reserve(scope, key, PLAN, None)
    terminal = store.finish(scope, key, status, {})
    assert ReviewStore(factory).reserve(scope, key, PLAN, None) == (False, terminal)
    assert ReviewStore(factory).finish(scope, key, status, {}) == terminal
    with pytest.raises(ReviewConflict):
        store.finish(scope, key, "completed", {})
    with pytest.raises(ReviewConflict):
        store.reserve(scope, uid(), REVISION, key)


@pytest.mark.postgres
@pytest.mark.parametrize("revoke", ["tombstone", "revision"])
def test_scope_loss_blocks_reads_and_writes_including_identical_retries(factory, scope, revoke):
    store, key, initial = ReviewStore(factory), uid(), judgment()
    store.save(scope, **initial)
    store.reserve(scope, key, PLAN, None)
    for change in (dict(principal="foreign"), dict(workspace_id=uid()), dict(project_id=uid()),
                   dict(project_revision=2), dict(graph_id=uid()), dict(display_graph_id="foreign")):
        with pytest.raises(ReviewUnavailable):
            store.history(dict(scope, **change), TARGET)
    if revoke == "tombstone":
        graph = ScopeBindingStore(factory).resolve(scope["principal"], scope["display_graph_id"]).scope
        Ledger(factory).tombstone_scope(graph)
    else:
        ProjectStore(factory).update("owner", scope["project_id"], 1,
                                     dict(snapshot(), graph_id=scope["display_graph_id"]))
        current = dict(scope, project_revision=2)
        assert store.history(current, TARGET) == store.recent(current) == []
        assert store.get(current, key) is None
    for call in (lambda: store.history(scope, TARGET), lambda: store.recent(scope),
                 lambda: store.get(scope, key), lambda: store.save(scope, **initial),
                 lambda: store.reserve(scope, key, PLAN, None),
                 lambda: store.finish(scope, key, "completed", {})):
        with pytest.raises(ReviewUnavailable):
            call()


@pytest.mark.postgres
def test_interrupted_v8_preserves_v7_investigation_and_checksums(factory, monkeypatch):
    """Use a separately owned fixture database. Leave the shared schema at its head."""
    from hashlib import sha256
    from importlib.resources import files
    import os
    from time import monotonic

    from psycopg.conninfo import conninfo_to_dict
    from nexaweave_storage import store
    from test_postgres_backup_restore import Databases

    assert not any(key.upper().startswith("PG") for key in os.environ)
    databases = Databases(conninfo_to_dict(os.environ["PROJECT_STORE_POSTGRES_TEST_DSN"]), monotonic() + 60)
    try:
        owned = databases.create("nw_review_migration_" + uuid4().hex)
        databases.empty(owned)
        connect = databases.factory(owned)
        migrations = files("nexaweave_storage").joinpath("migrations")
        catalog = store._catalog
        versions = "SELECT * FROM mf_app.schema_migrations ORDER BY version"
        with connect() as conn:
            for version, name in enumerate((
                "0001_project_revisions.sql", "0002_source_evidence.sql", "0003_research_imports.sql",
                "0004_source_binaries.sql", "0005_legacy_reports.sql", "0006_source_documents.sql",
                "0007_investigations.sql",
            ), start=1):
                sql = migrations.joinpath(name).read_text("utf-8")
                conn.execute(sql)
                conn.execute("INSERT INTO mf_app.schema_migrations VALUES (%s,%s,%s)",
                             (version, sha256(sql.encode()).hexdigest(), catalog(conn)))
            original = conn.execute(versions).fetchall()
        project_id = uuid4()
        ProjectStore(connect).create("owner", uuid4(), project_id, "proj_1", snapshot())
        with connect() as conn:
            prior = conn.execute(
                "INSERT INTO mf_app.investigations (project_id,project_revision,operation_id,principal,"
                "display_id,request_sha256,dependencies,result) VALUES (%s,1,%s,'owner','graph',%s,%s,"
                "'{}'::jsonb) RETURNING *", (project_id, uuid4(), TARGET, CLAIM)).fetchone()

        def interrupt(connection):
            if connection.execute("SELECT to_regclass('mf_app.report_assessments')").fetchone()[0]:
                raise RuntimeError("interrupted before receipt")
            return catalog(connection)

        with monkeypatch.context() as patch:
            patch.setattr(store, "_catalog", interrupt)
            with connect() as conn, pytest.raises(RuntimeError, match="interrupted before receipt"):
                store.migrate(conn)
        with connect() as conn:
            assert conn.execute(versions).fetchall() == original
            assert catalog(conn) == original[-1][-1]
            store.migrate(conn)
        with connect() as conn:
            store.migrate(conn)
            upgraded = conn.execute(versions).fetchall()
            assert upgraded[:-1] == original and upgraded[-1][0] == 8
            assert conn.execute("SELECT * FROM mf_app.investigations").fetchall() == [prior]
    finally:
        failures = databases.cleanup()
        assert not failures, failures
