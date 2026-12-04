"""Portable READY receipt round-trip and authority refusals."""
from copy import deepcopy
import hashlib
from io import BytesIO, StringIO
import json
from types import SimpleNamespace
from uuid import UUID

import pytest

from nexaweave_storage import research_bundle_cli as cli
from nexaweave_storage.portable_ready_bundle import KIND, export_ready_bundle, inspect_ready_bundle
from nexaweave_storage.research_bundle import BundleError, canonical, decode, inspect_bundle
from nexaweave_storage.research_import import ImportError, prepare_import


def sha(value):
    return hashlib.sha256(value).hexdigest()


def uid(value):
    return str(UUID(int=value))


@pytest.fixture
def ready():
    principal = "portable-ready-owner"
    project_id, workspace, graph, operation, source, evidence = (uid(i) for i in range(1, 7))
    plan = "a" * 64
    text = "A猫"
    passage = {"evidence_id": evidence, "start": 1, "end": 2, "page": 3,
               "excerpt": text[1:], "excerpt_sha256": sha(text[1:].encode("utf-8"))}
    snapshot = {"source_revision": source, "source_name": "private title",
                "source_sha256": sha(text.encode("utf-8")), "text": text, "passages": [passage]}
    scope = {"schema_version": 1, "workspace_id": workspace, "project_id": project_id,
             "graph_id": graph, "layer": "source", "run_id": None, "branch_id": None}
    options = {"platforms": ["twitter", "reddit"], "seed": 9, "max_rounds": 5}
    files = [{"name": name, "sha256": sha(name.encode("ascii")), "size": 17}
             for name in ("state.json", "simulation_config.json", "source_grounding.json",
                          "twitter_profiles.csv", "reddit_profiles.json")]
    manifest = sha(canonical({"schema_version": 1, "files": files}))
    row = SimpleNamespace(
        principal=principal, project_id=project_id, project_revision=2, display_graph_id="source_graph",
        operation_id=operation, plan_sha256=plan, state="ready", stage="ready", completed=100,
        model_calls_started=True, receipt={"simulation_id": "sim_" + UUID(operation).hex,
                                            "artifact_sha256": manifest, "files": files},
        frozen={"public": {"schema_version": 2, "scope": scope, "options": options,
                           "projection_sha256": "b" * 64}, "sources": [snapshot]},
    )
    project = SimpleNamespace(principal=principal, project_id=project_id, workspace_id=workspace,
                              revision=2, digest="c" * 64)
    retained = SimpleNamespace(
        project_id=project_id, source_revision=source, name=snapshot["source_name"], text=text,
        text_sha256=snapshot["source_sha256"], byte_length=4, codepoint_length=2,
        passages=[SimpleNamespace(project_id=project_id, source_revision=source, **passage)],
    )

    def get_preparation(owner, key, digest):
        assert (owner, key, digest) == (principal, operation, plan)
        return deepcopy(row)

    def get_sources(owner, key, revisions, *, validate_record):
        assert (owner, key, revisions) == (principal, project_id, [source])
        validate_record(0, retained)
        return (retained,)

    binding = SimpleNamespace(
        principal=principal, display_graph_id=row.display_graph_id,
        scope=SimpleNamespace(model_dump=lambda *, mode: scope),
    )
    stores = (SimpleNamespace(get=get_preparation), SimpleNamespace(get=lambda *args: deepcopy(project)),
              SimpleNamespace(get_sources=get_sources), SimpleNamespace(resolve=lambda *args: binding))
    request = dict(principal=principal, project_id=project_id, revision=2, operation_id=operation,
                   plan_sha256=plan, artifact_sha256=manifest)
    return SimpleNamespace(stores=stores, request=request, row=row, retained=retained, project=project)


def call(data):
    output = StringIO()
    status = cli.main(stdin=BytesIO(canonical(data)), stdout=output)
    return status, json.loads(output.getvalue())


def test_ready_receipt_round_trip_and_kind_isolation(ready, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_ready_stores", lambda: ready.stores)
    output = tmp_path / "ready.json"
    status, exported = call(dict(ready.request, operation="export_ready", output=str(output)))
    assert status == 0
    raw = output.read_bytes()
    assert raw == export_ready_bundle(*ready.stores, **ready.request)
    report = exported["result"]
    assert report["kind"] == KIND and report["preparation_artifact_sha256"] == ready.request["artifact_sha256"]
    assert report["passage_count"] == 1 and report["file_count"] == 5
    assert report["artifact_file_bytes_included"] is report["publisher_authenticated"] is False
    payload = decode(raw)["payload"]
    assert payload["receipt"] == ready.row.receipt
    assert payload["sources"][0]["passages"][0]["evidence_id"] == uid(6)
    assert b"private title" not in raw and b"portable-ready-owner" not in raw

    def forbidden():
        pytest.fail("offline inspection tried to open stores")
    monkeypatch.setattr(cli, "_ready_stores", forbidden)
    assert call({"operation": "inspect_ready", "input": str(output),
                 "expected_sha256": sha(raw)}) == (0, exported)
    with pytest.raises(BundleError):
        inspect_ready_bundle(raw, "0" * 64)
    with pytest.raises(BundleError):
        inspect_bundle(raw)
    with pytest.raises(ImportError):
        prepare_import(raw, ready.request["principal"], uid(99), 1, sha(raw))


@pytest.mark.parametrize("culprit", ["foreign_owner", "stale_revision", "changed_during_read",
                                    "foreign_passage", "not_ready", "manifest_changed"])
def test_ready_export_refuses_mixed_or_unowned_input(ready, culprit):
    if culprit == "foreign_owner":
        ready.project.principal = "foreign"
    elif culprit == "stale_revision":
        ready.project.revision += 1
    elif culprit == "changed_during_read":
        current = deepcopy(ready.project)
        newer = deepcopy(current)
        newer.revision += 1
        reads = iter((current, newer))
        ready.stores[1].get = lambda *args: next(reads)
    elif culprit == "foreign_passage":
        ready.retained.passages[0].project_id = uid(99)
    elif culprit == "not_ready":
        ready.row.state = "preparing"
    else:
        ready.row.receipt["artifact_sha256"] = "f" * 64
    with pytest.raises(BundleError, match="^bundle_denied$"):
        export_ready_bundle(*ready.stores, **ready.request)


@pytest.mark.parametrize("culprit", ["checkpoint", "runtime_sha256", "budget_attempt_id",
                                    "file_path", "file_size", "duplicate_evidence", "operation"])
def test_ready_inspection_refuses_rehashed_unsafe_or_mixed_receipts(ready, culprit):
    raw = export_ready_bundle(*ready.stores, **ready.request)
    artifact = decode(raw)
    payload = artifact["payload"]
    receipt = payload["receipt"]
    if culprit == "file_path":
        receipt["files"][0]["name"] = "../state.json"
    elif culprit == "file_size":
        receipt["files"][0]["size"] = 2 * 1024**2 + 1
    elif culprit == "duplicate_evidence":
        passages = payload["sources"][0]["passages"]
        passages.append(dict(passages[0]))
    elif culprit == "operation":
        payload["preparation"]["operation_id"] = uid(77)
    else:
        payload[culprit] = uid(88)
    receipt["artifact_sha256"] = sha(canonical({"schema_version": 1, "files": receipt["files"]}))
    artifact["payload_sha256"] = sha(canonical(payload))
    with pytest.raises(BundleError):
        inspect_ready_bundle(canonical(artifact))


def select_long_ready_source(ready):
    text = "A猫😀" + "unselected original " * 1900 + "e\u0301終"
    assert len(text) > 32768
    snapshot, = ready.row.frozen["sources"]
    revision = snapshot["source_revision"]
    passages = []
    for evidence_id, start, end, page in (
        (uid(6), 1, 3, 2), (uid(18), 3, 13, None), (uid(19), len(text) - 3, len(text), 9),
    ):
        excerpt = text[start:end]
        passages.append(dict(evidence_id=evidence_id, start=start, end=end, page=page,
                             excerpt=excerpt, excerpt_sha256=sha(excerpt.encode("utf-8"))))
    selected = [passages[2], passages[0]]
    del snapshot["text"]
    snapshot.update(source_sha256=sha(text.encode("utf-8")), byte_length=len(text.encode("utf-8")),
                    codepoint_length=len(text), passages=deepcopy(selected))
    ready.retained.text = text
    ready.retained.text_sha256 = snapshot["source_sha256"]
    ready.retained.byte_length, ready.retained.codepoint_length = snapshot["byte_length"], len(text)
    ready.retained.passages = [SimpleNamespace(project_id=ready.request["project_id"],
                                               source_revision=revision, **passage) for passage in passages]
    ready.row.frozen["public"]["options"]["source_context"] = dict(
        schema_version=1, kind="selected_passages",
        sources=[dict(source_revision=revision, evidence_ids=[item["evidence_id"] for item in selected])],
    )
    return text, selected


def test_selected_ready_receipt_preserves_long_original_and_exact_windows(ready):
    legacy = export_ready_bundle(*ready.stores, **ready.request)
    assert decode(legacy)["schema_version"] == inspect_ready_bundle(legacy)["schema_version"] == 1
    assert "source_context" not in decode(legacy)["payload"]
    text, passages = select_long_ready_source(ready)
    raw = export_ready_bundle(*ready.stores, **ready.request)
    assert raw == export_ready_bundle(*ready.stores, **ready.request)
    envelope = decode(raw)
    assert envelope["schema_version"] == 2
    payload = envelope["payload"]
    assert payload["source_context"] == {"schema_version": 1, "kind": "selected_passages"}
    assert payload["sources"] == [{
        "source_revision": ready.retained.source_revision, "text_sha256": sha(text.encode("utf-8")),
        "byte_length": len(text.encode("utf-8")), "codepoint_length": len(text),
        "passages": [{key: value for key, value in passage.items() if key != "excerpt"} for passage in passages],
    }]
    assert b"unselected original" not in raw and b"private title" not in raw and uid(18).encode() not in raw
    summary = inspect_ready_bundle(raw, sha(raw))
    assert summary["schema_version"] == 2 and summary["passage_count"] == 2
    with pytest.raises(BundleError):
        inspect_ready_bundle(raw, sha(legacy))

    for edited in (dict(envelope, schema_version=1), dict(envelope, payload=dict(payload, source_context=None)),
                   dict(envelope, payload={key: value for key, value in payload.items() if key != "source_context"})):
        edited["payload_sha256"] = sha(canonical(edited["payload"]))
        with pytest.raises(BundleError):
            inspect_ready_bundle(canonical(edited))
    for invalid_sources in (
        [dict(payload["sources"][0], byte_length=1024 * 1024 + 1)],
        [dict(payload["sources"][0], passages=[dict(payload["sources"][0]["passages"][0], start=0)])],
    ):
        edited_payload = dict(payload, sources=invalid_sources)
        edited = dict(envelope, payload=edited_payload, payload_sha256=sha(canonical(edited_payload)))
        with pytest.raises(BundleError):
            inspect_ready_bundle(canonical(edited))

    actual = ready.retained.passages[2]
    for key, changed in (("page", 10), ("excerpt_sha256", "0" * 64), ("project_id", uid(99)),
                         ("source_revision", uid(99))):
        original = getattr(actual, key)
        setattr(actual, key, changed)
        try:
            with pytest.raises(BundleError, match="^bundle_denied$"):
                export_ready_bundle(*ready.stores, **ready.request)
        finally:
            setattr(actual, key, original)

    original = deepcopy(ready.project)
    reads = iter((original, SimpleNamespace(**dict(vars(original), revision=original.revision + 1))))
    ready.stores[1].get = lambda *args: next(reads)
    with pytest.raises(BundleError, match="^bundle_denied$"):
        export_ready_bundle(*ready.stores, **ready.request)
