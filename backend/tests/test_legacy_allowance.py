"""Offline legacy boundary cases. No database or model is needed."""
from contextlib import nullcontext
from contextvars import copy_context
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.services import legacy_allowance as host
from app.services.oasis_profile_generator import OasisProfileGenerator
from app.services.simulation_config_generator import SimulationConfigGenerator
from app.services.zep_tools import ZepToolsService
from app.utils import legacy_allowance as legacy
from app.utils.llm_client import LLMClient
from app.utils.openai_chat_compat import create_chat_completion


URL = "https://api.deepseek.com/v1"
MODEL = "deepseek-flash"
MESSAGES = [{"role": "user", "content": "Synthetic question"}]
Denied = legacy.LegacyAllowanceError


@pytest.fixture
def scope(monkeypatch):
    events = []
    state = SimpleNamespace(events=events, enabled=True, replies=[], sends=[], deny=False)
    policy = SimpleNamespace(provider="deepseek", fingerprint="b" * 64, free=False,
                             role="generation", model=MODEL)

    class Database:
        def execute(self, sql, args):
            assert "mf_app.projects" in sql and "r.state='started'" in sql
            return SimpleNamespace(fetchone=lambda: (1,) if args == original else None)

    args = dict(connect=lambda: nullcontext(Database()), principal="owner",
                project_id=uuid4(), account_id=uuid4(), operation_id=uuid4(),
                attempt_id=uuid4(), fingerprint="a" * 64, allowed=lambda: state.enabled,
                base_url=URL, model=MODEL, policy_sha256=policy.fingerprint,
                max_output_tokens=128, max_requests=6)
    original = tuple(args[k] for k in ("principal", "project_id", "account_id",
                                       "operation_id", "attempt_id", "fingerprint"))

    class Meter:
        def __init__(self, connect, principal, account, operation, attempt, *, domain, allowed):
            assert (principal, account, operation, attempt) == (original[0], *original[2:5])
            assert domain == "legacy" and allowed()

        def begin(self, raw, *, policy, output_tokens):
            assert policy.fingerprint == args["policy_sha256"]
            payload = json.loads(raw)
            assert payload["max_tokens"] == output_tokens <= args["max_output_tokens"]
            assert payload["stream"] is False
            events.append("begin")
            if state.deny:
                raise ValueError("admission refused")
            return payload

        def success(self, auth, response):
            assert auth == state.sends[-1] and response is state.last
            events.append("success")

        def failure(self, auth):
            assert auth == state.sends[-1]
            events.append("failure")

        def fence(self):
            events.append("fence")

    def send(key, url, request):
        events.append("send")
        state.sends.append(request)
        reply = state.replies.pop(0) if state.replies else "{}"
        if isinstance(reply, Exception):
            raise reply
        state.last = SimpleNamespace(model=MODEL, choices=[SimpleNamespace(
            message=SimpleNamespace(content=reply), finish_reason="stop")])
        return state.last

    state.policy = policy
    state.args = args
    state.sdk_send = legacy._send
    state.client = LLMClient("fixture", URL, MODEL)
    monkeypatch.setattr(legacy, "_send", send)
    monkeypatch.setattr(host, "_metering", lambda: SimpleNamespace(
        configured_policy=lambda role, model: state.policy, RequestMeter=Meter))
    return state


@pytest.mark.parametrize("url", ["", URL, "https://127.0.0.1@elsewhere.test/v1",
                                  "http://127.0.0.1.evil/v1", "http://[::1]:70000",
                                  "http://127.0.0.1/v1?target=external"])
def test_unbound_paid_and_native_routes_refuse_before_sdk(scope, url):
    with pytest.raises(Denied):
        create_chat_completion(legacy.LegacyChat(api_key="fixture", base_url=url),
                               model=MODEL, messages=MESSAGES)
    with pytest.raises(Denied):
        host.legacy_camel_model(base_url=url, model=MODEL, api_key="fixture")
    with pytest.raises(Denied):
        create_chat_completion(SimpleNamespace(base_url=URL), model=MODEL, messages=MESSAGES)
    assert not scope.events


def test_explicit_local_keeps_legacy_shape(scope):
    client = LLMClient("fixture", "http://127.0.0.1:8000/v1", "fixture")
    assert client.chat_json(MESSAGES, max_tokens=None) == {}
    assert scope.events == ["send"]
    assert "max_tokens" not in scope.sends[0]


@pytest.mark.parametrize("field", ["principal", "project_id", "account_id", "operation_id",
                                  "attempt_id", "fingerprint", "policy_sha256"])
def test_wrong_binding_is_refused(scope, field):
    changed = uuid4() if field.endswith("_id") else "c" * 64
    with pytest.raises(Denied), host.bind_legacy_allowance(**{**scope.args, field: changed}):
        pytest.fail("invalid binding entered")
    assert not scope.events


def test_content_retry_is_bounded_and_metered_again(scope):
    scope.replies = ["incomplete", '{"answer":1}']
    with host.bind_legacy_allowance(**scope.args):
        assert scope.client.chat_json(MESSAGES, max_attempts=2, max_tokens=None) == {"answer": 1}
        stale = copy_context()
    with pytest.raises(Denied):
        stale.run(scope.client.chat, MESSAGES)
    with pytest.raises(Denied):
        scope.client.chat(MESSAGES)
    assert scope.events == ["begin", "send", "success"] * 2 + ["fence"]


@pytest.mark.parametrize("condition", ["denied", "cancelled", "price", "route", "model", "limit"])
def test_live_recheck_and_request_limit(scope, condition):
    scope.args["max_requests"] = 1
    with host.bind_legacy_allowance(**scope.args):
        if condition == "denied":
            scope.deny = True
        elif condition == "cancelled":
            scope.enabled = False
        elif condition == "price":
            scope.policy = SimpleNamespace(fingerprint="z" * 64)
        elif condition == "route":
            scope.client = LLMClient("fixture", "https://api.deepseek.com", MODEL)
        elif condition == "model":
            scope.client.model = "different"
        else:
            scope.client.chat(MESSAGES)
        with pytest.raises(Denied):
            scope.client.chat(MESSAGES)
    assert len(scope.sends) == (1 if condition == "limit" else 0)


def test_uncertain_config_call_fences_nested_retries_and_fallbacks(scope):
    scope.replies = [TimeoutError("private provider details")]
    generator = SimulationConfigGenerator("fixture", URL, MODEL)
    with host.bind_legacy_allowance(**scope.args):
        with pytest.raises(Denied, match="^legacy_request_uncertain$"):
            generator._generate_time_config("context", 2)
        with pytest.raises(Denied):
            scope.client.chat_json(MESSAGES, max_attempts=2)
    assert scope.events == ["begin", "send", "failure", "fence"]


def test_missing_returned_model_remains_uncertain(scope, monkeypatch):
    def no_model(key, url, request):
        scope.sends.append(request)
        scope.events.append("send")
        return SimpleNamespace(choices=[])

    monkeypatch.setattr(legacy, "_send", no_model)
    with host.bind_legacy_allowance(**scope.args), pytest.raises(Denied):
        scope.client.chat(MESSAGES)
    assert scope.events == ["begin", "send", "failure", "fence"]


@pytest.mark.parametrize("status", [307, 429, 503])
def test_sdk_does_not_redirect_or_resend(scope, monkeypatch, status):
    httpx = pytest.importorskip("httpx")
    pytest.importorskip("openai")
    captured = []

    def intercept(transport, request):
        captured.append((str(request.url), json.loads(request.content)))
        scope.sends.append(captured[-1][1])
        scope.events.append("send")
        return httpx.Response(status, headers={"Location": "https://other.invalid"},
                              json={"error": {"message": "unavailable"}})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", intercept)
    monkeypatch.setattr(legacy, "_send", scope.sdk_send)
    with host.bind_legacy_allowance(**scope.args), pytest.raises(Denied):
        scope.client.chat_json(MESSAGES, max_attempts=2)
    assert scope.events == ["begin", "send", "failure", "fence"]
    assert captured == [(URL + "/chat/completions", scope.sends[0])]
    assert captured[0][1]["max_tokens"] == 128


def test_nested_tools_and_parallel_profiles_share_meter(scope, monkeypatch):
    tools = object.__new__(ZepToolsService)
    tools._llm_client = scope.client
    profiles = OasisProfileGenerator("fixture", URL, MODEL, context_callback=lambda *_: {})
    entities = [SimpleNamespace(name="actor", get_entity_type=lambda: "person")] * 2
    monkeypatch.setattr(profiles, "_print_generated_profile", lambda *_: None)
    monkeypatch.setattr(profiles, "generate_profile_from_entity",
                        lambda **kwargs: scope.client.chat(MESSAGES))
    scope.replies = ['{"sub_queries":["first"]}', '{"questions":["why"]}', "one", "two"]
    with host.bind_legacy_allowance(**scope.args):
        assert tools._generate_sub_queries("question", "requirement") == ["first"]
        assert tools._generate_interview_questions("question", "requirement", []) == ["why"]
        assert sorted(profiles.generate_profiles_from_entities(entities, parallel_count=2)) == ["one", "two"]
    assert scope.events == ["begin", "send", "success"] * 4 + ["fence"]


def test_configuration_does_not_publish_paid_route(scope):
    generator = SimulationConfigGenerator("fixture", URL, MODEL)
    with host.bind_legacy_allowance(**scope.args):
        config = generator.generate_config("sim", "project", "graph", "requirement", "document", [])
    assert config.llm_model == config.llm_base_url == ""
    assert URL not in config.to_json() and MODEL not in config.to_json()
    assert scope.events == ["begin", "send", "success"] * 2 + ["fence"]
