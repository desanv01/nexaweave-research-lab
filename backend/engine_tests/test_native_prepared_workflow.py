"""Offline full native loader/environment/interview qualification.

Requires the locked OASIS/CAMEL engine. No external model or embeddings are used.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import csv
import json
import random
import sqlite3
from threading import current_thread
from types import SimpleNamespace
from uuid import UUID

import pytest

from app.services.native_simulation import NativeSimulationSession
from app.services.knowledge_report_tools import NeutralCapabilityError
from app.services.knowledge_read_facade import KnowledgeReadFacade, ReadHostSettings
from app.services.simulation_manager import SimulationManager, SimulationStatus


def _offline_model():
    from camel.models import BaseModelBackend
    from camel.utils.token_counting import BaseTokenCounter
    from openai.types.chat.chat_completion import (
        ChatCompletion, ChatCompletionMessage, Choice,
    )
    from openai.types.chat.chat_completion_message_tool_call import (
        ChatCompletionMessageToolCall, Function,
    )

    class Counter(BaseTokenCounter):
        def count_tokens_from_messages(self, messages):
            return sum(len(str(message.get("content", ""))) for message in messages) // 4 + 1

        def encode(self, value):
            return [ord(char) for char in value]

        def decode(self, values):
            return "".join(chr(value) for value in values)

    class OfflineModel(BaseModelBackend):
        def __init__(self):
            super().__init__(model_type="gpt-4o-mini")
            self.counter = Counter()
            self.calls = 0

        @property
        def token_counter(self):
            return self.counter

        def _response(self, tools):
            self.calls += 1
            tool_calls = None
            if tools:
                tool_calls = [ChatCompletionMessageToolCall(
                    id=f"offline-{self.calls}", type="function",
                    function=Function(name="create_post", arguments=json.dumps(
                        {"content": f"Synthetic native post {self.calls}"})),
                )]
            return ChatCompletion(
                id=f"offline-response-{self.calls}", object="chat.completion",
                created=1, model="offline-fixture",
                choices=[Choice(index=0, finish_reason="tool_calls" if tool_calls else "stop",
                                message=ChatCompletionMessage(
                                    role="assistant", content=None if tool_calls else
                                    "Synthetic native interview response",
                                    tool_calls=tool_calls))],
            )

        def _run(self, messages, response_format=None, tools=None):
            return self._response(tools)

        async def _arun(self, messages, response_format=None, tools=None):
            return self._response(tools)

    return OfflineModel()


def _prepared(tmp_path):
    root = tmp_path / "native-sim"
    root.mkdir()
    actors = [
        {"agent_id": 0, "entity_uuid": "source-a", "entity_name": "Mira Vale",
         "entity_type": "Person", "activity_level": 1.0, "active_hours": [0]},
        {"agent_id": 1, "entity_uuid": "source-b", "entity_name": "Harbor Labs",
         "entity_type": "Organization", "activity_level": 1.0, "active_hours": [0]},
    ]
    config = {
        "graph_id": "graph-fixture", "simulation_id": "sim-fixture",
        "agent_configs": actors,
        "time_config": {"total_simulation_hours": 1, "minutes_per_round": 60,
                        "agents_per_hour_min": 2, "agents_per_hour_max": 2,
                        "off_peak_activity_multiplier": 1.0},
        "event_config": {"initial_posts": [
            {"poster_agent_id": 0, "content": "Synthetic initial event"}]},
        "twitter_config": {"platform": "twitter"},
        "reddit_config": {"platform": "reddit"},
    }
    (root / "state.json").write_text(json.dumps({
        "status": "ready", "graph_id": "graph-fixture",
        "simulation_id": "sim-fixture", "enable_twitter": True,
        "enable_reddit": True, "profiles_generated": True,
        "config_generated": True}), encoding="utf-8")
    (root / "simulation_config.json").write_text(json.dumps(config), encoding="utf-8")
    (root / "source_grounding.json").write_text(json.dumps({
        "source-a": {"source_entity_uuid": "source-a"},
        "source-b": {"source_entity_uuid": "source-b"}}), encoding="utf-8")
    with (root / "twitter_profiles.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=[
            "user_id", "name", "username", "user_char", "description"])
        writer.writeheader()
        for item in actors:
            writer.writerow({"user_id": item["agent_id"], "name": item["entity_name"],
                             "username": f"actor{item['agent_id']}",
                             "user_char": "Synthetic profile",
                             "description": "Synthetic description"})
    (root / "reddit_profiles.json").write_text(json.dumps([{
        "user_id": item["agent_id"], "name": item["entity_name"],
        "username": f"actor{item['agent_id']}", "bio": "Synthetic description",
        "persona": "Synthetic persona", "mbti": "INTJ", "gender": "other",
        "age": 30, "country": "MY",
    } for item in actors]), encoding="utf-8")
    return root


def _connected_preparation(tmp_path):
    def uid(number):
        return str(UUID(int=number))

    scope = {"schema_version": 1, "workspace_id": uid(1),
             "project_id": uid(2), "graph_id": uid(3),
             "run_id": None, "branch_id": None, "layer": "source"}

    class ProjectionTransport:
        def call(self, raw):
            request = json.loads(raw)
            common = {"schema_version": 1, "scope": scope,
                      "episode_ids": [uid(800)], "evidence_ids": [uid(900)],
                      "valid_at": "2024-01-01T00:00:00Z", "invalid_at": None,
                      "expired_at": None, "created_at": "2024-01-02T00:00:00Z",
                      "attributes": {}, "score": None}
            nodes = [dict(common, provider_id=uid(10 + index), kind="node",
                          name=name, fact=None, source_node_id=None,
                          target_node_id=None, labels=["Entity", kind],
                          summary=f"Synthetic source for {name}")
                     for index, (name, kind) in enumerate(
                         (("Mira Vale", "Person"), ("Harbor Labs", "Organization")))]
            edge = dict(common, provider_id=uid(20), kind="edge", name="KNOWS",
                        fact="Mira knows Harbor Labs", source_node_id=uid(10),
                        target_node_id=uid(11), labels=[], summary=None)
            facts = nodes if request["payload"]["kind"] == "node" else [edge]
            return json.dumps({"version": 1, "request_id": request["request_id"],
                               "ok": True, "result": {"schema_version": 1,
                                                       "facts": facts,
                                                       "next_cursor": None}}).encode()

    class ScriptedPreparation:
        def __init__(self):
            self.chat = SimpleNamespace(completions=self)

        def create(self, **kwargs):
            prompt = kwargs["messages"][-1]["content"]
            if "agent_configs" in prompt:
                payload = {"agent_configs": [{
                    "agent_id": index, "activity_level": 1.0,
                    "posts_per_hour": 1.0, "comments_per_hour": 0.0,
                    "active_hours": [0], "response_delay_min": 0,
                    "response_delay_max": 0, "sentiment_bias": 0,
                    "stance": "neutral", "influence_weight": 1.0,
                } for index in range(2)]}
            elif "total_simulation_hours" in prompt:
                payload = {"total_simulation_hours": 1, "minutes_per_round": 60,
                           "agents_per_hour_min": 2, "agents_per_hour_max": 2,
                           "peak_hours": [0], "off_peak_hours": [],
                           "morning_hours": [0], "work_hours": [0]}
            elif "hot_topics" in prompt:
                payload = {"hot_topics": ["synthetic topic"],
                           "narrative_direction": "synthetic discussion",
                           "initial_posts": [{"content": "Initial fixture event",
                                              "poster_type": "Person"}]}
            else:
                payload = {"bio": "Explicitly synthetic profile",
                           "persona": "Synthetic participant for offline qualification"}
            return SimpleNamespace(choices=[SimpleNamespace(
                message=SimpleNamespace(content=json.dumps(payload)),
                finish_reason="stop")])

    settings = ReadHostSettings("python", "read_bootstrap.py", "fixture-token",
                                "owner", "display-1", scope, {})
    facade = KnowledgeReadFacade(settings, client_factory=ProjectionTransport)
    chat = ScriptedPreparation()
    dependencies = facade.preparation_dependencies(
        "display-1", chat_client=chat, model_name="scripted",
        base_url="injected://fixture")
    manager = SimulationManager(preparation=dependencies,
                                simulation_data_dir=tmp_path)
    state = manager.create_simulation("project-1", "display-1")
    ready = manager.prepare_simulation(
        state.simulation_id, "Synthetic discussion", "Synthetic source document",
        defined_entity_types=["Person", "Organization"],
        parallel_profile_count=1)
    assert ready.status is SimulationStatus.READY
    root = tmp_path / state.simulation_id
    profiles = json.loads((root / "reddit_profiles.json").read_text(encoding="utf-8"))
    assert len(profiles) == 2
    assert all(profile["persona"] == "Synthetic participant for offline qualification"
               and all(field not in profile for field in
                       ("mbti", "gender", "age", "country"))
               for profile in profiles)
    prepared_files = ("state.json", "simulation_config.json",
                      "source_grounding.json", "twitter_profiles.csv",
                      "reddit_profiles.json")
    original_bytes = {name: (root / name).read_bytes() for name in prepared_files}
    return root, state, facade, original_bytes


def test_connected_preparation_native_rounds_and_report_tool(tmp_path, monkeypatch):
    import io
    from time import monotonic

    deadline = monotonic() + 90

    from app.services.oasis_profile_generator import OasisProfileGenerator
    from native_reddit_checkpoint_fixture import assert_fresh_reddit_continuation

    monkeypatch.chdir(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(OasisProfileGenerator, "_generate_username",
                      lambda self, name: "paired_123")
        root, state, facade, original_bytes = _connected_preparation(tmp_path)
    expected_actors = [
        (0, "Mira Vale", "Person", "paired_123", str(UUID(int=10))),
        (1, "Harbor Labs", "Organization", "paired_123_2", str(UUID(int=11))),
    ]
    reddit_profiles = json.loads(original_bytes["reddit_profiles.json"])
    assert [(profile["user_id"], profile["name"], profile["username"])
            for profile in reddit_profiles] == [
        (actor_id, name, handle)
        for actor_id, name, _, handle, _ in expected_actors]
    assert len({profile["username"] for profile in reddit_profiles}) == 2
    twitter_profiles = list(csv.DictReader(io.StringIO(
        original_bytes["twitter_profiles.csv"].decode("utf-8"), newline="")))
    assert [(int(profile["user_id"]), profile["name"], profile["username"])
            for profile in twitter_profiles] == [
        (actor_id, name, handle)
        for actor_id, name, _, handle, _ in expected_actors]
    assert len({profile["username"] for profile in twitter_profiles}) == 2
    config = json.loads(original_bytes["simulation_config.json"])
    assert [(actor["agent_id"], actor["entity_uuid"], actor["entity_type"])
            for actor in config["agent_configs"]] == [
        (actor_id, source_id, entity_type)
        for actor_id, _, entity_type, _, source_id in expected_actors]
    assert [profile["user_id"] for profile in reddit_profiles] == [
        actor["agent_id"] for actor in config["agent_configs"]]
    assert [int(profile["user_id"]) for profile in twitter_profiles] == [
        actor["agent_id"] for actor in config["agent_configs"]]
    evidence_ids = [str(UUID(int=900))]
    grounding = json.loads(original_bytes["source_grounding.json"])
    for _, name, entity_type, _, source_id in expected_actors:
        record = grounding[source_id]
        assert record["source_entity_uuid"] == source_id
        assert record["labels"] == ["Entity", entity_type]
        assert record["summary"] == f"Synthetic source for {name}"
        assert record["episode_ids"] == [str(UUID(int=800))]
        assert record["evidence_ids"] == evidence_ids
        assert len(record["facts"]) == 1
        fact = record["facts"][0]
        assert fact["edge_uuid"] == str(UUID(int=20))
        assert fact["fact"] == "Mira knows Harbor Labs"
        assert fact["episode_ids"] == [str(UUID(int=800))]
        assert fact["evidence_ids"] == evidence_ids
    model = _offline_model()
    session = NativeSimulationSession(root, graph_id="display-1",
                                      simulation_id=state.simulation_id,
                                      models={"twitter": model, "reddit": model},
                                      seed=11, max_rounds=1)
    with session:
        native_agents = session._results["reddit"].agent_graph.get_agents()
        assert [agent_id for agent_id, _ in native_agents] == [0, 1]
        prepared_profiles = json.loads((root / "reddit_profiles.json").read_text(
            encoding="utf-8"))
        for actor_id, agent in native_agents:
            assert agent.user_info.name == prepared_profiles[actor_id]["username"]
            assert agent.user_info.description == prepared_profiles[actor_id]["bio"]
            assert agent.user_info.profile["other_info"] == {
                "user_profile": prepared_profiles[actor_id]["persona"]}
            prompt = agent.user_info.to_reddit_system_message()
            injected = agent.system_message.content
            assert prepared_profiles[actor_id]["persona"] in prompt
            assert all(f"{label} was not supplied." in prompt for label in
                       ("Gender", "Age", "MBTI", "Country"))
            assert all(f"{label} was not supplied." in injected for label in
                       ("Gender", "Age", "MBTI", "Country"))
            assert prepared_profiles[actor_id]["persona"] in injected
            assert "None years old" not in prompt and "30 years old" not in prompt
        for platform in ("twitter", "reddit"):
            with sqlite3.connect(root / f"{platform}_simulation.db") as connection:
                assert connection.execute(
                    "SELECT agent_id, user_id FROM user ORDER BY agent_id"
                ).fetchall() == [(0, 0), (1, 1)]
                posts = [row[0] for row in connection.execute("SELECT content FROM post")]
                assert "Initial fixture event" in posts
                assert any(post.startswith("Synthetic native post ") for post in posts)
                assert connection.execute(
                    "SELECT COUNT(*) FROM trace WHERE action = 'create_post'"
                ).fetchone()[0] >= 2
            action_log = (root / platform / "actions.jsonl").read_text(encoding="utf-8")
            assert "Synthetic native post " in action_log

        class OfflineReportModel:
            def chat(self, messages, **kwargs):
                return "Offline report fixture"

            def chat_json(self, messages, **kwargs):
                return {"title": "Offline report", "summary": "Fixture", "sections": []}

        capability = session.report_interview_capability(
            graph_id="display-1", simulation_id=state.simulation_id,
            platform="reddit", agent_ids=[0, 1])
        agent = facade.report_agent("display-1", state.simulation_id,
                                   "Synthetic report", model_client=OfflineReportModel(),
                                   interview_capability=capability)
        result = agent.zep_tools.interview_agents(
            state.simulation_id, "What happened?", custom_questions=[
                "What happened?", "Which actor posted?"])
        assert result.interview_questions == ["What happened?", "Which actor posted?"]
        assert len(result.interviews) == 2
        assert all("Which actor posted?" in item.question for item in result.interviews)
        assert all(item.response == "Synthetic native interview response"
                   for item in result.interviews)
    assert all((root / name).read_bytes() == content
               for name, content in original_bytes.items())
    assert_fresh_reddit_continuation(tmp_path, outer_deadline=deadline)
    assert monotonic() < deadline


def test_prepared_profiles_execute_native_rounds_and_interview(tmp_path, monkeypatch, caplog, capsys):
    monkeypatch.chdir(tmp_path)  # OASIS itself opens ./log on first import.
    from camel.models import BaseModelBackend
    from app.services.native_launch_models import BoundedNativeModelFactory, NativeModelBoundExceeded
    from scripts.run_parallel_simulation import ParallelIPCHandler

    root = _prepared(tmp_path)
    model = _offline_model()
    question = "PRIVATE_TRANSIENT_QUESTION_d946"
    answer = "PRIVATE_TRANSIENT_ANSWER_fa71"
    admissions = []

    def forbidden(*_args, **_kwargs):
        pytest.fail("transient interview called executable model or trace code")

    model._arun_transient_interview = forbidden

    def backends(*, timeout_seconds, max_tokens, max_retries):
        model._timeout = timeout_seconds
        model._max_retries = max_retries
        model.model_config_dict.update(max_tokens=max_tokens, stream=False)
        return {"twitter": model, "reddit": model}

    factory = BoundedNativeModelFactory(
        ("twitter", "reddit"),
        {"max_calls": 100, "max_input_bytes": 262144, "max_output_tokens": 512, "max_run_seconds": 120},
        backends, transport_timeout_seconds=1, cooperative_transport=True,
    )
    for executable_opt_in in (True, forbidden):
        with pytest.raises(NativeModelBoundExceeded, match="native_model_bound_exceeded"):
            factory(audited_scripted_interview=executable_opt_in)
    models = factory(audited_scripted_interview=answer)
    session = NativeSimulationSession(root, graph_id="graph-fixture",
                                      simulation_id="sim-fixture",
                                      models=models, seed=7, max_rounds=1)

    def files():
        return {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}

    with session:
        complete_agent = session._results["reddit"].agent_graph.get_agent(0)
        complete_info = complete_agent.user_info.profile["other_info"]
        assert complete_info["age"] == 30 and complete_info["mbti"] == "INTJ"
        assert "Age: 30 years old." in complete_agent.user_info.to_reddit_system_message()
        for platform in ("twitter", "reddit"):
            db = root / f"{platform}_simulation.db"
            with sqlite3.connect(db) as connection:
                assert connection.execute("SELECT COUNT(*) FROM user").fetchone()[0] == 2
                assert connection.execute("SELECT COUNT(*) FROM post").fetchone()[0] > 0
            actions = (root / platform / "actions.jsonl").read_text(encoding="utf-8")
            assert '"event_type": "simulation_end"' in actions

        owner = current_thread()
        loop = session._runner.get_loop()
        actor = session._results["twitter"].agent_graph.get_agent(0)
        assert actor.social_agent_id == 0 and actor.model_backend.models[0] is models["twitter"]
        memory = actor.memory._chat_history_block.storage.memory_list
        prior_memory = deepcopy(memory)
        prior_files = files()
        boundary = models["twitter"]._audited_interview.boundary
        calls_before, backend_calls = boundary.calls, model.calls
        assert calls_before == backend_calls > 0
        request = {"platform": "twitter", "agent_id": 0, "prompt": question}

        admit = boundary.admit

        def observe_admission(messages, response_format, tools):
            assert response_format is None and tools is None
            assert messages == [
                {"role": "system", "content": (
                    "Answer in plain text as Twitter actor 0, actor0. Persona: Synthetic profile"
                )},
                {"role": "user", "content": question},
            ]
            admit(messages, response_format, tools)
            admissions.append((current_thread(), asyncio.get_running_loop()))

        with monkeypatch.context() as patch:
            patch.setattr(boundary, "admit", observe_admission)
            patch.setattr(ParallelIPCHandler, "_interview_single_platform", forbidden)
            patch.setattr(BaseModelBackend, "arun", forbidden)
            patch.setattr(type(model.counter), "count_tokens_from_messages", forbidden)
            with ThreadPoolExecutor(max_workers=1) as other_thread:
                other = other_thread.submit(session.transient_interview, **request)
                with pytest.raises(NeutralCapabilityError, match="invalid_request"):
                    other.result(timeout=3)
            with pytest.raises(NeutralCapabilityError, match="invalid_request"):
                session.transient_interview(**dict(request, agent_id=99))
            with monkeypatch.context() as limited:
                limited.setattr(session, "_start_deadline", boundary.clock() + 2)
                with pytest.raises(NeutralCapabilityError, match="interview_unavailable"):
                    session.transient_interview(**request)
            with monkeypatch.context() as exhausted:
                exhausted.setattr(boundary, "calls", boundary.limits["max_calls"])
                with pytest.raises(NeutralCapabilityError, match="interview_unavailable"):
                    session.transient_interview(**request)
            assert boundary.calls == calls_before and model.calls == backend_calls and not admissions
            assert session.transient_interview(**request) == {
                "platform": "twitter", "agent_id": 0, "response": answer,
            }
            with pytest.raises(NeutralCapabilityError, match="interview_unavailable"):
                session.transient_interview(**request)
        assert admissions == [(owner, loop)]
        assert boundary.calls == calls_before + 1 and model.calls == backend_calls
        assert models["twitter"]._audited_interview.response is None
        assert actor.memory._chat_history_block.storage.memory_list == prior_memory
        assert files() == prior_files

        result = session.interview(platform="twitter", agent_id=0,
                                   prompt="What did you observe?")
        assert result["response"] == "Synthetic native interview response"
        with pytest.raises(NeutralCapabilityError, match="invalid_request"):
            session.interview(platform="twitter", agent_id=99, prompt="Unknown?")
        with pytest.raises(NeutralCapabilityError, match="graph_mismatch"):
            session.report_interview_capability(
                graph_id="wrong", simulation_id="sim-fixture",
                platform="reddit", agent_ids=[1])
        with pytest.raises(NeutralCapabilityError, match="simulation_mismatch"):
            session.report_interview_capability(
                graph_id="graph-fixture", simulation_id="wrong",
                platform="reddit", agent_ids=[1])
        with pytest.raises(NeutralCapabilityError, match="invalid_request"):
            session.report_interview_capability(
                graph_id="graph-fixture", simulation_id="sim-fixture",
                platform="reddit", agent_ids=[99])
        with pytest.raises(NeutralCapabilityError, match="invalid_request"):
            session.batch_interview(platform="twitter", agent_ids=[0, 0],
                                    prompt="Duplicate?")
        capability = session.report_interview_capability(
            graph_id="graph-fixture", simulation_id="sim-fixture",
            platform="reddit", agent_ids=[0, 1])
        report_result = capability(simulation_id="sim-fixture",
                                   interview_requirement="What happened?",
                                   custom_questions=["What happened?", "Who acted?"])
        assert len(report_result.interviews) == 2
        assert report_result.interview_questions == ["What happened?", "Who acted?"]
        assert all("What happened?" in item.question and "Who acted?" in item.question
                   for item in report_result.interviews)
        assert all(interview.response == "Synthetic native interview response"
                   for interview in report_result.interviews)
        assert [item["agent_id"] for item in report_result.selected_agents] == [0, 1]
        with sqlite3.connect(root / "reddit_simulation.db") as connection:
            assert connection.execute(
                "SELECT COUNT(DISTINCT user_id) FROM trace WHERE action = 'interview'"
            ).fetchone()[0] == 2
        assert list((root / "ipc_responses").glob("*.json")) == []
        original_result = ParallelIPCHandler._get_interview_result

        def missing_second_response(self, agent_id, native_platform):
            result = original_result(self, agent_id, native_platform)
            if native_platform == "reddit" and agent_id == 1:
                result["response"] = None
            return result

        with monkeypatch.context() as patch:
            patch.setattr(ParallelIPCHandler, "_get_interview_result",
                          missing_second_response)
            with pytest.raises(NeutralCapabilityError, match="interview_unavailable"):
                capability(simulation_id="sim-fixture",
                           interview_requirement="Is every response present?")
        assert list((root / "ipc_responses").glob("*.json")) == []
        for invalid in (["valid", ""], ["valid", "x" * 401], ["valid"] * 11):
            with pytest.raises(NeutralCapabilityError, match="invalid_request"):
                capability(simulation_id="sim-fixture", interview_requirement="topic",
                           custom_questions=invalid)
        with pytest.raises(NeutralCapabilityError, match="invalid_request"):
            capability(simulation_id="sim-fixture", interview_requirement="topic",
                       custom_questions=["x" * 400] * 10 + ["extra"])
        with pytest.raises(NeutralCapabilityError, match="invalid_request"):
            capability(simulation_id="sim-fixture", interview_requirement=" ")
        with pytest.raises(NeutralCapabilityError, match="invalid_request"):
            capability(simulation_id="sim-fixture", interview_requirement="topic",
                       max_agents=11)
        with pytest.raises(NeutralCapabilityError, match="invalid_request"):
            capability(simulation_id="sim-fixture", interview_requirement="topic",
                       simulation_requirement="x" * 4001)
        assert model.calls > 0
    assert loop.is_closed() and session._closed and not session._results
    with pytest.raises(NeutralCapabilityError, match="invalid_request"):
        session.transient_interview(**request)
    captured = capsys.readouterr()
    closed_files = files().values()
    for canary in (question, answer):
        assert all(canary not in output for output in (caplog.text, captured.out, captured.err))
        assert all(canary.encode("utf-8") not in raw for raw in closed_files)
    with pytest.raises(NeutralCapabilityError):
        session.interview(platform="twitter", agent_id=0, prompt="Closed?")
    with pytest.raises(NeutralCapabilityError):
        capability(simulation_id="sim-fixture", interview_requirement="Closed?")
    with pytest.raises(NeutralCapabilityError, match="invalid_request"):
        NativeSimulationSession(root, graph_id="graph-fixture",
                                simulation_id="sim-fixture",
                                models={"twitter": model, "reddit": model},
                                seed=7, max_rounds=1)


def test_existing_native_database_is_never_reset(tmp_path):
    root = _prepared(tmp_path)
    db = root / "twitter_simulation.db"
    original = b"existing native results must survive"
    db.write_bytes(original)
    with pytest.raises(NeutralCapabilityError, match="invalid_request"):
        NativeSimulationSession(root, graph_id="graph-fixture",
                                simulation_id="sim-fixture",
                                models={"twitter": object(), "reddit": object()},
                                seed=7, max_rounds=1)
    assert db.read_bytes() == original


def test_preconstructed_sessions_cannot_both_claim_one_directory(tmp_path, monkeypatch):
    root = _prepared(tmp_path)
    model = _offline_model()
    first = NativeSimulationSession(root, graph_id="graph-fixture",
                                    simulation_id="sim-fixture",
                                    models={"twitter": model, "reddit": model},
                                    seed=7, max_rounds=1)
    second = NativeSimulationSession(root, graph_id="graph-fixture",
                                     simulation_id="sim-fixture",
                                     models={"twitter": model, "reddit": model},
                                     seed=7, max_rounds=1)
    from scripts import run_parallel_simulation as native

    def stop_before_engine():
        raise RuntimeError("fixture stop after claim")

    with monkeypatch.context() as patch:
        patch.setattr(native, "_load_native_engine", stop_before_engine)
        with pytest.raises(NeutralCapabilityError, match="internal_error"):
            first.start()
    with pytest.raises(NeutralCapabilityError, match="invalid_request"):
        second.start()
    assert (root / ".native_prepared_start_claim").exists()
    assert not (root / "twitter_simulation.db").exists()
    with pytest.raises(NeutralCapabilityError, match="invalid_request"):
        NativeSimulationSession(root, graph_id="graph-fixture",
                                simulation_id="sim-fixture",
                                models={"twitter": model, "reddit": model},
                                seed=7, max_rounds=1)


def test_preflight_rejects_wrong_graph_and_unknown_actor(tmp_path):
    root = _prepared(tmp_path)
    with pytest.raises(NeutralCapabilityError, match="invalid_request"):
        NativeSimulationSession(root, graph_id="wrong", simulation_id="sim-fixture",
                                models={"twitter": object(), "reddit": object()},
                                seed=1, max_rounds=1)


def test_mixed_optional_reddit_profile_uses_only_supplied_values(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = _prepared(tmp_path)
    path = root / "reddit_profiles.json"
    profiles = json.loads(path.read_text(encoding="utf-8"))
    del profiles[0]["age"]
    profiles[0]["gender"] = None
    profiles[0]["persona"] = "Synthetic first line\r\nSynthetic second line"
    path.write_text(json.dumps(profiles), encoding="utf-8")
    original = path.read_bytes()
    model = _offline_model()
    session = NativeSimulationSession(root, graph_id="graph-fixture",
                                      simulation_id="sim-fixture",
                                      models={"twitter": model, "reddit": model},
                                      seed=1, max_rounds=1)
    with session:
        agent = session._results["reddit"].agent_graph.get_agent(0)
        other = agent.user_info.profile["other_info"]
        assert "age" not in other and "gender" not in other
        assert other["mbti"] == "INTJ" and other["country"] == "MY"
        prompt = agent.user_info.to_reddit_system_message()
        assert profiles[0]["persona"] in prompt
        assert "Age was not supplied." in prompt
        assert "Gender was not supplied." in prompt
        assert "MBTI: INTJ." in prompt and "Country: MY." in prompt
    assert path.read_bytes() == original


@pytest.mark.parametrize("field,value", [
    ("age", True), ("age", 0), ("age", 121), ("age", "30"),
    ("gender", []), ("mbti", "x" * 33), ("country", {}),
    ("mbti", " " * 32 + "I"),
])
def test_preflight_rejects_malformed_supplied_optional_value(tmp_path, field, value):
    root = _prepared(tmp_path)
    path = root / "reddit_profiles.json"
    profiles = json.loads(path.read_text(encoding="utf-8"))
    profiles[0][field] = value
    path.write_text(json.dumps(profiles), encoding="utf-8")
    with pytest.raises(NeutralCapabilityError, match="invalid_request"):
        NativeSimulationSession(root, graph_id="graph-fixture",
                                simulation_id="sim-fixture",
                                models={"twitter": _offline_model(),
                                        "reddit": _offline_model()},
                                seed=1, max_rounds=1)


def test_preflight_rejects_missing_reddit_core_field(tmp_path):
    root = _prepared(tmp_path)
    path = root / "reddit_profiles.json"
    profiles = json.loads(path.read_text(encoding="utf-8"))
    del profiles[0]["persona"]
    path.write_text(json.dumps(profiles), encoding="utf-8")
    with pytest.raises(NeutralCapabilityError, match="invalid_request"):
        NativeSimulationSession(root, graph_id="graph-fixture",
                                simulation_id="sim-fixture",
                                models={"twitter": _offline_model(),
                                        "reddit": _offline_model()},
                                seed=1, max_rounds=1)


def test_reddit_adapter_failure_precedes_every_platform_task(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = _prepared(tmp_path)
    model = _offline_model()
    session = NativeSimulationSession(root, graph_id="graph-fixture",
                                      simulation_id="sim-fixture",
                                      models={"twitter": model, "reddit": model},
                                      seed=1, max_rounds=1)
    from app.services import native_simulation
    from scripts import run_parallel_simulation as native

    operations = []

    async def unexpected_twitter(*_args, **_kwargs):
        operations.append("twitter")

    async def unexpected_reddit(*_args, **_kwargs):
        operations.append("reddit")

    def failed_adapter(*_args, **_kwargs):
        raise ValueError("private adapter failure")

    monkeypatch.setattr(native, "run_twitter_simulation", unexpected_twitter)
    monkeypatch.setattr(native, "run_reddit_simulation", unexpected_reddit)
    monkeypatch.setattr(native_simulation, "build_reddit_agent_graph",
                        failed_adapter)
    previous_random_state = random.getstate()
    with pytest.raises(NeutralCapabilityError, match="internal_error"):
        session.start()
    assert random.getstate() == previous_random_state
    assert operations == []
    assert session._closed
    assert not (root / "twitter_simulation.db").exists()
    assert not (root / "reddit_simulation.db").exists()


def test_native_failure_closes_adopted_environment(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = _prepared(tmp_path)
    from oasis.environment.env import OasisEnv

    closed = []
    original_close = OasisEnv.close

    async def observed_close(self):
        closed.append(self)
        await original_close(self)

    monkeypatch.setattr(OasisEnv, "close", observed_close)
    async def fail_step(*_args, **_kwargs):
        raise RuntimeError("PRIVATE_PROVIDER_DETAIL")

    monkeypatch.setattr(OasisEnv, "step", fail_step)
    model = _offline_model()
    session = NativeSimulationSession(root, graph_id="graph-fixture",
                                      simulation_id="sim-fixture",
                                      models={"twitter": model, "reddit": model},
                                      seed=7, max_rounds=1)
    with pytest.raises(NeutralCapabilityError, match="internal_error"):
        session.start()
    assert closed and session._closed


def test_native_cancellation_closes_adopted_environment(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = _prepared(tmp_path)
    from oasis.environment.env import OasisEnv

    closed = []
    original_close = OasisEnv.close

    async def observed_close(self):
        closed.append(self)
        await original_close(self)

    async def cancel_step(*_args, **_kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(OasisEnv, "close", observed_close)
    monkeypatch.setattr(OasisEnv, "step", cancel_step)
    model = _offline_model()
    session = NativeSimulationSession(root, graph_id="graph-fixture",
                                      simulation_id="sim-fixture",
                                      models={"twitter": model, "reddit": model},
                                      seed=7, max_rounds=1)
    with pytest.raises(asyncio.CancelledError):
        session.start()
    assert closed and session._closed
