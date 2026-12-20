"""Exercise the real file journal, build routes and batch algorithm with an offline Cloud boundary."""

from types import SimpleNamespace

import pytest
from flask import Flask

from app.api import graph as api
from app.models.project import ProjectManager, ProjectStatus
from app.models.task import TaskManager, TaskStatus
from app.services import graph_recovery as recovery
from app.services.graph_builder import GraphBuilderService


CHUNKS = ["opening", "repeat", "repeat", "中文", "closing"]
SOURCE = "\n".join(CHUNKS)


class Batch:
    def __init__(self, reopen):
        self.reopen = reopen
        self.rows = []
        self.writes = []
        self.late = []
        self.interrupt = "after_prefix"
        self.status = "draft"
        self.metadata = None

    def summary(self):
        return SimpleNamespace(batch_id="batch", status=self.status, item_count=len(self.rows),
                               metadata=self.metadata)

    def create(self, *, metadata):
        assert self.reopen().graph_draft["phase"] == "creating_batch"
        self.writes.append("create")
        self.metadata = metadata
        if self.interrupt == "create":
            raise TimeoutError()
        return self.summary()

    def list(self, **kwargs):
        return SimpleNamespace(batches=[self.summary()], next_cursor=None)

    def get(self, *, batch_id):
        assert batch_id == "batch"
        if self.interrupt == "after_prefix" and len(self.rows) == 3:
            self.interrupt = None
            raise ValueError("interrupted after the first add was recorded")
        return self.summary()

    def list_items(self, *, batch_id, cursor, limit):
        assert batch_id == "batch"
        start = cursor or 0
        page = self.rows[start:start + 2]
        end = start + len(page)
        return SimpleNamespace(items=page, next_cursor=end if end < len(self.rows) else None)

    def add(self, *, batch_id, items):
        journal = self.reopen().graph_draft
        assert journal["phase"] == "adding" and journal["batch_id"] == batch_id
        assert journal["sent_through"] == len(self.rows) + len(items)
        indices = [item.metadata["chunk_index"] for item in items]
        self.writes.append(indices)
        added = []
        for index, item in zip(indices, items):
            assert item.graph_id == journal["graph_id"] and item.data == CHUNKS[index]
            assert item.metadata == recovery.item_metadata(journal, index)
            added.append(SimpleNamespace(sequence_index=index, item_id=f"item-{index}", status="pending",
                                         episode_uuid=f"episode-{index}", graph_id=item.graph_id,
                                         metadata=dict(item.metadata), data=item.data))
        if self.interrupt == "late" and len(self.rows) == 3:
            self.late = added
            raise TimeoutError()
        self.rows.extend(added)
        if self.interrupt == "add":
            raise TimeoutError()
        return added

    def process(self, *, batch_id):
        assert batch_id == "batch" and self.reopen().graph_draft["phase"] == "processing"
        self.writes.append("process")
        assert [row.sequence_index for row in self.rows] == list(range(5))
        if self.interrupt == "process_unknown":
            raise TimeoutError()
        self.status = "succeeded"
        for row in self.rows:
            row.status = "succeeded"
        if self.interrupt == "process":
            raise TimeoutError()


@pytest.fixture
def graph(tmp_path, monkeypatch):
    monkeypatch.setattr(ProjectManager, "PROJECTS_DIR", str(tmp_path))
    monkeypatch.setattr(TaskManager, "_instance", None)
    monkeypatch.setattr(api.Config, "ZEP_API_KEY", "offline-fixture")
    monkeypatch.setattr(api.TextProcessor, "split_text", staticmethod(lambda text, **kw: text.splitlines()))
    monkeypatch.setattr(api, "_active_graph_consumers", lambda graph_id, **kw: [])
    monkeypatch.setattr(api, "threading", SimpleNamespace(
        Lock=api.threading.Lock, Thread=lambda *, target, daemon: SimpleNamespace(start=target)))
    project = ProjectManager.create_project("Library")
    project.graph_id = "published"
    project.zep_batch_id = "previous-batch"
    project.zep_batch_operation_id = "previous-operation"
    project.ontology = {"entity_types": [], "edge_types": []}
    project.status = ProjectStatus.GRAPH_COMPLETED
    ProjectManager.save_extracted_text(project.project_id, SOURCE)
    ProjectManager.save_project(project)

    def reopen():
        return ProjectManager.get_project(project.project_id)

    created, deleted = [], []
    batch = Batch(reopen)

    def create_graph(**values):
        saved = reopen()
        assert saved.graph_id == "published" and saved.graph_draft["phase"] == "creating_graph"
        assert saved.graph_draft["graph_id"] == values["graph_id"]
        created.append(values["graph_id"])

    client = SimpleNamespace(batch=batch, graph=SimpleNamespace(
        create=create_graph, delete=lambda *, graph_id: deleted.append(graph_id)))
    monkeypatch.setattr(GraphBuilderService, "__init__", lambda self, **kw: setattr(self, "client", client))
    monkeypatch.setattr(GraphBuilderService, "get_graph_data", lambda self, graph_id: {
        "graph_id": graph_id, "node_count": 2, "edge_count": 1})
    app = Flask(__name__)

    def build(**params):
        body = dict(project_id=project.project_id, **params)
        with app.test_request_context("/api/graph/build", method="POST", json=body):
            response = app.make_response(api.build_graph())
            return response.status_code, response.get_json()

    def review():
        draft = reopen().graph_draft
        return dict(expected_generation=1, expected_graph_id="published",
                    expected_draft_id=draft["graph_id"], operation_id=draft["operation_id"])

    return SimpleNamespace(build=build, batch=batch, created=created, deleted=deleted, reopen=reopen,
                           review=review, app=app, client=client, replace=dict(
                               action="replace", operation_id="reviewed-replacement", expected_generation=0,
                               expected_graph_id="published", expected_draft_id=None))


def test_partial_graph_reopens_three_exact_receipts_and_only_adds_two_unsent(graph):
    assert graph.build(force=True)[0] == 409
    assert graph.build(**graph.replace)[0] == 200
    interrupted = graph.reopen()
    assert interrupted.status == ProjectStatus.FAILED and interrupted.graph_id == "published"
    assert interrupted.zep_batch_id == "previous-batch"
    assert graph.created == [interrupted.graph_draft["graph_id"]]
    assert graph.batch.writes == ["create", [0, 1, 2]]
    assert graph.build()[0] == 409
    assert graph.build(**graph.replace)[1]["data"]["reused"]
    assert graph.build(**dict(graph.replace, operation_id="stale"))[0] == 409
    assert graph.build(**dict(graph.replace, graph_name="different"))[0] == 409

    review = graph.review()
    # Simulate losing the process-local task catalogue. Only disk and cloud
    # receipts are available to re-establish authority.
    TaskManager._instance = None
    code, body = graph.build(action="verify", **review)
    assert code == 200
    detail = body["data"]
    assert (detail["expected"], detail["verified"], detail["unconfirmed"], detail["unsent"]) == (5, 3, 0, 2)
    assert detail["receipts"] == interrupted.graph_draft["receipts"]
    assert graph.reopen() == interrupted
    assert graph.batch.writes == ["create", [0, 1, 2]]

    code, resumed = graph.build(action="recover", **review)
    assert code == 200 and resumed["data"]["resumed"]
    done = graph.reopen()
    assert TaskManager().get_task(done.graph_build_task_id).status == TaskStatus.COMPLETED
    assert done.status == ProjectStatus.GRAPH_COMPLETED and done.graph_generation == 1
    assert done.graph_draft is None and done.graph_id == review["expected_draft_id"]
    assert done.zep_batch_operation_id == review["operation_id"] and done.zep_batch_id == "batch"
    assert [(entry["generation"], entry["graph_id"], entry["batch_id"]) for entry in done.graph_history] == [
        (0, "published", "previous-batch")]
    assert done.graph_receipt["receipts"][:3] == detail["receipts"]
    assert [r["episode_uuid"] for r in done.graph_receipt["receipts"]] == [f"episode-{i}" for i in range(5)]
    assert [r["chunk_sha256"] for r in done.graph_receipt["receipts"]] == [recovery.digest(c) for c in CHUNKS]
    assert graph.build(action="recover", **review)[1]["data"]["reused"]
    assert graph.build(**graph.replace)[1]["data"]["state"] == "completed"
    assert graph.build()[1]["data"]["graph_id"] == done.graph_id
    assert graph.batch.writes == ["create", [0, 1, 2], [3, 4], "process"]
    assert graph.created == [done.graph_id] and graph.deleted == []

    # Only separate, deliberate deletion of the retained graph may remove it.
    with graph.app.test_request_context("/api/graph/delete/published", method="DELETE"):
        assert graph.app.make_response(api.delete_graph("published")).status_code == 200
    assert graph.deleted == ["published"]
    current = graph.reopen()
    assert current.graph_history[0]["deleted"] and current.graph_receipt == done.graph_receipt
    assert current.graph_id == done.graph_id and current.status == ProjectStatus.GRAPH_COMPLETED


def test_outstanding_items_can_arrive_after_restart_without_a_second_add(graph):
    graph.batch.interrupt = "late"
    assert graph.build(**graph.replace)[0] == 200
    review = graph.review()
    body = graph.build(action="verify", **review)[1]["data"]
    assert (body["verified"], body["unconfirmed"], body["unsent"]) == (3, 2, 0)
    assert graph.build(action="recover", **review)[0] == 409
    assert graph.reopen().graph_id == "published" and not graph.deleted
    assert graph.batch.writes == ["create", [0, 1, 2], [3, 4]]
    graph.batch.rows.extend(graph.batch.late)
    assert graph.build(action="recover", **review)[0] == 200
    assert graph.reopen().status == ProjectStatus.GRAPH_COMPLETED
    assert graph.batch.writes == ["create", [0, 1, 2], [3, 4], "process"]


@pytest.mark.parametrize("interrupt", ["create", "add", "process", "process_unknown"])
def test_lost_batch_response_never_repeats_the_effect(graph, interrupt):
    graph.batch.interrupt = interrupt
    assert graph.build(**graph.replace)[0] == 200
    if interrupt == "process_unknown":
        assert graph.reopen().graph_draft["phase"] == "processing"
        assert graph.build(action="recover", **graph.review())[0] == 409
        assert graph.reopen().graph_id == "published"
    else:
        assert graph.reopen().status == ProjectStatus.GRAPH_COMPLETED
    assert graph.batch.writes == ["create", [0, 1, 2], [3, 4], "process"]
    assert len(graph.created) == 1 and graph.deleted == []


@pytest.mark.parametrize("change", [
    "operation", "source", "foreign", "wrong_index", "duplicate_episode", "wrong_digest",
    "wrong_content", "missing", "failed", "authority", "generation",
])
def test_conflicting_graph_evidence_does_not_mutate_or_replace(graph, change):
    assert graph.build(**graph.replace)[0] == 200
    saved = graph.reopen()
    review = graph.review()
    rows = graph.batch.rows
    if change == "operation":
        graph.batch.metadata["mirofish_operation_id"] = "other"
    elif change == "source":
        ProjectManager.save_extracted_text(saved.project_id, SOURCE + " changed")
    elif change == "foreign":
        rows[1].graph_id = "other"
    elif change == "wrong_index":
        rows[1].sequence_index = 0
    elif change == "duplicate_episode":
        rows[1].episode_uuid = rows[0].episode_uuid
    elif change == "wrong_digest":
        rows[1].metadata["chunk_sha256"] = "0" * 64
    elif change == "wrong_content":
        rows[1].data = "different"
    elif change == "missing":
        rows.pop()
    elif change == "failed":
        graph.batch.status = "partial"
    elif change == "authority":
        review["expected_draft_id"] = "other"
    else:
        review["expected_generation"] = 0
    for action in ("verify", "recover"):
        assert graph.build(action=action, **review)[0] == 409
    assert graph.reopen() == saved
    assert graph.batch.writes == ["create", [0, 1, 2]]
    assert len(graph.created) == 1 and graph.deleted == []


def test_second_writer_and_stale_worker_are_fenced(graph, monkeypatch):
    waiting = []
    monkeypatch.setattr(api.threading, "Thread", lambda *, target, daemon: SimpleNamespace(
        start=lambda: waiting.append(target)))
    assert graph.build(**graph.replace)[0] == 200 and len(waiting) == 1
    project = graph.reopen()
    with ProjectManager.graph_owner(project.project_id):
        assert graph.build(action="recover", **graph.review())[0] == 409
        with graph.app.test_request_context("/api/graph/delete/published", method="DELETE"):
            assert graph.app.make_response(api.delete_graph("published")).status_code == 409
    # A new process may supersede a claimed but never started worker.
    TaskManager._instance = None
    assert graph.build(action="recover", **graph.review())[0] == 200 and len(waiting) == 2
    waiting[0]()
    assert not graph.created and not graph.batch.writes and not graph.deleted
    waiting[1]()
    assert graph.created == [project.graph_draft["graph_id"]]
    assert graph.batch.writes == ["create", [0, 1, 2]]


def test_sparse_sdk_items_require_the_exact_episode_when_an_ack_is_missing(graph):
    graph.batch.interrupt = "late"
    assert graph.build(**graph.replace)[0] == 200
    review = graph.review()
    graph.batch.rows.extend(graph.batch.late)
    episodes = {}
    for row in graph.batch.rows:
        episodes[row.episode_uuid] = SimpleNamespace(
            content=row.data, metadata=row.metadata, uuid_=row.episode_uuid, processed=True)
        del row.metadata, row.data
    graph.client.graph.episode = SimpleNamespace(get=lambda *, uuid_: episodes[uuid_])
    episodes["episode-4"].content = "different"
    assert graph.build(action="recover", **review)[0] == 409
    assert graph.batch.writes == ["create", [0, 1, 2], [3, 4]]
    episodes["episode-4"].content = CHUNKS[4]
    assert graph.build(action="recover", **review)[0] == 200
    assert graph.reopen().status == ProjectStatus.GRAPH_COMPLETED
    assert graph.batch.writes == ["create", [0, 1, 2], [3, 4], "process"]


def test_ambiguous_batch_discovery_cannot_create_or_append_again(graph, monkeypatch):
    graph.batch.interrupt = "create"
    monkeypatch.setattr(graph.batch, "list", lambda **kw: SimpleNamespace(
        batches=[graph.batch.summary(), graph.batch.summary()], next_cursor=None))
    assert graph.build(**graph.replace)[0] == 200
    review = graph.review()
    assert graph.reopen().graph_draft["phase"] == "creating_batch"
    assert graph.build(action="verify", **review)[0] == 409
    assert graph.build(action="recover", **review)[0] == 409
    assert graph.reopen().status == ProjectStatus.FAILED
    assert graph.batch.writes == ["create"]
    assert graph.reopen().graph_id == "published" and graph.deleted == []


def test_verified_graph_keeps_prior_active_graph_until_publication_is_safe(graph, monkeypatch):
    graph.batch.interrupt = None
    monkeypatch.setattr(api, "_active_graph_consumers", lambda graph_id: ["reader"])
    assert graph.build(**graph.replace)[0] == 200
    held = graph.reopen()
    assert held.graph_draft["phase"] == "verified" and held.graph_id == "published"
    monkeypatch.setattr(api, "_active_graph_consumers", lambda graph_id: [])
    assert graph.build(action="recover", **graph.review())[0] == 200
    published = graph.reopen()
    assert published.graph_id == held.graph_draft["graph_id"]
    assert published.graph_history[0]["graph_id"] == "published"
    assert graph.batch.writes == ["create", [0, 1, 2], [3, 4], "process"] and not graph.deleted


def test_standalone_ambiguous_add_with_positions_only_is_an_unconfirmed_handle():
    calls = []

    def lose_reply(**kwargs):
        calls.append("add")
        raise TimeoutError()

    batch = SimpleNamespace(
        create=lambda **kw: SimpleNamespace(batch_id="unconfirmed"),
        add=lose_reply,
        list_items=lambda **kw: SimpleNamespace(
            items=[SimpleNamespace(sequence_index=0, episode_uuid="episode")], next_cursor=None),
        process=lambda **kw: calls.append("process"),
    )
    builder = object.__new__(GraphBuilderService)
    builder.client = SimpleNamespace(batch=batch)
    handle = builder.add_text_batches("standalone", ["text"])
    assert handle.verification_pending and not handle.episode_uuids
    with pytest.raises(recovery.GraphConflict, match="unconfirmed"):
        builder._wait_for_batch(handle)
    assert calls == ["add"]


def test_reset_rejects_old_implicit_build_and_running_replacement_is_not_done(graph):
    project = graph.reopen()
    with graph.app.test_request_context("/reset", method="POST", json={
        "operation_id": "reset-once", "expected_generation": 0,
        "expected_graph_id": "published", "expected_draft_id": None,
    }):
        assert graph.app.make_response(api.reset_project(project.project_id)).status_code == 200
    assert graph.build()[0] == 409
    assert not graph.created and not graph.deleted
    project.status = ProjectStatus.GRAPH_BUILDING
    with graph.app.test_request_context("/"):
        result = api._existing_build(project).get_json()["data"]
        assert result["state"] == "running" and result["graph_id"] == "published"
