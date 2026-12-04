"""The trusted catalog command elects reconstruction only via its explicit flag."""

from contextlib import nullcontext
import json
from types import SimpleNamespace

import pytest

from nexaweave_execution import operator_bootstrap


def test_operator_bootstrap_migrate_requires_explicit_reconstruction_flag(monkeypatch, capsys):
    calls, owners = [], []
    schemas = [schema for schema, _ in operator_bootstrap._DRIVERS]

    def execute(query):
        assert query == "SELECT pg_catalog.to_regclass('mf_app.project_revisions') IS NOT NULL"
        return SimpleNamespace(fetchone=lambda: (True,))

    connection = SimpleNamespace(execute=execute)

    def connection_factory(database, role):
        owners.append((database, role))
        return lambda: nullcontext(connection)

    def migration(schema):
        def run(conn, **options):
            assert conn is connection
            calls.append((schema, options))
        return run

    monkeypatch.setattr(operator_bootstrap, "_connection_factory", connection_factory)
    monkeypatch.setattr(operator_bootstrap, "_DRIVERS", tuple((schema, migration(schema)) for schema in schemas))
    authority = ["--database", "owned_fixture", "--owner-role", "fixture_owner"]
    flag = "--restored-ready-reconstruction"
    receipt = {"schema_version": 1, "status": "ready", "catalogs": schemas}

    assert operator_bootstrap.main(["migrate", *authority]) == 0
    result = capsys.readouterr()
    assert json.loads(result.out) == receipt and result.err == ""
    assert calls == [(schema, {}) for schema in schemas]

    calls.clear()
    assert operator_bootstrap.main(["migrate", "--dat", "owned_fixture", "--owner", "fixture_owner"]) == 0
    result = capsys.readouterr()
    assert json.loads(result.out) == receipt and result.err == ""
    assert calls == [(schema, {}) for schema in schemas]

    calls.clear()
    assert operator_bootstrap.main(["migrate", *authority, flag]) == 0
    result = capsys.readouterr()
    assert json.loads(result.out) == receipt and result.err == ""
    assert calls == [
        (schema, {"restored_ready_reconstruction": True} if schema == "mf_preparation" else {})
        for schema in schemas
    ]

    calls.clear()
    binding = [
        "--principal", "owner", "--workspace-id", "workspace", "--project-id", "project",
        "--graph-id", "graph", "--display-graph-id", "display",
    ]
    for arguments in (
        ["migrate", *authority, "--restored-ready-reconstruct"],
        ["migrate", *authority, flag, "--r"],
        ["bind-source", *authority, *binding, flag],
    ):
        with pytest.raises(SystemExit) as error:
            operator_bootstrap.main(arguments)
        assert error.value.code == 2
        result = capsys.readouterr()
        assert result.out == "" and "unrecognized arguments:" in result.err
    assert calls == [] and owners == [("owned_fixture", "fixture_owner")] * 3
