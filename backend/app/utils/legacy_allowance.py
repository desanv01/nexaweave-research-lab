"""Legacy SDK boundary. Only the parent can bind a paid operation."""
from __future__ import annotations

from contextvars import ContextVar
import json
import os
import re
import threading
from types import SimpleNamespace


class LegacyAllowanceError(RuntimeError):
    """Safe to surface through legacy handlers which log exception strings."""

    def __init__(self, code="legacy_allowance_denied"):
        super().__init__(code)


_current = ContextVar("legacy_allowance", default=None)


def bind_profile_worker(function):
    """Share only this operation with the thread pool, without Flask context."""
    binding = _current.get()

    def run(*args):
        token = _current.set(binding)
        try:
            return function(*args)
        finally:
            _current.reset(token)

    return run


def is_loopback(base_url):
    # Match the entire authority and path. Do not resolve hostnames or accept
    # credentials, query strings, fragments or alternate numeric addresses.
    match = type(base_url) is str and re.fullmatch(
        r"https?://(?:127\.0\.0\.1|\[::1\])(?::([1-9][0-9]{0,4}))?(?:/[A-Za-z0-9_-]+)*/?",
        base_url,
    )
    return bool(match and (not match[1] or int(match[1]) <= 65535))


def _send(api_key, base_url, request):
    import httpx
    from openai import OpenAI

    # Do not inherit proxy routing, SDK resends or redirects. One call to
    # create corresponds to at most one physical POST.
    with httpx.Client(timeout=15, trust_env=False, follow_redirects=False) as http:
        client = OpenAI(api_key=api_key, base_url=base_url, http_client=http,
                        max_retries=0, timeout=15)
        return client.chat.completions.create(**request)


class LegacyChat:
    """Keep the SDK private, including for callers of client.chat.completions."""

    def __init__(self, *, api_key, base_url):
        self._api_key = api_key
        self._base_url = base_url
        self.chat = SimpleNamespace(completions=self)

    def create(self, **request):
        binding = _current.get()
        if binding is None:
            if not is_loopback(self._base_url):
                raise LegacyAllowanceError()
            return _send(self._api_key, self._base_url, request)
        return binding.dispatch(self._api_key, self._base_url, request)


class _Binding:
    """Share one serialized admission sequence across nested and parallel calls."""

    def __init__(self, meter, policy, permitted, base_url, model, max_output_tokens, max_requests):
        self.meter, self.policy, self.permitted = meter, policy, permitted
        self.base_url, self.model = base_url, model
        self.limit, self.remaining = max_output_tokens, max_requests
        self.pid = os.getpid()
        self.lock = threading.Lock()
        self.closed = False

    def close(self):
        with self.lock:
            self.closed = True

    def dispatch(self, api_key, base_url, request):
        if os.getpid() != self.pid:
            raise LegacyAllowanceError()
        with self.lock:
            try:
                if (self.closed or self.remaining <= 0 or base_url != self.base_url
                        or request.get("model") != self.model or not self.permitted()
                        or request.keys() - {"messages", "model", "temperature",
                                             "response_format", "max_tokens"}):
                    raise LegacyAllowanceError()
                tokens = request.get("max_tokens", self.limit)
                if type(tokens) is not int or tokens < 1:
                    raise LegacyAllowanceError()
                request["max_tokens"] = min(tokens, self.limit)
                request["stream"] = False
                raw = json.dumps(request, allow_nan=False, sort_keys=True,
                                 ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                # Dispatch the same detached text-only payload that was priced.
                payload = json.loads(raw)
                messages = payload["messages"]
                if (len(raw) > 262144 or type(messages) is not list or not messages
                        or any(type(item) is not dict or set(item) != {"role", "content"}
                               or item["role"] not in ("system", "user", "assistant")
                               or type(item["content"]) is not str for item in messages)):
                    raise LegacyAllowanceError()
                auth = self.meter.begin(raw, policy=self.policy, output_tokens=payload["max_tokens"])
            except Exception:
                self.closed = True
                raise LegacyAllowanceError() from None
            self.remaining -= 1
            # Fail closed even if an outer compatibility loop catches an
            # exception or a late response cannot be durably recorded.
            self.closed = True
            try:
                try:
                    result = _send(api_key, base_url, payload)
                except BaseException:
                    self.meter.failure(auth)
                    raise
                reported = result.get("model") if isinstance(result, dict) else getattr(result, "model", None)
                if not reported:
                    # No evidence of the model actually served. Do not let the
                    # compatibility parser substitute the requested alias.
                    self.meter.failure(auth)
                    raise LegacyAllowanceError()
                self.meter.success(auth, result)
                if reported != self.model:
                    raise LegacyAllowanceError()
            except Exception:
                raise LegacyAllowanceError("legacy_request_uncertain") from None
            self.closed = False
            return result


def dispatch_chat(client, request):
    if type(client) is LegacyChat:
        return client.create(**request)
    # Injected protected boundaries and offline recorders have their own
    # admission. Raw SDK clients cannot opt out by entering through injection.
    if (getattr(client, "base_url", None) is not None
            or getattr(client, "_base_url", None) is not None
            or type(client).__module__.split(".")[0] == "openai"
            or type(client.chat.completions).__module__.split(".")[0] == "openai"):
        raise LegacyAllowanceError()
    return client.chat.completions.create(**request)
