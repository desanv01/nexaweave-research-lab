"""Opt-in attribute material for rehydrating an owned READY directed graph."""

from datetime import datetime
import hashlib
import re

from .portable_ready_bundle import _ready_export_inputs, _recheck_ready_export, _sha
from .portable_ready_graph_transfer import (
    MAX_PROOF_BYTES, _attributes_sha256, _directed_slice, _ids, _text, _verify, verify_ready_graph_transfer,
)
from .portable_ready_material import verify_ready_material
from .research_bundle import BundleError, _digest, _fields, _int, canonical, decode

KIND = "mirofish_ready_graph_attributes"
VERSION = 1
MAX_GRAPH_ATTRIBUTE_BYTES = MAX_PROOF_BYTES
RECONSTRUCTION_KIND = "mirofish_ready_graph_reconstruction"
MAX_RECONSTRUCTION_BYTES = MAX_PROOF_BYTES
_NODE_CLOCKS = ("created_at",)
_EDGE_CLOCKS = ("created_at", "valid_at", "invalid_at", "expired_at")
_EPISODE_FIELDS = ("uuid name source_id source_revision selector content_sha256 fingerprint evidence_ids "
                   "created_at valid_at asserted_valid_at")
_CLOCK = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                    r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})\Z")


def _verify_attributes(raw, expected_sha256, directed, proof_sha256, material_sha256):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_GRAPH_ATTRIBUTE_BYTES:
        raise BundleError()
    _digest(expected_sha256, raw)
    value = decode(raw)
    _fields(value, "schema_version kind payload payload_sha256")
    _int(value["schema_version"], VERSION, VERSION)
    if value["kind"] != KIND:
        raise BundleError()
    payload = value["payload"]
    _fields(payload, "proof_sha256 material_sha256 nodes edges")
    if payload["proof_sha256"] != proof_sha256 or payload["material_sha256"] != material_sha256:
        raise BundleError()
    for category in ("nodes", "edges"):
        rows = payload[category]
        pinned = directed[category]
        if type(rows) is not list or len(rows) != len(pinned):
            raise BundleError()
        # Proof order is canonical and has unique IDs per kind.
        for row, reference in zip(rows, pinned, strict=True):
            _fields(row, "uuid attributes")
            if (row["uuid"] != reference["uuid"]
                    or _attributes_sha256(row["attributes"]) != reference["attributes_sha256"]):
                raise BundleError()
    _digest(value["payload_sha256"], canonical(payload))
    if canonical(value) != raw:
        raise BundleError()
    return payload


def verify_ready_graph_attributes(raw, expected_sha256, *, proof, proof_sha256, material, material_sha256):
    """Return detached attribute rows after independently checking all three external pins."""
    try:
        _sha(expected_sha256)
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_GRAPH_ATTRIBUTE_BYTES:
            raise BundleError()
        directed = verify_ready_graph_transfer(proof, proof_sha256, material=material,
                                              material_sha256=material_sha256)
        return _verify_attributes(raw, expected_sha256, directed, proof_sha256, material_sha256)
    except BundleError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError, OverflowError):
        raise BundleError() from None


def export_ready_graph_attributes(preparations, projects, sources, bindings, *, principal, project_id,
                                  revision, operation_id, plan_sha256, artifact_sha256, proof,
                                  proof_sha256, material, material_sha256):
    """Export attributes for exactly the directed slice of the still-owned frozen READY plan."""
    try:
        authorized, authority = _ready_export_inputs(
            preparations, projects, sources, bindings, principal=principal, project_id=project_id,
            revision=revision, operation_id=operation_id, plan_sha256=plan_sha256, artifact_sha256=artifact_sha256,
        )
        ready, files = verify_ready_material(material, material_sha256)
        if canonical(ready) != canonical(authorized):
            raise BundleError("bundle_denied")
        directed = _verify(proof, proof_sha256, ready, files, material_sha256)
        row = authority[1]
        expected = _directed_slice(row, ready)
        if canonical({key: directed[key] for key in expected}) != canonical(expected):
            raise BundleError("bundle_denied")
        graph = row.frozen["graph"]
        payload = {"proof_sha256": proof_sha256, "material_sha256": material_sha256}
        for category in ("nodes", "edges"):
            admitted = {member["uuid"] for member in directed[category]}
            attributes = {item["uuid"]: item["attributes"] for item in graph[category] if item["uuid"] in admitted}
            payload[category] = [{"uuid": member["uuid"], "attributes": attributes[member["uuid"]]}
                                 for member in directed[category]]
        raw = canonical({"schema_version": VERSION, "kind": KIND, "payload": payload,
                         "payload_sha256": hashlib.sha256(canonical(payload)).hexdigest()})
        _verify_attributes(raw, hashlib.sha256(raw).hexdigest(), directed, proof_sha256, material_sha256)
        _recheck_ready_export(preparations, projects, bindings, authorized, authority)
        return raw
    except BundleError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError, OverflowError):
        raise BundleError("bundle_denied") from None


def _clock(value, *, nullable=False):
    if nullable and value is None:
        return
    if type(value) is not str or not _CLOCK.fullmatch(value) or datetime.fromisoformat(value).utcoffset() is None:
        raise BundleError()


def _episode_ids(directed):
    return sorted({uid for key in ("nodes", "edges") for row in directed[key] for uid in row["episode_ids"]})


def _episode_evidence(episode, sources):
    _fields(episode, _EPISODE_FIELDS)
    _text(episode["name"], 1024, nonblank=True)
    if episode["source_id"] != "text":
        raise BundleError()
    _sha(episode["content_sha256"])
    _sha(episode["fingerprint"])
    evidence = _ids(episode["evidence_ids"])
    for key in ("created_at", "valid_at", "asserted_valid_at"):
        _clock(episode[key], nullable=key == "asserted_valid_at")
    selector = episode["selector"]
    source = sources[episode["source_revision"]]
    if selector["source_revision"] != source["source_revision"]:
        raise BundleError()
    passages = source["passages"]
    if selector["kind"] == "whole":
        _fields(selector, "kind source_revision")
        if (source["codepoint_length"] > 32768
                or episode["evidence_ids"] != [passage["evidence_id"] for passage in passages]
                or episode["content_sha256"] != source["text_sha256"]):
            raise BundleError()
    elif selector["kind"] == "passage":
        _fields(selector, "kind source_revision evidence_id start end excerpt_sha256")
        passage, = (item for item in passages if item["evidence_id"] == selector["evidence_id"])
        _int(selector["start"], 0, source["codepoint_length"] - 1)
        _int(selector["end"], selector["start"] + 1, source["codepoint_length"])
        if ((source["codepoint_length"] <= 32768 and len(passages) < 2)
                or evidence != {selector["evidence_id"]}
                or any(selector[key] != passage[key] for key in ("start", "end", "excerpt_sha256"))
                or episode["content_sha256"] != passage["excerpt_sha256"]):
            raise BundleError()
    else:
        raise BundleError()
    if not evidence:
        raise BundleError()
    return evidence


def _bound_rows(rows, identities):
    if type(rows) is not list or len(rows) != len(identities) or [row["uuid"] for row in rows] != identities:
        raise BundleError()


def _verify_reconstruction(raw, expected_sha256, directed, pins):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_RECONSTRUCTION_BYTES:
        raise BundleError()
    _digest(expected_sha256, raw)
    value = decode(raw)
    _fields(value, "schema_version kind payload payload_sha256")
    _int(value["schema_version"], VERSION, VERSION)
    if value["kind"] != RECONSTRUCTION_KIND or canonical(value) != raw:
        raise BundleError()
    payload = value["payload"]
    _fields(payload, "material_sha256 proof_sha256 attributes_sha256 episodes node_clocks edge_clocks")
    _digest(value["payload_sha256"], canonical(payload))
    if any(payload[key] != pin for key, pin in pins.items()):
        raise BundleError()
    _bound_rows(payload["episodes"], _episode_ids(directed))
    sources = {source["source_revision"]: source for source in directed["sources"]}
    episode_evidence = {row["uuid"]: _episode_evidence(row, sources) for row in payload["episodes"]}
    for category, key, fields in (("nodes", "node_clocks", _NODE_CLOCKS), ("edges", "edge_clocks", _EDGE_CLOCKS)):
        _bound_rows(payload[key], [row["uuid"] for row in directed[category]])
        for original, clocks in zip(directed[category], payload[key], strict=True):
            _fields(clocks, " ".join(("uuid", *fields)))
            for field in fields:
                _clock(clocks[field], nullable=True)
            if set(original["evidence_ids"]) != {
                evidence for uid in original["episode_ids"] for evidence in episode_evidence[uid]
            }:
                raise BundleError()
    return payload


def verify_ready_graph_reconstruction(raw, expected_sha256, *, proof, proof_sha256, material, material_sha256,
                                      attributes, attributes_sha256):
    """Verify independently pinned inputs and return detached reconstruction rows."""
    try:
        _sha(expected_sha256)
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_RECONSTRUCTION_BYTES:
            raise BundleError()
        directed = verify_ready_graph_transfer(proof, proof_sha256, material=material, material_sha256=material_sha256)
        _verify_attributes(attributes, attributes_sha256, directed, proof_sha256, material_sha256)
        pins = dict(material_sha256=material_sha256, proof_sha256=proof_sha256, attributes_sha256=attributes_sha256)
        return _verify_reconstruction(raw, expected_sha256, directed, pins)
    except BundleError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError, OverflowError):
        raise BundleError() from None


async def export_ready_graph_reconstruction(preparations, projects, sources, bindings, *, principal, project_id,
                                            revision, operation_id, plan_sha256, artifact_sha256, proof,
                                            proof_sha256, material, material_sha256, attributes,
                                            attributes_sha256, ledger, read_rows):
    """Export exact clocks and retained episode selectors under the owned source fence."""
    from nexaweave_knowledge.operations import LedgerError
    from nexaweave_knowledge.portable_ready_episode_read import read_ready_episodes
    from nexaweave_storage.store import NotFound, StorageError

    try:
        authorized, authority = _ready_export_inputs(
            preparations, projects, sources, bindings, principal=principal, project_id=project_id,
            revision=revision, operation_id=operation_id, plan_sha256=plan_sha256, artifact_sha256=artifact_sha256,
        )
        ready, files = verify_ready_material(material, material_sha256)
        if canonical(ready) != canonical(authorized):
            raise BundleError("bundle_denied")
        directed = _verify(proof, proof_sha256, ready, files, material_sha256)
        _verify_attributes(attributes, attributes_sha256, directed, proof_sha256, material_sha256)
        _, row, binding = authority
        expected = _directed_slice(row, ready)
        if canonical({key: directed[key] for key in expected}) != canonical(expected):
            raise BundleError("bundle_denied")
        pins = dict(material_sha256=material_sha256, proof_sha256=proof_sha256, attributes_sha256=attributes_sha256)
        episode_ids = _episode_ids(directed)
        if len(episode_ids) > MAX_RECONSTRUCTION_BYTES // 128:
            raise BundleError()
        payload = dict(pins)
        for category, key, fields in (("nodes", "node_clocks", _NODE_CLOCKS), ("edges", "edge_clocks", _EDGE_CLOCKS)):
            frozen = {item["uuid"]: item for item in row.frozen["graph"][category]}
            payload[key] = [{"uuid": item["uuid"], **{field: frozen[item["uuid"]].get(field) for field in fields}}
                            for item in directed[category]]
        async with read_ready_episodes(
            ledger, read_rows, sources, principal=principal, scope=binding.scope, snapshots=row.frozen["sources"],
            selectors=ready["sources"], episode_ids=episode_ids, source_context=ready.get("source_context"),
        ) as episodes:
            payload["episodes"] = episodes
            raw = canonical({"schema_version": VERSION, "kind": RECONSTRUCTION_KIND, "payload": payload,
                             "payload_sha256": hashlib.sha256(canonical(payload)).hexdigest()})
            _verify_reconstruction(raw, hashlib.sha256(raw).hexdigest(), directed, pins)
            _recheck_ready_export(preparations, projects, bindings, authorized, authority)
        return raw
    except BundleError:
        raise
    except (LedgerError, NotFound, StorageError, ValueError, TypeError, KeyError, AttributeError,
            UnicodeError, RecursionError, OverflowError):
        raise BundleError("bundle_denied") from None
