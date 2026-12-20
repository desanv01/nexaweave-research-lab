"""Inherited, local-only recovery. No provider or simulation subprocess."""

from concurrent.futures import ThreadPoolExecutor
import json
import threading
from types import SimpleNamespace

import pytest
from flask import Flask

from app.api import simulation as api
from app.services.legacy_simulation_recovery import Conflict, SimulationLedger, recipients
from app.services.simulation_ipc import SimulationIPCServer
from app.services.simulation_manager import SimulationManager, SimulationState, SimulationStatus
from app.services.simulation_runner import (
    RunnerStatus, SimulationRunState, SimulationRunner, SimulationStopPending,
)


SIM = "sim_recovery"


@pytest.fixture
def simulation(tmp_path, monkeypatch):
    monkeypatch.setattr(api.Config, "OASIS_SIMULATION_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(SimulationManager, "SIMULATION_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(SimulationRunner, "RUN_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(SimulationRunner, "_run_states", {})
    monkeypatch.setattr(api.ProjectManager, "PROJECTS_DIR", str(tmp_path / "projects"))
    project = SimpleNamespace(project_id="project", graph_id="graph", graph_generation=0,
                              simulation_requirement="Study a transit change")
    monkeypatch.setattr(api.ProjectManager, "get_project", lambda _: project)
    state = SimulationState(SIM, "project", "graph", status=SimulationStatus.READY, config_generated=True)
    SimulationManager()._save_simulation_state(state)
    path = tmp_path / SIM
    (path / "simulation_config.json").write_text('{"agent_configs":[{"agent_id":4}]}')
    (path / "reddit_profiles.json").write_text("[]")
    (path / "twitter_profiles.csv").write_text("id")
    app = Flask(__name__)
    app.register_blueprint(api.simulation_bp, url_prefix="/simulation")
    return app.test_client(), path, SimulationLedger(tmp_path, SIM)


def _post(client, route, **fields):
    return client.post("/simulation/" + route, json=dict(simulation_id=SIM, **fields))


def test_duplicate_admission_is_serialized_and_conflicts_fail_closed(simulation):
    _, path, ledger = simulation
    data = dict(simulation_id=SIM, operation_id="run-a", expected_generation=0)

    def claim(_):
        return SimulationLedger(path.parent, SIM).claim("start", data)

    with ThreadPoolExecutor(max_workers=4) as pool:
        records = list(pool.map(claim, range(4)))
    assert sum(admitted for _, admitted in records) == 1
    assert len({record["run_instance"] for record, _ in records}) == 1
    with pytest.raises(Conflict):
        ledger.claim("start", dict(data, max_rounds=3))
    with pytest.raises(Conflict):
        ledger.claim("start", dict(data, operation_id="run-b", force=True, expected_generation=1))


def test_force_replay_preserves_history_and_does_not_restart(simulation, monkeypatch):
    client, path, ledger = simulation
    starts = []

    def launch(**fields):
        starts.append(fields)
        run = SimulationRunState(SIM, runner_status=RunnerStatus.COMPLETED, owner_released=True,
                                 run_instance=fields["run_instance"], generation=fields["generation"])
        SimulationRunner._save_run_state(run)
        return run

    monkeypatch.setattr(SimulationRunner, "start_simulation", launch)
    initial = dict(operation_id="first", expected_generation=0)
    assert _post(client, "start", **initial).get_json()["data"]["generation"] == 1
    SimulationRunner._run_states.clear()
    assert _post(client, "start", **initial).get_json()["data"]["recovered"]
    (path / "simulation.log").write_text("original evidence")
    (path / "reddit_simulation.db").write_bytes(b"original database")
    replacement = dict(operation_id="replace-1", expected_generation=1, force=True)
    assert _post(client, "start", **replacement).get_json()["data"]["generation"] == 2
    history = path / ledger.lookup("replace-1")["history"]
    assert (history / "simulation.log").read_text() == "original evidence"
    assert (history / "reddit_simulation.db").read_bytes() == b"original database"
    assert _post(client, "start", **replacement).get_json()["data"]["recovered"]
    assert _post(client, "start", operation_id="old", expected_generation=1, force=True).status_code == 409
    assert _post(client, "stop", operation_id="old-stop", expected_generation=1).status_code == 409
    assert len(starts) == 2


def test_unowned_pid_never_becomes_verified_stop(simulation):
    _, _, ledger = simulation
    record, _ = ledger.claim("start", dict(simulation_id=SIM))
    run = SimulationRunState(SIM, runner_status=RunnerStatus.RUNNING, process_pid=123456,
                             generation=1, run_instance=record["run_instance"])
    SimulationRunner._save_run_state(run)
    SimulationRunner._run_states.clear()
    with pytest.raises(SimulationStopPending):
        SimulationRunner.stop_simulation(SIM)
    assert SimulationRunner.get_run_state(SIM).runner_status == RunnerStatus.RUNNING
    with pytest.raises(Conflict):
        ledger.claim("start", dict(operation_id="replace", expected_generation=1, force=True))


def test_late_batch_reply_is_retained_without_another_dispatch(simulation):
    client, path, ledger = simulation
    server = SimulationIPCServer(str(path))
    server.update_status("alive", twitter_available=True, reddit_available=True)
    data = dict(operation_id="survey", interviews=[
        {"agent_id": 4, "prompt": "Which route?"},
        {"agent_id": 7, "prompt": "What time?"},
    ])
    assert _post(client, "interview/batch", **data, timeout=0).status_code == 202
    command = server.poll_commands()
    assert command.command_id == ledger.lookup("survey")["command_id"]
    assert SimulationIPCServer(str(path)).poll_commands() is None
    assert _post(client, "interview/batch", **data, timeout=1).status_code == 202
    assert server.poll_commands() is None
    server.send_success(command.command_id, {"results": {
        "twitter_4": {"agent_id": 4, "platform": "twitter", "response": "Line A"},
        "reddit_4": {"agent_id": 4, "platform": "reddit", "status": "refused"},
        "twitter_7": {"agent_id": 7, "platform": "twitter", "status": "cancelled"},
    }})
    server.stop()
    recovered = _post(client, "interview/batch", **data).get_json()["data"]
    assert recovered["result"]["results"]["twitter_4"]["response"] == "Line A"
    assert [row["status"] for row in recovered["recipients"]] == [
        "replied", "refused", "cancelled", "missing",
    ]
    assert server.poll_commands() is None
    assert _post(client, "interview/batch", operation_id="survey", interviews=[
        {"agent_id": 4, "prompt": "different"}
    ]).status_code == 409


def test_close_acknowledgement_does_not_publish_completion(simulation):
    client, path, _ = simulation
    server = SimulationIPCServer(str(path))
    server.start()
    data = dict(operation_id="close", timeout=0)
    assert _post(client, "close-env", **data).status_code == 202
    command = server.poll_commands()
    server.send_success(command.command_id, {"message": "Closing"})
    answer = _post(client, "close-env", **data).get_json()
    assert answer["success"] and answer["data"]["cleanup"] == "pending"
    assert json.loads((path / "state.json").read_text(encoding="utf8"))["status"] == "ready"
    assert server.poll_commands() is None


def test_duplicate_recipient_is_not_dispatched():
    row = dict(agent_id=4, prompt="Question")
    with pytest.raises(ValueError):
        recipients({"interviews": [row, row]}, ["twitter", "reddit"])


def test_interrupted_archive_resumes_only_same_reviewed_request(simulation, monkeypatch):
    client, path, ledger = simulation
    prior = SimulationRunState(SIM, runner_status=RunnerStatus.STOPPED)
    SimulationRunner._save_run_state(prior)
    (path / "simulation.log").write_text("previous")
    data = dict(operation_id="reviewed", expected_generation=0, force=True)
    update = ledger.update
    started = []

    def interrupt(self, key, **fields):
        if "run_state.json" in fields.get("retained", []):
            raise OSError("interrupted after first archived output")
        return update(key, **fields)

    with monkeypatch.context() as scope:
        scope.setattr(SimulationLedger, "update", interrupt)
        assert _post(client, "start", **data).status_code == 500
    assert ledger.lookup("reviewed")["step"] == "archiving"
    assert _post(client, "start", force=True, operation_id="other", expected_generation=1).status_code == 409

    def launch(**fields):
        started.append(fields)
        run = SimulationRunState(SIM, runner_status=RunnerStatus.RUNNING,
                                 run_instance=fields["run_instance"], generation=fields["generation"])
        SimulationRunner._save_run_state(run)
        return run

    monkeypatch.setattr(SimulationRunner, "start_simulation", launch)
    assert _post(client, "start", **data).get_json()["success"]
    assert _post(client, "start", **data).get_json()["data"]["recovered"]
    assert len(started) == 1
    archive = path / ledger.lookup("reviewed")["history"]
    assert (archive / "simulation.log").read_text() == "previous"
    assert (archive / "run_state.json").is_file()


def test_stop_preserves_completion_and_replay_avoids_signalling(simulation, monkeypatch):
    client, _, _ = simulation
    state = SimulationRunState(SIM, runner_status=RunnerStatus.COMPLETED, owner_released=True)
    SimulationRunner._save_run_state(state)
    reply = _post(client, "stop", operation_id="stop")
    assert reply.get_json()["data"]["runner_status"] == "completed"
    monkeypatch.setattr(SimulationRunner, "stop_simulation", lambda *a, **k: pytest.fail("duplicate stop"))
    assert _post(client, "stop", operation_id="stop").get_json()["data"]["runner_status"] == "completed"
    assert _post(client, "stop", operation_id="second").get_json()["data"]["operation_id"] == "stop"


def test_prepare_evidence_survives_missing_memory_task(simulation):
    client, path, ledger = simulation
    data = dict(simulation_id=SIM, operation_id="prepare-1")
    receipt, _ = ledger.claim("prepare", data)
    ledger.update(receipt["operation_id"], task_id="missing", work="preparing")
    manager = SimulationManager()
    state = manager.get_simulation(SIM)
    state.preparation_id = "prepare-1"
    manager._save_simulation_state(state)
    response = _post(client, "prepare/status", operation_id="prepare-1", task_id="missing")
    assert response.get_json()["data"]["status"] == "ready"
    assert _post(client, "prepare", operation_id="prepare-1").get_json()["data"]["already_prepared"]
    assert not (path / "run_state.json").exists()


@pytest.mark.parametrize("owner", ["producer", "monitor", "failed_drain"])
def test_nonowner_stop_reaches_exact_owner_then_replays_after_replacement(simulation, monkeypatch, owner):
    client, path, ledger = simulation
    for attr in ("_processes", "_monitor_threads", "_graph_memory_enabled"):
        monkeypatch.setattr(SimulationRunner, attr, {})
    monkeypatch.setattr(SimulationRunner, "_manual_stop_requests", set())
    pending = {}
    effects = []
    monkeypatch.setattr(api.ZepGraphMemoryManager, "get_updater", lambda sid: pending.get(sid))

    def drain(sid):
        pending.pop(sid)
        effects.append("drain")

    monkeypatch.setattr(api.ZepGraphMemoryManager, "stop_updater", drain)
    admitted, _ = ledger.claim("start", {"simulation_id": SIM, "operation_id": "launch"})
    state = SimulationRunState(
        SIM, run_instance=admitted["run_instance"], generation=1, process_pid=456,
        runner_status=RunnerStatus.FAILED if owner == "failed_drain" else RunnerStatus.RUNNING,
    )
    SimulationRunner._save_run_state(state)
    # Worker B can read the files but has no local producer handle or updater.
    SimulationRunner._run_states.clear()
    request = {"operation_id": "stop-local", "expected_generation": 1}
    waiting = _post(client, "stop", **request)
    assert waiting.status_code == 202
    assert waiting.get_json()["data"]["operation_id"] == request["operation_id"]
    assert not effects
    assert not ledger.pending_stop(1, "another-instance")
    assert not ledger.pending_stop(2, state.run_instance)

    # Worker A still has either the exact producer or its failed updater.
    SimulationRunner._run_states[SIM] = state
    if owner == "failed_drain":
        pending[SIM] = object()
        SimulationRunner._graph_memory_enabled[SIM] = True
    else:
        process = SimpleNamespace(pid=456, returncode=None)
        process.poll = lambda: process.returncode
        SimulationRunner._processes[SIM] = process

        def terminate(target, sid):
            assert target is process and sid == SIM
            effects.append("terminate")
            target.returncode = 0

        monkeypatch.setattr(SimulationRunner, "_terminate_process", terminate)
        if owner == "monitor":
            assert ledger.pending_stop(1, state.run_instance)
            SimulationRunner._monitor_threads[SIM] = threading.current_thread()
            # A missed intent must fail promptly, never loop in a unit test.
            monkeypatch.setattr("app.services.simulation_runner.time", SimpleNamespace(
                sleep=lambda _: pytest.fail("monitor missed stop"),
            ))
            SimulationRunner._monitor_simulation(SIM)
            assert effects == ["terminate"]
    stopped = _post(client, "stop", **request)
    answer = stopped.get_json()
    assert stopped.status_code == 200 and answer["data"]["runner_status"] == "stopped"
    assert answer["data"]["owner_released"] is True
    assert ledger.lookup("stop-local")["result"] == answer["data"]
    assert effects == (["drain"] if owner == "failed_drain" else ["terminate"])
    assert not ledger.pending_stop(1, state.run_instance)

    # Exact replay must still return generation 1 after a new run is visible.
    replacement, _ = ledger.claim("start", dict(simulation_id=SIM, operation_id="new",
                                                force=True, expected_generation=1))
    SimulationRunner._save_run_state(SimulationRunState(
        SIM, runner_status=RunnerStatus.RUNNING, run_instance=replacement["run_instance"], generation=2,
    ))
    monkeypatch.setattr(SimulationRunner, "stop_simulation", lambda *a, **k: pytest.fail("duplicate signal"))
    assert _post(client, "stop", **request).get_json() == answer
    assert json.loads((path / "run_state.json").read_text(encoding="utf8"))["generation"] == 2


@pytest.mark.parametrize("force", [False, True])
def test_graph_reader_blocks_start_before_any_replacement_even_without_graph_writes(simulation, monkeypatch, force):
    client, path, ledger = simulation
    (path / "simulation.log").write_text("retained")
    monkeypatch.setattr(api, "get_graph_readers", lambda graph: ["chat"] if graph == "graph" else [])
    monkeypatch.setattr(SimulationRunner, "start_simulation", lambda **kwargs: pytest.fail("unsafe start"))
    response = _post(client, "start", operation_id="blocked", expected_generation=0,
                     force=force, enable_graph_memory_update=False)
    assert response.status_code == 409 and response.get_json()["active_reports"] == ["chat"]
    assert ledger.lookup("blocked") is None
    assert (path / "simulation.log").read_text() == "retained"


@pytest.mark.parametrize("boundary", ["claimed", "retained"])
def test_never_sent_preparation_can_resume_after_archive_crash(simulation, monkeypatch, boundary):
    from app.services.legacy_simulation_recovery import digest

    client, path, ledger = simulation
    project = api.ProjectManager.get_project("project")
    data = dict(simulation_id=SIM, operation_id="prep-archive", expected_generation=0, force_regenerate=True)
    record, won = ledger.claim("prepare", data, input_hash=digest([project.simulation_requirement, "", None]),
                               project_generation=0)
    assert won
    if boundary == "retained":
        ledger.retain(record)
    started = []
    monkeypatch.setattr(api, "ZepEntityReader", lambda: SimpleNamespace(
        filter_defined_entities=lambda **kw: SimpleNamespace(filtered_count=2, entity_types=["person"])))
    monkeypatch.setattr(threading.Thread, "start", lambda worker: started.append(worker))
    response = _post(client, "prepare", **{k: v for k, v in data.items() if k != "simulation_id"})
    assert response.status_code == 200, response.get_json()
    assert len(started) == 1
    _post(client, "prepare", **{k: v for k, v in data.items() if k != "simulation_id"})
    assert len(started) == 1
    assert ledger.lookup("prep-archive")["task_id"] == response.get_json()["data"]["task_id"]
