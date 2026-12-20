"""Operator-only signatures and real loopback PostgreSQL accounting."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO, TextIOWrapper
import json
import sys
from threading import Barrier
from uuid import uuid4

import pytest

ed25519 = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ed25519")
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from nexaweave_execution import BudgetLedger, BudgetUncertain, migrate
from nexaweave_execution import spending_admin as admin
from nexaweave_execution.spending import PricePolicy, SpendingLedger
from test_source_bridge_postgres import factory, owned_fixture


DATABASE = "mirofish_operations_test"
OWNER = "mirofish_fixture"
PRICE = PricePolicy("generation", "model-1", "fixture", "effective-2026-12-20", 1_000_000, 1_000_000)


def digest():
    return sha256(uuid4().bytes).hexdigest()


def public(key):
    return key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()


def sign(key, statement):
    canonical = json.dumps(statement, sort_keys=True, separators=(",", ":")).encode("ascii")
    signature = key.sign(b"NexaWeave/spending-admin/v1\0" + canonical)
    return json.dumps(dict(statement=statement, signature=signature.hex())).encode("utf-8")


@pytest.fixture
def signers(monkeypatch):
    owner, billing = (ed25519.Ed25519PrivateKey.generate() for _ in range(2))
    scope = dict(database=DATABASE, owner_role=OWNER, principal="owner", project_id=str(uuid4()), account_id=str(uuid4()))
    route = dict(provider=PRICE.provider, policy_sha256=PRICE.fingerprint, billing_account_sha256=digest())
    trust = dict(scope, **route, owner_public_key=public(owner), billing_public_key=public(billing))
    monkeypatch.setenv("NEXAWEAVE_SPENDING_TRUST", json.dumps(trust))
    statement = dict(scope, action="increase", schema_version=1, expected_cap="100", new_cap="150",
                     currency="USD", unit="microUSD", evidence_sha256=digest(), issued_at=1000, expires_at=1300)
    return owner, billing, trust, statement


def test_signature_role_binding_and_no_unsigned_decisions(signers, monkeypatch):
    owner, billing, trust, body = signers
    raw = sign(owner, body)
    assert admin._verify("increase", DATABASE, OWNER, raw) == body
    for invalid in (json.dumps(body).encode(), b"{" + raw, b" " * 8193,
                    b'{"statement":{},' + raw[1:], raw.replace(b'"150"', b'"200"'), sign(billing, body)):
        with pytest.raises((ValueError, InvalidSignature)):
            admin.import_signed(lambda: pytest.fail("unexpected database access"), "increase", DATABASE, OWNER, invalid)
    monkeypatch.setenv("NEXAWEAVE_SPENDING_TRUST", json.dumps(dict(trust, owner_public_key=public(billing))))
    with pytest.raises(admin.Refused):
        admin._verify("increase", DATABASE, OWNER, sign(billing, body))
    monkeypatch.delenv("NEXAWEAVE_SPENDING_TRUST")
    with pytest.raises(KeyError):
        admin._verify("increase", DATABASE, OWNER, raw)


@pytest.mark.parametrize("change", [
    dict(schema_version=True), dict(currency="EUR"), dict(unit="USD"), dict(expected_cap="0100"),
    dict(new_cap=200), dict(new_cap="100"), dict(debug="sensitive"), dict(principal="another"),
    dict(account_id=str(uuid4())), dict(project_id=str(uuid4())), dict(issued_at=0),
])
def test_even_signed_bad_or_out_of_scope_terms_refused(signers, change):
    owner, _, _, body = signers
    with pytest.raises(admin.Refused):
        admin._verify("increase", DATABASE, OWNER, sign(owner, dict(body, **change)))


def test_cli_sanitizes_rejection(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", TextIOWrapper(BytesIO(b'{"private":"sensitive"}')))
    monkeypatch.delenv("NEXAWEAVE_APPSTORE_DSN", raising=False)
    monkeypatch.delenv("MIROFISH_APPSTORE_DSN", raising=False)
    assert admin.main(["increase", "--database", DATABASE, "--owner-role", OWNER]) == 2
    result = capsys.readouterr()
    assert result.out == "" and result.err == "allowance_import_refused\n"


@pytest.fixture
def account(factory, signers, monkeypatch):
    owner, billing, trust, body = signers
    with factory() as conn:
        migrate(conn)
        now = conn.execute("SELECT floor(extract(epoch FROM clock_timestamp()))::bigint").fetchone()[0]
    _, scope, _ = owned_fixture(factory)
    account_id = uuid4()
    budget = BudgetLedger(factory)
    budget.create_account("owner", scope.project_id, account_id, 100)
    trust.update(account_id=str(account_id), project_id=str(scope.project_id))
    body.update(account_id=str(account_id), project_id=str(scope.project_id), issued_at=now, expires_at=now + 300)
    monkeypatch.setenv("NEXAWEAVE_SPENDING_TRUST", json.dumps(trust))
    return owner, billing, trust, body, scope, account_id, budget


@pytest.mark.postgres
def test_concurrent_same_approval_once_and_loopback_cli(factory, account, monkeypatch, capsys):
    owner, _, _, body, _, account_id, budget = account
    raw = sign(owner, body)
    barrier = Barrier(2)

    def apply(_):
        barrier.wait(timeout=10)
        try:
            admin.import_signed(factory, "increase", DATABASE, OWNER, raw)
        except admin.Refused:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(apply, range(2))) == [False, True]
    assert budget.status("owner", account_id).cap_microusd == 150
    stale = dict(body, issued_at=1, expires_at=301, expected_cap="150", new_cap="200", evidence_sha256=digest())
    with pytest.raises(admin.Refused):
        admin.import_signed(factory, "increase", DATABASE, OWNER, sign(owner, stale))
    from nexaweave_execution import operator_bootstrap
    monkeypatch.setattr(operator_bootstrap, "_connection_factory", lambda database, role: factory)
    second = sign(owner, dict(body, expected_cap="150", new_cap="175", evidence_sha256=digest()))
    monkeypatch.setattr(sys, "stdin", TextIOWrapper(BytesIO(second)))
    assert admin.main(["increase", "--database", DATABASE, "--owner-role", OWNER]) == 0
    result = capsys.readouterr()
    assert result.err == "" and json.loads(result.out) == {"schema_version": 1, "status": "applied", "action": "increase"}
    assert budget.status("owner", account_id).cap_microusd == 175


def billed_item(factory, account, *, reference=True):
    owner, billing, trust, body, scope, account_id, budget = account
    parent = budget.reserve("owner", account_id, scope, uuid4(), digest(), 80, ())
    key = ("owner", account_id, parent.operation_id, parent.attempt_id)
    budget.start(*key)
    spending = SpendingLedger(factory)
    auth = spending.reserve(*key, uuid4(), policy=PRICE, input_sha256=digest(), input_tokens=40, output_tokens=10)
    spending.before_send(auth)
    provider = sha256((PRICE.provider + "\0" + str(uuid4())).encode()).hexdigest()
    spending.response(auth, model=PRICE.model, input_tokens=30, output_tokens=5, cached_tokens=0,
                      provider_id_sha256=provider if reference else None)
    budget.mark_uncertain(*key, "dispatch_uncertain")
    spending.close(*key, call_ids=(auth.call_id,), evidence_sha256=digest())
    with factory() as conn:
        sent, now = conn.execute(
            "SELECT floor(extract(epoch FROM possible_at))::bigint, floor(extract(epoch FROM clock_timestamp()))::bigint "
            "FROM mf_spending.calls WHERE account_id=%s AND call_id=%s", (account_id, auth.call_id)).fetchone()
    item = {k: v for k, v in body.items() if k not in {"expected_cap", "new_cap"}}
    item.update(action="reconcile", provider=PRICE.provider, billing_account_sha256=trust["billing_account_sha256"],
                policy_sha256=PRICE.fingerprint, operation_id=str(auth.operation_id), attempt_id=str(auth.attempt_id),
                call_id=str(auth.call_id), input_sha256=auth.input_sha256, model=PRICE.model, role=PRICE.role,
                provider_id_sha256=provider, request_at=sent, input_tokens=30, output_tokens=5, cached_tokens=0,
                items=1, amount="35", final=True, issued_at=now, expires_at=now + 300)
    return item


@pytest.mark.postgres
def test_verified_final_after_recovery_no_duplicate_or_cross_role_reuse(factory, account):
    owner, billing, _, body, _, account_id, budget = account
    item = billed_item(factory, account)
    assert budget.status("owner", account_id).remaining_microusd == 50
    with pytest.raises(InvalidSignature):
        admin.import_signed(factory, "reconcile", DATABASE, OWNER, sign(owner, item))
    for change in (dict(final=False), dict(provider_id_sha256=digest()), dict(provider="different"),
                   dict(model="other"), dict(input_sha256=digest()), dict(request_at=item["request_at"] - 1),
                   dict(request_at=item["request_at"] - 1, input_tokens=41),
                   dict(provider_id_sha256=digest(), output_tokens=11, amount="51"),
                   dict(attempt_id=str(uuid4())), dict(policy_sha256=digest()), dict(billing_account_sha256=digest())):
        with pytest.raises(admin.Refused):
            admin.import_signed(factory, "reconcile", DATABASE, OWNER, sign(billing, dict(item, **change)))
    raw = sign(billing, item)
    admin.import_signed(factory, "reconcile", DATABASE, OWNER, raw)
    assert budget.status("owner", account_id).remaining_microusd == 65
    with pytest.raises(admin.Refused):
        admin.import_signed(factory, "reconcile", DATABASE, OWNER, raw)
    with pytest.raises(admin.Refused):
        admin.import_signed(factory, "increase", DATABASE, OWNER, sign(owner, body))
    assert budget.status("owner", account_id).cap_microusd == 100


@pytest.mark.postgres
def test_unmatched_id_keeps_hold(factory, account):
    _, billing, _, _, _, account_id, budget = account
    item = billed_item(factory, account, reference=False)
    with pytest.raises(admin.Refused):
        admin.import_signed(factory, "reconcile", DATABASE, OWNER, sign(billing, item))
    assert budget.status("owner", account_id).remaining_microusd == 50


@pytest.mark.postgres
@pytest.mark.parametrize(("change", "kind"), [
    (dict(amount="51"), "overrun"),
    (dict(input_tokens=41, amount="51"), "overrun"),
    (dict(input_tokens=41), "overrun"),
    (dict(output_tokens=11), "overrun"),
    (dict(items=2), "overrun"),
    (dict(input_tokens=31), "conflict"),
    (dict(output_tokens=6), "conflict"),
    (dict(cached_tokens=1), "conflict"),
    (dict(cached_tokens=31), "conflict"),
    (dict(items=0), "conflict"),
])
def test_attributed_discrepancy_freezes_across_outer_transaction(factory, account, change, kind):
    _, billing, _, _, _, account_id, budget = account
    item = billed_item(factory, account)
    item.update(change)
    raw = sign(billing, item)
    with pytest.raises(BudgetUncertain):
        admin.import_signed(factory, "reconcile", DATABASE, OWNER, raw)
    with pytest.raises(admin.Refused):
        admin.import_signed(factory, "reconcile", DATABASE, OWNER, raw)
    with pytest.raises(BudgetUncertain):
        budget.status("owner", account_id)
    with factory() as conn:
        assert conn.execute(
            "SELECT kind,amount,evidence_sha256,provider_id_sha256 FROM mf_spending.events WHERE account_id=%s",
            (account_id,)).fetchall() == [(kind, int(item["amount"]), item["evidence_sha256"], item["provider_id_sha256"])]
        assert conn.execute(
            "SELECT confirmed,state FROM mf_spending.calls WHERE account_id=%s",
            (account_id,)).fetchall() == [(None, "uncertain")]
