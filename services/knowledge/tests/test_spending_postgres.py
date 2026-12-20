"""Real independent transactions against the existing approved disposable fixture."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
from threading import Barrier
from uuid import uuid4

import pytest

from nexaweave_execution import (BudgetBusy, BudgetConflict, BudgetDenied, BudgetLedger,
                                BudgetUncertain, MigrationMismatch, migrate)
from nexaweave_execution.spending import PricePolicy, SpendingLedger
from test_source_bridge_postgres import factory, owned_fixture

pytestmark = pytest.mark.postgres
PRICE = PricePolicy("generation", "model-1", "fixture", "v1", 1_000_000, 1_000_000)


def digest():
    return hashlib.sha256(uuid4().bytes).hexdigest()


@pytest.fixture()
def project(factory):
    with factory() as conn:
        migrate(conn)
    _, scope, _ = owned_fixture(factory)
    account = uuid4()
    budget = BudgetLedger(factory)
    budget.create_account("owner", scope.project_id, account, 100)
    return scope, account, budget, SpendingLedger(factory)


def parent(project, ceiling=80, *, start=True):
    scope, account, budget, _ = project
    row = budget.reserve("owner", account, scope, uuid4(), digest(), ceiling, ())
    key = ("owner", account, row.operation_id, row.attempt_id)
    if start:
        budget.start(*key)
    return key


def reserve(project, key, limit=50, **kwargs):
    return project[3].reserve(*key, kwargs.pop("call_id", uuid4()), policy=PRICE,
                              input_sha256="a" * 64, input_tokens=limit, output_tokens=0, **kwargs)


def balances(project, expected):
    scope, account, budget, spending = project
    summary = spending.summary("owner", scope.project_id)
    assert tuple(summary[field] for field in ("accounted", "reserved", "uncertain", "available")) == tuple(
        str(amount) for amount in expected)
    assert sum(expected) == int(summary["cap"])
    legacy = budget.status("owner", account)
    assert (legacy.accounted_ceiling_microusd, legacy.reserved_microusd, legacy.uncertain_microusd,
            legacy.remaining_microusd) == (expected[0], expected[1] + expected[2], expected[2], expected[3])
    return summary


def race(action, choices):
    barrier = Barrier(len(choices))

    def run(choice):
        barrier.wait(timeout=10)
        try:
            return action(choice)
        except (BudgetDenied, BudgetBusy):
            return None

    with ThreadPoolExecutor(max_workers=len(choices)) as pool:
        return list(pool.map(run, choices))


def test_restart_after_possible_send_timeout_and_late_evidence(project, factory):
    scope, account, budget, spending = project
    key = parent(project)
    auth = reserve(project, key)
    balances(project, (0, 80, 0, 20))
    spending.before_send(auth)
    view = balances(project, (0, 30, 50, 20))
    assert view["operations"][0]["requests"][0]["state"] == "possible"
    assert view["confirmed"] is view["calculated"] is None
    restarted = SpendingLedger(factory)
    recovered = restarted.recover("owner", account, auth.call_id)
    assert recovered == auth
    with pytest.raises(BudgetBusy):
        restarted.before_send(recovered)
    with pytest.raises(BudgetBusy):
        restarted.release(recovered)
    restarted.failure(recovered)
    restarted.failure(recovered)
    budget.mark_uncertain(*key, "dispatch_uncertain")
    balances(project, (0, 0, 80, 20))
    with pytest.raises(BudgetConflict):
        restarted.close(*key, call_ids=(uuid4(),), evidence_sha256=digest())
    closure = dict(call_ids=(auth.call_id,), evidence_sha256=digest())
    restarted.close(*key, **closure)
    restarted.close(*key, **closure)
    balances(project, (0, 0, 50, 50))
    provider = digest()
    restarted.response(auth, model=PRICE.model, input_tokens=33, output_tokens=0, provider_id_sha256=provider)
    summary = balances(project, (0, 0, 50, 50))
    assert summary["confirmed"] is None and summary["calculated"] == "33"
    proof = dict(amount=35, provider_id_sha256=provider, evidence_sha256=digest())
    for _ in range(2):
        SpendingLedger(factory).reconcile(recovered, **proof)
        summary = balances(project, (35, 0, 0, 65))
        assert summary["confirmed"] == "35" and summary["calculated"] == "33"
        assert summary["operations"][0]["requests"][0]["state"] == "settled"
    with pytest.raises(BudgetDenied):
        parent(project, 66)
    parent(project, 65)
    balances(project, (35, 65, 0, 0))


def test_settled_product_receipt_is_not_final_billing(project):
    scope, account, budget, spending = project
    plan = digest()
    row = budget.reserve_prepared("owner", account, scope, uuid4(), plan, 80)
    key = ("owner", account, row.operation_id, row.attempt_id)
    budget.start(*key)
    auth = reserve(project, key)
    spending.before_send(auth)
    spending.response(auth, model=PRICE.model)
    budget.settle_prepared("owner", account, scope, row.operation_id, row.attempt_id, plan, digest())
    assert balances(project, (30, 0, 50, 20))["calculated"] is None
    spending.reconcile(auth, amount=0, provider_id_sha256=digest(), evidence_sha256=digest())
    assert balances(project, (80, 0, 0, 20))["confirmed"] == "0"
    spending.close(*key, call_ids=(auth.call_id,), evidence_sha256=digest())
    balances(project, (0, 0, 0, 100))


@pytest.mark.parametrize("first", ["prepared", "ingestion"])
def test_both_last_money_winner_orders_and_cross_domain_replay(project, first):
    scope, account, budget, _ = project
    operation = uuid4()

    def admit(kind, operation):
        if kind == "prepared":
            return budget.reserve_prepared("owner", account, scope, operation, digest(), 80)
        return budget.reserve("owner", account, scope, operation, digest(), 70, ())

    second = "ingestion" if first == "prepared" else "prepared"
    winner = admit(first, operation)
    with pytest.raises(BudgetConflict):
        admit(second, operation)
    with pytest.raises(BudgetDenied):
        admit(second, uuid4())
    amount = winner.ceiling_microusd
    balances(project, (0, amount, 0, 100 - amount))


def test_two_parent_domains_race_for_last_funds(project):
    scope, account, budget, _ = project

    def admit(kind):
        if kind == "prepared":
            return budget.reserve_prepared("owner", account, scope, uuid4(), digest(), 80)
        return budget.reserve("owner", account, scope, uuid4(), digest(), 70, ())

    winners = [r for r in race(admit, ("prepared", "ingestion")) if r]
    assert len(winners) == 1
    amount = winners[0].ceiling_microusd
    balances(project, (0, amount, 0, 100 - amount))


def test_parallel_siblings_and_same_dispatch_race(project):
    _, _, _, spending = project
    key = parent(project)
    winners = [a for a in race(lambda limit: reserve(project, key, limit), (50, 31)) if a]
    assert len(winners) == 1
    auth = winners[0]

    def dispatch(call_id):
        replay = reserve(project, key, auth.maximum, call_id=call_id)
        spending.before_send(replay)
        return call_id

    sent = race(dispatch, (auth.call_id, auth.call_id))
    assert sent.count(auth.call_id) == 1
    reserve(project, key, 80 - auth.maximum)
    with pytest.raises(BudgetDenied):
        reserve(project, key, 1)
    balances(project, (0, 80 - auth.maximum, auth.maximum, 20))


def test_parent_attempt_identity_binding_and_safe_unsent_release(project):
    scope, account, budget, spending = project
    key = parent(project, start=False)
    auth = reserve(project, key)
    with pytest.raises(BudgetBusy):
        spending.before_send(auth)
    with pytest.raises(BudgetConflict):
        spending.before_send(replace(auth, attempt_id=uuid4()))
    with pytest.raises(BudgetConflict):
        spending.before_send(replace(auth, policy=replace(PRICE, revision="v2")))
    with pytest.raises(BudgetConflict):
        reserve(project, key, 20, call_id=auth.call_id)
    with pytest.raises(BudgetDenied):
        spending.recover("other", account, auth.call_id)
    with pytest.raises(BudgetDenied):
        spending.summary("other", scope.project_id)
    with pytest.raises(BudgetDenied):
        spending.summary("owner", scope.project_id, operation_id=uuid4())
    spending.release(auth)
    spending.release(auth)
    budget.start(*key)
    with pytest.raises(BudgetBusy):
        spending.before_send(auth)
    retry = reserve(project, key, 50, logical_id=auth.call_id, number=2)
    spending.before_send(retry)
    spending.failure(retry)
    with pytest.raises(BudgetDenied):
        reserve(project, key, 50, logical_id=auth.call_id, number=3)
    balances(project, (0, 30, 50, 20))


@pytest.mark.parametrize("problem", ["model", "overrun", "conflicting", "reused_proof"])
def test_conflicting_evidence_is_durable_and_freezes_admission(project, factory, problem):
    _, account, budget, spending = project
    key = parent(project)
    auth = reserve(project, key)
    sibling = reserve(project, key, 10)
    waiting = reserve(project, key, 5)
    spending.before_send(auth)
    spending.before_send(sibling)
    proof, provider = digest(), digest()
    if problem in ("conflicting", "reused_proof"):
        spending.reconcile(auth, amount=2, provider_id_sha256=provider, evidence_sha256=proof)
    with pytest.raises(BudgetUncertain):
        if problem == "model":
            spending.response(auth, model="unreviewed")
        elif problem == "overrun":
            spending.reconcile(auth, amount=51, provider_id_sha256=provider, evidence_sha256=proof)
        elif problem == "conflicting":
            spending.reconcile(auth, amount=1, provider_id_sha256=provider, evidence_sha256=digest())
        else:
            spending.reconcile(sibling, amount=1, provider_id_sha256=digest(), evidence_sha256=proof)
    with pytest.raises(BudgetUncertain):
        budget.status("owner", account)
    with pytest.raises(BudgetUncertain):
        SpendingLedger(factory).before_send(waiting)
    with pytest.raises(BudgetUncertain):
        parent(project, 1)
    with factory() as conn:
        rows = conn.execute("SELECT kind, amount FROM mf_spending.events "
                            "WHERE account_id=%s AND kind <> 'final'", (account,)).fetchall()
        assert len(rows) == 1
        if problem == "overrun":
            assert rows == [("overrun", 51)]


def test_cap_approval_is_exact_atomic_and_nonrenewing(project):
    _, account, _, spending = project
    parent(project, 100)
    proof = dict(expected_cap=100, new_cap=121, approval_sha256=digest())
    with pytest.raises(BudgetDenied):
        spending.increase("other", account, **proof)
    for _ in range(2):
        spending.increase("owner", account, **proof)
        balances(project, (0, 100, 0, 21))
    with pytest.raises(BudgetConflict):
        spending.increase("owner", account, expected_cap=100, new_cap=122, approval_sha256=digest())
    with pytest.raises(BudgetConflict):
        spending.increase("owner", account, expected_cap=121, new_cap=122, approval_sha256=proof["approval_sha256"])


def test_migration_reentry_unmodified_v1_and_spending_catalog_drift(project, factory):
    parent(project, 100)
    with factory() as conn:
        v1 = conn.execute("SELECT * FROM mf_execution.schema_migrations").fetchall()
        migrate(conn)
        assert conn.execute("SELECT * FROM mf_execution.schema_migrations").fetchall() == v1
        with pytest.raises(MigrationMismatch):
            with conn.transaction():
                conn.execute("ALTER TABLE mf_spending.calls ADD COLUMN unexpected integer")
                migrate(conn)
        migrate(conn)
    balances(project, (0, 100, 0, 0))


def test_exact_scope_and_bounded_requests_keep_whole_account_totals(project):
    scope, _, _, spending = project
    key = parent(project, 51)
    parent(project, 20)
    calls = [reserve(project, key, 1) for _ in range(51)]
    spending.before_send(calls[0])
    spending.response(calls[0], model=PRICE.model, input_tokens=1, output_tokens=0)
    view = spending.summary("owner", scope.project_id, operation_id=key[2])
    assert len(view["operations"]) == 1
    operation = view["operations"][0]
    assert operation["calculated"] == view["calculated"] == "1"
    assert operation["operation_id"] == str(key[2])
    assert len(operation["requests"]) == 50
    assert all(set(row) == {"call_id", "role", "model", "maximum", "state", "confirmed", "calculated"}
               for row in operation["requests"])
    assert (view["available"], view["reserved"], view["uncertain"]) == ("29", "70", "1")


def test_no_authorization_from_stale_repeatable_snapshot(project, factory):
    scope, account, _, _ = project
    with factory() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with pytest.raises(BudgetDenied):
            BudgetLedger._account(conn, "owner", account, lock=True)
    assert SpendingLedger(factory).summary("owner", scope.project_id)["operations"] == []
