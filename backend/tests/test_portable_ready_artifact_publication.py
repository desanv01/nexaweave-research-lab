"""Synthetic exact-file witness for owned READY publication."""
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import stat

import pytest

from app.services import portable_ready_artifact_publication as publication
from app.services.preparation_client import PreparationError, digest, file_names
from nexaweave_storage.portable_ready_projection import TargetReadyProjection
from nexaweave_storage.research_bundle import canonical

OPERATION = "00000000-0000-0000-0000-000000000017"
SIMULATION = "sim_" + OPERATION.replace("-", "")
PLATFORMS = ["twitter", "reddit"]


def sha(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def material():
    files = tuple((name, canonical({"simulation_id": SIMULATION, "file": name}))
                  for name in file_names(PLATFORMS))
    manifest = [{"name": name, "size": len(data), "sha256": sha(data)} for name, data in files]
    receipt = {"simulation_id": SIMULATION, "files": manifest,
               "artifact_sha256": digest({"schema_version": 1, "files": manifest})}
    provenance = {"schema_version": 1, "kind": "mirofish_restored_ready_projection",
                  "target": {"operation_id": OPERATION, "simulation_id": SIMULATION},
                  "native_controls": {"platforms": PLATFORMS},
                  "target_artifact_sha256": receipt["artifact_sha256"]}
    raw = canonical(provenance)
    return TargetReadyProjection(files, canonical(receipt), raw, sha(raw))


def verify_files(path):
    files = []
    for name in file_names(PLATFORMS):
        data = (path / name).read_bytes()
        files.append({"name": name, "size": len(data), "sha256": sha(data)})
    return {"simulation_id": SIMULATION, "files": files,
            "artifact_sha256": digest({"schema_version": 1, "files": files})}


def checkpoint():
    return None


def publish(root, material, **kwargs):
    args = {"verify": verify_files, "check": checkpoint, **kwargs}
    return publication.publish_ready_artifacts(root, material, **args)


def test_lost_acknowledgement_recovers_exact_existing_files(tmp_path, material):
    destination = tmp_path / SIMULATION
    calls = []

    def lost_ack(path):
        calls.append(path)
        if path == destination:
            raise OSError("lost test acknowledgement")
        return verify_files(path)

    with pytest.raises(PreparationError, match="^preparation_uncertain$"):
        publish(tmp_path, material, replay=True)
    assert list(tmp_path.iterdir()) == []
    with pytest.raises(PreparationError, match="^preparation_uncertain$"):
        publish(tmp_path, material, verify=lost_ack)
    assert len(calls) == 2 and calls[0].parent == tmp_path and calls[0] != destination
    assert calls[1] == destination and list(tmp_path.iterdir()) == [destination]
    before = destination.stat()
    assert publish(tmp_path, material) == material.receipt
    assert publish(tmp_path, material, replay=True) == material.receipt
    assert os.path.samestat(before, destination.stat())
    assert {path.name: path.read_bytes() for path in destination.iterdir()} == dict(material.files)


def test_selected_ready_artifact_publication_replays_and_refuses_crossed_markers(tmp_path, material, monkeypatch):
    whole = material.provenance
    marker = {"schema_version": 1, "kind": "selected_passages"}
    selected = dict(whole, schema_version=2, source_context=marker)

    def with_provenance(provenance):
        raw = canonical(provenance)
        return replace(material, _provenance_json=raw, provenance_sha256=sha(raw))

    def forbidden(*args, **kwargs):
        pytest.fail("invalid projection reached artifact staging or verification")

    invalid = (
        dict(whole, source_context=marker),
        dict(whole, source_context=None),
        dict(whole, schema_version=2),
        dict(selected, schema_version=3),
        dict(whole, schema_version=True),
        dict(selected, schema_version=2.0),
        dict(selected, source_context=None),
        dict(selected, source_context=[]),
        dict(selected, source_context={"kind": "selected_passages"}),
        dict(selected, source_context=dict(marker, schema_version=True)),
        dict(selected, source_context=dict(marker, schema_version=2)),
        dict(selected, source_context=dict(marker, kind="whole_document")),
        dict(selected, source_context=dict(marker, sources=[])),
    )
    with monkeypatch.context() as scoped:
        scoped.setattr(publication.tempfile, "mkdtemp", forbidden)
        for provenance in invalid:
            with pytest.raises(PreparationError, match="^preparation_uncertain$"):
                publish(tmp_path, with_provenance(provenance), verify=forbidden)
        assert list(tmp_path.iterdir()) == []

    projection = with_provenance(selected)
    assert publish(tmp_path, projection) == projection.receipt
    destination = tmp_path / SIMULATION
    before = destination.stat()
    assert publish(tmp_path, projection, replay=True) == projection.receipt
    assert os.path.samestat(before, destination.stat())
    assert list(tmp_path.iterdir()) == [destination]
    assert {path.name: path.read_bytes() for path in destination.iterdir()} == dict(projection.files)


def test_refuses_unqualified_material_and_aliased_paths_before_writes(tmp_path, material, monkeypatch):
    root = tmp_path / "owned"
    root.mkdir()

    def premature(_):
        pytest.fail("an unqualified path or candidate reached the verifier")

    first, *rest = material.files
    bad_bytes = replace(material, files=((first[0], b"unverified"), *rest))
    provenance = material.provenance
    provenance["target"]["simulation_id"] = "../unsafe"
    raw = canonical(provenance)
    bad_identity = replace(material, _provenance_json=raw, provenance_sha256=sha(raw))
    changed = canonical({"simulation_id": "sim_" + "0" * 32})
    receipt = material.receipt
    receipt["files"][0].update(size=len(changed), sha256=sha(changed))
    receipt["artifact_sha256"] = digest({"schema_version": 1, "files": receipt["files"]})
    provenance = dict(material.provenance, target_artifact_sha256=receipt["artifact_sha256"])
    raw = canonical(provenance)
    bad_member = replace(material, files=((first[0], changed), *rest),
                         _receipt_json=canonical(receipt), _provenance_json=raw, provenance_sha256=sha(raw))
    for invalid in (bad_bytes, bad_identity, bad_member):
        with pytest.raises(PreparationError, match="^preparation_uncertain$"):
            publish(root, invalid, verify=premature)
    with pytest.raises(PreparationError, match="^invalid_request$"):
        publish(Path("relative"), material, verify=premature)
    assert list(root.iterdir()) == []

    destination = root / SIMULATION
    destination.mkdir()
    external = tmp_path / "external.json"
    external.write_bytes(first[1])
    member = destination / first[0]
    linked = True
    try:
        os.link(external, member)
    except OSError as error:
        if os.name != "nt" or getattr(error, "winerror", None) != 5:
            raise
        linked = False
        with member.open("xb") as stream:
            assert stream.write(first[1]) == len(first[1])
    for name, content in rest:
        (destination / name).write_bytes(content)

    before = external.stat()
    real_lstat = Path.lstat
    substituted = []
    with monkeypatch.context() as scoped:
        if not linked:
            def report_aliased_member(path):
                details = real_lstat(path)
                if str(path) != str(member):
                    return details
                assert details.st_nlink == 1
                values = list(details)
                values[stat.ST_NLINK] = 2
                fields = {name: getattr(details, name) for name in dir(details) if name.startswith("st_")}
                fields["st_nlink"] = 2
                aliased = os.stat_result(values, fields)
                assert all(getattr(aliased, name) == value for name, value in fields.items())
                substituted.append(path)
                return aliased

            scoped.setattr(Path, "lstat", report_aliased_member)
        with pytest.raises(PreparationError, match="^preparation_uncertain$"):
            publish(root, material, verify=premature)

    assert external.read_bytes() == first[1] and member.read_bytes() == first[1]
    assert os.path.samestat(before, external.stat())
    if linked:
        assert os.path.samestat(before, member.stat())
    else:
        assert substituted == [member]
        assert member.stat().st_nlink == 1 and not os.path.samestat(before, member.stat())
    if os.name == "posix":
        alias = tmp_path / "owned-alias"
        alias.symlink_to(root, target_is_directory=True)
        with pytest.raises(PreparationError, match="^preparation_uncertain$"):
            publish(alias, material, verify=premature)
        assert alias.is_symlink() and external.read_bytes() == first[1]


@pytest.mark.parametrize("tamper", ["bytes", "extra"])
def test_existing_tamper_is_preserved(tmp_path, material, tamper):
    destination = tmp_path / SIMULATION
    destination.mkdir()
    original = dict(material.files)
    if tamper == "bytes":
        original["state.json"] = b"unexpected owned bytes"
    else:
        original["auxiliary.txt"] = b"preserved diagnostics"
    for name, content in original.items():
        (destination / name).write_bytes(content)
    for replay in (False, True):
        with pytest.raises(PreparationError, match="^preparation_uncertain$"):
            publish(tmp_path, material, replay=replay)
        assert list(tmp_path.iterdir()) == [destination]
        assert {path.name: path.read_bytes() for path in destination.iterdir()} == original


def test_promotion_never_replaces_even_an_empty_late_destination(tmp_path, material):
    destination = tmp_path / SIMULATION
    competing = []

    def install_competitor(staging):
        assert staging != destination
        destination.mkdir()
        competing.append(destination.stat())
        return verify_files(staging)

    with pytest.raises(PreparationError, match="^preparation_uncertain$"):
        publish(tmp_path, material, verify=install_competitor)
    assert os.path.samestat(competing[0], destination.stat())
    assert list(tmp_path.iterdir()) == [destination] and list(destination.iterdir()) == []


def test_late_extra_file_is_refused_and_kept(tmp_path, material):
    destination = tmp_path / SIMULATION

    def add_auxiliary_after_verification(path):
        receipt = verify_files(path)
        if path == destination:
            (destination / "diagnostic.txt").write_bytes(b"never delete this file")
        return receipt

    with pytest.raises(PreparationError, match="^preparation_uncertain$"):
        publish(tmp_path, material, verify=add_auxiliary_after_verification)
    assert (destination / "diagnostic.txt").read_bytes() == b"never delete this file"
    assert list(tmp_path.iterdir()) == [destination]

def test_unowned_staging_entries_are_preserved(tmp_path, material):
    staged = []

    def unexpected_staging_file(path):
        staged.append(path)
        (path / "diagnostic.txt").write_bytes(b"belongs to another writer")
        return verify_files(path)

    with pytest.raises(PreparationError, match="^preparation_uncertain$"):
        publish(tmp_path, material, verify=unexpected_staging_file)
    assert not (tmp_path / SIMULATION).exists()
    assert (staged[0] / "diagnostic.txt").read_bytes() == b"belongs to another writer"
