"""Cold recovery, denial and routing. No external traffic or operator files."""
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest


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
