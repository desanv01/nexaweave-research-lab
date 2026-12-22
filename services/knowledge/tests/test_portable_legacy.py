"""Historical writer fidelity, bounded refusal and registration in a new namespace."""
from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from nexaweave_storage import Conflict, InvalidProject, NotFound, ProjectStore, canonical_payload
from nexaweave_storage.legacy_report import LegacyReportStore
from nexaweave_storage.portable_legacy import (
    export_legacy, legacy_archive, legacy_files, legacy_import, restore_legacy,
    retained_documents, validate_legacy, write_legacy_files,
)
from nexaweave_storage.research_bundle import export_bundle
from test_project_store import snapshot
from test_project_store_postgres import factory
from test_research_bundle import EVIDENCE, PROJECT, SOURCE, fixture_records


def _bytes(value):
    return json.dumps(value, ensure_ascii=False, indent=2).replace("\n", "\r\n").encode()


def _files():
    settings = {
        "project_id": "proj_1", "graph_id": "graph_demo", "simulation_id": "sim_0192ab34cd58",
        "twitter_config": {"platform": "twitter"}, "reddit_config": {"platform": "reddit"},
        "agent_configs": [{"agent_id": 0}, {"agent_id": 1}],
        "llm_base_url": "https://historical-model.invalid/v1",
    }
    rows = [{"user_id": 0, "username": "library", "name": "図書館", "bio": "雪", "persona": "😀"},
            {"user_id": 1, "username": "east", "name": "", "bio": " \t", "persona": "   "}]
    return {"simulation_config.json": _bytes(settings), "reddit_profiles.json": _bytes(rows),
            "twitter_profiles.csv": ('user_id,name,username,user_char,description\r\n'
                                     '0,図書館,library,"A, B",雪 😀\r\n1,,east,,\r\n').encode()}


def _report(text="# Report\n雪\n"):
    meta = {"report_id": "report_1", "simulation_id": "sim_0192ab34cd58", "graph_id": "graph_demo",
            "simulation_requirement": "Synthetic", "status": "completed", "error": None,
            "outline": {"title": "Report", "summary": "", "sections": [{"title": "East", "content": "32"}]},
            "created_at": "2026-06-10", "completed_at": "2026-06-11", "markdown_content": text}
    return {"meta.json": _bytes(meta), "full_report.md": text.replace("\n", "\r\n").encode()}


def test_flat_and_envelope_strict_reader_preserve_original_without_following_paths():
    snap, refs, digest = canonical_payload(snapshot(), [], "proj_1")
    envelope = {"schema_version": 1, "principal": "owner", "workspace_id": str(uuid4()),
                "project_id": str(uuid4()), "display_id": "proj_1", "revision": 1,
                "snapshot": snap, "evidence": refs, "digest": digest, "binary_migration": False}
    for value in (snap, envelope):
        raw = _bytes(value)
        record = legacy_import("project", {"project.json": raw})
        assert legacy_files(record)["project.json"] == raw
        assert record["metadata"]["snapshot"] == snap
        assert record["metadata"]["digest"] == digest
        assert "originals_unavailable" in record["warnings"]
    for change in ({"revision": 2}, {"digest": "0" * 64}, {"binary_migration": True},
                   {"workspace_id": "unknown"}, {"display_id": "other"}):
        with pytest.raises(InvalidProject):
            legacy_import("project", {"project.json": _bytes(envelope | change)})


@pytest.mark.parametrize("kind", ["twitter", "reddit", "paired"])
def test_profiles_preserve_writer_bytes_and_reject_ambiguous_ownership(kind):
    files = _files()
    if kind != "paired":
        del files["twitter_profiles.csv" if kind == "reddit" else "reddit_profiles.json"]
    record = legacy_import(kind, files)
    assert legacy_files(record) == files and record["metadata"]["actor_count"] == 2
    assert record["sha256"] == {k: sha256(v).hexdigest() for k, v in files.items()}
    if kind != "paired":
        assert legacy_import(kind, {kind + ".zip": legacy_archive(record)}) == record
    with pytest.raises(InvalidProject):
        validate_legacy([record, record])
    forged = deepcopy(record)
    forged["metadata"]["actor_count"] = 1
    with pytest.raises(InvalidProject):
        validate_legacy([forged])
    for change in ({"api_key": "prohibited"}, {"llm_base_url": "https://user:pass@invalid.test"},
                   {"agent_configs": [{"agent_id": 1}, {"agent_id": 0}]}, {"simulation_id": "foreign"}):
        settings = json.loads(files["simulation_config.json"])
        with pytest.raises(InvalidProject):
            legacy_import(kind, {**files, "simulation_config.json": _bytes(settings | change)})


def test_paired_profile_disagreement_and_bad_input_refused():
    files = _files()
    for key, original, change in (
        ("reddit_profiles.json", b'"east"', b'"other"'),
        ("reddit_profiles.json", b'"east"', b'"  "'),
        ("twitter_profiles.csv", b"1,,east", b"2,,east"),
        ("twitter_profiles.csv", b"user_char", b"wrong"),
        ("simulation_config.json", b'"twitter"', b'"reddit"'),
        ("simulation_config.json", b'"agent_id": 0', b'"agent_id": 0, "agent_id": 0'),
    ):
        with pytest.raises(InvalidProject):
            legacy_import("paired", {**files, key: files[key].replace(original, change)})


def test_completed_report_matches_historical_newline_rule_and_exact_zip():
    files = _report()
    record = legacy_import("report", files)
    raw = legacy_archive(record)
    assert legacy_import("report", {"report.zip": raw}) == record
    for invalid in ({"report.zip": raw + b"tail"}, {"report.zip": raw[:30]},
                    {**files, "full_report.md": b"wrong"}, {**files, "../extra": b"x"},
                    {**files, "meta.json": files["meta.json"].replace(b'"completed"', b'"failed"')}):
        with pytest.raises(InvalidProject):
            legacy_import("report", invalid)


@pytest.mark.parametrize("version", [1, 2, 3, 4])
def test_retained_readers_keep_old_link_contracts(version):
    project, source = fixture_records()
    reference = {"evidence_id": EVIDENCE, "source_revision": SOURCE,
                 "sha256": "0" * 64, "object_key": "inert/original.bin", "byte_length": 42}
    project.snapshot, project.evidence, project.digest = canonical_payload(
        project.snapshot, [] if version == 1 else [reference], project.display_id)
    pdf = b"%PDF-1.4\n% synthetic\n%%EOF\n"
    original = SimpleNamespace(source=source, content=pdf, media_type="application/pdf",
                               byte_length=len(pdf), sha256=sha256(pdf).hexdigest())
    raw = export_bundle(SimpleNamespace(get=lambda *args: project),
        SimpleNamespace(get_source=lambda *args: source, get_original=lambda *args: original),
        "owner", PROJECT, 1, [SOURCE], schema_version=version)
    record = legacy_import("retained", {"bundle.json": raw})
    docs, blobs = retained_documents(record)
    assert record["version"] == version and legacy_files(record)["bundle.json"] == raw
    assert docs[0]["passages"][0]["excerpt"] == source.passages[0].excerpt
    assert blobs == ({f"originals/{SOURCE}": pdf} if version == 3 else {})
    if version == 4:
        assert "selected_context_required" in record["warnings"]
    with pytest.raises(InvalidProject):
        legacy_import("retained", {"bundle.json": raw.replace(b"synthetic retained", b"altered retained")})


def test_interrupted_pair_removes_only_owned_output_then_exact_retry(tmp_path, monkeypatch):
    from nexaweave_storage import portable_legacy

    files = _files()
    record = legacy_import("paired", files)
    output = tmp_path.resolve() / "fresh"
    write = portable_legacy._write_member

    def stop(path, data, custody, written):
        if path.name == "reddit_profiles.json":
            raise InterruptedError()
        write(path, data, custody, written)

    with monkeypatch.context() as m:
        m.setattr(portable_legacy, "_write_member", stop)
        with pytest.raises(InterruptedError):
            write_legacy_files(record, output)
    assert not output.exists()
    write_legacy_files(record, output)
    with pytest.raises(FileExistsError):
        write_legacy_files(record, output)
    assert {p.name: p.read_bytes() for p in output.iterdir()} == files


@pytest.mark.postgres
def test_report_registration_uses_target_owner_and_rejects_changed_pair(factory):
    target, workspace = uuid4(), uuid4()
    ProjectStore(factory).create("receiver", workspace, target, "proj_1", snapshot())
    record = legacy_import("report", _report())
    with factory() as conn:
        restore_legacy(conn, [record], target)
    with factory() as conn:
        assert export_legacy(conn, target) == [record]
        restore_legacy(conn, [record], target)
        with pytest.raises(Conflict):
            restore_legacy(conn, [legacy_import("report", _report("changed"))], target)
    store = LegacyReportStore(factory)
    raw, _ = store.export_archive("receiver", workspace, target, "report_1")
    assert raw == legacy_archive(record)
    with pytest.raises(NotFound):
        store.read("other", workspace, target, "report_1")
