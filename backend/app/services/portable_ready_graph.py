"""Pure qualification of portable READY material against a trusted target read."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib

from nexaweave_knowledge.bindings import BindingRecord
from nexaweave_storage.portable_ready_bundle import _validate_sources
from nexaweave_storage.portable_ready_projection import TargetReadyProjection, _rebind_sources, _receipt
from nexaweave_storage.research_bundle import BundleError, canonical, decode
from nexaweave_storage.research_import import (
    MAX_PROVENANCE_BYTES, ImportReceipt, VerifiedRetainedLineage, _match_ready_sources,
)
from nexaweave_storage.store import Conflict, ProjectRecord
from nexaweave_storage.validation import principal_id

from .durable_preparation_host import validate_graph
from .knowledge_reader import _scope
from .preparation_client import PreparationError, digest

_GROUNDING = "source_grounding.json"
_SOURCE_FIELDS = ("text_sha256", "byte_length", "codepoint_length")
_PASSAGE_FIELDS = ("start", "end", "page", "excerpt_sha256")


@dataclass(frozen=True)
class QualifiedReadyGraph:
    """Detached READY files and the digest of their authoritative graph read."""

    projection: TargetReadyProjection
    graph_sha256: str


def _validate_target(target, principal, project, binding):
    principal_id(principal)
    if type(project) is not ProjectRecord or type(binding) is not BindingRecord:
        raise BundleError()
    scope = _scope(binding.scope.model_dump(mode="json"))
    if (project.principal != principal or binding.principal != principal
            or binding.display_graph_id != target["display_graph_id"]
            or type(target["revision"]) is not int or project.revision != target["revision"]
            or scope["layer"] != "source" or scope["run_id"] is not None
            or scope["branch_id"] is not None or scope["graph_id"] != target["graph_id"]
            or scope["project_id"] != str(project.project_id) or scope["project_id"] != target["project_id"]
            or scope["workspace_id"] != str(project.workspace_id)
            or scope["workspace_id"] != target["workspace_id"]):
        raise BundleError()


def _same_ids(left, right):
    """Compare unordered IDs without allowing duplicates on either side."""
    left_ids, right_ids = set(left), set(right)
    return len(left) == len(left_ids) and len(right) == len(right_ids) and left_ids == right_ids


def _validate_selected_retained(sources, source_context, prior, origin, retained):
    _validate_sources(sources, source_context=source_context)
    reverse = {key: {target: original for original, target in getattr(retained, key)}
               for key in ("sources", "evidence")}
    origin_selectors = _rebind_sources(sources, reverse, source_context=source_context)
    try:
        ordered = _match_ready_sources({"project": prior["origin_project"], "sources": prior["sources"]},
                                       origin, origin_selectors, source_context=source_context)
    except Conflict:
        raise BundleError() from None

    imported = {source["source_revision"]: source for source in prior["sources"]}
    source_ids, evidence_ids = [], []
    for source_id, passage_ids in ordered:
        source = imported[source_id]
        source_ids.append((source_id, source["imported_source_revision"]))
        passages = {passage["evidence_id"]: passage["imported_evidence_id"] for passage in source["passages"]}
        evidence_ids.extend((evidence_id, passages[evidence_id]) for evidence_id in passage_ids)
    if tuple(source_ids) != retained.sources or tuple(evidence_ids) != retained.evidence:
        raise BundleError()
    return {target for _, target in evidence_ids}


def _validate_retained(provenance, retained, project):
    if type(retained) is not VerifiedRetainedLineage or type(retained.receipt) is not ImportReceipt:
        raise BundleError()
    receipt = retained.receipt
    origin = provenance["origin"]["project"]
    lineage = provenance["lineage"]
    if (retained.target_workspace_id != project.workspace_id
            or retained.target_revision != project.revision
            or receipt.target_project_id != project.project_id
            or str(receipt.origin_project_id) != origin["project_id"]
            or receipt.origin_revision != origin["revision"]
            or receipt.artifact_sha256 != provenance["retained_artifact_sha256"]
            or lineage["graph"] != {origin["graph_id"]: provenance["target"]["graph_id"]}):
        raise BundleError()
    prior = receipt.provenance
    imported_origin = prior["origin_project"]
    if (imported_origin["digest"] != origin["project_sha256"]
            or any(imported_origin[key] != origin[key] for key in ("workspace_id", "project_id", "revision"))):
        raise BundleError()
    for key in ("sources", "evidence"):
        if not _same_ids(tuple(lineage[key].items()), getattr(retained, key)):
            raise BundleError()

    source_context = provenance.get("source_context")
    if source_context is not None:
        return _validate_selected_retained(provenance["sources"], source_context, prior, origin, retained)

    # Import provenance retains source selectors and the exact passage attributes
    # verified under the transaction's source and passage locks.
    expected = []
    for source in prior["sources"]:
        old_id = source["source_revision"]
        source_id = source["imported_source_revision"]
        if source_id != lineage["sources"].get(old_id):
            raise BundleError()
        passages = []
        for passage in source["passages"]:
            passage_id = passage["imported_evidence_id"]
            if passage_id != lineage["evidence"].get(passage["evidence_id"]):
                raise BundleError()
            passages.append({"evidence_id": passage_id,
                             **{key: passage[key] for key in _PASSAGE_FIELDS}})
        expected.append({"source_revision": source_id, "passages": passages,
                         **{key: source[key] for key in _SOURCE_FIELDS}})

    selected = provenance["sources"]
    for sources in (selected, expected):
        _validate_sources(sources)
    selected_by_id = {source["source_revision"]: source for source in selected}
    expected_by_id = {source["source_revision"]: source for source in expected}
    admitted_evidence = {p["evidence_id"] for source in expected for p in source["passages"]}
    if (selected_by_id != expected_by_id
            or not _same_ids(tuple(expected_by_id), tuple(lineage["sources"].values()))
            or not _same_ids(tuple(admitted_evidence), tuple(lineage["evidence"].values()))):
        raise BundleError()
    return admitted_evidence


def _checked_references(record, expected, admitted_evidence, seen_episodes):
    if (not _same_ids(record["episode_ids"], expected["episodes"])
            or not _same_ids(record["evidence_ids"], expected["evidence_ids"])
            or not admitted_evidence.issuperset(expected["evidence_ids"])):
        raise BundleError()
    seen_episodes.update(expected["episodes"])
    return {"episode_ids": expected["episodes"], "evidence_ids": expected["evidence_ids"]}


def _qualified_grounding(graph, grounding, actors, lineage, admitted_evidence):
    nodes = {node["uuid"]: node for node in graph["nodes"]}
    actor_ids = tuple(actor["entity_uuid"] for actor in actors)
    if (not _same_ids(actor_ids, tuple(grounding))
            or not _same_ids(actor_ids, tuple(lineage["entities"].values()))
            or any(node_id not in nodes for node_id in actor_ids)):
        raise BundleError()

    incident = {node_id: [] for node_id in actor_ids}
    incident_ids = set()
    for edge in graph["edges"]:
        source, target = edge["source_node_uuid"], edge["target_node_uuid"]
        for endpoint in (source,) if source == target else (source, target):
            if endpoint in incident:
                incident[endpoint].append(edge)
                incident_ids.add(edge["uuid"])
    if not _same_ids(tuple(incident_ids), tuple(lineage["edges"].values())):
        raise BundleError()

    result = {}
    seen_episodes = set()
    for actor in actors:
        node_id = actor["entity_uuid"]
        actual, expected = grounding[node_id], nodes[node_id]
        entity_type = next((label for label in expected["labels"] if label not in {"Entity", "Node"}), None)
        if (actor["entity_name"] != expected["name"] or actor["entity_type"] != entity_type
                or actual["source_entity_uuid"] != node_id
                or not _same_ids(actual["labels"], expected["labels"])
                or actual["summary"] != expected["summary"]
                or canonical(actual["attributes"]) != canonical(expected["attributes"])):
            raise BundleError()
        node_refs = _checked_references(actual, expected, admitted_evidence, seen_episodes)
        facts = {fact["edge_uuid"]: fact for fact in actual["facts"]}
        if len(facts) != len(actual["facts"]) or facts.keys() != {edge["uuid"] for edge in incident[node_id]}:
            raise BundleError()
        qualified_facts = []
        for edge in incident[node_id]:
            fact = facts[edge["uuid"]]
            if fact["fact"] != edge["fact"]:
                raise BundleError()
            fact_refs = _checked_references(fact, edge, admitted_evidence, seen_episodes)
            qualified_facts.append({"edge_uuid": edge["uuid"], "fact": edge["fact"], **fact_refs})
        result[node_id] = {"source_entity_uuid": node_id, "labels": expected["labels"],
                           "summary": expected["summary"], "attributes": expected["attributes"],
                           "facts": qualified_facts, **node_refs}
    if not _same_ids(tuple(seen_episodes), tuple(lineage["episodes"].values())):
        raise BundleError()
    return result


def qualify_portable_ready_graph(projection, *, retained, principal, project, binding, graph) -> QualifiedReadyGraph:
    """Check a verified projection against the authoritative graph for a target binding.

    The trusted caller supplies the verified retained proof, owned project and
    binding, and a complete graph read from that binding under its publication
    fence. A projected graph carries only a display ID. The caller must keep
    graph and binding custody together and recheck the fence through publication.
    This function returns detached bytes plus the target graph digest.
    """
    try:
        if type(projection) is not TargetReadyProjection:
            raise BundleError()
        provenance = projection.provenance
        if hashlib.sha256(canonical(provenance)).hexdigest() != projection.provenance_sha256:
            raise BundleError()
        version = provenance.get("schema_version")
        if "source_context" in provenance:
            if type(version) is not int or version != 2 or provenance["source_context"] is None:
                raise BundleError()
        elif version == 2:
            raise BundleError()
        target = provenance["target"]
        _validate_target(target, principal, project, binding)
        admitted_evidence = _validate_retained(provenance, retained, project)

        files = dict(projection.files)
        platforms = provenance["native_controls"]["platforms"]
        receipt = _receipt(files, target["operation_id"], target["simulation_id"], platforms)
        if (len(files) != len(projection.files) or receipt != projection.receipt
                or provenance["target_artifact_sha256"] != receipt["artifact_sha256"]):
            raise BundleError()
        authoritative = validate_graph(graph, target["display_graph_id"])
        grounding = decode(files[_GROUNDING])
        actors = decode(files["simulation_config.json"])["agent_configs"]
        qualified = _qualified_grounding(authoritative, grounding, actors, provenance["lineage"],
                                         admitted_evidence)
        files[_GROUNDING] = canonical(qualified)
        receipt = _receipt(files, target["operation_id"], target["simulation_id"], platforms)
        provenance["target_artifact_sha256"] = receipt["artifact_sha256"]
        raw_provenance = canonical(provenance)
        if len(raw_provenance) > MAX_PROVENANCE_BYTES:
            raise BundleError()
        qualified_projection = TargetReadyProjection(
            tuple(files.items()), canonical(receipt), raw_provenance,
            hashlib.sha256(raw_provenance).hexdigest(),
        )
        return QualifiedReadyGraph(qualified_projection, digest(authoritative))
    except (PreparationError, ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError):
        raise BundleError() from None
