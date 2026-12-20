"""Parent-owned generation for preparation and native runs.

Only the spawn-time channel enters the child. It carries bounded request and
reply bytes, never a pickle from the child, credentials or a ledger handle.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace
from functools import partial
import json
import math
import multiprocessing
import re
import struct
import threading
from time import monotonic

from .native_launch_models import (
    ManagedHostedNativeBackend, ManagedLocalNativeBackend, NativeModelBoundExceeded,
    _completion, _local_json, _LOCAL_RESPONSE_BYTES, _unexpected_model_error,
)


def _flash_body(body, domain):
    """Allow text and explicit CAMEL function calls only. Never hosted media."""
    messages, tools = body["messages"], body.get("tools", [])
    if (not messages or type(tools) is not list
            or body.get("response_format") not in (None, {"type": "text"}, {"type": "json_object"})
            or "temperature" in body and type(body["temperature"]) not in (float, int)
            or domain == "preparation" and "tools" in body):
        raise NativeModelBoundExceeded()
    for tool in tools:
        if (type(tool) is not dict or set(tool) != {"type", "function"} or tool["type"] != "function"
                or type(tool["function"]) is not dict or type(tool["function"].get("name")) is not str):
            raise NativeModelBoundExceeded()
    calls = 0
    for entry in messages:
        if (type(entry) is not dict or entry.get("role") not in ("system", "user", "assistant", "tool")
                or set(entry) - {"role", "content", "name", "tool_call_id", "tool_calls"}
                or domain == "preparation" and (entry["role"] == "tool" or set(entry) != {"role", "content"})):
            raise NativeModelBoundExceeded()
        actions = entry.get("tool_calls", [])
        if (type(actions) is not list or actions and entry["role"] != "assistant"
                or type(entry.get("content")) is not str and not (actions and entry.get("content") is None)):
            raise NativeModelBoundExceeded()
        for action in actions:
            if (type(action) is not dict or action.get("type") != "function"
                    or type(action.get("function")) is not dict
                    or type(action["function"].get("arguments")) is not str):
                raise NativeModelBoundExceeded()
        calls += len(actions)
    raw = _local_json(dict(body, thinking={"type": "disabled"}))
    return raw, len(raw) + 256 + 16 * len(messages) + 64 * (len(tools) + calls)


class GenerationRequests:
    """One sender shared by all physical requests under a started attempt."""

    def __init__(self, connect, principal, account, operation, attempt, *, domain,
                 endpoint, model, max_calls, max_input_bytes, output_tokens, allowed, active,
                 terms_sha256=None):
        from nexaweave_execution.metering import RequestMeter, configured_policy, free_policy

        if domain not in {"native", "preparation"}:
            raise NativeModelBoundExceeded()
        self.endpoint, self.model, self._domain = endpoint, model, domain
        self.terms_sha256, self.hosted = terms_sha256, terms_sha256 is not None
        self._calls, self._lock = max_calls, threading.Lock()
        self._input, self._output = max_input_bytes, output_tokens
        self._active, self._failed = active, threading.Event()
        if self.hosted:
            from .research_transport import FLASH_URL
            if (not ManagedHostedNativeBackend(model, terms_sha256).configured()
                    or endpoint + "/chat/completions" != FLASH_URL):
                raise NativeModelBoundExceeded()
            self._policy = configured_policy("generation", model)
            if self._policy.free or self._policy.provider != "deepseek" or self._policy.model != model:
                raise NativeModelBoundExceeded()
            self._check_terms()
        else:
            match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/v1", endpoint)
            if not match or int(match[1]) > 65535:
                raise NativeModelBoundExceeded()
            self._policy = free_policy("generation", model)

        def guard():
            self._check_terms()
            return not self._failed.is_set() and allowed() is True

        self._guard = guard
        self._meter = RequestMeter(connect, principal, account, operation, attempt,
                                   domain=domain, allowed=guard)

    def _check_terms(self):
        if self.hosted:
            from nexaweave_execution.metering import configured_policy
            from .research_transport import hosted_terms
            if (hosted_terms(self._domain.upper(), self.model) != self.terms_sha256
                    or configured_policy("generation", self.model) != self._policy):
                raise NativeModelBoundExceeded()

    def credential(self, deadline):
        if not self.permitted(deadline):
            raise NativeModelBoundExceeded()
        if not self.hosted:
            return "local"
        from .research_transport import _key
        if not self._guard() or not self.permitted(deadline):
            raise NativeModelBoundExceeded()
        key = _key()
        self._check_terms()
        if not self.permitted(deadline):
            raise NativeModelBoundExceeded()
        return key

    def permitted(self, deadline):
        return not self._failed.is_set() and self._active() is True and monotonic() < deadline

    def begin(self, endpoint, model, raw, deadline):
        try:
            if (endpoint != self.endpoint or model != self.model or not self.permitted(deadline)
                    or type(raw) is not bytes or not 0 < len(raw) <= self._input):
                raise NativeModelBoundExceeded()
            # Recheck the exact wire body in the parent. Reject duplicate keys,
            # non-finite numbers, streaming, and parameters outside this route.
            body = json.loads(raw)
            if (type(body) is not dict or _local_json(body) != raw
                    or set(body) - {"model", "messages", "max_tokens", "stream",
                                    "response_format", "tools", "temperature"}
                    or body.get("model") != model or body.get("stream") is not False
                    or type(body.get("messages")) is not list
                    or type(body.get("max_tokens")) is not int or body["max_tokens"] != self._output):
                raise NativeModelBoundExceeded()
            inputs = None
            if self.hosted:
                raw, inputs = _flash_body(body, self._domain)
                if len(raw) > self._input:
                    raise NativeModelBoundExceeded()
            with self._lock:
                if self._calls <= 0 or not self.permitted(deadline):
                    raise NativeModelBoundExceeded()
                self._calls -= 1
                admission = self._meter.begin(raw, policy=self._policy, output_tokens=self._output,
                                              input_tokens=inputs)
                return admission, raw
        except Exception as error:
            # Inherited generators may catch model errors and try again.
            self._failed.set()
            _unexpected_model_error(error)
            raise NativeModelBoundExceeded() from None

    def failure(self, admission):
        self._failed.set()
        try:
            self._meter.failure(admission)
        except Exception as error:
            _unexpected_model_error(error)
            raise NativeModelBoundExceeded() from None

    def success(self, admission, response):
        try:
            self._meter.success(admission, response)
            if response["model"] != self.model or not response["choices"]:
                raise NativeModelBoundExceeded()
        except Exception as error:
            self._failed.set()
            _unexpected_model_error(error)
            raise NativeModelBoundExceeded() from None


    def finish_paid(self, proof):
        if self.hosted:
            self._meter.finish_paid(proof)


_DEADLINE = struct.Struct("!d")


class NativeChannel:
    """One private, ordered pipe for both platforms in a single child."""

    def __init__(self):
        self.pipe = None
        self._lock = threading.Lock()

    def __getstate__(self):
        return {"pipe": self.pipe}

    def __setstate__(self, state):
        self.pipe = state["pipe"]
        self._lock = threading.Lock()

    def bind(self, factory):
        # Runtime only. Never change the original pickled planning fingerprint.
        prepared = getattr(factory, "prepared", factory)
        bound = replace(prepared, model_factory=partial(prepared.model_factory, channel=self))
        return bound if prepared is factory else replace(factory, prepared=bound)

    async def complete(self, raw, deadline):
        from openai.types.chat.chat_completion import ChatCompletion

        if self.pipe is None:
            raise NativeModelBoundExceeded()
        cancelled = threading.Event()
        try:
            async with asyncio.timeout(max(0, deadline - monotonic())):
                result = await asyncio.to_thread(self._exchange, raw, deadline, cancelled)
            return ChatCompletion.model_validate_json(result)
        except (EOFError, OSError, ValueError, TimeoutError):
            raise NativeModelBoundExceeded() from None
        finally:
            cancelled.set()

    def _exchange(self, raw, deadline, cancelled):
        # Serialize the full exchange, including consumption of late replies.
        # A timed-out frame can never be mistaken for another actor's answer.
        with self._lock:
            if cancelled.is_set() or monotonic() >= deadline:
                raise NativeModelBoundExceeded()
            try:
                self.pipe.send_bytes(_DEADLINE.pack(deadline) + raw)
                if not self.pipe.poll(max(0, deadline - monotonic())):
                    raise NativeModelBoundExceeded()
                return self.pipe.recv_bytes(_LOCAL_RESPONSE_BYTES)
            except BaseException:
                self.pipe.close()
                raise


class MeteredNativeDriver:
    """Tie the parent sender's lifetime and cancellation fence to the driver."""

    def __init__(self, coordinator, channel, request, model_factory, *, connect, account, attempt):
        self._driver, self._coordinator = coordinator.driver, coordinator
        self._channel, self._request = channel, request
        self._stop = threading.Event()
        self._thread = self._pipe = self._attempt = self._child = self._task = None
        limits, backend = model_factory.limits, model_factory.backend_factory
        self._timeout = model_factory.transport_timeout_seconds
        self._seconds, self._input = limits["max_run_seconds"], limits["max_input_bytes"]
        if model_factory.mode == "hosted" and type(backend) is ManagedHostedNativeBackend:
            from .research_transport import FLASH_URL
            endpoint, terms = FLASH_URL.removesuffix("/chat/completions"), backend.terms_sha256
        elif model_factory.mode == "local" and type(backend) is ManagedLocalNativeBackend:
            endpoint, terms = f"http://127.0.0.1:{backend.port}/v1", None
        else:
            raise NativeModelBoundExceeded()
        self._requests = GenerationRequests(
            connect, request.principal, account, request.run_id, attempt, domain="native",
            endpoint=endpoint, model=backend.model, terms_sha256=terms,
            max_calls=limits["max_calls"], max_input_bytes=self._input,
            output_tokens=limits["max_output_tokens"], allowed=self._allowed,
            active=lambda: not self._stop.is_set(),
        )

    def _allowed(self):
        from nexaweave_execution.native_run_contracts import RunState

        coordinator, request = self._coordinator, self._request
        if self._stop.is_set() or coordinator.dispatch_allowed(request) is not True:
            return False
        current = coordinator.status(request.run_id)
        return (current.request == request and current.state == RunState.running
                and current.owner_id == coordinator.owner_id and current.attempt_id == self._attempt
                and current.child == self._child and not current.cancel_requested and not self._stop.is_set())

    def launch(self, request, attempt_id):
        if self._stop.is_set() or self._attempt is not None or request != self._request:
            raise NativeModelBoundExceeded()
        self._attempt = attempt_id
        self._pipe, self._channel.pipe = multiprocessing.get_context("spawn").Pipe()
        try:
            self._child = self._driver.launch(request, attempt_id)
        finally:
            self._channel.pipe.close()
        self._thread = threading.Thread(target=self._serve, name="native-model-owner", daemon=False)
        self._thread.start()
        return self._child

    async def _complete(self, raw, deadline):
        self._task = asyncio.current_task()
        try:
            remaining = min(deadline - monotonic(), self._timeout)
            if remaining <= 0 or self._stop.is_set():
                raise NativeModelBoundExceeded()
            return await _completion(self._requests.endpoint, self._requests.model,
                                     raw, remaining, requests=self._requests, return_wire=True)
        finally:
            self._task = None

    def _serve(self):
        try:
            end = None
            while not self._stop.is_set():
                if not self._pipe.poll(0.1):
                    continue
                frame = self._pipe.recv_bytes(self._input + _DEADLINE.size)
                deadline, = _DEADLINE.unpack_from(frame)
                if not math.isfinite(deadline):
                    raise NativeModelBoundExceeded()
                now = monotonic()
                if end is None:
                    end = now + self._seconds
                raw = asyncio.run(self._complete(frame[_DEADLINE.size:], min(end, deadline)))
                if len(raw) > _LOCAL_RESPONSE_BYTES or self._stop.is_set():
                    break
                self._pipe.send_bytes(raw)
        except (Exception, asyncio.CancelledError) as error:
            # Lost transport or ledger acknowledgement permanently closes this
            # channel. Do not serialize exceptions, retry or release the hold.
            if not self._stop.is_set():
                _unexpected_model_error(error)
        finally:
            # During cancellation leave the child blocked until the owned
            # driver has established its termination and receipt.
            if not self._stop.is_set():
                self._pipe.close()
            self._stop.set()

    def fence_execution(self):
        self._stop.set()
        self._driver.fence_execution()
        task = self._task
        if task is not None:
            try:
                task.get_loop().call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass  # The request loop already exited.

    def observe(self, request, attempt_id, child):
        return self._driver.observe(request, attempt_id, child)

    def cancel(self, request, attempt_id, child):
        self.fence_execution()
        return self._driver.cancel(request, attempt_id, child)

    def close(self):
        self.fence_execution()
        cleaned = self._driver.close()
        if self._thread is not None and self._thread.ident is not None:
            self._thread.join(2)
            if self._thread.is_alive():
                return False
        if self._pipe is not None:
            self._pipe.close()
        proof = getattr(self, "_terminal_evidence", None)
        if cleaned is True and proof is not None:
            self._requests.finish_paid(proof)
        return cleaned

    def remember_settlement(self, proof):
        # The supervisor reaches its cleanup loop only after _run returns.
        self._terminal_evidence = proof
