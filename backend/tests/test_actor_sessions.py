"""Deterministic actor windows and sender interruption. No private project or services."""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from uuid import UUID, uuid4, uuid5

import pytest

from app.services import actor_operations as service, actor_owner
from app.services.actor_allowance import Allowance
from app.services.actor_artifact import result
from app.services.native_launch_client import NativeLaunchError
from app.services.preparation_client import digest
from nexaweave_execution.actor_contracts import ActorError, gap
from nexaweave_execution.actor_store import ActorStore, _intent, _proof, _record

NOW = datetime(2026, 12, 29, tzinfo=timezone.utc)
SHA = 'a' * 64


@pytest.fixture
def session(monkeypatch):
    now = Mock(return_value=100.0)
    monkeypatch.setattr(actor_owner, 'time', SimpleNamespace(monotonic=now))
    endpoint = SimpleNamespace(deadline=220.0, closed=False, expires=NOW.isoformat(),
                               info=dict(context_sha256=SHA), owner={}, ready=lambda: now() < 220,
                               request=SimpleNamespace(artifact_sha256=SHA))
    ops = object.__new__(service.ActorOperations)
    ops.binding = ('operator', {})
    ops.host = MagicMock()
    ops.host.actor_owners.get.return_value = endpoint
    ops.store = MagicMock()
    ops.store.guard.return_value = nullcontext(True)
    ops.live = Mock(return_value=endpoint)
    ops.source = Mock()
    ops.boundary = Mock(return_value=nullcontext((endpoint, object())))
    recipients = [dict(agent_id=i, platform=p, entity_id=str(uuid4()), name=p)
                  for i, p in enumerate(('twitter', 'reddit'))]
    plan = dict(operation_id=str(uuid4()), mode='live', kind='batch', questions=['One?', 'Two?'],
                source=dict(launch_id=str(uuid4()), schema_version=1, launch_sha256=SHA),
                round=3, language='en', recipients=recipients, predecessor_sha256=None,
                model='scripted-actor-v1', hosted=False, slot_ceiling_microusd=0, ceiling_microusd=0,
                bindings=[[SHA, SHA]] * 2, checkpoint_sha256=None, omitted_history=None,
                source_run_id=str(uuid4()), tariff_sha256=SHA, history_sha256=SHA, project_revision=2,
                context_sha256=digest(['live', SHA, endpoint.info, ops.binding, endpoint.owner]))
    record = dict(plan=plan, operation_id=plan['operation_id'], state='planned', attempt_id=None,
                  plan_sha256=digest(plan), created_at=NOW.isoformat(), artifact_sha256=None,
                  cancel_requested=False, slots=[None, None], command_ids=[None, None], progress=[[], []])
    ops.store.get.return_value = record
    ops.freeze = Mock(return_value=(plan, []))
    ops.inputs = Mock(return_value=(b'input', [SHA, SHA]))
    allowance = Mock()
    allowance.held.return_value = 0
    monkeypatch.setattr(service, 'Allowance', Mock(return_value=allowance))
    return ops, record, now, endpoint, allowance


def test_clock_is_not_identity_and_late_start_cannot_reserve(session):
    ops, record, now, endpoint, allowance = session
    initial = ops.summary(record)
    assert initial['timing']['remaining_ms'] == 120000
    assert initial['timing']['required_ms'] == 35000
    now.return_value = 185
    assert ops.summary(record)['timing']['admissible']
    now.return_value = 214.19
    refused = ops.start(record)
    assert refused['state'] == 'planned' and refused['timing']['reason'] == 'short_window'
    assert 5809 <= refused['timing']['remaining_ms'] <= 5810
    assert refused['plan_sha256'] == initial['plan_sha256'] == digest(record['plan'])
    allowance.reserve.assert_not_called()
    allowance.answer.assert_not_called()
    ops.store.begin_slot.assert_not_called()
    endpoint.owner = dict(attempt_id=str(uuid4()))
    assert ops.summary(record)['timing']['reason'] == 'session_closed'


@pytest.mark.parametrize('interruption', ['second_short', 'cancel_after_response', 'expired', None])
def test_one_shot_sequential_batch_and_verified_stages(session, interruption):
    ops, record, now, endpoint, allowance = session
    record.update(attempt_id=str(uuid4()), state='running')
    plan = record['plan']
    seen = []

    def respond(attempt, command, raw, guard, stage):
        assert guard()
        stage('request_admitted')
        seen.append(command)
        stage('reply_received')
        if interruption == 'cancel_after_response':
            record['cancel_requested'] = True
        if interruption == 'expired':
            now.return_value = endpoint.deadline
        if interruption == 'second_short':
            now.return_value = endpoint.deadline - 19
        return 'Reply', str(uuid5(UUID(attempt), f'request-v1:actor:{command}:1'))

    def trace(action, **args):
        assert action == 'record'
        item = dict(plan['recipients'][args['agent_id']], command_id=args['command_id'],
                    answer_sha256=sha256(args['answer'].encode()).hexdigest(), prompt_sha256=SHA,
                    owner={}, context_sha256=SHA, actor_context_sha256=SHA, round=3, at=NOW.isoformat(),
                    position=1, before=0)
        return dict(item, trace_sha256=digest(item))

    endpoint.call = trace
    allowance.answer.side_effect = respond
    if interruption:
        expected = service.ShortWindow if interruption == 'second_short' else NativeLaunchError
        with pytest.raises(expected):
            ops.dispatch(record, allowance, endpoint, [])
        assert len(seen) == ops.store.begin_slot.call_count == 1
        assert ops.store.finish_slot.call_count == int(interruption == 'second_short')
    else:
        ops.dispatch(record, allowance, endpoint, [])
        assert len(set(seen)) == len(seen) == 2
        assert [item.args[-1] for item in ops.store.stage.call_args_list] == [
            'context_verified', 'request_admitted', 'reply_received', 'trace_verified'] * 2
        record['slots'] = [call.args[-1] for call in ops.store.finish_slot.call_args_list]
        record['command_ids'] = seen
        export = result(record)
        assert export['audience']['answered'] == 2
        assert [s['name'] for s in export['slots']] == ['twitter', 'reddit']
        assert all(s['request_reference'] == s['call_id'] for s in export['slots'])


def test_status_while_sender_alive_never_drains_or_restarts(session):
    ops, record, _, _, allowance = session
    record.update(attempt_id=str(uuid4()), state='running')
    ops.store.guard.return_value = nullcontext(False)
    ref = dict(operation_id=record['operation_id'], plan_sha256=record['plan_sha256'])
    assert ops.execute('status', ref)['state'] == 'running'
    assert ops.execute('start', ref)['state'] == 'running'
    ops.store.fill_gaps.assert_not_called()
    allowance.reserve.assert_not_called()
    allowance.answer.assert_not_called()


def test_lost_sender_reconciles_same_attempt_and_revocation_blocks_delivery(session, monkeypatch):
    ops, record, _, _, allowance = session
    record.update(attempt_id=str(uuid4()), state='running')
    ref = dict(operation_id=record['operation_id'], plan_sha256=record['plan_sha256'])
    closed = dict(record, state='partial', artifact_sha256=SHA)
    ops.complete = Mock(return_value=closed)
    assert ops.execute('status', ref)['attempt_id'] == record['attempt_id']
    ops.complete.assert_called_once_with(record)
    ops.store.get.return_value = closed
    ops.root = object()
    monkeypatch.setattr(service, 'verify', Mock(return_value=({'protected': True}, SHA)))
    for action in ('read', 'download'):
        ops.source.side_effect = [None, None, NativeLaunchError('unauthorized')]
        with pytest.raises(NativeLaunchError, match='unauthorized'):
            ops.execute(action, ref)
    allowance.answer.assert_not_called()


def test_active_progress_is_not_final_and_legacy_gap_proof_is_unchanged(session):
    _, row, _, _, _ = session
    plan = row['plan']
    command, attempt = str(uuid4()), str(uuid4())
    row.update(attempt_id=attempt, command_ids=[command, None])
    gaps = [gap(slot, cmd, False, 'not_dispatched') for slot, cmd in zip(plan['recipients'], row['command_ids'])]
    row.update(slots=gaps)
    export = result(row)
    assert export['audience']['uncertain'] == export['audience']['unavailable'] == 1
    assert export['audience']['answered'] == 0
    assert 'request_reference' in export['slots'][0] and 'request_reference' not in export['slots'][1]
    assert all('progress' not in item for item in export['slots'])

    def read(state, slots):
        rows = [[i, slot['platform'], slot['agent_id'], slot['entity_id'], command if not i else None,
                 slot, _proof(row, i, command if not i else None, slot)] for i, slot in enumerate(slots)]
        return _record((plan['operation_id'], plan, digest(plan), state, False, attempt, SHA, NOW, rows))

    assert result(read('partial', gaps)) == export
    provisional = dict(gaps[0], progress=[dict(stage='claimed', at=NOW.isoformat())], provisional=True)
    active = read('running', [provisional, gaps[1]])
    assert active['slots'][0] is None and active['progress'][0] == provisional['progress']
    with pytest.raises(ActorError):
        read('partial', [provisional, gaps[1]])
    with pytest.raises(ActorError):
        read('running', [dict(provisional, progress=[dict(stage='reply_received', at=NOW.isoformat())]), gaps[1]])


def test_review_identity_excludes_random_ids_only(session):
    _, row, _, _, _ = session
    plan = row['plan']
    assert _intent(plan) == _intent(dict(plan, operation_id=str(uuid4()), conversation_key=SHA))
    for change in (dict(recipients=plan['recipients'][::-1]), dict(language='ms'), dict(questions=['Two?', 'One?']),
                   dict(context_sha256='b' * 64), dict(project_revision=3), dict(round=4),
                   dict(predecessor_sha256=SHA), dict(bindings=[[SHA, 'b' * 64]] * 2)):
        assert _intent(plan) != _intent(dict(plan, **change))


@pytest.mark.parametrize('receipt,cancelled,expected', [
    (None, False, 'unavailable'), (None, True, 'cancelled'),
    (('released', None), True, 'cancelled'), (('possible', NOW), False, 'uncertain'),
    (('sent', NOW), True, 'uncertain'), (('uncertain', NOW), True, 'uncertain'),
])
def test_context_deadline_before_metering_preserves_only_the_command(session, receipt, cancelled, expected):
    from nexaweave_execution.actor_store import _gaps
    _, row, _, _, _ = session
    command = str(uuid4())
    row['plan']['account_id'] = str(uuid4())
    row.update(attempt_id=str(uuid4()), command_ids=[command, None], cancel_requested=cancelled)
    row['progress'][0] = [dict(stage=step, at=NOW.isoformat()) for step in ('claimed', 'context_verified')]
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = receipt
    conn.execute.return_value.rowcount = 1
    _gaps(conn, row, 'short_window')
    row['slots'] = [call.args[1][0].obj for call in conn.execute.call_args_list if 'UPDATE' in call.args[0]]
    first, second = result(row)['slots']
    assert first['state'] == expected and first['command_id'] == command
    assert ('request_reference' in first) == (expected == 'uncertain')
    if expected != 'uncertain':
        assert first['reason'] == ('cancelled_before_send' if cancelled else 'not_dispatched')
    assert 'request_reference' not in second


def test_shared_batch_and_repeated_questions_match_both_directions(session, monkeypatch):
    from nexaweave_execution import actor_store
    _, row, _, _, _ = session
    account = uuid4()
    shared = dict(row['plan'], questions=['Q'], account_id=str(account))
    expanded = dict(shared, questions=['Q', 'Q'], operation_id=str(uuid4()))
    assert _intent(shared) == _intent(expanded)
    assert _intent(dict(shared, kind='survey')) != _intent(dict(expanded, kind='survey'))
    assert shared['questions'] == ['Q'] and expanded['questions'] == ['Q', 'Q']
    conn = Mock()
    monkeypatch.setattr(actor_store, 'transaction', lambda _: nullcontext(conn))
    monkeypatch.setattr(actor_store, '_record', lambda value: value)
    store = ActorStore(Mock())
    for saved, other in ((shared, expanded), (expanded, shared)):
        existing = dict(row, plan=saved, state='running')
        conn.execute.return_value = [existing]
        draft = dict(other, recipients=[{k: v for k, v in slot.items() if k != 'name'}
                                        for slot in other['recipients']])
        assert store.inflight('owner', {'test': True}, draft, 2, account) is existing
        assert store.inflight('owner', {'test': True}, dict(draft, questions=['Q', 'R']), 2, account) is None


def test_grant_replacement_prevents_dispatch_and_delivery(session):
    ops, row, _, _, allowance = session
    row['plan']['grant_revision'] = 'b' * 64
    ops.grant_revision = 'c' * 64
    ref = dict(operation_id=row['operation_id'], plan_sha256=row['plan_sha256'])
    for action in ('start', 'status', 'download', 'read'):
        with pytest.raises(NativeLaunchError, match='unauthorized'):
            ops.execute(action, ref)
    allowance.reserve.assert_not_called()
    allowance.answer.assert_not_called()


@pytest.mark.parametrize('trigger,already_closed', [('history', False), ('status', True)])
def test_crash_then_grant_replacement_quarantines_once_without_delivery(session, monkeypatch, trigger, already_closed):
    ops, row, _, _, allowance = session
    ops.host.account_id = uuid4()
    ops.grant_revision = 'c' * 64
    row['plan'].update(grant_revision='b' * 64, account_id=str(ops.host.account_id))
    row.update(state='running', attempt_id=str(uuid4()), plan_sha256=digest(row['plan']),
               command_ids=[str(uuid4()), None])
    closed = dict(row, slots=[gap(slot, cmd, False, 'not_dispatched')
                              for slot, cmd in zip(row['plan']['recipients'], row['command_ids'])])
    ref = dict(operation_id=row['operation_id'], plan_sha256=row['plan_sha256'])
    ops.store.pending.return_value = [row]
    ops.store.history.return_value = [row]
    ops.store.fill_gaps.return_value = closed
    ops.request_authorized = Mock(return_value=False)
    ops.summary = Mock()
    monkeypatch.setattr(service, 'verify', Mock())
    conn = ops.host.connect.return_value.__enter__.return_value
    prior = digest(result(closed))
    conn.execute.return_value.fetchone.return_value = (prior,) if already_closed else None

    def check():
        if trigger == 'history':
            assert ops.execute('history', dict(offset=0, limit=10)) == dict(items=[], more=False)
        else:
            with pytest.raises(NativeLaunchError, match='unauthorized'):
                ops.execute('status', ref)

    check()
    ops.store.fill_gaps.assert_not_called()
    ops.request_authorized.return_value = True
    ops.store.guard.return_value = nullcontext(False)
    check()
    ops.store.fill_gaps.assert_not_called()
    ops.store.guard.return_value = nullcontext(True)
    check()
    # A second tab can still hold the old history page. Re-read under the lock.
    ops.store.get.return_value = dict(closed, state='failed')
    check()
    proof = prior if already_closed else digest(['quarantined', closed['plan_sha256'],
                                                closed['command_ids'], closed['slots']])
    key = (*ops.binding, row['operation_id'], row['attempt_id'])
    ops.store.fill_gaps.assert_called_once_with(*key, 'not_dispatched')
    allowance.settle.assert_called_once_with(closed, proof)
    ops.store.seal.assert_called_once_with(*key, 'failed', None)
    ops.summary.assert_not_called()
    service.verify.assert_not_called()
    allowance.reserve.assert_not_called()
    allowance.answer.assert_not_called()


def test_late_usage_is_bound_to_the_exact_attempt_outside_the_sealed_answer(session):
    ops, row, _, _, _ = session
    attempt, command = uuid4(), str(uuid4())
    call_id = uuid5(attempt, f'request-v1:actor:{command}:1')
    reader = object.__new__(Allowance)
    reader.host = ops.host
    reader.plan, reader.account, reader.operation, reader.fingerprint = row['plan'], uuid4(), uuid4(), SHA
    row.update(attempt_id=str(attempt), command_ids=[command, None])
    row['slots'] = [gap(slot, cmd, False, 'not_dispatched') for slot, cmd in zip(reader.plan['recipients'], row['command_ids'])]
    saved = digest(result(row))
    conn = ops.host.connect.return_value.__enter__.return_value
    receipts = conn.execute.return_value.fetchall
    receipts.return_value = [(call_id, SHA, NOW, NOW - timedelta(seconds=1))]
    assert reader.response_evidence(row) == [
        dict(request_reference=str(call_id), at=NOW.isoformat(), after_close=True), None]
    assert conn.execute.call_args.args[1] == (reader.account, reader.operation, attempt, SHA)
    assert digest(result(row)) == saved
    receipts.return_value = [(call_id, 'c' * 64, NOW, NOW)]
    with pytest.raises(NativeLaunchError, match='conflict'):
        reader.response_evidence(row)
    assert digest(result(row)) == saved
