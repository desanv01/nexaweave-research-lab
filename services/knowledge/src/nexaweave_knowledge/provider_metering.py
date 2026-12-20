"""One authorization per Graphiti HTTP request, including nested retrieval.

Bindings are task-local because a Temporal worker can share a provider across
operations. Graphiti's child tasks inherit the binding, including its fence.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import Lock
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import httpx

from nexaweave_execution.budget import BudgetDenied, BudgetLedger, ReservationState, _transaction
from nexaweave_execution.metering import RequestMeter, configured_policy, free_policy
from .contracts import KnowledgeScope, SearchQuery
from .local_transport import LocalTransport

if TYPE_CHECKING:
    from .provider import ProviderConfig


@dataclass(frozen=True, repr=False)
class QueryAdmission:
    """Trusted host grant within an already started, authorized parent.

    The parent supplies its existing meter (including its access check).
    No wire field, new account or implicit query reservation grants access.
    """

    scope: KnowledgeScope
    query: SearchQuery
    config: ProviderConfig
    meter: RequestMeter
    max_requests: int
    _used: Lock = field(default_factory=Lock, init=False, compare=False)

    def __post_init__(self):
        if (type(self.max_requests) is not int or not 1 <= self.max_requests <= 1000
                or type(self.meter) is not RequestMeter or not callable(self.meter.allowed)):
            raise BudgetDenied()

    def claim(self):
        if not self._used.acquire(blocking=False) or self.meter.allowed() is not True:
            raise BudgetDenied()
        principal, account_id, operation, attempt = self.meter.owner
        with _transaction(self.meter.ledger._connect) as conn:
            account = BudgetLedger._account(conn, principal, account_id)
            parent = BudgetLedger._row(conn, account_id, operation)
            if (account[2] != self.scope.project_id or parent is None
                    or parent.scope_group_id != self.scope.group_id or parent.attempt_id != attempt
                    or parent.state != ReservationState.started):
                raise BudgetDenied()


class _Window:
    def __init__(self, meter, scope, fingerprint, limit):
        self.meter = meter
        self.scope = scope
        self.fingerprint = fingerprint
        self.remaining = limit
        self.active = True
        self.lock = asyncio.Lock()
        self.policies = {}

    def check(self):
        if not self.active:
            raise BudgetDenied()

    def pin(self, role, endpoint, policy):
        self.check()
        if self.fingerprint is None and role not in {"embedding", "reranking"}:
            raise BudgetDenied()
        if self.policies.setdefault(role, (endpoint, policy)) != (endpoint, policy):
            raise BudgetDenied()

    async def begin(self, raw, policy, output_tokens, items):
        # Serialize admissions for sibling tasks, never the HTTP requests.
        async with self.lock:
            self.check()
            if self.remaining is not None:
                if self.remaining <= 0:
                    raise BudgetDenied()
                self.remaining -= 1
            return await asyncio.to_thread(
                self.meter.begin, raw, policy=policy, output_tokens=output_tokens, items=items,
            )


_current: ContextVar[_Window | None] = ContextVar("knowledge_requests", default=None)


@contextmanager
def metered_requests(meter, scope, *, fingerprint=None, limit=None):
    if _current.get() is not None or (fingerprint is None and limit is None):
        raise BudgetDenied()
    window = _Window(meter, scope, fingerprint, limit)
    token = _current.set(window)
    try:
        yield
        window.check()  # Graphiti may catch a helper's failure internally.
    finally:
        window.active = False
        _current.reset(token)


def check_ingestion(scope, fingerprint):
    window = _current.get()
    if window is not None:
        window.check()
        if window.scope != scope or window.fingerprint != fingerprint:
            raise BudgetDenied()


@asynccontextmanager
async def query_requests(admission, scope, query, config):
    if _current.get() is not None:
        # An independent public search cannot borrow an ingestion allowance.
        raise BudgetDenied()
    if admission is None:
        yield  # Only injected fixtures and explicit local transports can send.
        return
    if (type(admission) is not QueryAdmission or admission.scope != scope
            or admission.query != query or config is None or admission.config != config):
        raise BudgetDenied()
    await asyncio.to_thread(admission.claim)
    with metered_requests(admission.meter, scope, limit=admission.max_requests):
        yield


def _items(value):
    if isinstance(value, str):
        return 1
    if not isinstance(value, list) or not value:
        raise BudgetDenied()
    if all(type(token) is int for token in value):
        return 1
    if all(isinstance(item, str) for item in value) or all(
        isinstance(item, list) and item and all(type(token) is int for token in item)
        for item in value
    ):
        return len(value)
    raise BudgetDenied()


def _hosted_policy(role, model, base):
    expiry = os.environ.get("NEXAWEAVE_HOSTED_EXPIRES_UTC", "")
    if (os.environ.get("NEXAWEAVE_HOSTED_ALLOWED") != "1"
            or not re.fullmatch("[0-9]{10}", expiry) or int(expiry) <= time.time()):
        raise BudgetDenied()
    policy = configured_policy(role, model)
    if role == "generation":
        if (model != "deepseek-flash" or policy.provider != "deepseek"
                or policy.input_per_million < 300000 or policy.output_per_million < 1200000
                or policy.cached_per_million is not None and policy.cached_per_million < 6000
                or base not in {"https://api.deepseek.com", "https://api.deepseek.com/v1"}):
            raise BudgetDenied()
    else:
        # A separately reviewed retrieval tariff must name the exact TLS host.
        route = urlsplit(base)
        if (route.scheme != "https" or not route.hostname or route.netloc != route.hostname
                or route.hostname != policy.provider or route.query or route.fragment
                or not re.fullmatch(r"(?:/[A-Za-z0-9_-]+)*", route.path)):
            raise BudgetDenied()
    return policy


class MeteredTransport(httpx.AsyncBaseTransport):
    """Enforce route, model, batch size and output bound on the SDK's wire JSON."""

    def __init__(self, role, endpoint, *, local, max_tokens, enabled=True):
        self.role, self.model = role, endpoint.model
        self.base = endpoint.base_url.rstrip("/")
        self.local, self.enabled = local, enabled
        self.max_tokens = max_tokens
        path = "/embeddings" if role == "embedding" else "/chat/completions"
        self.target = httpx.URL(self.base + path)
        self.transport = (LocalTransport(endpoint.base_url) if local else
                          httpx.AsyncHTTPTransport(trust_env=False, retries=0))
        self.closed = False

    def policy(self):
        window = _current.get()
        if self.closed or not self.enabled:
            raise BudgetDenied()
        if window is None:
            if self.local:
                return None
            raise BudgetDenied()
        if self.local:
            policy = free_policy(self.role, self.model)
        else:
            policy = _hosted_policy(self.role, self.model, self.base)
        if (policy.role != self.role or policy.model != self.model or policy.free != self.local):
            raise BudgetDenied()
        window.pin(self.role, self.base, policy)
        return policy

    def _bounds(self, request):
        if request.method != "POST" or request.url != self.target:
            raise BudgetDenied()
        body = json.loads(request.content)
        if (type(body) is not dict or body.get("model") != self.model
                or body.get("stream", False) is not False):
            raise BudgetDenied()
        if self.role == "embedding":
            output, items = 0, _items(body.get("input"))
        else:
            output, items = body.get("max_tokens"), 1
            if (type(output) is not int or not 1 <= output <= self.max_tokens
                    or "max_completion_tokens" in body or "best_of" in body
                    or type(body.get("n", 1)) is not int or body.get("n", 1) != 1
                    or not isinstance(body.get("messages"), list)
                    or any(type(message) is not dict or type(message.get("content")) is not str
                           for message in body["messages"])):
                raise BudgetDenied()
        raw = json.dumps(body, sort_keys=True, ensure_ascii=False, allow_nan=False,
                         separators=(",", ":")).encode("utf-8")
        return raw, output, items

    async def handle_async_request(self, request):
        window = _current.get()
        try:
            policy = self.policy()
            raw, output, items = self._bounds(request)
            if window is None:
                return await self.transport.handle_async_request(request)
            auth = await window.begin(raw, policy, output, items)
            try:
                # Authorization may have waited behind a sibling or a DB lock.
                self.policy()
                response = await self.transport.handle_async_request(request)
                try:
                    if not response.is_success:
                        raise RuntimeError("knowledge model request failed")
                    await response.aread()
                    reply = response.json()
                    if type(reply) is not dict or (not self.local and not reply.get("model")):
                        raise ValueError("invalid knowledge model response")
                finally:
                    await response.aclose()
            except BaseException:
                await asyncio.to_thread(window.meter.failure, auth)
                raise
            # Do not retain choices, vectors, or repeated scripted IDs as billing evidence.
            evidence = {key: reply[key] for key in ("model", "usage") if key in reply}
            if not self.local and "id" in reply:
                evidence["id"] = reply["id"]
            await asyncio.to_thread(window.meter.success, auth, evidence)
            return response
        except BaseException:
            if window is not None:
                window.active = False
            raise

    async def aclose(self):
        if not self.closed:
            self.closed = True
            await self.transport.aclose()
