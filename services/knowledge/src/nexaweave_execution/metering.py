"""Per-transport charges under a single durable operation reservation.

Never consult dotenv or infer billing authority from a provider key. Only a
trusted caller that owns the current operation supplies the account/attempt.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from threading import Lock
from uuid import UUID, uuid5

from .budget import BudgetConflict, BudgetDenied, InvalidBudget
from .spending import PricePolicy, SpendingLedger


def free_policy(role, model):
    """For explicitly controlled non-billing transports only."""
    return PricePolicy(role, model, "local", "unbilled-v1", 0, 0, free=True)


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def configured_policy(role, model):
    """Read one operator-pinned server-side tariff. No unknown or free fallback."""
    if role not in {"generation", "embedding", "reranking", "vision"}:
        raise BudgetDenied()
    raw = os.environ.get("NEXAWEAVE_PRICE_" + role.upper(), "")
    try:
        if not 1 <= len(raw) <= 2048:
            raise ValueError
        data = json.loads(raw, object_pairs_hook=_unique)
        if type(data) is not dict or "free" in data or "role" in data:
            raise ValueError
        policy = PricePolicy(role=role, **data)
        if policy.model != model or policy.free:
            raise ValueError
        return policy
    except (InvalidBudget, TypeError, ValueError, RecursionError):
        raise BudgetDenied() from None


def _field(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _usage(response, policy):
    usage = _field(response, "usage")
    inputs = _field(usage, "prompt_tokens", _field(usage, "input_tokens"))
    outputs = _field(usage, "completion_tokens", _field(usage, "output_tokens"))
    if policy.role == "embedding" and inputs is not None and outputs is None:
        outputs = 0
    cached = _field(usage, "prompt_cache_hit_tokens",
                    _field(_field(usage, "prompt_tokens_details"), "cached_tokens"))
    ref = _field(response, "id")
    reference = None
    if not policy.free and type(ref) is str and 0 < len(ref) <= 512:
        reference = hashlib.sha256((policy.provider + "\0" + ref).encode("utf-8")).hexdigest()
    return dict(model=_field(response, "model") or policy.model, input_tokens=inputs,
                output_tokens=outputs, cached_tokens=cached, provider_id_sha256=reference)


class RequestMeter:
    """One non-resumable sender per claimed operation and domain.

    A restart reuses the exact sequence from 1. A previously admitted number
    cannot send twice, even after a lost acknowledgement of before_send().
    """
    def __init__(self, connect, principal, account_id, operation_id, attempt_id, *, domain, allowed=None):
        if (type(domain) is not str or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,100}", domain)
                or allowed is not None and not callable(allowed)):
            raise InvalidBudget()
        self.ledger = SpendingLedger(connect)
        self.owner = principal, UUID(str(account_id)), UUID(str(operation_id)), UUID(str(attempt_id))
        self.domain, self.allowed = domain, allowed
        self._lock = Lock()
        self._sequence = 0
        self._calls = {}
        self._closed = False
        self._policies = {}

    def _guard(self):
        if self._closed or self.allowed is not None and self.allowed() is not True:
            raise BudgetDenied()

    def begin(self, raw, *, policy, output_tokens, items=1, input_tokens=None):
        if type(policy) is not PricePolicy:
            raise InvalidBudget()
        if type(raw) is bytes and raw:
            digest = hashlib.sha256(raw).hexdigest()
            if input_tokens is None:
                input_tokens = len(raw) + 256
        elif type(raw) is str and re.fullmatch("[a-f0-9]{64}", raw) and input_tokens is not None:
            digest = raw
        else:
            raise InvalidBudget()
        with self._lock:
            self._guard()
            if self._policies.setdefault(policy.role, policy.fingerprint) != policy.fingerprint:
                raise BudgetConflict()
            self._sequence += 1
            call_id = uuid5(self.owner[3], f"request-v1:{self.domain}:{self._sequence}")
            auth = self.ledger.reserve(*self.owner, call_id, policy=policy, input_sha256=digest,
                                       input_tokens=input_tokens, output_tokens=output_tokens, items=items,
                                       ingestion=self.domain == "ingestion")
            self._calls[call_id] = auth
            try:
                self._guard()
            except BaseException:
                self.ledger.release(auth)
                raise
            # Never release on a lost acknowledgement of this transition.
            self.ledger.before_send(auth)
            return auth

    def _known(self, auth):
        if self._calls.get(auth.call_id) != auth:
            raise BudgetDenied()

    def success(self, auth, response=None, *, usage=None):
        self._known(auth)
        fields = _usage(response, auth.policy) if usage is None else dict(usage)
        fields.setdefault("model", auth.policy.model)
        try:
            self.ledger.response(auth, **fields)
        except Exception:
            self.ledger.failure(auth)
            raise

    def failure(self, auth):
        self._known(auth)
        self.ledger.failure(auth)

    def fence(self):
        with self._lock:
            self._closed = True
            return tuple(self._calls)

    def close_after_drain(self, evidence_sha256):
        """Only after trusted proof of terminal publication and exclusive drain."""
        ids = self.fence()
        if ids:
            self.ledger.close(*self.owner, call_ids=ids, evidence_sha256=evidence_sha256)

    def finish_paid(self, proof):
        """Best effort after settlement and drain. An incomplete inventory stays held."""
        try:
            self.fence()
            if any(not auth.policy.free for auth in self._calls.values()):
                self.close_after_drain(proof)
        except Exception:
            import logging
            logging.getLogger(__name__).warning("Allowance retained pending reconciliation")
