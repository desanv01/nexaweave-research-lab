"""Independent account and browser witnesses for the installed scripted journey."""
from concurrent.futures import ThreadPoolExecutor
import json
from queue import Queue
from threading import get_ident
import time
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest

from followup_browser_fixture import FollowupBrowserSession, encoded, require, sha, strict
from nexaweave_execution.budget import BudgetDenied, BudgetLedger
from nexaweave_execution.spending import SpendingLedger


def settled_allowance(factory, status, ceilings):
    """Tie each conservative v1 debit to the actual operation, including the paired run."""
    summary = SpendingLedger(factory).summary(status.principal, status.project_id)
    total = sum(ceilings.values())
    assert total == status.accounted_ceiling_microusd
    assert status.remaining_microusd == status.cap_microusd - total
    assert status.actual_usage_microusd is None
    assert status.reserved_microusd == status.uncertain_microusd == 0
    assert summary == dict(schema_version=1, currency='USD', cap=str(status.cap_microusd),
                           available=str(status.remaining_microusd), accounted=str(total),
                           reserved='0', uncertain='0', confirmed=None, calculated=None,
                           operations=summary['operations'])
    assert len(summary['operations']) == len(ceilings)
    assert {row['operation_id']: row['ceiling'] for row in summary['operations']} == {
        str(key): str(value) for key, value in ceilings.items()}
    for row in summary['operations']:
        assert row['state'] == 'settled'
        assert row['confirmed'] is None and row['calculated'] is None and row['requests'] == []
    return summary


def scoped_allowance(summary, turn_id):
    operations = [op for op in summary['operations'] if op['operation_id'] == turn_id]
    assert len(operations) == 1 and operations[0]['ceiling'] == '4'
    return dict(summary, operations=operations)


class AllowanceBrowserSession(FollowupBrowserSession):
    """Keep the original server witness and permit only the two explicit allowance actions."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.allowance_events = {'OPTIONS': 0, 'POST': 0}

    def _count_event(self, method, path):
        if path != self.allowance_path:
            return super()._count_event(method, path)
        # Two plan reviews, two initial reads and two recovered reads.
        # Preflights can be cached. They never count as account observations.
        require(method in self.allowance_events and self.allowance_events[method] < 6,
                'followup_browser_allowance_bound')
        self.allowance_events[method] += 1

    @property
    def allowance_path(self):
        return '/api/operations/' + self.prep.display_graph_id + '/allowance'

    def _allowed(self, stage, payload):
        allowed = super()._allowed(stage, payload)
        if stage in ('followup-plan', 'followup-read'):
            allowed.add(('POST', self.allowance_path))
        return allowed

    def _app(self):
        from flask import g, request
        app = super()._app()

        @app.before_request
        def capture_allowance():
            # The operations route has no facade hook. Cache only this bounded
            # authenticated request for both the real parser and the witness.
            if request.method == 'POST' and request.path == self.allowance_path:
                require(request.mimetype == 'application/json' and 0 < (request.content_length or 0) <= 128)
                body = strict(request.get_data(cache=True))
                g.followup_browser_body = body
                g.followup_browser_request_sha256 = sha(encoded(body))

        return app

    def _verify(self, stage, payload, proof, events):
        if stage == 'close':
            require(self.allowance_events['POST'] == 6, 'followup_browser_missing_allowance')
        if stage in ('followup-plan', 'followup-read'):
            matches = [e for e in events if e['method'] == 'POST' and e['path'] == self.allowance_path]
            require(len(matches) == 1)
            event = matches[0]
            expected = self.expected_summary
            body = {}
            if stage == 'followup-read':
                body = dict(operation_id=payload['turn_id'])
                expected = scoped_allowance(expected, payload['turn_id'])
                # The checked_at timestamp changes on re-read. Compare the entire
                # exported operation to PostgreSQL, including every request.
                canonical = json.dumps(expected['operations'][0], sort_keys=True,
                                       ensure_ascii=False, separators=(',', ':')).encode()
                proof = dict(proof)
                require(proof.pop('cost_sha256', None) == sha(canonical))
            require(event['request'] == body and event['request_sha256'] == sha(encoded(body)))
            require(event['data'] == dict(expected, routing=dict(destination='unknown', model=None)))
        return super()._verify(stage, payload, proof, events)


def race_last_allowance(factory, prep, preparation_payload, followups, identity):
    """Queue the real second turn while a second connection competes for the same four units."""
    from test_preparation_store import reference

    status = prep.budget.status('owner', prep.account_id)
    assert status.remaining_microusd == prep.ceiling == followups.ceiling == 4
    candidate = prep.plan(dict(preparation_payload, operation_id=str(uuid4())))
    planned = prep.store.get('owner', candidate['operation_id'])
    assert planned.state == 'planned' and planned.budget_attempt_id is None
    winner = get_ident()
    waiting = Queue()
    account = BudgetLedger._account
    competitor = None

    def locked(conn, principal, account_id, *, lock=False):
        nonlocal competitor
        if not lock or account_id != prep.account_id or principal != 'owner':
            return account(conn, principal, account_id, lock=lock)
        if get_ident() != winner:
            waiting.put(conn.info.backend_pid)
            return account(conn, principal, account_id, lock=True)
        row = account(conn, principal, account_id, lock=True)
        if competitor is None:
            # Preserve the real lock and transaction. Wait for PostgreSQL to
            # confirm overlap before letting the follow-up commit its claim.
            competitor = pool.submit(prep.start, reference(candidate))
            pid = waiting.get(timeout=5)
            end = time.monotonic() + 1.5
            while conn.info.backend_pid not in conn.execute(
                    'SELECT pg_blocking_pids(%s)', (pid,)).fetchone()[0]:
                assert not competitor.done() and time.monotonic() < end
                time.sleep(.01)
        return row

    with ThreadPoolExecutor(max_workers=1) as pool, patch.object(
            prep, 'scheduler', side_effect=AssertionError('unexpected preparation dispatch')) as scheduler:
        with patch.object(BudgetLedger, '_account', staticmethod(locked)):
            followups.start(identity)
        assert competitor is not None
        with pytest.raises(BudgetDenied):
            competitor.result(timeout=5)
        scheduler.assert_not_called()
    assert prep.store.get('owner', candidate['operation_id']) == planned
    with factory() as conn:
        assert BudgetLedger._row(conn, prep.account_id, planned.operation_id) is None
        turn = BudgetLedger._row(conn, prep.account_id, UUID(identity['turn_id']))
        assert turn is not None and turn.ceiling_microusd == 4
    assert prep.budget.status('owner', prep.account_id).remaining_microusd == 0
