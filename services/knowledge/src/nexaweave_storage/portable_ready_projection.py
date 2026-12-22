"""Pure reconstruction of target-owned READY file material.

A transfer pin and mappings supplied by a trusted target caller bind the input.
The caller must obtain those mappings under the target publication fence.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import json
import re
from uuid import UUID

from nexaweave_execution.dynamic_bridge_contract import TRANSFER_FIELDS
from nexaweave_execution.paired_checkpoint_options import PAIRED_CHECKPOINT_ROUND

from .portable_ready_bundle import MAX_FILE_BYTES, _sha, _validate_receipt, _validate_sources
from .portable_ready_material import (
    MAX_MATERIAL_BYTES, _provider_labels, _validate_files, verify_ready_material, portable_execution_controls,
)
from .research_bundle import BundleError, _fields, _int, _timestamp, _uuid, canonical, decode
from .research_import import MAX_PROVENANCE_BYTES, remap_id
from .validation import display_id

_SCOPE = ("workspace_id", "project_id", "revision", "graph_id", "display_graph_id")
_REFERENCE_KEYS = frozenset(
    prefix + suffix
    for prefix in ("workspace", "project", "graph", "displaygraph", "scope", "simulation",
                   "source", "sourcerevision", "entity", "sourceentity", "node", "edge",
                   "episode", "evidence")
    for suffix in ("id", "ids", "uuid", "uuids", "revision", "revisions")
)


@dataclass(frozen=True)
class TargetReadyProjection:
    """Immutable detached bytes and inert provenance for a future publisher."""

    files: tuple[tuple[str, bytes], ...]
    _receipt_json: bytes
    _provenance_json: bytes
    provenance_sha256: str

    @property
    def receipt(self):
        return json.loads(self._receipt_json)

    @property
    def provenance(self):
        return json.loads(self._provenance_json)


def _scope(value):
    _fields(value, " ".join(_SCOPE))
    for key in ("workspace_id", "project_id", "graph_id"):
        _uuid(value[key])
    _int(value["revision"], 1, 2_147_483_647)
    display_id(value["display_graph_id"])


def _target(value, origin, operation_id):
    scope = {key: value[key] for key in _SCOPE}
    _scope(scope)
    if any(value[key] == origin[key] for key in _SCOPE if key != "revision"):
        raise BundleError()
    operation = _uuid(value["operation_id"])
    if operation == operation_id or value["simulation_id"] != "sim_" + UUID(operation).hex:
        raise BundleError()
    stamp = value["restored_at"]
    _timestamp(stamp)
    if datetime.fromisoformat(stamp).utcoffset() != timedelta(0):
        raise BundleError()
    return scope


def _id_map(value, identifiers):
    if type(value) is not dict or len(value) != len(identifiers) or set(value) != identifiers:
        raise BundleError()
    result = {key: _uuid(target) for key, target in value.items()}
    if len(set(result.values())) != len(result):
        raise BundleError()
    return result


def _is_uuid(value):
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def _check_inert_attributes(value):
    # Transfer validation has already bounded the tree. A UUID or structured
    # reference here has no typed remapping contract. Ordinary text is data.
    if type(value) is dict:
        for key, item in value.items():
            normalized = re.sub(r"[^a-z0-9]", "", key.casefold())
            if normalized in _REFERENCE_KEYS or _is_uuid(key):
                raise BundleError()
            _check_inert_attributes(item)
    elif type(value) is list:
        for item in value:
            _check_inert_attributes(item)
    elif type(value) is str and _is_uuid(value):
        raise BundleError()


def _verify_retained_selectors(transferred, retained, *, source_context=None):
    _validate_sources(retained, source_context=source_context)
    by_revision = {source["source_revision"]: source for source in retained}
    for source in transferred:
        prior = by_revision.get(source["source_revision"])
        if prior is None or any(source[key] != prior[key]
                                for key in ("text_sha256", "byte_length", "codepoint_length")):
            raise BundleError()
        passages = {passage["evidence_id"]: passage for passage in prior["passages"]}
        if any(passages.get(passage["evidence_id"]) != passage for passage in source["passages"]):
            raise BundleError()


def _mappings(ready, grounding, target_scope, lineage):
    _fields(lineage, "origin_scope target_scope retained_artifact_sha256 retained_selectors "
                     "graph sources evidence entities edges episodes")
    origin = {key: ready["project"][key] for key in _SCOPE}
    for key, expected in (("origin_scope", origin), ("target_scope", target_scope)):
        _scope(lineage[key])
        if lineage[key] != expected:
            raise BundleError()
    retained_pin = lineage["retained_artifact_sha256"]
    _sha(retained_pin)
    _verify_retained_selectors(ready["sources"], lineage["retained_selectors"],
                               source_context=ready.get("source_context"))

    sources = {source["source_revision"] for source in ready["sources"]}
    evidence = {p["evidence_id"] for source in ready["sources"] for p in source["passages"]}
    edges, episodes = {}, set()
    for node in grounding.values():
        _check_inert_attributes(node["attributes"])
        for fact in node["facts"]:
            if edges.setdefault(fact["edge_uuid"], fact) != fact:
                raise BundleError()
        for record in (node, *node["facts"]):
            episodes.update(record["episode_ids"])
            if not set(record["evidence_ids"]) <= evidence:
                raise BundleError()

    identities = {"graph": {origin["graph_id"]}, "sources": sources, "evidence": evidence,
                  "entities": set(grounding), "edges": set(edges), "episodes": episodes}
    mapped = {key: _id_map(lineage[key], values) for key, values in identities.items()}
    if mapped["graph"][origin["graph_id"]] != target_scope["graph_id"]:
        raise BundleError()
    old_ids = {origin["workspace_id"], origin["project_id"], ready["preparation"]["operation_id"]}
    old_ids.update(*identities.values())
    if any(set(mapping.values()) & old_ids for mapping in mapped.values()):
        raise BundleError()

    for category, kind in (("sources", "source"), ("evidence", "passage")):
        for source, target in mapped[category].items():
            if target != str(remap_id(target_scope["project_id"], kind, retained_pin, source)):
                raise BundleError()
    return retained_pin, mapped


def _rebind_grounding(grounding, mapped):
    result = {}
    for source, node in grounding.items():
        target = mapped["entities"][source]
        node["source_entity_uuid"] = target
        for fact in node["facts"]:
            fact["edge_uuid"] = mapped["edges"][fact["edge_uuid"]]
        for record in (node, *node["facts"]):
            record["episode_ids"] = [mapped["episodes"][key] for key in record["episode_ids"]]
            record["evidence_ids"] = [mapped["evidence"][key] for key in record["evidence_ids"]]
        result[target] = node
    return result


def _rebind_sources(sources, mapped, *, source_context=None):
    result = []
    for source in sources:
        passages = [dict(passage, evidence_id=mapped["evidence"][passage["evidence_id"]])
                    for passage in source["passages"]]
        result.append(dict(source, source_revision=mapped["sources"][source["source_revision"]],
                           passages=passages))
    _validate_sources(result, source_context=source_context)
    return result


def _receipt(blobs, operation, simulation, platforms):
    files = [{"name": name, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
             for name, raw in blobs.items()]
    if (any(pin["size"] > MAX_FILE_BYTES for pin in files)
            or sum(pin["size"] for pin in files) > MAX_MATERIAL_BYTES):
        raise BundleError()
    manifest = {"schema_version": 1, "files": files}
    receipt = {"simulation_id": simulation, "files": files,
               "artifact_sha256": hashlib.sha256(canonical(manifest)).hexdigest()}
    _validate_receipt(receipt, operation, platforms)
    return receipt


def _project(raw, expected_sha256, target, provider, lineage):
    ready, blobs = verify_ready_material(raw, expected_sha256)
    origin = ready["project"]
    preparation = ready["preparation"]
    _fields(target, " ".join((*_SCOPE, "operation_id", "simulation_id", "restored_at")))
    target = dict(target)
    scope = _target(target, origin, preparation["operation_id"])
    _fields(provider, "model base_url")
    if not provider["model"] or not provider["base_url"]:
        raise BundleError()
    provider_fields = {"llm_model": provider["model"], "llm_base_url": provider["base_url"]}
    _provider_labels(provider_fields)

    state = decode(blobs["state.json"])
    config = decode(blobs["simulation_config.json"])
    grounding = decode(blobs["source_grounding.json"])
    retained_pin, mapped = _mappings(ready, grounding, scope, lineage)
    used = {target[key] for key in ("workspace_id", "project_id", "graph_id", "operation_id")}
    if (len(used) != 4 or used & {origin["workspace_id"], origin["project_id"],
                                 origin["graph_id"], preparation["operation_id"]}
            or any(used & set(mapping) for category, mapping in mapped.items() if category != "graph")):
        raise BundleError()
    for category, mapping in mapped.items():
        if category != "graph":
            destinations = set(mapping.values())
            if used & destinations:
                raise BundleError()
            used.update(destinations)

    identity = {"project_id": scope["project_id"], "graph_id": scope["display_graph_id"],
                "simulation_id": target["simulation_id"]}
    state.update(identity, created_at=target["restored_at"], updated_at=target["restored_at"])
    # Config generation time remains historical. Reconstruction never generates.
    config.update(identity, **provider_fields)
    for actor in config["agent_configs"]:
        actor["entity_uuid"] = mapped["entities"][actor["entity_uuid"]]

    blobs["state.json"] = canonical(state)
    blobs["simulation_config.json"] = canonical(config)
    blobs["source_grounding.json"] = canonical(_rebind_grounding(grounding, mapped))
    platforms = preparation["platforms"]
    receipt = _receipt(blobs, target["operation_id"], target["simulation_id"], platforms)
    _validate_files({"project": scope, "preparation": preparation, "receipt": receipt}, blobs)

    controls = {key: preparation[key] for key in ("platforms", "seed", "max_rounds")}
    policy = portable_execution_controls(config, platforms, len(config["agent_configs"]))
    if policy is not None:
        controls["execution_controls"] = policy
    for key in (*TRANSFER_FIELDS, PAIRED_CHECKPOINT_ROUND):
        if key in config:
            controls[key] = config[key]
    source_context = ready.get("source_context")
    provenance = {
        "schema_version": 1, "kind": "mirofish_restored_ready_projection",
        "transfer_sha256": expected_sha256, "retained_artifact_sha256": retained_pin,
        "origin": {"project": origin, "operation_id": preparation["operation_id"],
                   "plan_sha256": preparation["plan_sha256"],
                   "projection_sha256": preparation["projection_sha256"],
                   "artifact_sha256": ready["receipt"]["artifact_sha256"]},
        "target": target, "target_artifact_sha256": receipt["artifact_sha256"],
        "lineage": mapped, "sources": _rebind_sources(ready["sources"], mapped, source_context=source_context),
        "native_controls": controls,
    }
    if source_context is not None:
        provenance.update(schema_version=2, source_context=source_context)
    raw_provenance = canonical(provenance)
    if len(raw_provenance) > MAX_PROVENANCE_BYTES:
        raise BundleError()

    return TargetReadyProjection(tuple(blobs.items()), canonical(receipt), raw_provenance,
                                 hashlib.sha256(raw_provenance).hexdigest())


def project_ready_material(raw, expected_sha256, *, target, provider, lineage):
    """Rebuild an owned candidate. This function never grants READY or launch authority."""
    try:
        return _project(raw, expected_sha256, target, provider, lineage)
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError, OverflowError):
        raise BundleError() from None
