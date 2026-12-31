"""Report boundary tests. No PostgreSQL, provider calls or real credentials."""
from contextlib import nullcontext
from datetime import datetime, timezone
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.services import investigation_report as report


def _id():
    return str(uuid4())


def _citation(project, text):
    return dict(evidence_id=_id(), project_id=project, excerpt=text,
                excerpt_sha256=hashlib.sha256(text.encode()).hexdigest())


def _reply(answer, refs):
    content = json.dumps(dict(answer=answer, references=refs))
    return dict(id="response", model="deepseek-flash", usage=dict(prompt_tokens=200, completion_tokens=20),
                choices=[dict(finish_reason="stop", message=dict(role="assistant", content=content))])


@pytest.fixture
def case():
    project, key = _id(), _id()
    settings = SimpleNamespace(principal="operator", display_graph_id="graph",
                               scope=dict(project_id=project, graph_id=_id(), workspace_id=_id(), layer="source"))
    a = _citation(project, "Riverside assigned staffing to Cedar.")
    b = _citation(project, "Cedar reports to East Council.")
    data = dict(schema_version=4, operation="investigate", display_graph_id="graph", project_id=project,
                operation_id=key, request=dict(operation_id=key, text="Who handles staffing?"),
                effective="2026-02-05", known="2026-02-11", status="evidence", events=[], conflicts=[],
                coverage=[dict(layer="source", pending=0, unknown=0, truncated=False)],
                routes=dict(status="not_requested", paths=[]), edges=[], citations=[a, b],
                hits=[dict(evidence_id=a["evidence_id"], citation=a)])
    payload = dict(investigation_id=key, operation_id=_id(), question="Which provider?", parent_id=None)
    return SimpleNamespace(settings=settings, data=data, payload=payload, reopen=lambda k: data,
                           a=a["evidence_id"], b=b["evidence_id"])


@pytest.mark.parametrize("edit", [
    dict(parent_id="bad"), dict(operation_id=None), dict(question=" "), dict(question="a" * 2001),
    dict(question=1), dict(account_id="client-selected"), dict(question="\x00")])
def test_payload_denied_before_reopen(case, edit):
    with pytest.raises(ValueError):
        report.discuss(case.settings, {**case.payload, **edit}, lambda _: pytest.fail("unexpected read"))


@pytest.mark.parametrize("edit", [
    dict(status="competing"), dict(status="insufficient_evidence"), dict(status="incomplete_scan"),
    dict(routes=dict(status="no_route")), dict(routes=dict(status="evidence_unavailable")),
    dict(routes=dict(status="alternatives")), dict(events=[{}]), dict(edges=[dict(layer="inference")]),
    dict(coverage=[dict(layer="source", truncated=True)]), dict(coverage=[dict(layer="simulation")]),
    dict(coverage=[dict(layer="source", truncated=False, unknown=1)]), dict(project_id="foreign")])
def test_refusal_before_admission(case, edit, monkeypatch):
    monkeypatch.setattr(report, "_connect", lambda _: pytest.fail("unexpected admission"))
    case.data.update(edit)
    with pytest.raises(ValueError):
        report.discuss(case.settings, case.payload, case.reopen)


def test_only_ranked_passages_and_verbatim_answers(case):
    session = report._Discussion(case.settings, case.payload["investigation_id"], case.reopen)
    assert set(session.passages) == {case.a}
    for quote, refs in [("East Council", [case.b]), ("Another name", [case.a]),
                        ("Cedar", []), ("Cedar", [case.a, case.a])]:
        with pytest.raises(ValueError):
            report._extract(_reply(quote, refs), session.passages, [])
    assert report._extract(_reply("", []), session.passages, []) == (report._NO_ANSWER, [])
    case.data["citations"][0]["excerpt"] = "rewritten"
    with pytest.raises(ValueError):
        report._Discussion(case.settings, case.payload["investigation_id"], case.reopen)


def test_both_links_required_even_when_only_one_passage_ranked(case):
    case.data["request"].update(source_node_id="a", target_node_id="c")
    case.data.update(routes=dict(status="candidate", paths=[
        dict(middle="b", edge_ids=["1", "2"], reason="both_hops_match")]), edges=[
            dict(provider_id="1", layer="source", display_graph_id="graph", evidence_ids=[case.a],
                 source_node_id="a", target_node_id="b"),
            dict(provider_id="2", layer="source", display_graph_id="graph", evidence_ids=[case.b],
                 source_node_id="b", target_node_id="c")])
    session = report._Discussion(case.settings, case.payload["investigation_id"], case.reopen)
    with pytest.raises(ValueError):
        report._extract(_reply("East Council", [case.b]), session.passages, session.links)
    answer, refs = report._extract(_reply("East Council", [case.b, case.a]), session.passages, session.links)
    assert refs == [case.a, case.b]
    assert all(c["excerpt"] in answer for c in case.data["citations"])
    negative = "Cedar does not report to East Council."
    shown, _ = report._extract(_reply("East Council", [case.a]), {case.a: negative}, [])
    assert shown == f"[{case.a}] {negative}"
    case.data["edges"][1]["source_node_id"] = "c"
    with pytest.raises(ValueError):
        report._Discussion(case.settings, case.payload["investigation_id"], case.reopen)
    case.data["edges"][1]["target_node_id"] = "b"
    with pytest.raises(ValueError):
        report._Discussion(case.settings, case.payload["investigation_id"], case.reopen)
    case.data["routes"]["paths"][0]["reason"] = "shared_neighbor"
    shared = report._Discussion(case.settings, case.payload["investigation_id"], case.reopen)
    assert shared.links == [[case.a], [case.b]]
    with pytest.raises(ValueError):
        report._extract(_reply("East Council", [case.b]), shared.passages, shared.links)


class _Store:
    """Emulate a locked grant and durable turns, keeping request and receipt validation intact."""
    def __init__(self, settings):
        self.rows = {}
        self.settings = settings
        self.granted = True
        self.stamp = datetime.now(timezone.utc)

    def transaction(self):
        return nullcontext(self)

    def execute(self, statement, args=None):
        if args is None:
            assert statement in {"SET LOCAL statement_timeout = '5s'", "SET LOCAL lock_timeout = '2s'",
                                 "SET LOCAL idle_in_transaction_session_timeout = '10s'"}
            return
        from nexaweave_knowledge.contracts import KnowledgeScope
        scope = KnowledgeScope.model_validate_json(json.dumps(self.settings.scope))
        if statement.startswith("SELECT 1 FROM mf_knowledge.scopes"):
            assert args == (scope.group_id,) and statement.endswith("FOR SHARE")
            return SimpleNamespace(fetchone=lambda: (1,))
        if "FROM mf_knowledge.scope_bindings" in statement:
            assert args[:2] == (self.settings.principal, self.settings.display_graph_id)
            if len(args) == 3:
                assert args[2] == scope.group_id and statement.endswith("FOR SHARE OF b")
            grant = (*args[:2], scope.group_id, self.stamp, scope.model_dump(mode="json"), False)
            return SimpleNamespace(fetchone=lambda: grant if self.granted else None)
        if statement.startswith("SELECT 1 FROM mf_app.projects"):
            assert args == (scope.project_id, scope.workspace_id, self.settings.principal)
            assert statement.endswith("FOR SHARE")
            return SimpleNamespace(fetchone=lambda: (1,))
        if statement.startswith("SELECT operation_id"):
            keys = [(k[0],) for k, row in reversed(self.rows.items()) if k[1:] == args and row[1]]
            return SimpleNamespace(fetchall=lambda: keys)
        if statement.startswith("SELECT request_sha256"):
            row = self.rows.get(args)
        elif statement.startswith("INSERT"):
            key = args[:4]
            row = None if key in self.rows else (key[0],)
            self.rows.setdefault(key, (args[4], None, None))
        else:
            assert statement.startswith("UPDATE") and self.rows[args[2:6]] == (args[-1], None, None)
            self.rows[args[2:6]] = (args[-1], json.loads(args[0]), args[1])
            row = (args[2],)
        return SimpleNamespace(fetchone=lambda: row)


@pytest.fixture
def host(case, monkeypatch):
    from app.services import research_transport as rt
    from nexaweave_execution import budget, spending
    db = _Store(case.settings)
    monkeypatch.setattr(report, "_connect", lambda _: nullcontext(db))
    budget_mock, ledger = Mock(), Mock()
    budget_mock.reserve_prepared.return_value.attempt_id = uuid4()
    ledger.reserve.return_value.call_id = uuid4()
    monkeypatch.setattr(budget, "BudgetLedger", lambda _: budget_mock)
    monkeypatch.setattr(spending, "SpendingLedger", lambda _: ledger)
    price = spending.PricePolicy("generation", rt.FLASH, "deepseek", "test", 300000, 1200000)
    profile = Mock(return_value=(uuid4(), 100000, price, "reviewed"))
    monkeypatch.setattr(report, "_profile", profile)
    monkeypatch.setattr(rt, "_key", lambda: "synthetic")
    sender = Mock(return_value=json.dumps(_reply("Cedar", [case.a])).encode())
    monkeypatch.setattr(rt, "_send", sender)
    def role():
        return SimpleNamespace(account_id=profile.return_value[0], ceiling=100000,
                               authorize=Mock(return_value=True), **vars(case.settings), scope_dto=case.settings.scope)
    return SimpleNamespace(hosts=(role(), role()), db=db, budget=budget_mock, ledger=ledger, profile=profile, sender=sender)


def test_replay_history_and_parent_chain(case, host):
    first = report.discuss(case.settings, case.payload, case.reopen, hosts=host.hosts)
    assert first["cost"]["held_microusd"] > first["cost"]["estimated_microusd"] > 0
    assert first["references"] == [case.a]
    second_request = dict(case.payload, parent_id=first["operation_id"], operation_id=_id(), question="Why?")
    second = report.discuss(case.settings, second_request, case.reopen, hosts=host.hosts)
    body = json.loads(host.sender.call_args.args[2])
    context = json.loads(body["messages"][1]["content"])
    assert list(context["passages"]) == [case.a] and context["history"][0]["answer"] == first["answer"]
    assert host.profile.call_args.args == ("FOLLOWUP",)
    host.profile.side_effect = AssertionError("provider disabled for replay")
    assert report.discuss(case.settings, second_request, case.reopen, hosts=host.hosts) == second
    assert report.history(case.settings, case.payload["investigation_id"], case.reopen) == [first, second]
    for edit in (dict(question="Changed"), dict(parent_id=None), dict(parent_id=_id())):
        with pytest.raises(ValueError):
            report.discuss(case.settings, {**second_request, **edit}, case.reopen, hosts=host.hosts)
    assert host.sender.call_count == host.ledger.before_send.call_count == host.budget.settle_prepared.call_count == 2
    case.data["known"] = "2026-02-12"
    with pytest.raises(ValueError):
        report.discuss(case.settings, second_request, case.reopen, hosts=host.hosts)
    case.data["known"] = "2026-02-11"
    next(iter(host.db.rows.values()))[1]["cost"]["held_microusd"] = 0
    with pytest.raises(ValueError):
        report.discuss(case.settings, second_request, case.reopen, hosts=host.hosts)


def test_lost_response_and_competing_tab_never_resend(case, host):
    def lost(*args):
        with pytest.raises(ValueError):
            report.discuss(case.settings, case.payload, case.reopen, hosts=host.hosts)
        raise TimeoutError
    host.sender.side_effect = lost
    with pytest.raises(TimeoutError):
        report.discuss(case.settings, case.payload, case.reopen, hosts=host.hosts)
    with pytest.raises(ValueError):
        report.discuss(case.settings, case.payload, case.reopen, hosts=host.hosts)
    host.sender.assert_called_once()
    host.ledger.failure.assert_called_once()
    host.budget.mark_uncertain.assert_called_once()
    host.budget.settle_prepared.assert_not_called()


def test_revocation_after_send_suppresses_publication(case, host):
    def reopen(key):
        if host.sender.called:
            raise PermissionError
        return case.data
    with pytest.raises(PermissionError):
        report.discuss(case.settings, case.payload, reopen, hosts=host.hosts)
    assert report.history(case.settings, case.payload["investigation_id"], case.reopen) == []
    host.budget.mark_uncertain.assert_called_once()
    host.budget.settle_prepared.assert_not_called()


def test_binding_withdrawn_during_send_cannot_publish(case, host):
    from nexaweave_knowledge.operations import NotFound
    def withdraw(*args):
        host.db.granted = False
        return host.sender.return_value
    host.sender.side_effect = withdraw
    with pytest.raises(NotFound):
        report.discuss(case.settings, case.payload, case.reopen, hosts=host.hosts)
    assert report.history(case.settings, case.payload["investigation_id"], case.reopen) == []
    host.sender.assert_called_once()
    host.budget.mark_uncertain.assert_called_once()
    host.budget.settle_prepared.assert_not_called()


def test_no_account_or_price_fallback(case, host):
    from nexaweave_execution.budget import BudgetDenied
    host.budget.reserve_prepared.side_effect = BudgetDenied()
    with pytest.raises(BudgetDenied):
        report.discuss(case.settings, case.payload, case.reopen, hosts=host.hosts)
    host.budget.create_account.assert_not_called()
    host.ledger.before_send.assert_not_called()
    host.sender.assert_not_called()


def test_followup_requires_both_managed_guards(case, host):
    first = report.discuss(case.settings, case.payload, case.reopen, hosts=host.hosts)
    question = dict(case.payload, parent_id=first["operation_id"], operation_id=_id())
    host.hosts[0].authorize.return_value = False
    with pytest.raises(ValueError):
        report.discuss(case.settings, question, case.reopen, hosts=host.hosts)
    host.sender.assert_called_once()
    assert report.discuss(case.settings, case.payload, case.reopen) == first


def test_missing_hosted_authority_refuses_before_credentials(monkeypatch):
    from app.services import research_transport as rt
    monkeypatch.setattr(rt, "_key", lambda: pytest.fail("unexpected credential read"))
    monkeypatch.setenv("NEXAWEAVE_MANAGED_REPORT_ENABLED", "0")
    with pytest.raises(ValueError):
        report._profile("REPORT")
