"""Parent-only legacy generation binding and local-only legacy CAMEL factory."""
from __future__ import annotations

from contextlib import contextmanager
import re
from uuid import UUID

from ..utils.legacy_allowance import LegacyAllowanceError, LegacyChat, _Binding, _current, is_loopback


def _metering():
    from nexaweave_execution import metering
    return metering


@contextmanager
def bind_legacy_allowance(*, connect, principal, project_id, account_id, operation_id,
                          attempt_id, fingerprint, allowed, base_url, model,
                          policy_sha256, max_output_tokens, max_requests):
    """Enter once in a trusted worker after the durable parent start.

    Use canonical project/operation IDs and the original budget attempt and
    reviewed fingerprint. Pin the reviewed price policy fingerprint separately.
    The host's allowed() must recheck live ownership of
    the journal entry, authorization and cancellation. Never bind on replay.
    Yields the meter for the host's later drain/closure. The host remains
    responsible for publication, recovery and settlement.
    """
    try:
        if (_current.get() is not None or not callable(connect) or not callable(allowed)
                or type(principal) is not str or not principal.strip()
                or any(type(value) is not UUID for value in
                       (project_id, account_id, operation_id, attempt_id))
                or type(fingerprint) is not str or not re.fullmatch("[0-9a-f]{64}", fingerprint)
                or type(base_url) is not str or not re.fullmatch(r"https://api\.deepseek\.com(?:/v1)?/?", base_url)
                or type(model) is not str or not model.endswith("-flash")
                or type(max_output_tokens) is not int or not 1 <= max_output_tokens <= 8192
                or type(max_requests) is not int or max_requests < 1):
            raise LegacyAllowanceError()
        metering = _metering()
        policy = metering.configured_policy("generation", model)
        if (policy.provider.lower() != "deepseek" or policy.free
                or policy.role != "generation" or policy.model != model
                or policy.fingerprint != policy_sha256):
            raise LegacyAllowanceError()

        def permitted():
            if allowed() is not True or metering.configured_policy("generation", model) != policy:
                return False
            with connect() as conn:
                row = conn.execute(
                    "SELECT 1 FROM mf_execution.accounts a "
                    "JOIN mf_app.projects p ON p.project_id=a.project_id AND p.principal=a.principal "
                    "JOIN mf_execution.reservations r ON r.account_id=a.account_id "
                    "WHERE a.principal=%s AND a.project_id=%s AND a.account_id=%s "
                    "AND r.operation_id=%s AND r.attempt_id=%s AND r.fingerprint=%s "
                    "AND r.state='started'",
                    (principal, project_id, account_id, operation_id, attempt_id, fingerprint),
                ).fetchone()
            return row == (1,)

        if not permitted():
            raise LegacyAllowanceError()
        meter = metering.RequestMeter(connect, principal, account_id, operation_id,
                                      attempt_id, domain="legacy", allowed=allowed)
        binding = _Binding(meter, policy, permitted, base_url, model, max_output_tokens, max_requests)
    except Exception:
        raise LegacyAllowanceError() from None
    token = _current.set(binding)
    try:
        yield meter
    finally:
        _current.reset(token)
        binding.close()
        meter.fence()


def legacy_camel_model(*, base_url, model, api_key):
    """CLI actors, including manual and batch interview actions, are local only.

    A CLI child cannot authenticate a paid parent. Avoid provider defaults in
    CAMEL and use the same no-proxy, no-redirect loopback transport as chat.
    Protected native runners inject their own model and bypass this factory.
    """
    if not is_loopback(base_url) or not api_key or not model or _current.get() is not None:
        raise LegacyAllowanceError()
    import asyncio
    import json
    from camel.models import BaseModelBackend
    from camel.utils.token_counting import BaseTokenCounter

    class Counter(BaseTokenCounter):
        def count_tokens_from_messages(self, messages):
            return len(self.encode(json.dumps(messages, ensure_ascii=False)))

        def encode(self, value):
            return list(value.encode("utf-8"))

        def decode(self, values):
            return bytes(values).decode("utf-8", errors="replace")

    class LoopbackModel(BaseModelBackend):
        def __init__(self):
            super().__init__(model_type=model, model_config_dict={"stream": False})
            self._counter = Counter()
            self._chat = LegacyChat(api_key=api_key, base_url=base_url)

        @property
        def token_counter(self):
            return self._counter

        def _run(self, messages, response_format=None, tools=None):
            request = dict(model=model, messages=messages, stream=False)
            if tools is not None:
                request["tools"] = tools
            if response_format is not None:
                request["response_format"] = response_format
            return self._chat.create(**request)

        async def _arun(self, messages, response_format=None, tools=None):
            return await asyncio.to_thread(self._run, messages, response_format, tools)

    return LoopbackModel()
