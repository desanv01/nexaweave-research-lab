"""Request authorization within an existing operation reservation.

Only the trusted transport owns this API. It must authenticate the project,
check the current plan and tariff, disable SDK resends and bound the request
before invoking before_send. No transaction spans a network operation.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import KW_ONLY, asdict, dataclass
from uuid import UUID

from psycopg.types.json import Jsonb

from .budget import personal_flash
from .budget import (MAX_MONEY, BudgetBusy, BudgetConflict, BudgetDenied, BudgetLedger,
                     BudgetUncertain, InvalidBudget, ReservationState, _fingerprint,
                     _money, _principal, _transaction, _uuid)

_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}\Z")
_ROLES = ("generation", "embedding", "reranking", "vision")


def _label(value):
    if type(value) is not str or not _LABEL.fullmatch(value):
        raise InvalidBudget()
    return value


def _units(value):
    if type(value) is not int or not 0 <= value <= MAX_MONEY:
        raise InvalidBudget()
    return value


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class PricePolicy:
    """Reviewed tariff. Rates are integer micro-USD per million tokens or per item.

    The version identifies the exact provider route and billing terms. Include
    reasoning and tool overhead in token limits. Routes with different billing
    units or rounding must supply a conservative equivalent or stay disabled.
    """

    role: str
    model: str
    provider: str
    revision: str
    input_per_million: int
    output_per_million: int
    _: KW_ONLY
    cached_per_million: int | None = None
    per_item: int = 0
    free: bool = False

    def __post_init__(self):
        if _label(self.role) not in _ROLES or type(self.free) is not bool:
            raise InvalidBudget()
        for value in (self.model, self.provider, self.revision):
            _label(value)
        rates = [self.input_per_million, self.output_per_million, self.per_item]
        if self.cached_per_million is not None:
            rates.append(self.cached_per_million)
        if self.free != (max(_units(v) for v in rates) == 0):
            raise InvalidBudget()

    @property
    def fingerprint(self):
        return _digest(asdict(self))

    def cost(self, input_tokens, output_tokens, items=1, *, cached_tokens=None):
        inputs, outputs, items = _units(input_tokens), _units(output_tokens), _money(items)
        cache_rate = self.input_per_million if self.cached_per_million is None else self.cached_per_million
        if cached_tokens is None:
            numerator = inputs * max(self.input_per_million, cache_rate)
        else:
            cached = _units(cached_tokens)
            if cached > inputs:
                raise InvalidBudget()
            numerator = (inputs - cached) * self.input_per_million + cached * cache_rate
        numerator += outputs * self.output_per_million
        return _units((numerator + 999_999) // 1_000_000 + items * self.per_item)

    def maximum(self, input_tokens, output_tokens, items=1):
        result = self.cost(input_tokens, output_tokens, items)
        if not self.free and result == 0:
            raise InvalidBudget()
        return result


@dataclass(frozen=True)
class Authorization:
    principal: str
    account_id: UUID
    operation_id: UUID
    attempt_id: UUID
    call_id: UUID
    policy: PricePolicy
    input_sha256: str
    input_tokens: int
    output_tokens: int
    items: int
    logical_id: UUID
    number: int

    @property
    def maximum(self):
        return self.policy.maximum(self.input_tokens, self.output_tokens, self.items)

    def binding(self):
        return (self.operation_id, self.logical_id, self.number, self.input_sha256, asdict(self.policy),
                self.input_tokens, self.output_tokens, self.items, self.maximum)


# Admission and status use exactly the same computation. A v1 settlement
# conservatively consumes the ceiling unless an exhaustive closure proves the
# unused portion permanently fenced. A calculated cost never reduces exposure.
_TOTALS = """
WITH calls AS (
    SELECT account_id, operation_id, count(*) AS inventory,
           sum(maximum) FILTER (WHERE state <> 'released') AS allocated,
           sum(maximum) FILTER (WHERE state IN ('possible','sent','uncertain')) AS risk,
           sum(confirmed) AS confirmed, sum(calculated) AS calculated,
           bool_or(state='reserved') AS pending,
           bool_or(possible_at IS NOT NULL) AS dispatched,
           bool_or(confirmed IS DISTINCT FROM e.amount OR
                   (e.amount IS NOT NULL AND c.provider_id_sha256 IS DISTINCT FROM e.provider_id_sha256)) AS mismatch
    FROM mf_spending.calls c
    LEFT JOIN (SELECT account_id, call_id, amount, provider_id_sha256 FROM mf_spending.events
               WHERE kind='final') e USING(account_id,call_id)
    WHERE account_id=%(account)s GROUP BY account_id,operation_id
), amounts AS (
    SELECT r.state, r.ceiling_microusd AS ceiling, o.closed_at IS NOT NULL AS closed,
           coalesce(c.risk,0) AS risk, coalesce(c.confirmed,0) AS debit,
           c.confirmed, c.calculated,
           (o.account_id IS NOT NULL AND (
               c.account_id IS NULL OR o.attempt_id <> r.attempt_id OR
               o.ceiling <> r.ceiling_microusd OR o.fingerprint <> r.fingerprint OR
               c.allocated > o.ceiling OR c.mismatch OR
               (r.state IN ('reserved','released') AND c.dispatched) OR
               (o.closed_at IS NOT NULL AND (r.state NOT IN ('settled','uncertain') OR c.pending
                                             OR c.inventory <> o.closure_count))
           )) AS invalid
    FROM mf_execution.reservations r
    LEFT JOIN mf_spending.operations o USING(account_id,operation_id)
    LEFT JOIN calls c USING(account_id,operation_id)
    WHERE r.account_id=%(account)s
)
SELECT sum(CASE WHEN closed THEN debit WHEN state='settled' THEN ceiling-risk ELSE debit END),
       sum(CASE WHEN NOT closed AND state IN ('reserved','started') THEN ceiling-debit-risk ELSE 0 END),
       sum(CASE WHEN closed OR state IN ('started','settled') THEN risk
                WHEN state='uncertain' THEN ceiling-debit ELSE 0 END),
       sum(confirmed), sum(calculated),
       coalesce(bool_or(invalid),false) OR EXISTS (
           SELECT FROM mf_spending.events WHERE account_id=%(account)s AND kind <> 'final'
       )
FROM amounts
"""


def account_totals(conn, account_id):
    row = conn.execute(_TOTALS, {"account": account_id}).fetchone()
    if row[5]:
        raise BudgetUncertain()
    return (int(row[0] or 0), int(row[1] or 0), int(row[2] or 0), row[3], row[4])


def _spendable(conn, account):
    accounted, reserved, uncertain, _, _ = account_totals(conn, account[0])
    if not personal_flash(account[0]) and accounted + reserved + uncertain > account[3]:
        raise BudgetUncertain()


def _parent(conn, principal, account_id, operation_id, attempt_id):
    # Same account lock as queue, cancellation and terminal publication. No
    # domain authority locks are acquired below this point.
    account = BudgetLedger._account(conn, _principal(principal), _uuid(account_id), lock=True)
    parent = BudgetLedger._row(conn, account_id, _uuid(operation_id))
    if not parent:
        raise BudgetDenied()
    if parent.attempt_id != _uuid(attempt_id):
        raise BudgetConflict()
    row = conn.execute("SELECT attempt_id, fingerprint, ceiling, closure_sha256 "
                       "FROM mf_spending.operations WHERE account_id=%s AND operation_id=%s",
                       (account_id, operation_id)).fetchone()
    if row and row[:3] != (parent.attempt_id, parent.fingerprint, parent.ceiling_microusd):
        raise BudgetUncertain()
    return account, parent, row[3] if row else None


def _call(conn, auth):
    row = conn.execute(
        "SELECT operation_id,logical_id,number,input_sha256,policy,input_tokens,output_tokens,items,maximum,"
        "state,response,provider_id_sha256 FROM mf_spending.calls WHERE account_id=%s AND call_id=%s",
        (auth.account_id, auth.call_id)).fetchone()
    if row and row[:9] != auth.binding():
        raise BudgetConflict()
    return row[9:] if row else None


def _locked(conn, auth):
    if type(auth) is not Authorization or type(auth.policy) is not PricePolicy:
        raise InvalidBudget()
    account, parent, closure = _parent(conn, auth.principal, auth.account_id, auth.operation_id, auth.attempt_id)
    row = _call(conn, auth)
    if not row:
        raise BudgetDenied()
    return account, parent, closure, *row


def _event(conn, auth, kind, provider_id, evidence, amount=None):
    if kind != "final" and conn.execute(
            "SELECT 1 FROM mf_spending.events WHERE account_id=%s AND call_id=%s AND kind=%s "
            "AND evidence_sha256=%s AND provider_id_sha256 IS NOT DISTINCT FROM %s "
            "AND amount IS NOT DISTINCT FROM %s",
            (auth.account_id, auth.call_id, kind, evidence, provider_id, amount)).fetchone():
        return None
    return conn.execute(
        "INSERT INTO mf_spending.events(account_id,call_id,kind,provider_id_sha256,evidence_sha256,amount) "
        "VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING event_id",
        (auth.account_id, auth.call_id, kind, provider_id, evidence, amount)).fetchone()


def _provider_bound(conn, auth, current, supplied):
    if supplied is None:
        return True
    if current is not None:
        return current == supplied
    # Serialize receipt identifiers across projects as well as within one account.
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,720106))", (supplied,))
    if conn.execute("SELECT 1 FROM mf_spending.calls WHERE provider_id_sha256=%s", (supplied,)).fetchone():
        return False
    conn.execute("UPDATE mf_spending.calls SET provider_id_sha256=%s WHERE account_id=%s AND call_id=%s",
                 (supplied, auth.account_id, auth.call_id))
    return True


class SpendingLedger:
    def __init__(self, connection_factory):
        if not callable(connection_factory):
            raise InvalidBudget()
        self._connect = connection_factory

    def recover(self, principal, account_id, call_id):
        """Rebuild an existing binding for reconciliation without renewing it."""
        principal, account_id, call_id = _principal(principal), _uuid(account_id), _uuid(call_id)
        with _transaction(self._connect) as conn:
            BudgetLedger._account(conn, principal, account_id, lock=True)
            row = conn.execute(
                "SELECT operation_id,attempt_id,policy,input_sha256,input_tokens,output_tokens,items,logical_id,number "
                "FROM mf_spending.calls JOIN mf_spending.operations USING(account_id,operation_id) "
                "WHERE account_id=%s AND call_id=%s", (account_id, call_id)).fetchone()
            if not row:
                raise BudgetDenied()
            operation, attempt, policy, digest, inputs, outputs, items, logical_id, number = row
            try:
                auth = Authorization(principal, account_id, operation, attempt, call_id, PricePolicy(**policy),
                                     _fingerprint(digest), inputs, outputs, items, logical_id, number)
                _locked(conn, auth)
            except (TypeError, InvalidBudget, BudgetConflict):
                raise BudgetUncertain() from None
            return auth

    def increase(self, principal, account_id, *, expected_cap, new_cap, approval_sha256):
        """Apply an independently verified owner approval once, with compare-and-set."""
        principal, account_id = _principal(principal), _uuid(account_id)
        if _money(expected_cap) >= _money(new_cap):
            raise InvalidBudget()
        approval = _fingerprint(approval_sha256)
        with _transaction(self._connect) as conn:
            account = BudgetLedger._account(conn, principal, account_id, lock=True)
            prior = conn.execute("SELECT account_id, principal, old_cap, new_cap "
                                 "FROM mf_spending.cap_increases WHERE approval_sha256=%s", (approval,)).fetchone()
            if prior == (account_id, principal, expected_cap, new_cap):
                return
            if prior or account[3] != expected_cap:
                raise BudgetConflict()
            conn.execute("INSERT INTO mf_spending.cap_increases "
                         "(approval_sha256,account_id,principal,old_cap,new_cap) VALUES (%s,%s,%s,%s,%s)",
                         (approval, account_id, principal, expected_cap, new_cap))
            conn.execute("UPDATE mf_execution.accounts SET cap_microusd=%s WHERE account_id=%s", (new_cap, account_id))

    def reserve(self, principal, account_id, operation_id, attempt_id, call_id, *,
                policy, input_sha256, input_tokens, output_tokens, items=1, number=1, logical_id=None, ingestion=False):
        if type(policy) is not PricePolicy:
            raise InvalidBudget()
        auth = Authorization(_principal(principal), _uuid(account_id), _uuid(operation_id), _uuid(attempt_id),
                             _uuid(call_id), policy, _fingerprint(input_sha256), _units(input_tokens),
                             _units(output_tokens), _money(items), _uuid(call_id if logical_id is None else logical_id),
                             _money(number))
        maximum = auth.maximum
        with _transaction(self._connect) as conn:
            account, parent, closure = _parent(conn, principal, account_id, operation_id, attempt_id)
            if _call(conn, auth):
                # Recover the same identity, never a fresh dispatch right.
                return auth
            if closure or parent.state not in (ReservationState.reserved, ReservationState.started):
                raise BudgetBusy()
            _spendable(conn, account)
            prior = conn.execute(
                "SELECT number,input_sha256,policy,state FROM mf_spending.calls "
                "WHERE account_id=%s AND operation_id=%s AND logical_id=%s ORDER BY number DESC LIMIT 1",
                (account_id, operation_id, auth.logical_id)).fetchone()
            if (not prior and number != 1 or prior and (
                    prior[:3] != (number - 1, input_sha256, asdict(policy))
                    or prior[3] not in ('uncertain', 'released', 'charged'))):
                raise BudgetConflict()
            allocated = conn.execute(
                "SELECT coalesce(sum(maximum),0) FROM mf_spending.calls "
                "WHERE account_id=%s AND operation_id=%s AND state <> 'released'",
                (account_id, operation_id)).fetchone()[0]
            # An ingestion can discover more passages while it runs. Grow its
            # hold before dispatch, under the same account lock and transaction
            # as the new call. Previous receipts and released calls stay intact.
            hold = parent.ceiling_microusd
            needed = int(allocated) + maximum
            if needed > hold:
                if not (ingestion is True and personal_flash(account_id)
                        and parent.state == ReservationState.started
                        and policy.provider == "deepseek" and policy.model == "deepseek-flash"):
                    raise BudgetDenied()
                hold = _money(needed)
                if conn.execute(
                    "UPDATE mf_execution.reservations SET ceiling_microusd=%s "
                    "WHERE account_id=%s AND operation_id=%s AND attempt_id=%s "
                    "AND state='started' AND ceiling_microusd=%s",
                    (hold, account_id, operation_id, attempt_id, parent.ceiling_microusd)
                ).rowcount != 1:
                    raise BudgetConflict()
                conn.execute("UPDATE mf_spending.operations SET ceiling=%s "
                             "WHERE account_id=%s AND operation_id=%s AND attempt_id=%s",
                             (hold, account_id, operation_id, attempt_id))
            conn.execute(
                "INSERT INTO mf_spending.operations(account_id,operation_id,attempt_id,fingerprint,ceiling) "
                "VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                (account_id, operation_id, attempt_id, parent.fingerprint, hold))
            conn.execute(
                "INSERT INTO mf_spending.calls(account_id,operation_id,call_id,logical_id,number,input_sha256,"
                "policy,input_tokens,output_tokens,items,maximum,state) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'reserved')",
                (account_id, operation_id, call_id, auth.logical_id, number, input_sha256, Jsonb(asdict(policy)),
                 input_tokens, output_tokens, items, maximum))
        return auth

    def before_send(self, auth):
        """Consume this authorization once. A lost commit reply must not cause a resend."""
        with _transaction(self._connect) as conn:
            account, parent, closure, state, _, _ = _locked(conn, auth)
            if closure or parent.state != ReservationState.started or state != "reserved":
                raise BudgetBusy()
            _spendable(conn, account)
            conn.execute("UPDATE mf_spending.calls SET state='possible',possible_at=clock_timestamp() "
                         "WHERE account_id=%s AND call_id=%s", (auth.account_id, auth.call_id))

    def release(self, auth):
        """Fence a request that has never crossed the dispatch boundary."""
        with _transaction(self._connect) as conn:
            _, _, _, state, _, _ = _locked(conn, auth)
            if state == "released":
                return
            if state != "reserved":
                raise BudgetBusy()
            conn.execute("UPDATE mf_spending.calls SET state='released' WHERE account_id=%s AND call_id=%s",
                         (auth.account_id, auth.call_id))

    def failure(self, auth):
        with _transaction(self._connect) as conn:
            _, _, _, state, _, _ = _locked(conn, auth)
            if state in ("released", "reserved"):
                raise BudgetBusy()
            if state == "possible":
                conn.execute("UPDATE mf_spending.calls SET state='uncertain',failed_at=clock_timestamp() "
                             "WHERE account_id=%s AND call_id=%s", (auth.account_id, auth.call_id))

    def response(self, auth, *, model, input_tokens=None, output_tokens=None,
                 cached_tokens=None, provider_id_sha256=None):
        """Persist sanitized usage. Even complete usage is not a final invoice."""
        if provider_id_sha256 is not None:
            _fingerprint(provider_id_sha256)
        for value in (input_tokens, output_tokens, cached_tokens):
            if value is not None:
                _units(value)
        body = dict(model=_label(model), input_tokens=input_tokens, output_tokens=output_tokens,
                    cached_tokens=cached_tokens, provider_id_sha256=provider_id_sha256)
        anomaly = None
        with _transaction(self._connect) as conn:
            _, _, _, state, saved, provider = _locked(conn, auth)
            if state in ("reserved", "released"):
                raise BudgetBusy()
            if saved is not None and saved != body:
                anomaly = "conflict"
            elif not _provider_bound(conn, auth, provider, provider_id_sha256):
                anomaly = "conflict"
            elif model != auth.policy.model:
                anomaly = "substitution"
            elif ((input_tokens is not None and input_tokens > auth.input_tokens)
                  or (output_tokens is not None and output_tokens > auth.output_tokens)
                  or (cached_tokens is not None and cached_tokens > (
                      input_tokens if input_tokens is not None else auth.input_tokens))):
                anomaly = "overrun"
            if saved is None:
                calculated = None
                if anomaly is None and input_tokens is not None and output_tokens is not None:
                    calculated = auth.policy.cost(input_tokens, output_tokens, auth.items, cached_tokens=cached_tokens)
                conn.execute(
                    "UPDATE mf_spending.calls SET response=%s, response_at=clock_timestamp(), calculated=%s, "
                    "state=CASE WHEN confirmed IS NOT NULL THEN state ELSE %s END "
                    "WHERE account_id=%s AND call_id=%s",
                    (Jsonb(body), calculated, "uncertain" if anomaly else "sent", auth.account_id, auth.call_id))
            if anomaly:
                _event(conn, auth, anomaly, provider_id_sha256, _digest(body))
        if anomaly:
            # Raise outside the transaction so the account stays frozen.
            raise BudgetUncertain()

    def reconcile(self, auth, *, amount, provider_id_sha256, evidence_sha256, usage=None):
        """Record an independently verified, attributable final USD charge.

        The trusted importer must verify provider, billing account, call, model,
        time window, currency and units, then hash that scoped provider request
        ID and the itemized final proof. A usage report alone cannot call this.
        """
        amount = _units(amount)
        provider_id = _fingerprint(provider_id_sha256)
        proof = _fingerprint(evidence_sha256)
        fields = ("input_tokens", "output_tokens", "cached_tokens", "items")
        if usage is not None:
            if type(usage) is not dict or set(usage) != set(fields):
                raise InvalidBudget()
            usage = {key: _units(usage[key]) for key in fields}
        with _transaction(self._connect) as conn:
            _, _, closure, state, response, provider = _locked(conn, auth)
            if state in ("reserved", "released"):
                raise BudgetBusy()
            prior = conn.execute(
                "SELECT provider_id_sha256,evidence_sha256,amount FROM mf_spending.events "
                "WHERE account_id=%s AND call_id=%s AND kind='final'", (auth.account_id, auth.call_id)).fetchone()
            if amount > auth.maximum or (usage is not None and (
                    usage["input_tokens"] > auth.input_tokens or usage["output_tokens"] > auth.output_tokens
                    or usage["items"] > auth.items or usage["cached_tokens"] > auth.input_tokens)):
                anomaly = "overrun"
            elif usage is not None and (
                    usage["items"] != auth.items or usage["cached_tokens"] > usage["input_tokens"]
                    or any(response.get(k) is not None and response[k] != usage[k]
                           for k in ("input_tokens", "output_tokens", "cached_tokens") if response)):
                anomaly = "conflict"
            elif prior == (provider_id, proof, amount):
                return
            elif prior or not _provider_bound(conn, auth, provider, provider_id):
                anomaly = "conflict"
            elif _event(conn, auth, "final", provider_id, proof, amount):
                conn.execute("UPDATE mf_spending.calls SET confirmed=%s,state=%s WHERE account_id=%s AND call_id=%s",
                             (amount, "settled" if closure else "charged", auth.account_id, auth.call_id))
                return
            else:
                anomaly = "conflict"
            _event(conn, auth, anomaly, provider_id, proof, amount)
        raise BudgetUncertain()

    def close(self, principal, account_id, operation_id, attempt_id, *, call_ids, evidence_sha256):
        """Fence an exhaustively metered operation after verified transport drain.

        The supervisor attests that no unmetered effects exist. A v1 product
        receipt, timeout or cancellation by itself is insufficient evidence.
        """
        proof = _fingerprint(evidence_sha256)
        if type(call_ids) is not tuple or not call_ids:
            raise InvalidBudget()
        expected = {_uuid(call_id) for call_id in call_ids}
        if len(expected) != len(call_ids):
            raise InvalidBudget()
        with _transaction(self._connect) as conn:
            account, parent, closure = _parent(conn, principal, account_id, operation_id, attempt_id)
            if parent.state not in (ReservationState.uncertain, ReservationState.settled):
                raise BudgetBusy()
            ids = conn.execute("SELECT call_id FROM mf_spending.calls WHERE account_id=%s AND operation_id=%s",
                               (account_id, operation_id)).fetchall()
            if {row[0] for row in ids} != expected or closure is not None and proof != closure:
                raise BudgetConflict()
            if closure:
                return
            _spendable(conn, account)
            conn.execute("UPDATE mf_spending.operations SET closure_sha256=%s,closure_count=%s,closed_at=clock_timestamp() "
                         "WHERE account_id=%s AND operation_id=%s", (proof, len(ids), account_id, operation_id))
            conn.execute(
                "UPDATE mf_spending.calls SET state=CASE state WHEN 'reserved' THEN 'released' "
                "WHEN 'charged' THEN 'settled' ELSE 'uncertain' END "
                "WHERE account_id=%s AND operation_id=%s AND state <> 'released'", (account_id, operation_id))

    def summary(self, principal, project_id, *, operation_id=None):
        """Return disjoint whole-account balances and bounded, sanitized detail."""
        principal, project_id = _principal(principal), _uuid(project_id)
        selected = None if operation_id is None else _uuid(operation_id)
        with _transaction(self._connect) as conn:
            account = conn.execute(
                "SELECT account_id,cap_microusd FROM mf_execution.accounts "
                "WHERE principal=%s AND project_id=%s FOR SHARE", (principal, project_id)).fetchone()
            if not account:
                raise BudgetDenied()
            account_id, cap = account
            accounted, reserved, uncertain, confirmed, calculated = account_totals(conn, account_id)
            available = cap - accounted - reserved - uncertain
            uncapped = personal_flash(account_id)
            if not uncapped and available < 0:
                raise BudgetUncertain()
            operations = []
            rows = conn.execute(
                "SELECT r.operation_id,r.ceiling_microusd,r.state,t.confirmed,t.calculated "
                "FROM (SELECT * FROM mf_execution.reservations "
                "WHERE account_id=%s AND (%s::uuid IS NULL OR operation_id=%s) "
                "ORDER BY created_at DESC,operation_id LIMIT 50) r LEFT JOIN LATERAL ("
                "SELECT sum(confirmed) AS confirmed,sum(calculated) AS calculated FROM mf_spending.calls "
                "WHERE account_id=r.account_id AND operation_id=r.operation_id) t ON true "
                "ORDER BY r.created_at DESC,r.operation_id",
                (account_id, selected, selected)).fetchall()
            if selected and not rows:
                raise BudgetDenied()
            requests = {row[0]: [] for row in rows}
            calls = conn.execute(
                "SELECT r.id,c.call_id,c.policy->>'role',c.policy->>'model',c.state,c.maximum,c.confirmed,c.calculated "
                "FROM unnest(%s::uuid[]) r(id) CROSS JOIN LATERAL ("
                "SELECT * FROM mf_spending.calls WHERE account_id=%s AND operation_id=r.id "
                "ORDER BY created_at DESC,call_id LIMIT 50) c ORDER BY r.id,c.created_at DESC,c.call_id",
                (list(requests), account_id)).fetchall()
            for operation, call, role, model, status, maximum, final, estimate in calls:
                if role not in _ROLES:
                    raise BudgetUncertain()
                requests[operation].append(dict(call_id=str(call), role=role, model=_label(model), state=status,
                                                maximum=str(maximum), confirmed=_amount(final),
                                                calculated=_amount(estimate)))
            for operation, ceiling, state, charged, usage in rows:
                operations.append(dict(operation_id=str(operation), ceiling=str(ceiling), state=state,
                                       confirmed=_amount(charged), calculated=_amount(usage), requests=requests[operation]))
            return dict(schema_version=1, currency="USD", cap=None if uncapped else str(cap),
                        available=None if uncapped else str(available),
                        accounted=str(accounted), reserved=str(reserved), uncertain=str(uncertain),
                        confirmed=_amount(confirmed), calculated=_amount(calculated), operations=operations)


def _amount(value):
    return None if value is None else str(int(value))
