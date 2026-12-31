"""Independent account and browser witnesses for the installed scripted journey."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from queue import Queue
from threading import get_ident
import time
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest

from followup_browser_fixture import FollowupBrowserSession, digest, encoded, keys, require, sha, strict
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
    """Witness six explicit reads and the nine totals reads triggered by the real UI."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.allowance_events = {'OPTIONS': 0, 'POST': 0}

    def _count_event(self, method, path):
        if path != self.allowance_path:
            return super()._count_event(method, path)
        # Preflights can be cached. They never count as account observations.
        require(method in self.allowance_events and self.allowance_events[method] < 15,
                'followup_browser_allowance_bound')
        self.allowance_events[method] += 1

    @property
    def allowance_path(self):
        return '/api/operations/' + self.prep.display_graph_id + '/allowance'

    @staticmethod
    def _reads(stage, payload):
        if stage == 'followup-plan':
            return 2  # manual review before history, automatic review after plan
        if stage == 'followup-recover':
            return int(payload['reload'])
        return int(stage in ('connect', 'followup-start', 'followup-ready', 'followup-read'))

    def _allowed(self, stage, payload):
        allowed = super()._allowed(stage, payload)
        if self._reads(stage, payload):
            allowed.add(('POST', self.allowance_path))
        return allowed

    def _app(self):
        from flask import g, request
        from nexaweave_execution.actor_store import migrate as migrate_actors
        app = super()._app()
        # The spending review joins every funded domain, even with zero actor
        # operations. Install or verify its catalog on the owned fixture only.
        with self.followups.store.connect() as conn:
            migrate_actors(conn)

        @app.before_request
        def capture_allowance():
            # The operations route has no facade hook. Cache only this bounded
            # authenticated request for both the real parser and the witness.
            if request.method == 'POST' and request.path == self.allowance_path:
                require(request.mimetype == 'application/json' and 0 < (request.content_length or 0) <= 128)
                require(request.headers.getlist('X-Project-Revision') == [g.project_binding['revision']])
                body = strict(request.get_data(cache=True))
                g.followup_browser_body = body
                g.followup_browser_request_sha256 = sha(encoded(body))

        return app

    def _snapshot(self, stage, payload, data):
        # The integration independently reads the v1 ledger after settlement.
        # Check every original field and the v2 attribution of its fixed holds.
        binding = self.report_result['binding']
        expected = self.expected_summary
        count = len(expected['operations'])
        if stage == 'followup-read':
            expected = scoped_allowance(expected, payload['turn_id'])
        elif stage in ('followup-start', 'followup-ready'):
            # These automatic checks precede the integration's next ledger
            # snapshot. The new four-unit hold may already have settled.
            count += 1
            state = data['operations'][0]['state']
            require(state == 'settled' or stage == 'followup-start' and state == 'started')
            added = dict(operation_id=payload['turn_id'], ceiling='4', state=state,
                         confirmed=None, calculated=None, requests=[])
            expected = dict(expected, operations=[added, *expected['operations']],
                available=str(int(expected['available']) - 4), reserved='0' if state == 'settled' else '4',
                accounted=str(int(expected['accounted']) + (4 if state == 'settled' else 0)))
        kinds = {binding['preparation']['operation_id']: 'preparation',
                 binding['native']['run_id']: 'native', self.report_reference['report_id']: 'report',
                 **{turn: 'followup' for turn in self.turns}}
        operations = []
        for row in expected['operations']:
            amount = row['ceiling']
            operations.append(dict(row, kind=kinds[row['operation_id']], initial=amount,
                initial_source='fixed', changes=[], sent_maximum=None, request_count=0, closed=False,
                accounted=amount if row['state'] == 'settled' else '0', released='0', uncertain='0',
                reserved='0' if row['state'] == 'settled' else amount))
        digest(data['grant_revision'])
        routes = data['capabilities']
        keys(routes, ('ingestion', 'preparation', 'native', 'actor', 'report', 'followup'))
        require(routes['followup'] == dict(state='unverified' if self.followups.authorize() else 'disabled', routes=[]))
        require(data == dict(expected, schema_version=2, operations=operations, operation_count=count,
            project_id=binding['scope']['project_id'], project_revision=binding['project_revision'],
            observed_at=data['observed_at'], grant_revision=data['grant_revision'],
            capabilities=routes, ingestion_initial=None, embedding=None))

    def _verify(self, stage, payload, proof, events):
        if stage == 'close':
            require(self.allowance_events['POST'] == 15, 'followup_browser_missing_allowance')
        matches = [e for e in events if e['method'] == 'POST' and e['path'] == self.allowance_path]
        require(len(matches) == self._reads(stage, payload), 'followup_browser_missing_allowance')
        if stage == 'followup-plan':
            require(events.index(matches[0]) < events.index(self._one(events, 'followup', 'history'))
                    and events.index(matches[1]) > events.index(self._one(events, 'followup', 'plan')))
        elif stage in ('followup-start', 'followup-ready', 'followup-read'):
            method = {'followup-start': 'start', 'followup-ready': 'status', 'followup-read': 'read'}[stage]
            require(events.index(matches[0]) > events.index(self._one(events, 'followup', method)))
        for event in matches:
            body = dict(operation_id=payload['turn_id']) if stage == 'followup-read' else {}
            require(event['request'] == body and event['request_sha256'] == sha(encoded(body)))
            data = event['data']
            self._snapshot(stage, payload, data)
            if stage == 'followup-read':
                # Verify the entire exported receipt, including the timestamp
                # converted to JavaScript's UTC millisecond precision.
                receipt = {k: data[k] for k in ('schema_version', 'currency', 'project_id',
                                                'project_revision', 'grant_revision', 'observed_at')}
                observed = datetime.fromisoformat(data['observed_at']).astimezone(timezone.utc)
                receipt.update(operation=data['operations'][0], unit='microUSD',
                               checked_at=observed.isoformat(timespec='milliseconds').replace('+00:00', 'Z'))
                canonical = json.dumps(receipt, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()
                proof = dict(proof)
                require(proof.pop('cost_sha256', None) == sha(canonical))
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
