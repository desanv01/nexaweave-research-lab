"""One actual cross-store history. Never dispatch or settle through this query."""
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from test_followup_store import factory, seed

pytestmark = pytest.mark.postgres


def test_reopen_exact_project_and_recheck_authority(factory, tmp_path):
    from app.services.recent_operations import recent, RecoveryError

    store, prep, scope, parent, plan = seed(factory, tmp_path)
    row = plan()
    queued, won = store.queue("owner", row.turn_id, row.plan_sha256, scope, prep.account_id)
    assert won
    facades = {"preparation": SimpleNamespace(host=prep)}

    def read(settings=prep.settings, **payload):
        return recent(settings, facades, payload, connect=factory)

    result = read()
    assert "PRIVATE_SOURCE_SENTINEL" not in str(result)
    assert "What is supported?" not in str(result)
    index = {item["kind"]: item for item in result["items"]}
    assert {"preparation", "native", "report", "followup", "source"} <= index.keys()
    assert index["preparation"]["work"] == "completed"
    assert index["preparation"]["charge"] == "settled"
    assert index["report"]["operation_id"] == str(parent.report_id)
    assert index["report"]["cleanup"] == "closed"
    assert index["native"]["delivery"] == "reply_missing"
    assert index["native"]["work"] == "unknown"
    turn = index["followup"]
    # An accepted follow-up queue marks its reservation started atomically.
    # Keep that amount held until its owning attempt returns a settlement.
    assert turn["work"] == "queued" and turn["charge"] == "held"
    assert turn["delivery"] == "reply_missing"
    assert turn in read(filter="attention")["items"]
    assert read(operation_id=str(row.turn_id))["items"] == [turn]
    assert not read(operation_id=str(uuid4()))["items"]
    assert store.get("owner", row.turn_id, row.plan_sha256) == queued
    first = read(limit=2)
    second = read(limit=2, cursor=first["next_cursor"])
    assert first["items"] + second["items"] == result["items"][:4]
    for alternate in (replace(prep.settings, principal="other"),
                      replace(prep.settings, display_graph_id="unknown"),
                      replace(prep.settings, scope=dict(prep.scope_dto, workspace_id=str(uuid4())))):
        with pytest.raises(RecoveryError, match="not_found"):
            read(alternate)
    store.cancel("owner", row.turn_id, row.plan_sha256)
    after = read(operation_id=str(row.turn_id))["items"][0]
    assert after["charge"] == "released" and after["work"] == "cancelled"
    with factory() as conn:
        conn.execute("UPDATE mf_knowledge.scopes SET tombstoned=true WHERE group_id=%s", (scope.group_id,))
    with pytest.raises(RecoveryError, match="tombstoned"):
        read(cursor=first["next_cursor"])
