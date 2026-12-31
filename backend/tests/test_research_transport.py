"""Cold recovery, denial and routing. No external traffic or operator files."""
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest


def test_hosted_section_waits_for_slow_reply_once_and_fences_timeout(monkeypatch):
    """Replay a 15.62 second interval without sleeping or making requests."""
    import httpx
    from contextlib import nullcontext
    from threading import Lock
    from unittest.mock import Mock
    from app.services import research_transport as rt
    clock = [0]
    delays = iter([15.62, 15.62, 46])
    requests = []
    def chunks(chunk_size):
        clock[0] += next(delays)
        yield b'{"id":"fixture","model":"demo"}'
    def stream(*args, **kwargs):
        requests.append(True)
        return nullcontext(SimpleNamespace(status_code=200, headers={'content-type': 'application/json'}, iter_raw=chunks))
    monkeypatch.setattr(rt, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(rt, '_key', lambda: 'fixture')
    monkeypatch.setattr(httpx, 'Client', lambda **kw: nullcontext(SimpleNamespace(stream=stream)))
    monkeypatch.setattr(httpx, 'HTTPTransport', lambda **kw: None)
    with pytest.raises(TimeoutError):
        rt._send('fixture', 'fixture', b'{}')
    sender = object.__new__(rt.ResearchTransport)
    sender.lock, sender.closed = Lock(), False
    sender.meter, sender.policy = Mock(), object()
    sender.count, sender.hosted, sender.model, sender.url = 0, True, 'demo', 'fixture'
    sender._allowed = lambda: not sender.closed or (_ for _ in ()).throw(RuntimeError())
    sender.reauthorize = sender.checkpoint = lambda: None
    sender.limits = dict(max_calls=5, max_input_bytes=1024, max_output_tokens=16)
    raw = json.dumps(dict(model='demo', max_tokens=10, messages=[dict(role='user', content='hello')])).encode()
    assert json.loads(sender.send(raw))['id'] == 'fixture'
    with pytest.raises(rt.ReportError):
        sender.send(raw)
    assert sender.closed and sender.failure_code == 'report_provider_timeout'
    with pytest.raises(rt.ReportError):
        sender.send(raw)
    assert sender.count == 2 and len(requests) == 3
    sender.meter.success.assert_called_once()
    sender.meter.failure.assert_called_once()


def test_revoked_terms_are_read_only_and_can_never_reactivate(monkeypatch, tmp_path):
    from app.services import managed_research_startup as startup
    from app.services.research_transport import FLASH
    from app.services.report_gateway import HostedReportTransportFactory
    account, runtime = uuid4(), "c" * 64
    paths = [tmp_path / n for n in ("prep", "report", "turn")]
    for p in paths:
        p.mkdir()
    for k, v in dict(FOLLOWUP_ENABLED="1", FOLLOWUP_ROUTE="deepseek", FOLLOWUP_MODEL=FLASH,
                     FOLLOWUP_ARTIFACT_ROOT=str(paths[2]), FOLLOWUP_CEILING_MICROUSD="10000",
                     BUDGET_ACCOUNT_ID=str(account), RUNTIME_SHA256=runtime).items():
        monkeypatch.setenv("NEXAWEAVE_MANAGED_" + k, v)
    monkeypatch.delenv("NEXAWEAVE_MANAGED_FOLLOWUP_PORT", raising=False)
    monkeypatch.delenv("NEXAWEAVE_HOSTED_ALLOWED", raising=False)
    def settings():
        return startup._managed_followup_settings(account, runtime, paths[0], (paths[1],))
    root, _, model, allow = settings()
    assert root == paths[2] and not allow()
    assert isinstance(model.transport_factory, startup._ReadOnlyRoute)
    monkeypatch.setattr("app.services.research_transport.hosted_terms", lambda *args: "a" * 64)
    assert not allow()
    _, _, reopened, current = settings()
    assert isinstance(reopened.transport_factory, HostedReportTransportFactory) and current()
    monkeypatch.setenv("NEXAWEAVE_MANAGED_FOLLOWUP_ENABLED", "0")
    assert not current() and not settings()[3]() and settings()[0] == paths[2]


def test_refused_first_price_requires_an_empty_fenced_inventory(monkeypatch):
    from app.services import research_transport as rt
    from nexaweave_execution.budget import BudgetDenied
    calls = []
    monkeypatch.setattr(rt, "_send", lambda *args: calls.append(1))
    def refuse(*args, **kwargs):
        raise BudgetDenied()
    for inventory in ((), (uuid4(),)):
        sender = object.__new__(rt.ResearchTransport)
        sender.meter = SimpleNamespace(begin=refuse, fence=lambda: inventory)
        sender._allowed = lambda: True
        sender.count, sender.hosted, sender.model = 0, False, "demo"
        sender.limits = dict(max_calls=1, max_input_bytes=1024, max_output_tokens=16)
        sender.policy = object()
        with pytest.raises(BudgetDenied):
            sender._attempt(json.dumps(dict(model="demo", max_tokens=10,
                messages=[dict(role="user", content="hello")])).encode())
        assert sender.price_refused is (not inventory)
    assert calls == []
