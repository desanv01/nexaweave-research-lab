"""Server-side report and follow-up transport. Credentials never enter worker factories."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time

from .connected_report_client import ReportError

FLASH = "deepseek-flash"
FLASH_URL = "https://api.deepseek.com/chat/completions"
_PREFIX = "NEXAWEAVE_MANAGED_"


def _secret_path():
    path = Path(os.environ.get("NEXAWEAVE_DEEPSEEK_KEY_FILE", ""))
    if (not path.is_absolute() or path.resolve(strict=True) != path or not path.is_file()
            or path.stat().st_size > 16384 or path.stat().st_nlink != 1):
        raise ValueError("invalid server credential location")
    return path


def _key():
    from dotenv import dotenv_values
    try:
        value = dotenv_values(_secret_path(), interpolate=False, encoding="utf-8-sig").get("DEEPSEEK_API_KEY")
        if type(value) is str and re.fullmatch(r"[A-Za-z0-9_-]{16,256}", value):
            return value
    except Exception:
        pass
    raise ReportError("model_calls_disabled")


def hosted_terms(kind, model):
    """Bind the reviewed rate, destination, role, credential location and expiry."""
    from nexaweave_execution.metering import configured_policy
    if (kind not in ("REPORT", "FOLLOWUP", "NATIVE", "PREPARATION") or model != FLASH
            or os.environ.get(_PREFIX + kind + "_ROUTE") != "deepseek"
            or os.environ.get("NEXAWEAVE_HOSTED_ALLOWED") != "1"):
        raise ValueError("hosted generation disabled")
    policy = configured_policy("generation", model)
    expiry = os.environ.get("NEXAWEAVE_HOSTED_EXPIRES_UTC", "")
    if (policy.provider != "deepseek" or policy.input_per_million < 300000
            or policy.output_per_million < 1200000
            or policy.cached_per_million is not None and policy.cached_per_million < 6000
            or not re.fullmatch(r"[0-9]{10}", expiry) or int(expiry) <= time.time()):
        raise ValueError("missing current bounded tariff")
    data = [kind, model, FLASH_URL, policy.fingerprint, str(_secret_path()), expiry]
    return hashlib.sha256(json.dumps(data, separators=(",", ":")).encode()).hexdigest()


def _object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError
    return value


def _json(raw):
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_object,
                       parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    if type(value) is not dict:
        raise ValueError
    return value


def _send(url, key, raw, *, review=False):
    import httpx

    # No model SDK retry, redirected credentials, environment proxy or body logging.
    timeout = 45 if review else 14
    deadline = time.monotonic() + timeout
    with httpx.Client(timeout=timeout, transport=httpx.HTTPTransport(retries=0, trust_env=False),
                      trust_env=False, follow_redirects=False) as client:
        with client.stream("POST", url, content=raw, headers={
            "Authorization": "Bearer " + key, "Content-Type": "application/json",
            "Accept-Encoding": "identity",
        }) as reply:
            if (reply.status_code != 200 or reply.headers.get("content-encoding", "identity") != "identity"
                    or reply.headers.get("content-type", "").split(";")[0].strip() != "application/json"):
                raise ReportError("transport_failure")
            body = bytearray()
            for chunk in reply.iter_raw(chunk_size=16384):
                if time.monotonic() >= deadline:
                    raise TimeoutError
                if len(body) + len(chunk) > 2 * 1024 * 1024:
                    raise ReportError("transport_failure")
                body.extend(chunk)
            return bytes(body)


class ResearchTransport:
    """A single operation owns this instance. Child input cannot select a route."""
    def __init__(self, host, row, checkpoint, reauthorize):
        from nexaweave_execution.metering import RequestMeter, configured_policy, free_policy
        from .managed_research_startup import _LocalReportTransportFactory
        from .report_gateway import HostedReportTransportFactory

        self.checkpoint, self.reauthorize = checkpoint, reauthorize
        self.kind = "FOLLOWUP" if hasattr(row, "turn_id") else "REPORT"
        self.model = host.model_factory.model_name
        self.limits = dict(host.model_factory.limits)
        self.route = host.model_factory.transport_factory
        self.hosted = type(self.route) is HostedReportTransportFactory
        self.lock, self.closed, self.count = threading.Lock(), False, 0
        self.price_refused = False
        self.failure_code = None
        if self.hosted:
            self.url = FLASH_URL
            self.policy = configured_policy("generation", self.model)
        elif type(self.route) is _LocalReportTransportFactory:
            self.url = f"http://127.0.0.1:{self.route.port}/v1/chat/completions"
            self.policy = free_policy("generation", self.model)
        else:
            raise ReportError("model_calls_disabled")
        self.meter = RequestMeter(host.store.connect, host.principal, host.account_id,
                                  getattr(row, "turn_id", None) or row.report_id, row.attempt_id,
                                  domain=self.kind.lower(), allowed=self._allowed)
        self._allowed()

    def _allowed(self):
        self.checkpoint()
        if self.closed:
            raise ReportError("model_calls_disabled")
        if self.hosted and hosted_terms(self.kind, self.model) != self.route.terms_sha256:
            raise ReportError("model_calls_disabled")
        return True

    def send(self, raw):
        with self.lock:
            try:
                return self._attempt(raw)
            except Exception:
                self.closed = True
        raise ReportError("transport_failure") from None

    def _attempt(self, raw):
        self._allowed()
        if (type(raw) is not bytes or not 0 < len(raw) <= self.limits["max_input_bytes"]
                or self.count >= self.limits["max_calls"]):
            raise ReportError("result_too_large")
        data = _json(raw)
        tokens = data.get("max_tokens", data.get("max_completion_tokens"))
        if (data.get("model") != self.model or type(tokens) is not int
                or not 1 <= tokens <= self.limits["max_output_tokens"]
                or ("max_tokens" in data and "max_completion_tokens" in data)
                or data.get("stream", False) is not False or type(data.get("n", 1)) is not int
                or data.get("n", 1) != 1 or type(data.get("messages")) is not list
                or not data["messages"]):
            raise ReportError("invalid_request")
        if self.hosted:
            if (set(data) - {"model", "messages", "temperature", "max_tokens", "response_format",
                             "max_completion_tokens", "stream", "n", "top_p", "stop"}
                    or any(type(m) is not dict or set(m) != {"role", "content"}
                           or m["role"] not in ("system", "user", "assistant")
                           or type(m["content"]) is not str for m in data["messages"])):
                raise ReportError("invalid_request")
            data.pop("max_completion_tokens", None)
            data.update(max_tokens=tokens, thinking={"type": "disabled"})
            raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
            if len(raw) > self.limits["max_input_bytes"]:
                raise ReportError("result_too_large")
            self.reauthorize()
            key = _key()
        else:
            key = "local"
        self.count += 1
        from nexaweave_execution.budget import BudgetDenied
        try:
            auth = self.meter.begin(raw, policy=self.policy, output_tokens=tokens,
                                    input_tokens=len(raw) + 256 + 16 * len(data["messages"]))
        except BudgetDenied:
            self.price_refused = self.count == 1 and not self.meter.fence()
            raise
        try:
            self._allowed()
            # A report section can exceed the short interactive request window.
            # Reuse the bounded review window for hosted requests only. The
            # worker still enforces its absolute deadline and zero retries.
            import httpx
            try:
                body = _send(self.url, key, raw, review=True) if self.hosted else _send(self.url, key, raw)
            except (TimeoutError, httpx.TimeoutException):
                self.failure_code = 'report_provider_timeout'
                raise
            except Exception:
                self.failure_code = 'report_provider_transport'
                raise
            try:
                result = _json(body)
                if self.hosted and (not result.get("id") or not result.get("model")):
                    raise ReportError("transport_failure")
            except Exception:
                self.failure_code = 'report_provider_response'
                raise
            self.meter.success(auth, result)
        except BaseException:
            self.meter.failure(auth)
            raise
        self.checkpoint()
        return body

    def close(self):
        with self.lock:
            self.closed = True
            self.meter.fence()
