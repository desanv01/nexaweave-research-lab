"""Legacy report recovery with local files, parked workers and no provider."""

from concurrent.futures import ThreadPoolExecutor
import json
from types import SimpleNamespace

import pytest
from flask import Flask

from app.api import report as api
from app.services import legacy_report_recovery as recovery
from app.services.report_agent import Report, ReportManager, ReportOutline, ReportSection, ReportStatus
from app.utils.zep_lifecycle import get_graph_readers


@pytest.fixture
def legacy(tmp_path, monkeypatch):
    app = Flask(__name__)
    app.register_blueprint(api.report_bp, url_prefix="/report")
    state = SimpleNamespace(project_id="project", graph_id="graph_legacy")
    project = SimpleNamespace(graph_id=state.graph_id, status=api.ProjectStatus.GRAPH_COMPLETED,
                              simulation_requirement="analysis")
    run = SimpleNamespace(runner_status=api.RunnerStatus.COMPLETED, started_at="first")
    monkeypatch.setattr(api.Config, "OASIS_SIMULATION_DATA_DIR", str(tmp_path / "simulations"))
    monkeypatch.setattr(api.ProjectManager, "PROJECTS_DIR", str(tmp_path / "projects"))
    monkeypatch.setattr(ReportManager, "REPORTS_DIR", str(tmp_path))
    monkeypatch.setattr(api, "SimulationManager", lambda: SimpleNamespace(get_simulation=lambda _: state))
    monkeypatch.setattr(api.ProjectManager, "get_project", lambda _: project)
    monkeypatch.setattr(api.SimulationRunner, "get_run_state", lambda _: run)
    monkeypatch.setattr(api.ZepGraphMemoryManager, "get_updater", lambda _: None)
    calls, parked = [], []

    class Worker:
        def __init__(self, *, target, daemon):
            self.target = target

        def start(self):
            parked.append(self.target)

    class Agent:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def generate_report(self, *, progress_callback, report_id):
            calls.append(report_id)
            section = ReportSection("Scope", "Evidence")
            ReportManager.save_section(report_id, 1, section)
            outline = ReportOutline("Results", "Summary", [section])
            report = Report(report_id=report_id, status=ReportStatus.COMPLETED,
                            outline=outline, created_at=str(len(calls)), completed_at="done",
                            markdown_content=ReportManager.assemble_full_report(report_id, outline),
                            **self.kwargs)
            self.legacy_publish(report)
            return report

        def chat(self, message, chat_history):
            calls.append((self.legacy_parent.report_id, message, len(chat_history)))
            return {"response": "answer " + message, "sources": []}

    monkeypatch.setattr(api, "threading", SimpleNamespace(Thread=Worker))
    monkeypatch.setattr(api, "ReportAgent", Agent)
    yield SimpleNamespace(client=app.test_client(), root=tmp_path, calls=calls,
                          parked=parked, run=run, project=project)
    for worker in parked:
        worker()
    assert not get_graph_readers("graph_legacy")


def _start(legacy, key="initial", **kwargs):
    request = dict(simulation_id="legacy", operation_id=key)
    return legacy.client.post("/report/generate", json={**request, **kwargs})


def _complete(legacy, key="initial"):
    receipt = _start(legacy, key).get_json()["data"]
    legacy.parked.pop()()
    return receipt["report_id"]


def test_lost_start_reply_and_deliberate_regeneration(legacy):
    first = _start(legacy).get_json()["data"]
    assert _start(legacy).get_json()["data"] == first
    assert _start(legacy, "another-tab").get_json()["data"]["report_id"] == first["report_id"]
    assert _start(legacy, force_regenerate=True, predecessor_report_id=first["report_id"]).status_code == 409
    assert len(legacy.parked) == 1
    legacy.parked.pop()()
    original = first["report_id"]
    replacement = dict(force_regenerate=True, predecessor_report_id=original)
    second = _start(legacy, "replacement", **replacement).get_json()["data"]
    assert second["predecessor_report_id"] == original
    assert second["report_id"] != original
    assert _start(legacy).get_json()["data"]["report_id"] == original
    assert _start(legacy, "replacement", **replacement).get_json()["data"] == second
    assert _start(legacy, "stale", **replacement).status_code == 409
    legacy.parked.pop()()
    assert legacy.client.get("/report/" + original).get_json()["data"]["status"] == "completed"
    assert legacy.calls == [original, second["report_id"]]
    legacy.run.started_at = "rerun"
    assert _start(legacy).status_code == 409
    assert not legacy.parked


def _managed_run(legacy):
    directory = legacy.root / "simulations" / "legacy"
    directory.mkdir(parents=True)
    (directory / "state.json").write_text(json.dumps(dict(
        simulation_id="legacy", graph_id="graph_legacy", project_id="project", status="ready")))
    ledger = api.SimulationLedger(api.Config.OASIS_SIMULATION_DATA_DIR, "legacy")
    start, admitted = ledger.claim("start", dict(simulation_id="legacy", operation_id="run1",
                                                expected_generation=0), project_generation=0)
    assert admitted
    legacy.run.generation = start["generation"]
    legacy.run.run_instance = start["run_instance"]
    (directory / "run_state.json").write_text(json.dumps(dict(
        simulation_id="legacy", generation=start["generation"], run_instance=start["run_instance"],
        runner_status="completed", owner_released=True)))
    return ledger, dict(simulation_id="legacy", expected_generation=start["generation"],
                        expected_run_instance=start["run_instance"])


def test_completed_reply_lost_before_another_tab_opens_same_run(legacy):
    _, identity = _managed_run(legacy)
    first = legacy.client.post("/report/generate", json=identity).get_json()["data"]
    legacy.parked.pop()()
    tab_b = legacy.client.application.test_client()
    for request in (identity, {**identity, "operation_id": "another-tab"}):
        reply = tab_b.post("/report/generate", json=request, headers={"Accept-Language": "en"})
        assert reply.get_json()["data"]["report_id"] == first["report_id"]
        assert reply.get_json()["data"]["already_generated"]
    lookup = tab_b.post("/report/generate/status", json={**identity, "lookup_only": True})
    assert lookup.get_json()["data"]["report_id"] == first["report_id"]
    assert legacy.calls == [first["report_id"]]
    assert not legacy.parked


def test_only_reviewed_predecessor_can_authorize_replacement(legacy):
    _, identity = _managed_run(legacy)
    def generate(**params):
        return legacy.client.post("/report/generate", json={**identity, **params})

    original = generate().get_json()["data"]["report_id"]
    legacy.parked.pop()()
    force = dict(force_regenerate=True, operation_id="replacement")
    assert generate(**force).status_code == 409
    assert generate(**force, predecessor_report_id="other").status_code == 409
    assert generate(force_regenerate=True, predecessor_report_id=original).status_code == 409
    reviewed = dict(**force, predecessor_report_id=original)
    replacement = generate(**reviewed).get_json()["data"]["report_id"]
    assert replacement != original
    assert generate().get_json()["data"]["report_id"] == replacement
    legacy.parked.pop()()
    assert generate().get_json()["data"]["report_id"] == replacement
    assert generate(**reviewed).get_json()["data"]["report_id"] == replacement
    assert generate(**{**reviewed, "operation_id": "stale"}).status_code == 409
    assert legacy.calls == [original, replacement]
    assert not legacy.parked


def test_stale_run_identity_and_reserved_rerun_are_rejected(legacy):
    ledger, identity = _managed_run(legacy)
    for bad in ({"simulation_id": "legacy"}, {**identity, "expected_generation": 0},
                {**identity, "expected_generation": True}, {**identity, "expected_run_instance": "other"}):
        assert legacy.client.post("/report/generate", json=bad).status_code == 409
    first = legacy.client.post("/report/generate", json=identity).get_json()["data"]["report_id"]
    legacy.parked.pop()()
    # A newer attempt has been admitted but run_state.json still names the old one.
    next_run, admitted = ledger.claim("start", dict(simulation_id="legacy", operation_id="run2",
                                                   expected_generation=1, force=True), project_generation=0)
    assert admitted
    assert legacy.client.post("/report/generate", json=identity).status_code == 409
    assert not legacy.parked
    legacy.run.generation = next_run["generation"]
    legacy.run.run_instance = next_run["run_instance"]
    assert legacy.client.post("/report/generate", json=identity).status_code == 409
    assert not legacy.parked
    current = dict(simulation_id="legacy", expected_generation=legacy.run.generation,
                   expected_run_instance=legacy.run.run_instance)
    (legacy.root / "simulations" / "legacy" / "run_state.json").write_text(json.dumps(dict(
        simulation_id="legacy", generation=legacy.run.generation, run_instance=legacy.run.run_instance,
        runner_status="completed", owner_released=True)))
    assert legacy.client.post("/report/generate", json=identity).status_code == 409
    assert legacy.client.post("/report/generate", json={
        **current, "force_regenerate": True, "operation_id": "wrong-run",
        "predecessor_report_id": first}).status_code == 409
    second = legacy.client.post("/report/generate", json=current).get_json()["data"]["report_id"]
    assert second != first
    legacy.parked.pop()()
    assert legacy.calls == [first, second]


def test_concurrent_claims_share_one_attempt(legacy):
    data = dict(simulation_id="legacy", operation_id="simultaneous")
    plan = dict(graph_id="graph_legacy", requirement="analysis")
    admissions = []

    def claim(_):
        def start(report_id):
            admissions.append(report_id)
            return "one-task"
        return recovery.LegacyReports(ReportManager).admit(data, plan, None, start)

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(claim, range(12)))
    assert len(admissions) == sum(owner for _, owner in results) == 1
    assert {row["report_id"] for row, _ in results} == set(admissions)
    response = legacy.client.post("/report/generate/status", json={"operation_id": "simultaneous"})
    assert response.get_json()["data"]["status"] == "unknown"
    assert legacy.client.delete("/report/" + admissions[0]).status_code == 409


def test_partial_publication_lost_task_and_repeat_download(legacy, monkeypatch):
    receipt = _start(legacy).get_json()["data"]
    rid = receipt["report_id"]
    directory = legacy.root / rid
    with monkeypatch.context() as scoped:
        def interrupted(*args):
            raise OSError("interrupted after sealing")
        scoped.setattr(recovery, "atomic_write", interrupted)
        legacy.parked.pop()()
    assert not (directory / "meta.json").exists()
    monkeypatch.setattr(api, "TaskManager", lambda: pytest.fail("must recover from sealed receipt"))
    for field in ("task_id", "operation_id", "report_id"):
        response = legacy.client.post("/report/generate/status", json={field: receipt[field]})
        assert response.get_json()["data"]["status"] == "completed"
    assert (directory / "meta.json").exists()
    first = legacy.client.get(f"/report/{rid}/download")
    assert first.status_code == 200 and b"Evidence" in first.data
    (directory / "full_report.md").write_bytes(b"partial")
    (directory / "section_01.md").unlink()
    (directory / "meta.json").write_bytes(b"{")
    second = legacy.client.get(f"/report/{rid}/download")
    assert second.data == first.data
    assert second.headers["ETag"] == first.headers["ETag"]
    assert (directory / "section_01.md").is_file()
    assert (directory / "full_report.md").read_bytes() == first.data
    assert legacy.calls == [rid]


def test_incomplete_report_never_downloaded_and_delete_does_not_republish(legacy):
    rid = _complete(legacy)
    report = Report("unfinished", "legacy", "graph_legacy", "analysis",
                    ReportStatus.GENERATING, markdown_content="partial")
    ReportManager.save_report(report)
    assert legacy.client.get("/report/unfinished/download").status_code == 409
    assert legacy.client.delete("/report/" + rid).status_code == 200
    assert legacy.client.get(f"/report/{rid}/download").status_code == 404
    assert _start(legacy).status_code == 409
    assert not (legacy.root / rid).exists()
    assert not legacy.parked
    assert _complete(legacy, "new-after-delete") != rid


def test_answer_replay_and_competing_turns(legacy):
    rid = _complete(legacy)
    body = dict(simulation_id="legacy", report_id=rid, operation_id="turn",
                message="why", position=0, chat_history=[])

    def chat(**kwargs):
        return legacy.client.post("/report/chat", json={**body, **kwargs})

    answer = chat().get_json()["data"]
    assert answer["response"] == "answer why"
    assert chat().get_json()["data"] == answer
    assert chat(message="other").status_code == 409
    assert chat(operation_id="competing", message="other").status_code == 409
    assert chat(operation_id="initial").status_code == 409
    history = legacy.client.get(f"/report/{rid}?include_chat=true").get_json()["data"]["chat_history"]
    assert history == [{"role": "user", "content": "why"}, {"role": "assistant", "content": "answer why"}]
    assert chat(operation_id="next", position=1, chat_history=history, message="what").status_code == 200
    assert chat().get_json()["data"] == answer
    assert legacy.calls == [rid, (rid, "why", 0), (rid, "what", 2)]


def test_late_attempt_and_restart_cannot_overwrite_claim(legacy):
    rid = _complete(legacy)
    report = ReportManager.get_report(rid)
    body = dict(operation_id="question", message="why")
    store = recovery.LegacyReports(ReportManager)
    key, attempt, _ = store.claim_turn(body, report, "en")
    reopened = recovery.LegacyReports(ReportManager)
    with pytest.raises(recovery.ReportConflict):
        reopened.claim_turn(body, report, "en")
    with pytest.raises(recovery.ReportConflict):
        reopened.claim_turn(dict(operation_id="competing", message="what"), report, "en")
    with pytest.raises(recovery.ReportConflict):
        reopened.answer(key, "wrong", {"response": "stale"})
    assert legacy.client.delete("/report/" + rid).status_code == 409
    store.answer(key, attempt, {"response": "original"})
    with pytest.raises(recovery.ReportConflict):
        store.answer(key, attempt, {"response": "overwrite"})
    assert reopened.claim_turn(body, report, "en")[2]["response"] == "original"


def test_modified_section_and_wrong_attempt_cannot_publish(legacy):
    receipt = _start(legacy).get_json()["data"]
    rid = receipt["report_id"]
    store = recovery.LegacyReports(ReportManager)
    section = ReportSection("Scope", "Evidence")
    outline = ReportOutline("Results", "Summary", [section])
    ReportManager.save_section(rid, 1, section)
    report = Report(rid, "legacy", "graph_legacy", "analysis", ReportStatus.COMPLETED,
                    outline, ReportManager.assemble_full_report(rid, outline, write_file=False))
    with pytest.raises(recovery.ReportConflict):
        store.seal(report, "other-task")
    (legacy.root / rid / "section_01.md").write_bytes(b"partial")
    with pytest.raises(recovery.ReportConflict):
        store.seal(report, receipt["task_id"])
    assert store.status({"report_id": rid})["status"] == "generating"
    assert legacy.client.get("/report/" + rid).status_code == 404


def test_unkeyed_legacy_client_replay_and_old_report(legacy):
    old = Report("old", "legacy", "graph_legacy", "analysis", ReportStatus.COMPLETED,
                 markdown_content="original")
    ReportManager.save_report(old)
    response = legacy.client.post("/report/generate", json={"simulation_id": "legacy"})
    assert response.get_json()["data"]["report_id"] == "old"
    assert legacy.client.get("/report/old/download").data == b"original"
    data = {"simulation_id": "legacy", "message": "why"}
    answer = legacy.client.post("/report/chat", json=data)
    assert answer.status_code == 200
    assert legacy.client.post("/report/chat", json=data).get_json() == answer.get_json()
    assert legacy.calls == [("old", "why", 0)]
    assert not legacy.parked
