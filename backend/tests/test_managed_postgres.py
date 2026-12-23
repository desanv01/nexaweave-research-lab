"""Offline managed login tests. Real PostgreSQL ACL and DML probes remain separate."""
from contextlib import contextmanager
import os
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.services import managed_postgres as pg


def _catalog():
    rows = []
    for schema, tables in pg._TABLES.items():
        for table in tables.split():
            name = f"{schema}.{table}"
            grants, columns = ["SELECT"], []
            if table not in ("migration", "version", "schema_migrations"):
                if name not in ("mf_execution.accounts", "mf_knowledge.scope_bindings"):
                    grants.append("INSERT")
                if name in pg._COLUMNS:
                    columns.append("UPDATE:" + pg._COLUMNS[name])
                else:
                    grants.append("UPDATE")
                if name in ("mf_knowledge.scope_admissions", "mf_transfer.parts"):
                    grants.append("DELETE")
            lock = name == "mf_knowledge.scope_bindings"
            rows.append([schema, table, "r", True, grants, columns, lock, lock])
    return rows


@pytest.mark.parametrize("table,field,value", [
    ("mf_app.projects", 3, False),
    ("mf_app.projects", 4, ["SELECT", "INSERT", "TRUNCATE"]),
    ("mf_execution.accounts", 5, ["UPDATE:principal"]),
    ("mf_knowledge.scope_bindings", 7, False),
    ("mf_knowledge.scope_bindings", 6, False),
    ("mf_app.schema_migrations", 4, ["SELECT", "INSERT"]),
    ("mf_transfer.parts", 4, ["SELECT", "INSERT", "UPDATE"]),
    ("mf_transfer.parts", 4, ["SELECT", "INSERT", "UPDATE", "DELETE", "GRANT"]),
    ("mf_actor.slots", 1, "foreign_table"),
    ("mf_actor.slots", 2, "v"),
])
def test_catalog_refuses_privilege_and_ownership_drift(table, field, value):
    rows = _catalog()
    pg._check_catalog(rows)
    target = next(row for row in rows if ".".join(row[:2]) == table)
    target[field] = value
    with pytest.raises(ValueError):
        pg._check_catalog(rows)


@pytest.fixture
def setup(monkeypatch):
    for key in list(os.environ):
        if key.upper().startswith("PG") or key.upper() in pg._FORBIDDEN:
            monkeypatch.delenv(key)
    monkeypatch.setenv(pg.OWNER_KEY, "migration")
    scope = dict(schema_version=1, workspace_id=str(uuid4()), project_id=str(uuid4()), graph_id=str(uuid4()),
                 layer="source", run_id=None, branch_id=None)
    settings = SimpleNamespace(scope=scope, principal="alice", display_graph_id="g1", child_environment={
        "KNOWLEDGE_PG_USER": "runtime", "KNOWLEDGE_PG_PASSWORD": "fixture", "KNOWLEDGE_PG_DATABASE": "owned",
        "KNOWLEDGE_PG_HOST": "127.0.0.1", "KNOWLEDGE_PG_PORT": "5432",
    })
    state = SimpleNamespace(identity=("owned", "runtime", "runtime", "migration", 1, 2, 3), catalog=_catalog(),
                            binding=(1, 2, 3, "project", 4, "a" * 64, 5), connections=[],
                            account=uuid4(), settings=settings)

    class Connection:
        def __init__(self, **options):
            self.options = options
            self.closed = self.active = False
            self.queries = []
            state.connections.append(self)

        @contextmanager
        def transaction(self):
            self.active = True
            try:
                yield
            finally:
                self.active = False

        def execute(self, query, params=None):
            assert self.active and not self.closed
            self.queries.append(query)
            if query == pg._IDENTITY:
                return SimpleNamespace(fetchone=lambda: state.identity)
            if query == pg._CATALOG:
                assert params == {"owner": 3, "login": 2}
                return SimpleNamespace(fetchall=lambda: state.catalog)
            assert query == pg._BINDING
            assert params[:4] == (5, "alice", "g1", pg._scope_group(scope))
            assert str(params[5]) == scope["workspace_id"] and str(params[6]) == scope["project_id"]
            assert params[7] == state.account
            return SimpleNamespace(fetchone=lambda: state.binding)

        def close(self):
            self.closed = True

    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(connect=Connection))
    state.start = lambda: pg.runtime_factory(settings, "migration", state.account, 5)
    return state


def test_fresh_checked_idle_connections_and_project_advance(setup):
    connect = setup.start()
    assert setup.connections[0].closed
    for revision in (5, 6):
        setup.binding = (*setup.binding[:-1], revision)
        conn = connect()
        assert not conn.closed and not conn.active
        assert conn.queries == [pg._IDENTITY, pg._CATALOG, pg._BINDING]
        assert conn.options["user"] == "runtime" and conn.options["passfile"] == os.devnull
        assert conn.options["require_auth"] == "scram-sha-256"
        assert "search_path=pg_catalog" in conn.options["options"]
        conn.close()
    assert len(setup.connections) == 3


@pytest.mark.parametrize("change", [
    lambda state: setattr(state, "identity", None),
    lambda state: setattr(state, "identity", ("owned", "other", "runtime", "migration", 1, 2, 3)),
    lambda state: setattr(state, "identity", ("owned", "runtime", "migration", "migration", 1, 2, 3)),
    lambda state: setattr(state, "identity", ("owned", "runtime", "runtime", "other", 1, 2, 3)),
    lambda state: setattr(state, "identity", ("owned", "runtime", "runtime", "migration", 9, 2, 3)),
    lambda state: state.catalog.pop(0),
    lambda state: setattr(state, "binding", None),
    lambda state: setattr(state, "binding", (7, *state.binding[1:])),
    lambda state: setattr(state, "binding", (*state.binding[:-2], "b"*64, 6)),
    lambda state: setattr(state, "binding", (*state.binding[:-1], 4)),
])
def test_drift_closes_connection_before_return(setup, change):
    connect = setup.start()
    change(setup)
    with pytest.raises(ValueError):
        connect()
    assert len(setup.connections) == 2 and all(c.closed for c in setup.connections)


@pytest.mark.parametrize("key", ["PGOPTIONS", "NEXAWEAVE_RECOVERY_READER_OWNER", "NEXAWEAVE_APPSTORE_DSN",
                                 "MIROFISH_APPSTORE_DSN", pg.OWNER_KEY])
def test_no_ambient_or_mixed_authority(setup, monkeypatch, key):
    connect = setup.start()
    monkeypatch.setenv(key, "unexpected")
    with pytest.raises(ValueError):
        connect()
    assert len(setup.connections) == 1


def test_runtime_is_never_the_owner_and_startup_requires_current_revision(setup):
    with pytest.raises(ValueError):
        pg.runtime_factory(setup.settings, "runtime", setup.account, 5)
    assert not setup.connections
    setup.binding = (*setup.binding[:-1], 6)
    with pytest.raises(ValueError):
        setup.start()
    assert setup.connections[0].closed


def test_operator_uses_checked_factory_and_preserves_owner_fallback(monkeypatch, setup):
    from app.services.managed_research_startup import _operator_store
    from uuid import UUID

    settings = setup.settings
    scope = settings.scope
    project = SimpleNamespace(project_id=UUID(scope["project_id"]), workspace_id=UUID(scope["workspace_id"]),
                              principal=settings.principal, revision=5)
    binding = SimpleNamespace(scope=SimpleNamespace(model_dump=lambda **_: scope))

    class Store:
        def __init__(self, factory):
            self.factory = factory

        def resolve(self, principal, display):
            assert (principal, display) == ("alice", "g1")
            return binding

        def get(self, principal, project_id):
            assert (principal, project_id) == ("alice", project.project_id)
            return project

        @staticmethod
        def _account(conn, principal, account):
            assert (principal, account) == ("alice", setup.account)
            return account, principal, project.project_id

    monkeypatch.setitem(sys.modules, "nexaweave_execution.budget", SimpleNamespace(BudgetLedger=Store))
    monkeypatch.setitem(sys.modules, "nexaweave_knowledge.bindings", SimpleNamespace(ScopeBindingStore=Store))
    monkeypatch.setitem(sys.modules, "nexaweave_storage", SimpleNamespace(ProjectStore=Store))
    monkeypatch.setenv("NEXAWEAVE_MANAGED_PROJECT_REVISION", "5")
    monkeypatch.setenv("NEXAWEAVE_MANAGED_BUDGET_ACCOUNT_ID", str(setup.account))
    connection = sys.modules["psycopg"].connect
    monkeypatch.setattr(connection, "__enter__", lambda self: self, raising=False)
    monkeypatch.setattr(connection, "__exit__", lambda self, *_: self.close(), raising=False)
    factory, account = _operator_store(settings)
    assert account == setup.account and len(setup.connections) == 2
    setup.identity = None
    with pytest.raises(ValueError):
        factory()
    assert all(c.closed for c in setup.connections)

    monkeypatch.delenv(pg.OWNER_KEY)
    monkeypatch.setattr(connection, "execute", lambda self, sql: SimpleNamespace(
        fetchone=lambda: ("owned", "runtime", "runtime", "migration")))
    with pytest.raises(ValueError, match="ownership mismatch"):
        _operator_store(settings)
    monkeypatch.setattr(connection, "execute", lambda self, sql: SimpleNamespace(
        fetchone=lambda: ("owned", "runtime", "runtime", "runtime")))
    assert _operator_store(settings)[1] == setup.account


def test_ordinary_http_services_share_managed_connections(setup):
    from app.services import investigation_report, recent_operations

    setup.settings.managed_connect = setup.start()
    for route in (investigation_report, recent_operations):
        conn = route._connect(setup.settings)
        assert conn.queries[-1] == pg._BINDING
        conn.close()
    setup.identity = None
    with pytest.raises(ValueError):
        recent_operations._connect(setup.settings)
