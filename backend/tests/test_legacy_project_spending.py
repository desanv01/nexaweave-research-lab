"""Local SQLite, fake account and in-memory sender only. No server credentials."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import secrets
import time
from types import SimpleNamespace
from uuid import UUID, uuid4

from flask import Flask, request
import pytest

from app.services import legacy_project_spending as bridge
from app.services.legacy_report_recovery import LegacyReports, ReportConflict, TurnRefused, digest
from app.utils.legacy_allowance import LegacyAllowanceError


_real_authority = bridge._authority
_real_reservation = bridge._reservation


@pytest.fixture
def approval(tmp_path, monkeypatch):
    store = LegacyReports(SimpleNamespace(REPORTS_DIR=str(tmp_path),
                                         _ensure_reports_dir=lambda: None))
    token = secrets.token_urlsafe(32)
    report = SimpleNamespace(report_id='report_1', to_dict=lambda: {'report_id': 'report_1'})
    data = dict(message='What changed?', report_id=report.report_id, operation_id=str(uuid4()))
    fingerprint = digest([digest(report.to_dict()), 'en', dict(data, operation_id=None, chat_history=[])])
    grant = dict(kind='chat', operation_id=data['operation_id'], fingerprint=fingerprint,
                 legacy_project_id='local', graph_id='graph', graph_sha256='1'*64,
                 principal='operator', project_id=str(uuid4()), account_id=str(uuid4()),
                 project_revision=2, role='generation', terms_sha256='2'*64, policy_sha256='3'*64,
                 ceiling_microusd=500, max_requests=2, max_output_tokens=128,
                 expires_utc=int(time.time())+120,
                 token_sha256=hashlib.sha256(token.encode('ascii')).hexdigest())
    monkeypatch.setenv(bridge._PROJECT, 'local')
    monkeypatch.setenv(bridge._APPROVAL, json.dumps(grant))
    monkeypatch.setattr(bridge, '_authority', lambda _: None)
    app = Flask(__name__)

    def prepare(*, bearer=token, address='127.0.0.1', headers=None, **changes):
        params = dict(kind='chat', project_id='local', graph_id='graph',
                      operation_id=data['operation_id'], fingerprint=fingerprint)
        with app.test_request_context('/chat', method='POST',
                headers={'Authorization': 'Bearer ' + bearer, **(headers or {})},
                environ_base={'REMOTE_ADDR': address}):
            return bridge.prepare(request, store, **{**params, **changes})
    return SimpleNamespace(prepare=prepare, grant=grant, store=store, data=data, report=report)


@pytest.mark.parametrize('changes', [
    {'kind': 'report'}, {'graph_id': 'foreign'}, {'operation_id': str(uuid4())},
    {'operation_id': None}, {'project_id': 'foreign'}, {'fingerprint': '5'*64},
    {'bearer': ''}, {'bearer': secrets.token_urlsafe(32)}, {'address': '192.0.2.1'},
    {'headers': {'Origin': 'https://example.invalid'}},
    {'headers': {'Sec-Fetch-Site': 'same-origin'}}, {'headers': {'Forwarded': 'for=127.0.0.1'}},
])
def test_unauthorized_or_ambiguous_caller_cannot_consume_turn(approval, changes):
    with pytest.raises(ReportConflict):
        approval.prepare(**changes)
    with approval.store.transaction() as db:
        assert db.execute('SELECT count(*) FROM turns').fetchone()[0] == 0


@pytest.mark.parametrize('changes', [
    {'role': 'embedding'}, {'expires_utc': 1}, {'max_requests': 0}, {'max_output_tokens': 9000},
    {'ceiling_microusd': True}, {'ceiling_microusd': 0}, {'ceiling_microusd': 2**63},
    {'project_revision': False}, {'terms_sha256': 'invalid'}, {'unknown': True},
])
def test_approval_is_strict_and_expires(approval, monkeypatch, changes):
    monkeypatch.setenv(bridge._APPROVAL, json.dumps({**approval.grant, **changes}))
    with pytest.raises(ReportConflict):
        approval.prepare()


def test_disabled_profile_does_not_open_authority_or_change_legacy_agent(approval, monkeypatch):
    monkeypatch.delenv(bridge._PROJECT)
    monkeypatch.delenv(bridge._APPROVAL)
    assert approval.prepare() is None
    with bridge.owned_agent(None, approval.store, report_id='r', owner='o', local_authorized=None,
            agent_type=SimpleNamespace, graph_id='g', simulation_id='s',
            simulation_requirement='legacy') as (agent, check):
        check()
        assert vars(agent) == dict(graph_id='g', simulation_id='s', simulation_requirement='legacy')


def test_stale_account_link_never_strands_a_position_and_replay_skips_the_account(approval, monkeypatch):
    def denied(_):
        raise RuntimeError('private account detail')
    monkeypatch.setattr(bridge, '_authority', denied)
    with pytest.raises(ReportConflict) as exc:
        approval.prepare()
    assert 'private' not in str(exc.value)
    key, attempt, _ = approval.store.claim_turn(approval.data, approval.report, 'en')
    assert attempt and approval.store.answer(key, attempt, dict(response='historical'))['position'] == 0
    assert approval.prepare(bearer='') is bridge._REPLAY


@pytest.mark.parametrize('field', ['principal', 'project_id', 'account_id', 'graph_id',
                                   'project_revision', 'terms_sha256', 'policy_sha256'])
def test_actual_managed_binding_compares_all_reviewed_fields(approval, monkeypatch, field):
    from nexaweave_execution import metering
    from app.config import Config
    from app.services import managed_research_startup, research_transport
    from app.services.knowledge_read_facade import ReadHostSettings

    grant = approval.grant
    settings = SimpleNamespace(principal=grant['principal'], display_graph_id=grant['graph_id'],
                               scope={'project_id': grant['project_id']})
    account = UUID(grant['account_id'])
    monkeypatch.setattr(Config, 'DEBUG', False)
    monkeypatch.setenv('NEXAWEAVE_MANAGED_PROJECT_REVISION', '2')
    monkeypatch.setattr(ReadHostSettings, 'from_config', lambda _: settings)
    monkeypatch.setattr(research_transport, 'hosted_terms', lambda *_: grant['terms_sha256'])
    monkeypatch.setattr(metering, 'configured_policy', lambda *_: SimpleNamespace(fingerprint=grant['policy_sha256']))
    monkeypatch.setattr(managed_research_startup, '_operator_store', lambda _: (None, account))
    assert _real_authority(grant) == (settings, None, account)
    changed = {**grant, field: 3 if field == 'project_revision' else str(uuid4())}
    monkeypatch.setenv(bridge._APPROVAL, json.dumps(changed))
    with pytest.raises(LegacyAllowanceError):
        _real_authority(changed)


def test_racing_tabs_share_report_owner_and_sqlite_binding(approval, monkeypatch):
    data = dict(simulation_id='simulation', operation_id=approval.data['operation_id'])
    plan = dict(graph_id='graph', locale='en')
    fingerprint = digest([plan, dict(data, force_regenerate=False, operation_id=None)])
    grant = dict(approval.grant, fingerprint=fingerprint, kind='report')
    monkeypatch.setenv(bridge._APPROVAL, json.dumps(grant))
    assert approval.prepare(kind='report', fingerprint=fingerprint) == grant

    def claim(_):
        return approval.store.admit(data, plan, None, lambda _: 'task')

    with ThreadPoolExecutor(max_workers=2) as pool:
        rows = list(pool.map(claim, range(2)))
    assert sum(owner for _, owner in rows) == 1
    report_id = rows[0][0]['report_id']
    assert bridge._journal(approval.store, grant, report_id, 'task')
    assert not bridge._journal(approval.store, grant, report_id, 'different-task')
    assert approval.prepare(kind='report', fingerprint=fingerprint, bearer='') is bridge._REPLAY
    approval.store.fail(report_id, 'task')
    assert not bridge._journal(approval.store, grant, report_id, 'task')


@pytest.fixture
def owner(approval, monkeypatch):
    grant = approval.prepare()
    assert grant == approval.grant
    key, attempt, _ = approval.store.claim_turn(approval.data, approval.report, 'en')
    events = []
    state = SimpleNamespace(events=events, permitted=True, fail_close=False)
    account = uuid4()
    settings = SimpleNamespace(principal=grant['principal'], scope={})
    identity = (grant['principal'], account, uuid4(), uuid4())

    class Ledger:
        def mark_uncertain(self, *args):
            assert args == (*identity, 'dispatch_uncertain')
            events.append('hold')

    class Meter:
        def close_after_drain(self, proof):
            assert len(proof) == 64
            events.append('close')
            if state.fail_close:
                raise RuntimeError('unavailable')

    @contextmanager
    def bind(**options):
        assert options['max_requests'] == 2 and options['max_output_tokens'] == 128
        assert options['allowed']() and options['attempt_id'] == identity[3]
        state.allowed = options['allowed']
        events.append('bind')
        try:
            yield Meter()
        finally:
            events.append('fence')

    def reservation(connect, settings, checked, account_id, report_id, current):
        assert checked['ceiling_microusd'] == 500 and current == attempt
        events.extend(['reserve', 'start'])
        return Ledger(), identity, '1'*64

    monkeypatch.setattr(bridge, '_authority', lambda _: (settings, object(), account))
    monkeypatch.setattr(bridge, '_projection', lambda *_: {})
    monkeypatch.setattr(bridge, '_agent_options', lambda *_: {})
    monkeypatch.setattr(bridge, '_reservation', reservation)
    monkeypatch.setattr(bridge, 'bind_legacy_allowance', bind)
    state.open = lambda: bridge.owned_agent(grant, approval.store, report_id='report_1',
        owner=attempt, local_authorized=lambda: state.permitted,
        agent_type=lambda **kwargs: SimpleNamespace(tools={'interview_agents': {}},
            VALID_TOOL_NAMES={'interview_agents', 'quick_search'}),
        graph_id='graph', simulation_id='simulation', simulation_requirement='legacy')
    state.save = lambda: approval.store.answer(key, attempt, {'response': 'exact saved answer'})
    return state


@pytest.mark.parametrize('fail_close', [True, False])
def test_publication_fences_before_hold_and_replay_stays_cold(approval, owner, fail_close):
    owner.fail_close = fail_close
    with owner.open() as (agent, check):
        assert agent.tools == {} and agent.VALID_TOOL_NAMES == {'quick_search'}
        check()
        saved = owner.save()
        assert not owner.allowed()
    assert approval.prepare(bearer='') is bridge._REPLAY
    _, attempt, restored = approval.store.claim_turn(approval.data, approval.report, 'en')
    assert attempt is None and restored == saved
    assert owner.events == ['reserve', 'start', 'bind', 'fence', 'hold', 'close']


def test_revocation_fences_unpublished_work_and_keeps_hold(owner):
    with pytest.raises(LegacyAllowanceError):
        with owner.open() as (_, check):
            owner.permitted = False
            assert not owner.allowed()
            check()
    assert owner.events == ['reserve', 'start', 'bind', 'fence', 'hold']


def test_wrong_ownership_before_reservation_is_cold(approval, owner):
    owner.permitted = False
    with pytest.raises(TurnRefused) as error, owner.open():
        pytest.fail('wrong owner entered generation')
    assert error.value.reason == 'preflight_refused' and not owner.events
    assert approval.store.history(approval.report) == []
    _, attempt, _ = approval.store.claim_turn(
        dict(approval.data, operation_id=str(uuid4()), position=0), approval.report, 'en')
    assert attempt


@pytest.mark.parametrize('phase', ['denied', 'reserve_unknown', 'start_denied', 'start_unknown'])
def test_only_conclusive_reserve_denial_reclaims_a_position(approval, owner, monkeypatch, phase):
    from nexaweave_execution import budget
    from nexaweave_knowledge.contracts import KnowledgeScope

    calls = []

    class Ledger:
        def __init__(self, connect):
            pass

        def reserve(self, *args):
            calls.append('reserve')
            if phase == 'denied':
                raise budget.BudgetDenied()
            if phase == 'reserve_unknown':
                raise budget.BudgetUnavailable()
            return SimpleNamespace(attempt_id=uuid4())

        def start(self, *args):
            calls.append('start')
            if phase == 'start_denied':
                raise budget.BudgetDenied()
            raise budget.BudgetUnavailable()

    monkeypatch.setattr(bridge, '_reservation', _real_reservation)
    monkeypatch.setattr(budget, 'BudgetLedger', Ledger)
    monkeypatch.setattr(KnowledgeScope, 'model_validate_json', lambda _: object())
    approval.store.manager.delete_report = lambda _: True
    expected = TurnRefused if phase == 'denied' else LegacyAllowanceError
    with pytest.raises(expected) as error, owner.open():
        pytest.fail('reservation refusal must not enter the sender')
    assert not owner.events
    assert calls == (['reserve', 'start'] if phase.startswith('start') else ['reserve'])
    store = LegacyReports(approval.store.manager)
    assert approval.prepare(bearer='') is bridge._REPLAY
    fresh = dict(approval.data, operation_id=str(uuid4()), position=0)
    with store.transaction() as db:
        row = db.execute('SELECT * FROM turn_admissions').fetchone()
        assert row['operation_id'] == approval.data['operation_id'] and row['position'] == 0
    if phase == 'denied':
        assert error.value.reason == row['disposition'] == 'budget_denied'
        with pytest.raises(TurnRefused) as replay:
            store.claim_turn(approval.data, approval.report, 'en')
        assert replay.value.reason == 'budget_denied'
        with pytest.raises(ReportConflict, match='inputs changed'):
            store.claim_turn(dict(approval.data, message='different'), approval.report, 'en')
        with pytest.raises(ReportConflict, match='conversation'):
            store.admit(dict(simulation_id='sim', operation_id=row['operation_id']),
                        dict(graph_id='graph'), None, lambda _: 'unexpected')
        with pytest.raises(ReportConflict, match='ownership'):
            owner.save()
        key, attempt, _ = store.claim_turn(fresh, approval.report, 'en')
        assert store.answer(key, attempt, dict(response='new'))['position'] == 0
        assert store.delete(approval.report.report_id)
    else:
        assert row['disposition'] == 'admission_attempted'
        with pytest.raises(ReportConflict, match='original conversation'):
            store.claim_turn(fresh, approval.report, 'en')
        with pytest.raises(ReportConflict, match='unresolved'):
            store.delete(approval.report.report_id)
        with pytest.raises(LegacyAllowanceError), owner.open():
            pytest.fail('a stale worker repeated admission')
        assert calls.count('reserve') == 1


def test_refusal_retires_only_the_owned_pending_tail(approval, owner):
    first = owner.save()
    store = approval.store
    history = store.history(approval.report)
    data = dict(approval.data, operation_id=str(uuid4()), chat_history=history, position=1)
    key, attempt, _ = store.claim_turn(data, approval.report, 'en')
    with store.transaction() as db:
        fingerprint = db.execute('SELECT fingerprint FROM turns WHERE operation_id=?', (key,)).fetchone()[0]
    proof = (key, approval.report.report_id, attempt, fingerprint)
    store.record_turn_admission(*proof, 'admission_attempted')
    for invalid in [(key, proof[1], 'foreign', fingerprint), (*proof[:3], '0'*64)]:
        with pytest.raises(ReportConflict):
            store.record_turn_admission(*invalid, 'budget_denied')
    with pytest.raises(ReportConflict):
        store.record_turn_admission(*proof, 'preflight_refused')
    store.record_turn_admission(*proof, 'budget_denied')
    assert store.history(approval.report) == history
    assert store.claim_turn(approval.data, approval.report, 'en')[2] == first
    next_key, next_attempt, _ = store.claim_turn(dict(data, operation_id=str(uuid4())), approval.report, 'en')
    with pytest.raises(ReportConflict):
        store.record_turn_admission(*proof, 'budget_denied')
    assert store.answer(next_key, next_attempt, dict(response='new'))['position'] == 1
