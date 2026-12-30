"""Actor journal tests using the guarded disposable PostgreSQL fixture."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
from threading import Barrier
from uuid import uuid4

import pytest

from nexaweave_execution.actor_contracts import ActorError, digest
from nexaweave_execution.actor_store import ActorStore, migrate

pytestmark = pytest.mark.postgres


def uid():
    return str(uuid4())


@pytest.fixture(scope='module')
def factory():
    from test_native_launch_store import factory as native_factory, migrate_all
    connect = native_factory.__wrapped__()
    migrate_all(connect)
    return connect


@pytest.fixture
def journal(factory):
    with factory() as conn:
        migrate(conn)
    return ActorStore(factory), ('owner', dict(graph_id=uid(), project_id=uid()))


def survey():
    first, second = uid(), uid()
    return dict(operation_id=uid(), kind='survey', language='en', mode='live', round=2,
                source=dict(schema_version=1, launch_id=uid(), launch_sha256='b' * 64),
                model='scripted', context_sha256='a' * 64, ceiling_microusd=300,
                predecessor_sha256=None, conversation_key=None,
                recipients=[dict(platform='reddit', agent_id=1, entity_id=second, name='林'),
                            dict(platform='twitter', agent_id=0, entity_id=first, name='林'),
                            dict(platform='reddit', agent_id=0, entity_id=first, name='林')],
                questions=['What did you see?', 'What changed?'])


def answer(row, index, command, body='1. I saw an offer.'):
    who = row['plan']['recipients'][index]
    trace = dict(who, command_id=command, at='2026-12-20T12:00:00+00:00',
                 prompt_sha256='d' * 64, answer_sha256=sha256(body.encode()).hexdigest())
    trace['trace_sha256'] = digest(trace)
    return dict(who, state='answered', answer=body, at=trace['at'], trace=trace,
                trace_sha256=trace['trace_sha256'], reason=None, call_id=uid(),
                coverage=[True, False] if row['plan']['kind'] == 'survey' else None)


def race(fn, first, second):
    ready = Barrier(2, timeout=10)

    def run(arg):
        ready.wait()
        return fn(arg)

    with ThreadPoolExecutor(2) as executor:
        return list(executor.map(run, (first, second)))


def test_migration_reentry_rollback_and_private_schema_fence(factory):
    with factory() as conn:
        versions = 'SELECT * FROM mf_native_launch.schema_migrations ORDER BY version'
        before = conn.execute(versions).fetchall()
        exists = "SELECT to_regnamespace('mf_actor') IS NOT NULL"
        installed = conn.execute(exists).fetchone()
        with conn.transaction(force_rollback=True):
            migrate(conn)
            assert conn.execute(exists).fetchone() == (True,)
        assert conn.execute(exists).fetchone() == installed
        migrate(conn)
        migrate(conn)
        with conn.transaction(force_rollback=True):
            conn.execute("INSERT INTO mf_native_launch.schema_migrations VALUES(7,'private','hold')")
            with pytest.raises(ActorError, match='actor_launch_schema_mismatch'):
                migrate(conn)
        with conn.transaction(force_rollback=True):
            conn.execute("ALTER TABLE mf_actor.slots ADD COLUMN unreviewed text")
            with pytest.raises(ActorError, match='actor_unavailable'):
                migrate(conn)
        migrate(conn)
        assert conn.execute(versions).fetchall() == before


def test_duplicate_plan_and_start_have_one_durable_winner(journal):
    store, owner = journal
    plan = survey()
    op = plan['operation_id']
    left, right = race(lambda payload: store.put(*owner, payload), plan, deepcopy(plan))
    assert left == right and left['plan_sha256'] == digest(plan)
    for changed in (dict(plan, recipients=plan['recipients'][::-1]),
                    dict(plan, questions=['Changed?']), dict(plan, round=3)):
        with pytest.raises(ActorError):
            store.put(*owner, changed)
    for foreign in (('stranger', owner[1]), ('owner', dict(owner[1], graph_id=uid()))):
        with pytest.raises(ActorError, match='not_found'):
            store.get(*foreign, op)
        assert store.history(*foreign, 0, 10) == []
    with pytest.raises(ActorError):
        store.claim(*owner, op, 'f' * 64, uid())
    attempts = [uid(), uid()]
    result = race(lambda attempt: store.claim(*owner, op, digest(plan), attempt), *attempts)
    assert sum(won for _, won in result) == 1
    assert result[0][0] == result[1][0] == store.get(*owner, op)
    winner = result[0][0]['attempt_id']
    with pytest.raises(ActorError):
        store.begin_slot(*owner, op, next(a for a in attempts if a != winner), 0, uid())
    args = (*owner, op, winner)
    commands = [uid(), uid()]
    started = race(lambda cmd: store.begin_slot(*args, 0, cmd), *commands)
    assert sum(started) == 1
    cmd = commands[started.index(True)]
    assert not store.begin_slot(*args, 0, cmd)
    with pytest.raises(ActorError):
        store.begin_slot(*args, 1, cmd)
    assert store.get(*owner, op)['command_ids'] == [cmd, None, None]


def test_distinct_tab_ids_share_review_and_partial_survives_reopen(factory, journal):
    store, owner = journal
    plan = dict(survey(), bindings=[['d' * 64, 'e' * 64]] * 3)
    other = dict(plan, operation_id=uid())
    left, right = race(lambda p: store.put(*owner, p), plan, other)
    assert left == right and len(store.history(*owner, 0, 10)) == 1
    op, attempt, command = left['operation_id'], uid(), uid()
    assert store.claim(*owner, op, left['plan_sha256'], attempt)[1]
    args = (*owner, op, attempt)
    assert store.begin_slot(*args, 0, command, track=True)
    for stage in ('context_verified', 'request_admitted', 'reply_received', 'trace_verified'):
        store.stage(*args, 0, command, stage)
    store.finish_slot(*args, 0, command, answer(left, 0, command))
    cmd = uid()
    assert store.begin_slot(*args, 1, cmd, track=True)
    store.stage(*args, 1, cmd, 'context_verified')
    store.stage(*args, 1, cmd, 'request_admitted')
    assert store.put(*owner, dict(plan, operation_id=uid()))['operation_id'] == op
    cold = ActorStore(factory)
    assert cold.get(*owner, op)['slots'][1] is None
    gaps = cold.fill_gaps(*args)
    assert [slot['state'] for slot in gaps['slots']] == ['answered', 'uncertain', 'unavailable']
    assert gaps['slots'][1]['progress'][-1]['stage'] == 'request_admitted'
    sealed = cold.seal(*args, 'partial', digest(gaps['slots']))
    with pytest.raises(ActorError):
        store.stage(*args, 1, cmd, 'reply_received')
    assert store.get(*owner, op) == sealed
    assert store.put(*owner, dict(plan, operation_id=uid())) == sealed
    repeat = dict(plan, operation_id=uid(), repeat_of=dict(operation_id=op, plan_sha256=left['plan_sha256']))
    assert store.put(*owner, repeat)['operation_id'] == repeat['operation_id']
    assert store.put(*owner, dict(repeat, operation_id=uid()))['operation_id'] == repeat['operation_id']


def test_recovery_preserves_outcomes_and_fences_late_commands(factory, journal):
    store, owner = journal
    plan = survey()
    row = store.put(*owner, plan)
    op, attempt, command = plan['operation_id'], uid(), uid()
    args = (*owner, op, attempt)
    assert store.claim(*owner, op, digest(plan), attempt)[1]
    with store.guard(*owner, op) as locked:
        assert locked
        with ActorStore(factory).guard(*owner, op) as other:
            assert not other
        assert store.begin_slot(*args, 0, command)
        outcome = answer(row, 0, command)
        for changed in (dict(outcome, agent_id=True), dict(outcome, platform='twitter'),
                        dict(outcome, trace_sha256='e' * 64), dict(outcome, answer='Changed'),
                        dict(outcome, coverage=[1, False]), answer(row, 0, uid())):
            with pytest.raises(ActorError):
                store.finish_slot(*args, 0, command, changed)
        saved = store.finish_slot(*args, 0, command, outcome)
        assert store.finish_slot(*args, 0, command, outcome) == saved
        assert store.begin_slot(*args, 1, uid())
        assert store.cancel(*owner, op, digest(plan))['cancel_requested']
        assert not store.begin_slot(*args, 2, uid())
        with pytest.raises(ActorError):
            store.seal(*args, 'partial', digest(saved))
    cold = ActorStore(factory)
    assert [r['operation_id'] for r in cold.pending(*owner)] == [op]
    with cold.guard(*owner, op) as acquired:
        assert acquired
        recovered = cold.fill_gaps(*args)
        assert recovered == cold.fill_gaps(*args)
        assert [s['state'] for s in recovered['slots']] == ['answered', 'uncertain', 'cancelled']
        assert recovered['slots'][0] == outcome
        assert all(s['answer'] is s['at'] is s['trace_sha256'] is None for s in recovered['slots'][1:])
        artifact = digest(recovered['slots'])
        final = cold.seal(*args, 'partial', artifact)
    assert not cold.pending(*owner)
    assert cold.seal(*args, 'partial', artifact) == cold.get_by_artifact(*owner, artifact) == final
    assert cold.cancel(*owner, op, digest(plan)) == final
    with pytest.raises(ActorError):
        cold.seal(*args, 'partial', digest(final))
    with pytest.raises(ActorError):
        late = final['command_ids'][1]
        cold.finish_slot(*args, 1, late, answer(row, 1, late))
    assert cold.get(*owner, op) == final


def test_cancellation_and_paged_history(journal):
    store, owner = journal
    plan = survey()
    row = store.put(*owner, plan)
    op = row['operation_id']
    cancelled = store.cancel(*owner, op, digest(plan))
    assert cancelled['state'] == 'cancelled'
    assert all(slot['state'] == 'cancelled' for slot in cancelled['slots'])
    assert store.claim(*owner, op, digest(plan), uid()) == (cancelled, False)
    second = store.put(*owner, survey())
    pages = store.history(*owner, 0, 1) + store.history(*owner, 1, 1)
    assert pages == store.history(*owner, 0, 2)
    assert {r['operation_id'] for r in pages} == {op, second['operation_id']}


def test_cancellation_before_or_after_slot_admission_never_reopens_it(journal):
    store, owner = journal
    plan = survey()
    store.put(*owner, plan)
    op, attempt, command = plan['operation_id'], uid(), uid()
    store.claim(*owner, op, digest(plan), attempt)
    args = (*owner, op, attempt)
    start = lambda: store.begin_slot(*args, 0, command)
    cancel = lambda: store.cancel(*owner, op, digest(plan))
    sent, requested = race(lambda action: action(), start, cancel)
    assert requested['cancel_requested']
    assert not start() and not store.begin_slot(*args, 1, uid())
    closed = store.fill_gaps(*args)
    assert closed['slots'][0]['state'] == ('uncertain' if sent else 'cancelled')
    assert closed['command_ids'] == [command if sent else None, None, None]
    assert store.seal(*args, 'cancelled', digest(closed))['state'] == 'cancelled'


def test_finished_batch_gaps_keep_their_original_positions(journal):
    store, owner = journal
    plan = dict(survey(), kind='batch', questions=['One?', 'Two?', 'Three?'])
    row = store.put(*owner, plan)
    op, attempt = plan['operation_id'], uid()
    store.claim(*owner, op, digest(plan), attempt)
    args = (*owner, op, attempt)
    for i in (2, 0):
        command = uid()
        assert store.begin_slot(*args, i, command)
        store.finish_slot(*args, i, command, answer(row, i, command))
    closed = store.fill_gaps(*args, 'platform_unavailable')
    assert [slot['state'] for slot in closed['slots']] == ['answered', 'unavailable', 'answered']
    assert closed['slots'][1]['reason'] == 'platform_unavailable'
    assert not store.begin_slot(*args, 1, uid())
    with pytest.raises(ActorError):
        store.seal(*args, 'completed', digest(closed))
    assert store.seal(*args, 'partial', digest(closed))['slots'] == closed['slots']


def test_concurrent_followups_reserve_only_the_current_speaker_and_head(journal):
    store, owner = journal
    plan = survey()
    plan.update(kind='interview', questions=['What did you see?'],
                recipients=plan['recipients'][1:2], conversation_key=digest(uid()))
    first = store.put(*owner, plan)
    op, attempt, cmd = first['operation_id'], uid(), uid()
    assert store.claim(*owner, op, digest(plan), attempt)[1]
    assert store.begin_slot(*owner, op, attempt, 0, cmd)
    saved = store.finish_slot(*owner, op, attempt, 0, cmd, answer(first, 0, cmd))
    head = digest(saved)
    store.seal(*owner, op, attempt, 'completed', head)
    next_plan = dict(plan, predecessor_sha256=head)
    for invalid in (plan, dict(next_plan, conversation_key=digest(uid())),
                    dict(next_plan, recipients=[dict(plan['recipients'][0], platform='reddit')])):
        stale = store.put(*owner, dict(invalid, operation_id=uid()))
        with pytest.raises(ActorError):
            store.claim(*owner, stale['operation_id'], stale['plan_sha256'], uid())

    def claim(row):
        try:
            return store.claim(*owner, row['operation_id'], row['plan_sha256'], uid())[1]
        except ActorError as exc:
            assert exc.code == 'busy'
            return False

    turns = [store.put(*owner, dict(next_plan, operation_id=uid())) for _ in range(2)]
    assert sum(race(claim, *turns)) == 1
    assert len(store.pending(*owner)) == 1


def test_changed_roster_and_saved_outcome_fail_closed(factory, journal):
    store, owner = journal
    plan = survey()
    row = store.put(*owner, plan)
    op, attempt, cmd = plan['operation_id'], uid(), uid()
    assert store.claim(*owner, op, digest(plan), attempt)[1]
    assert store.begin_slot(*owner, op, attempt, 0, cmd)
    saved = store.finish_slot(*owner, op, attempt, 0, cmd, answer(row, 0, cmd))
    # Keep intentional corruption inside rollback-only subtransactions.
    from nexaweave_execution.actor_store import _get
    from nexaweave_execution.actor_contracts import owner as binding
    with factory() as conn:
        for update in ("UPDATE mf_actor.slots SET agent_id=42 WHERE ordinal=0 AND operation_id=%s",
                       "UPDATE mf_actor.slots SET outcome=outcome-'answer' WHERE ordinal=0 AND operation_id=%s",
                       "UPDATE mf_actor.operations SET plan=plan-'questions' WHERE operation_id=%s"):
            with conn.transaction(force_rollback=True):
                conn.execute(update, (op,))
                with pytest.raises(ActorError, match='actor_uncertain'):
                    _get(conn, binding(*owner), op)
    assert store.get(*owner, op) == saved
