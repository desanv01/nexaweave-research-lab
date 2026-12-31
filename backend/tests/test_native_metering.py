"""Exercise the actual admission and loopback boundary with no model or database."""
import asyncio
import builtins
from contextlib import contextmanager
import hashlib
import json
import multiprocessing
import pickle
import threading
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.services import native_metering, research_transport
from app.services.native_launch_models import (
    BoundedNativeModelFactory, ManagedHostedNativeBackend, ManagedLocalNativeBackend, ManagedPreparationChat,
    NativeModelBoundExceeded, _completion, _local_json,
)
from app.services.native_metering import MeteredNativeDriver, NativeChannel
from app.services.preparation_client import PreparationError
from nexaweave_execution import metering
from nexaweave_execution.native_run_contracts import RunState
from nexaweave_execution.spending import PricePolicy
from test_durable_preparation import offline_host, plan_request, status_request


MODEL = "managed-test"
ENDPOINT = "http://127.0.0.1:18080/v1"


class Recorder:
    """Keep the real RequestMeter. Replace its SQL and httpx's network I/O."""

    def __init__(self):
        self.events, self.rows = [], []
        self.deny = self.lose_reply = False
        self.hosted = False
        self.answer = lambda body: body["messages"][-1]["content"]

    def reserve(self, *identity, **fields):
        row = SimpleNamespace(owner=identity[:4], call_id=identity[4], **fields)
        self.rows.append(row)
        self.events.append("reserve")
        return row

    def before_send(self, auth):
        self.events.append("possible")
        if self.deny:
            raise RuntimeError("lost admission")

    def response(self, auth, **fields):
        assert fields["model"] == auth.policy.model
        assert bool(fields["provider_id_sha256"]) == self.hosted
        assert fields["input_tokens"] == 7 and fields["output_tokens"] == 2
        self.events.append("response")

    def failure(self, auth):
        self.events.append("failure")

    async def respond(self, request):
        row = self.rows[-1]
        assert self.events[-1] == "possible"
        assert row.input_sha256 == hashlib.sha256(request.content).hexdigest()
        assert row.policy.role == "generation" and row.policy.free != self.hosted
        body = json.loads(request.content)
        if self.hosted:
            assert row.policy.provider == "deepseek" and row.policy.model == research_transport.FLASH
            assert str(request.url) == research_transport.FLASH_URL
            assert body["thinking"] == {"type": "disabled"}
            assert request.headers["Authorization"] == "Bearer offline-sentinel"
            assert row.input_tokens > len(request.content) + 256
        else:
            assert row.policy.model == MODEL and str(request.url) == ENDPOINT + "/chat/completions"
            assert request.headers["Authorization"] == "Bearer local"
        assert body["max_tokens"] == row.output_tokens and body["stream"] is False
        self.events.append("send")
        if self.lose_reply:
            raise httpx.ReadError("lost reply")
        content = self.answer(body)

        class Reply(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield _local_json(dict(
                    id="one", object="chat.completion", created=1, model=row.policy.model,
                    usage=dict(prompt_tokens=7, completion_tokens=2, total_tokens=9),
                    choices=[dict(index=0, finish_reason="stop",
                                  message=dict(role="assistant", content=content))],
                ))
        return httpx.Response(200, headers={"content-type": "application/json"}, stream=Reply())


@pytest.fixture
def recorder(monkeypatch):
    saved = Recorder()
    monkeypatch.setattr(metering, "SpendingLedger", lambda connect: saved)

    def transport(*, retries, trust_env):
        assert retries == 0 and trust_env is False
        return httpx.MockTransport(saved.respond)
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", transport)
    return saved


@pytest.fixture
def flash(monkeypatch, recorder):
    recorder.hosted = True
    recorder.terms = "c" * 64
    recorder.domains = set()
    recorder.policy = PricePolicy("generation", research_transport.FLASH, "deepseek", "test", 1, 2)

    def terms(kind, model):
        assert model == research_transport.FLASH
        recorder.domains.add(kind)
        return recorder.terms

    monkeypatch.setattr(research_transport, "hosted_terms", terms)
    monkeypatch.setattr(research_transport, "_key", lambda: "offline-sentinel")
    monkeypatch.setattr(metering, "configured_policy", lambda *args: recorder.policy)
    return recorder


def test_profile_and_configuration_share_started_attempt_and_ready_replay(tmp_path, recorder):
    host, scripted, _, _ = offline_host(tmp_path)
    host.base_url, host.model_name = ENDPOINT, MODEL
    host.client_factory = lambda: ManagedPreparationChat(18080, MODEL, host.authorize)

    def answer(body):
        assert host.budget.starts == 1
        return scripted.create(**body).choices[0].message.content

    recorder.answer = answer
    reference = status_request(host.plan(plan_request()))
    host.start(reference)
    row = host.store.get(host.principal, reference["operation_id"])
    host.generate(row.dispatch.to_wire())
    assert host.start(reference)["state"] == host.status(reference)["state"] == "ready"
    assert len(scripted.calls) == 4
    assert recorder.events == ["reserve", "possible", "send", "response"] * 4
    assert {call.owner for call in recorder.rows} == {
        (host.principal, host.account_id, row.operation_id, row.budget_attempt_id)}
    assert len({call.call_id for call in recorder.rows}) == 4


def test_unrecognized_preparation_client_cannot_charge_as_local(tmp_path, recorder):
    host, scripted, _, _ = offline_host(tmp_path)
    host.base_url, host.model_name = ENDPOINT, MODEL
    reference = status_request(host.plan(plan_request()))
    host.start(reference)
    row = host.store.get(host.principal, reference["operation_id"])
    with pytest.raises(PreparationError):
        host.generate(row.dispatch.to_wire())
    assert not scripted.calls and not recorder.events and not host.budget.starts


@contextmanager
def native_pair(monkeypatch, *, terms=None):
    """Real private pipe, one in-process peer in place of CAMEL and spawn."""
    parent, peer = multiprocessing.get_context("spawn").Pipe()
    child = NativeChannel()
    child.pipe = peer
    spawn = SimpleNamespace(Pipe=lambda: (parent, SimpleNamespace(close=lambda: None)))
    monkeypatch.setattr(native_metering, "multiprocessing", SimpleNamespace(get_context=lambda _: spawn))
    request = SimpleNamespace(principal="owner", run_id=uuid4())
    current = SimpleNamespace(request=request, state=RunState.running, owner_id=uuid4(),
                              attempt_id=uuid4(), child=uuid4(), cancel_requested=False)
    underlying = SimpleNamespace(launch=lambda *_: current.child, close=lambda: True,
                                 fence_execution=lambda: None)
    coordinator = SimpleNamespace(owner_id=current.owner_id, driver=underlying,
                                  dispatch_allowed=lambda req: req is request, status=lambda _: current)
    backend = (ManagedLocalNativeBackend(18080, MODEL) if terms is None
               else ManagedHostedNativeBackend(research_transport.FLASH, terms))
    factory = BoundedNativeModelFactory(
        ("twitter", "reddit"), dict(max_calls=2, max_input_bytes=4096, max_output_tokens=256,
                                   max_run_seconds=30),
        backend, mode="local" if terms is None else "hosted", cooperative_transport=True,
    )
    account, attempt = uuid4(), uuid4()
    driver = MeteredNativeDriver(coordinator, NativeChannel(), request, factory,
                                 connect=lambda: None, account=account, attempt=attempt)
    try:
        driver.launch(request, current.attempt_id)
        yield child, driver, current, (request.principal, account, request.run_id, attempt)
    finally:
        peer.close()
        assert driver.close()


def message(text, **changes):
    body = dict(model=MODEL, max_tokens=256, stream=False,
                messages=[dict(role="user", content=text)])
    return _local_json(dict(body, **changes))


def test_managed_native_parent_respects_provider_import_fence(monkeypatch, recorder):
    original = builtins.__import__
    blocked = []

    def guarded(name, *args, **kwargs):
        if (threading.current_thread().name == "native-model-owner"
                and name.split(".", 1)[0] in {"openai", "camel", "oasis"}):
            blocked.append(name)
            raise AssertionError("provider import in managed parent")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded)
    with native_pair(monkeypatch) as (channel, *_):
        reply = asyncio.run(channel.complete(message("held"), monotonic() + 5))
        assert reply.choices[0].message.content == "held"
    assert not blocked
    assert recorder.events == ["reserve", "possible", "send", "response"]


def test_native_sender_logs_only_exception_class_and_function(monkeypatch, recorder, caplog):
    def unexpected(*args, **kwargs):
        raise RuntimeError("PRIVATE_ERROR")

    recorder.reserve = unexpected
    with native_pair(monkeypatch) as (channel, *_):
        with pytest.raises(NativeModelBoundExceeded):
            asyncio.run(channel.complete(message("PRIVATE_TEXT"), monotonic() + 5))
    records = [r for r in caplog.records if r.getMessage().startswith("native_model_failure")]
    assert [r.getMessage() for r in records] == ["native_model_failure class=RuntimeError function=unexpected"]
    assert records[0].exc_info is None and "PRIVATE" not in caplog.text
    assert recorder.events == []


def test_paired_requests_share_parent_limit_and_keep_replies_separate(monkeypatch, recorder):
    async def pair():
        replies = await asyncio.gather(*(
            channel.complete(message(name), monotonic() + 5) for name in ("twitter", "reddit")
        ))
        assert [r.choices[0].message.content for r in replies] == ["twitter", "reddit"]
        with pytest.raises(NativeModelBoundExceeded):
            await channel.complete(message("extra"), monotonic() + 5)

    with native_pair(monkeypatch) as (channel, _, _, owner):
        asyncio.run(pair())
    assert recorder.events == ["reserve", "possible", "send", "response"] * 2
    assert {call.owner for call in recorder.rows} == {owner}
    assert len({call.call_id for call in recorder.rows}) == 2


@pytest.mark.parametrize("change", [
    {"model": "other"}, {"stream": True}, {"max_tokens": 257}, {"endpoint": ENDPOINT},
])
def test_child_cannot_change_bound_request(monkeypatch, recorder, change):
    with native_pair(monkeypatch) as (channel, *_):
        with pytest.raises(NativeModelBoundExceeded):
            asyncio.run(channel.complete(message("bad", **change), monotonic() + 5))
    assert not recorder.events


@pytest.mark.parametrize("fault", ["owner", "cancel", "admission", "reply"])
def test_lost_authority_or_uncertain_send_fences_next_actor(monkeypatch, recorder, fault):
    with native_pair(monkeypatch) as (channel, _, current, _):
        if fault == "owner":
            current.owner_id = uuid4()
        current.cancel_requested = fault == "cancel"
        recorder.deny, recorder.lose_reply = fault == "admission", fault == "reply"
        for _ in range(2):
            with pytest.raises(NativeModelBoundExceeded):
                asyncio.run(channel.complete(message("test"), monotonic() + 5))
    assert recorder.events == {
        "owner": [], "cancel": [], "admission": ["reserve", "possible"],
        "reply": ["reserve", "possible", "send", "failure"],
    }[fault]


def test_cancel_closes_parent_transport_and_records_failure(monkeypatch, recorder):
    started, closed = threading.Event(), threading.Event()

    async def hold(request):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed.set()

    recorder.respond = hold
    with native_pair(monkeypatch) as (channel, driver, _, _):
        async def interrupt():
            call = asyncio.create_task(channel.complete(message("held"), monotonic() + 10))
            try:
                assert await asyncio.to_thread(started.wait, 3)
                driver.fence_execution()
                assert await asyncio.to_thread(closed.wait, 2)
            finally:
                assert driver.close()
            with pytest.raises(NativeModelBoundExceeded):
                await call
        asyncio.run(interrupt())
    assert recorder.events == ["reserve", "possible", "failure"]


def test_unbound_adapters_cannot_use_a_network_transport(monkeypatch):
    class BlockNetwork(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            pytest.fail("unmetered send")

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kwargs: BlockNetwork())
    with pytest.raises(NativeModelBoundExceeded):
        asyncio.run(_completion(ENDPOINT, MODEL, message("unbound"), 2))


def test_runtime_channel_keeps_original_factory_pin_and_excludes_parent():
    from nexaweave_execution.native_owned_binding import NativeOwnedSessionFactory

    original = NativeOwnedSessionFactory("root", "graph", "simulation", "owner", str(uuid4()),
                                         1, ("twitter",), 1, 1, "a" * 64, dict)
    frozen = pickle.dumps(original)
    bound = NativeChannel().bind(original)
    assert pickle.dumps(original) == frozen
    restored = pickle.loads(pickle.dumps(bound))
    assert restored.model_factory.func is dict
    assert restored.model_factory.keywords["channel"].__getstate__() == {"pipe": None}


def test_flash_native_prices_final_tool_body_and_fences_tariff_drift(monkeypatch, flash):
    raw = message("tool", model=research_transport.FLASH, tools=[
        dict(type="function", function=dict(name="create_post", parameters=dict(type="object")))])
    with native_pair(monkeypatch, terms=flash.terms) as (channel, _, _, owner):
        result = asyncio.run(channel.complete(raw, monotonic() + 5))
        assert result.choices[0].message.content == "tool"
        flash.policy = PricePolicy("generation", research_transport.FLASH, "deepseek", "changed", 2, 4)
        with pytest.raises(NativeModelBoundExceeded):
            asyncio.run(channel.complete(raw, monotonic() + 5))
    assert flash.domains == {"NATIVE"} and flash.rows[0].owner == owner
    assert flash.events == ["reserve", "possible", "send", "response"]


def test_flash_preparation_requires_newly_reviewed_terms_and_original_owner(tmp_path, flash):
    host, scripted, _, _ = offline_host(tmp_path)
    original_put = host.store.put
    terms_by_plan = {}

    def put(principal, frozen, *, hosted_terms=None):
        row = original_put(principal, frozen)
        index = (principal, row.operation_id, row.plan_sha256)
        assert terms_by_plan.setdefault(index, hosted_terms) == hosted_terms
        return row

    host.store.put = put
    host.store.preparation_terms = lambda *key: terms_by_plan.get(key)
    local = status_request(host.plan(plan_request()))
    host.base_url = research_transport.FLASH_URL.removesuffix("/chat/completions")
    host.model_name = research_transport.FLASH
    host.client_factory = lambda: ManagedPreparationChat(
        None, host.model_name, host.authorize, terms_sha256=flash.terms)
    with pytest.raises(PreparationError):
        host.start(local)
    outdated = status_request(host.plan(plan_request()))
    flash.terms = "e" * 64
    with pytest.raises(PreparationError):
        host.start(outdated)
    assert not flash.events
    flash.answer = lambda body: scripted.create(**body).choices[0].message.content
    reference = status_request(host.plan(plan_request()))
    host.start(reference)
    row = host.store.get(host.principal, reference["operation_id"])
    host.generate(row.dispatch.to_wire())
    assert host.status(reference)["state"] == "ready"
    assert flash.domains == {"PREPARATION"}
    assert flash.events == ["reserve", "possible", "send", "response"] * 4
    assert {r.owner for r in flash.rows} == {
        (host.principal, host.account_id, row.operation_id, row.budget_attempt_id)}


def test_hosted_output_has_independent_token_and_byte_checks():
    from app.services.native_launch_models import SharedCallBoundary
    boundary = SharedCallBoundary(dict(max_calls=32, max_input_bytes=65536,
                                      max_output_tokens=1024, max_run_seconds=600))
    message = SimpleNamespace(model_dump=lambda **kw: {"content": "图书馆" * 180})
    choice = SimpleNamespace(message=message, finish_reason="stop")
    reply = SimpleNamespace(choices=[choice], model_dump_json=lambda: "{}")
    for count in [None, False, -1, 0, 1025, "100"]:
        reply.usage = SimpleNamespace(completion_tokens=count)
        with pytest.raises(NativeModelBoundExceeded):
            boundary.accept(reply, None, hosted=True)
    reply.usage.completion_tokens = 1024
    assert boundary.accept(reply, None, hosted=True) is reply
    choice.finish_reason = "length"
    with pytest.raises(NativeModelBoundExceeded):
        boundary.accept(reply, None, hosted=True)
    choice.finish_reason = "stop"
    message.model_dump = lambda **kw: {"content": "a" * 21000}
    with pytest.raises(NativeModelBoundExceeded):
        boundary.accept(reply, None, hosted=True)


def test_hosted_never_falls_back_to_direct_backend_or_loopback(flash):
    backend = ManagedHostedNativeBackend(research_transport.FLASH, flash.terms)
    assert backend.configured()
    assert b"offline-sentinel" not in pickle.dumps(backend)
    with pytest.raises(NativeModelBoundExceeded):
        backend(timeout_seconds=2, max_tokens=256, max_retries=0, deadline=monotonic() + 2,
                max_input_bytes=1024)
    with pytest.raises(NativeModelBoundExceeded):
        ManagedPreparationChat(18080, backend.model, lambda: True, terms_sha256=flash.terms)
    assert not flash.events
