"""Local operator import of signed allowance decisions. No provider access."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
import json
import os
import re
import sys

from .budget import (BudgetLedger, BudgetUncertain, _fingerprint, _principal,
                     _transaction, _uuid)
from .spending import SpendingLedger, _label, _units

_CONTEXT = b"NexaWeave/spending-admin/v1\0"
_LIMIT = 8192
_SCOPE = {"database", "owner_role", "principal", "project_id", "account_id"}
_ROUTE = {"provider", "billing_account_sha256", "policy_sha256"}
_COMMON = _SCOPE | {"schema_version", "action", "currency", "unit", "issued_at", "expires_at", "evidence_sha256"}
_INCREASE = {"expected_cap", "new_cap"}
_FINAL = _ROUTE | {"operation_id", "attempt_id", "call_id", "input_sha256", "role", "model",
                   "provider_id_sha256", "request_at", "input_tokens", "output_tokens",
                   "cached_tokens", "items", "amount", "final"}


class Refused(ValueError):
    """Generic rejection. Never print the envelope, verifier inputs or DSN."""


def _require(valid):
    if not valid:
        raise Refused()


def _unique(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs))
    return obj


def _object(raw):
    _require(type(raw) is bytes and 0 < len(raw) <= _LIMIT)
    result = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    _require(type(result) is dict)
    return result


def _amount(value):
    _require(type(value) is str and re.fullmatch(r"0|[1-9][0-9]{0,18}", value))
    return _units(int(value))


def _verify(action, database, owner_role, raw):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    _require(action in ("increase", "reconcile"))
    trust = _object(os.environ["NEXAWEAVE_SPENDING_TRUST"].encode("utf-8"))
    billing = "billing_public_key" in trust
    owner = "owner_public_key" in trust
    _require(set(trust) == _SCOPE | ({"owner_public_key"} if owner else set())
             | (_ROUTE | {"billing_public_key"} if billing else set()))
    _require((action == "increase" and owner) or (action == "reconcile" and billing))
    if owner and billing:
        _require(trust["owner_public_key"] != trust["billing_public_key"])
    _require(trust["database"] == database and trust["owner_role"] == owner_role)
    _principal(trust["principal"])
    _uuid(trust["account_id"])
    _uuid(trust["project_id"])

    envelope = _object(raw)
    _require(set(envelope) == {"statement", "signature"})
    statement = envelope["statement"]
    _require(type(statement) is dict and set(statement) == _COMMON | (_INCREASE if action == "increase" else _FINAL))
    _require(type(envelope["signature"]) is str and re.fullmatch("[0-9a-f]{128}", envelope["signature"]))
    public_key = _fingerprint(trust["owner_public_key" if action == "increase" else "billing_public_key"])
    canonical = json.dumps(statement, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                           allow_nan=False).encode("ascii")
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key)).verify(
        bytes.fromhex(envelope["signature"]), _CONTEXT + canonical)

    _require(type(statement["schema_version"]) is int and statement["schema_version"] == 1)
    _require(statement["action"] == action and statement["currency"] == "USD" and statement["unit"] == "microUSD")
    _require(all(statement[k] == trust[k] for k in _SCOPE))
    _fingerprint(statement["evidence_sha256"])
    _require(0 < _units(statement["expires_at"]) - _units(statement["issued_at"]) <= 600)
    if action == "increase":
        _require(0 < _amount(statement["expected_cap"]) < _amount(statement["new_cap"]))
    else:
        _require(statement["final"] is True and all(statement[k] == trust[k] for k in _ROUTE))
        _label(statement["provider"])
        for field in ("billing_account_sha256", "policy_sha256", "input_sha256", "provider_id_sha256"):
            _fingerprint(statement[field])
        for field in ("operation_id", "attempt_id", "call_id"):
            _uuid(statement[field])
        _require(_units(statement["request_at"]) <= statement["issued_at"])
        for field in ("input_tokens", "output_tokens", "cached_tokens", "items"):
            _units(statement[field])
        _amount(statement["amount"])
    return statement


def _match_item(conn, ledger, statement):
    auth = ledger.recover(statement["principal"], _uuid(statement["account_id"]), _uuid(statement["call_id"]))
    _require(not auth.policy.free and auth.policy.fingerprint == statement["policy_sha256"])
    _require((auth.policy.role, auth.policy.model, auth.policy.provider) ==
             (statement["role"], statement["model"], statement["provider"]))
    _require((str(auth.operation_id), str(auth.attempt_id), auth.input_sha256) ==
             (statement["operation_id"], statement["attempt_id"], statement["input_sha256"]))
    # The response must have attributed the provider ID before this import.
    # A signed item cannot create its own match for a missing transport receipt.
    row = conn.execute(
        "SELECT provider_id_sha256,response,floor(extract(epoch FROM possible_at))::bigint,"
        "floor(extract(epoch FROM response_at))::bigint FROM mf_spending.calls "
        "WHERE account_id=%s AND call_id=%s AND possible_at IS NOT NULL AND response_at IS NOT NULL",
        (auth.account_id, auth.call_id)).fetchone()
    _require(row is not None)
    provider_id, response, sent, received = row
    _require(type(response) is dict and provider_id == response.get("provider_id_sha256")
             == statement["provider_id_sha256"] and response.get("model") == statement["model"])
    _require(sent <= statement["request_at"] <= received <= statement["issued_at"])
    return auth


def import_signed(connect, action, database, owner_role, raw):
    """Verify server trust first, then hold the account lock across replay check and write."""
    statement = _verify(action, database, owner_role, raw)
    principal, account_id = statement["principal"], _uuid(statement["account_id"])
    proof = statement["evidence_sha256"]
    frozen = False
    with _transaction(connect) as conn:
        account = BudgetLedger._account(conn, principal, account_id, lock=True)
        _require(account[2] == _uuid(statement["project_id"]))
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,720107))", (proof,))
        _require(conn.execute(
            "SELECT 1 FROM mf_spending.events WHERE evidence_sha256=%s UNION ALL "
            "SELECT 1 FROM mf_spending.cap_increases WHERE approval_sha256=%s LIMIT 1",
            (proof, proof)).fetchone() is None)
        now = conn.execute("SELECT floor(extract(epoch FROM clock_timestamp()))::bigint").fetchone()[0]
        _require(statement["issued_at"] <= now < statement["expires_at"])
        ledger = SpendingLedger(lambda: nullcontext(conn))
        if statement["action"] == "increase":
            BudgetLedger._totals(conn, account_id)
            ledger.increase(principal, account_id, expected_cap=_amount(statement["expected_cap"]),
                            new_cap=_amount(statement["new_cap"]), approval_sha256=proof)
        else:
            auth = _match_item(conn, ledger, statement)
            # After attribution, discrepant usage must survive the refusal.
            usage = {k: statement[k] for k in ("input_tokens", "output_tokens", "cached_tokens", "items")}
            try:
                ledger.reconcile(auth, amount=_amount(statement["amount"]), usage=usage,
                                 provider_id_sha256=statement["provider_id_sha256"], evidence_sha256=proof)
            except BudgetUncertain:
                # Preserve the ledger's durable overrun/conflict record when
                # the inner savepoint has committed. Report failure after commit.
                frozen = True
    if frozen:
        raise BudgetUncertain()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False, exit_on_error=False)
    parser.add_argument("action", choices=("increase", "reconcile"))
    parser.add_argument("--database", required=True)
    parser.add_argument("--owner-role", required=True)
    try:
        args, unknown = parser.parse_known_args(argv)
        _require(not unknown and sys.stdin.buffer is not None)
        raw = sys.stdin.buffer.read(_LIMIT + 1)
        from .operator_bootstrap import _connection_factory
        connect = _connection_factory(args.database, args.owner_role)
        import_signed(connect, args.action, args.database, args.owner_role, raw)
    except Exception:
        print("allowance_import_refused", file=sys.stderr)
        return 2
    print(json.dumps({"schema_version": 1, "action": args.action, "status": "applied"}, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
