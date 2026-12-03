from unittest.mock import patch
from uuid import UUID

import pytest

from nexaweave_execution.budget import BudgetLedger, ReservationState
from nexaweave_execution.followup_contracts import FollowupError


def assert_refuses_predecessor_budget(factory, followups, account_id, predecessor, identity, follow_log):
    store = followups.store
    turn_id = UUID(identity['turn_id'])
    parent_turn_id = UUID(predecessor['turn_id'])
    planned = store.get('owner', turn_id, identity['plan_sha256'])
    report = planned.frozen['identity']['binding']['report']
    head_args = ('owner', report['report_id'], report['plan_sha256'])
    before_calls = follow_log.read_bytes()
    update_ceiling = (
        'UPDATE mf_execution.reservations SET ceiling_microusd=%s '
        'WHERE account_id=%s AND operation_id=%s AND state=%s'
    )

    with factory() as conn:
        head = store._head(conn, *head_args)
        original = BudgetLedger._row(conn, account_id, parent_turn_id)
        assert original.state == ReservationState.settled
        assert original.ceiling_microusd == 4
        assert BudgetLedger._row(conn, account_id, turn_id) is None
        assert conn.execute(update_ceiling, (3, account_id, parent_turn_id, 'settled')).rowcount == 1

    try:
        with patch.object(followups, 'scheduler', side_effect=AssertionError('unexpected dispatch')) as scheduler:
            with pytest.raises(FollowupError, match=r'^followup_uncertain$'):
                followups.start(identity)
            scheduler.assert_not_called()
        assert store.get('owner', turn_id, identity['plan_sha256']) == planned
        assert follow_log.read_bytes() == before_calls
        with factory() as conn:
            assert store._head(conn, *head_args) == head
            assert BudgetLedger._row(conn, account_id, turn_id) is None
    finally:
        with factory() as conn:
            assert conn.execute(
                update_ceiling, (original.ceiling_microusd, account_id, parent_turn_id, 'settled')
            ).rowcount == 1
            assert BudgetLedger._row(conn, account_id, parent_turn_id) == original
