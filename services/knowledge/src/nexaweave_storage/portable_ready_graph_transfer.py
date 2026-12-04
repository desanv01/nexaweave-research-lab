"""Optional directed incidence proof from an owned, frozen READY graph."""

import hashlib
import re

from nexaweave_execution.preparation_contracts import digest, validate_preparation_sources

from .portable_ready_bundle import _ready_export_inputs, _recheck_ready_export, _sha
from .portable_ready_material import _grounding_attributes, verify_ready_material
from .research_bundle import BundleError, _digest, _fields, _int, _uuid, canonical, decode

KIND = "mirofish_ready_directed_graph_proof"
SCOPE = "selected_ready_actor_incidence"
VERSION = 1
MAX_PROOF_BYTES = 262144  # Existing protected preparation reply ceiling.
_MAX_GRAPH_BYTES = 8 * 1024 * 1024
_MAX_NODES, _MAX_EDGES, _MAX_REFERENCES = 10000, 20000, 100
_NODE = "uuid name labels summary attributes_sha256 episode_ids evidence_ids"
_EDGE = "uuid name source_node_uuid target_node_uuid fact attributes_sha256 episode_ids evidence_ids"
_CREDENTIAL_SUFFIXES = (
    "apikey", "token", "password", "secret", "privatekey", "authorization", "authorizationheader",
    "authheader", "credential", "credentials", "connectionstring", "dsn",
)


def _text(value, maximum, *, nonblank=False):
    if (type(value) is not str or len(value) > maximum or "\x00" in value
            or nonblank and not value.strip()):
        raise BundleError()


def _labels(values):
    if type(values) is not list or not 1 <= len(values) <= 64:
        raise BundleError()
    for label in values:
        _text(label, 128, nonblank=True)
        if any(ord(char) < 32 or ord(char) == 127 for char in label):
            raise BundleError()
    if len(set(values)) != len(values):
        raise BundleError()


def _ids(values, maximum=_MAX_REFERENCES):
    if type(values) is not list or len(values) > maximum:
        raise BundleError()
    result = {_uuid(value) for value in values}
    if len(result) != len(values):
        raise BundleError()
    return result


def _no_credential_keys(value):
    if type(value) is dict:
        for key, item in value.items():
            normalized = re.sub(r"[^a-z0-9]", "", key.casefold())
            if normalized.endswith(_CREDENTIAL_SUFFIXES):
                raise BundleError()
            _no_credential_keys(item)
    elif type(value) is list:
        for item in value:
            _no_credential_keys(item)


def _attributes_sha256(value):
    # Raw graph attributes do not travel in this proof. The digest binds a
    # selected actor's exact attributes to the separately verified material.
    if type(value) is not dict:
        raise BundleError()
    _grounding_attributes(value)
    _no_credential_keys(value)
    return hashlib.sha256(canonical(value)).hexdigest()


def _bindings(ready, material_sha256):
    return {"scope": SCOPE, "material_sha256": material_sha256,
            "project": ready["project"], "preparation": ready["preparation"],
            "preparation_artifact_sha256": ready["receipt"]["artifact_sha256"],
            "sources": ready["sources"]}


def _admitted_evidence(ready):
    return {p["evidence_id"] for source in ready["sources"] for p in source["passages"]}


def _node(value, evidence, *, selected):
    references = _ids(value["evidence_ids"])
    if selected and not references <= evidence:
        raise BundleError()
    return {"uuid": value["uuid"], "name": value["name"], "labels": value["labels"],
            "summary": value["summary"], "attributes_sha256": _attributes_sha256(value["attributes"]),
            "episode_ids": value["episodes"],
            "evidence_ids": [item for item in value["evidence_ids"] if item in evidence]}


def _edge(value):
    return {**{key: value[key] for key in ("uuid", "name", "source_node_uuid", "target_node_uuid",
                                          "fact", "evidence_ids")},
            "attributes_sha256": _attributes_sha256(value["attributes"]), "episode_ids": value["episodes"]}


def _directed_slice(row, ready):
    frozen = row.frozen
    validate_preparation_sources(frozen)
    public = frozen["public"]
    if (frozen["plan_identity"] != {key: value for key, value in public.items() if key != "plan_sha256"}
            or digest(frozen["plan_identity"]) != ready["preparation"]["plan_sha256"]
            or digest(frozen["request"]) != row.request_sha256):
        raise BundleError("bundle_denied")
    graph = frozen["graph"]
    _fields(graph, "graph_id nodes edges node_count edge_count")
    if (graph["graph_id"] != ready["project"]["display_graph_id"]
            or len(canonical(graph)) > _MAX_GRAPH_BYTES
            or digest(graph) != ready["preparation"]["projection_sha256"]):
        raise BundleError("bundle_denied")
    _int(graph["node_count"], 1, _MAX_NODES)
    _int(graph["edge_count"], 0, _MAX_EDGES)
    if graph["node_count"] != len(graph["nodes"]) or graph["edge_count"] != len(graph["edges"]):
        raise BundleError()
    nodes = {}
    for node in graph["nodes"]:
        uid = _uuid(node["uuid"])
        if uid in nodes:
            raise BundleError()
        nodes[uid] = node
    actor_order = [actor["source_entity_uuid"] for actor in frozen["public"]["actors"]]
    actors = _ids(actor_order)
    included = set(actors)
    evidence = _admitted_evidence(ready)
    edges, seen = [], set()
    for edge in graph["edges"]:
        uid = _uuid(edge["uuid"])
        endpoints = {_uuid(edge["source_node_uuid"]), _uuid(edge["target_node_uuid"])}
        if uid in seen or not endpoints <= nodes.keys():
            raise BundleError()
        seen.add(uid)
        if endpoints & actors:
            if not _ids(edge["evidence_ids"]) <= evidence:
                raise BundleError()
            edges.append(_edge(edge))
            included.update(endpoints)
    return {"actors": actor_order,
            "nodes": [_node(nodes[uid], evidence, selected=uid in actors) for uid in sorted(included)],
            "edges": sorted(edges, key=lambda edge: edge["uuid"])}


def _indexes(payload, evidence):
    actors = _ids(payload["actors"])
    if not actors:
        raise BundleError()
    nodes, edges = payload["nodes"], payload["edges"]
    if (type(nodes) is not list or not 1 <= len(nodes) <= _MAX_NODES
            or type(edges) is not list or len(edges) > _MAX_EDGES):
        raise BundleError()
    by_id, incident = {}, {uid: {} for uid in actors}
    previous = ""
    for node in nodes:
        _fields(node, _NODE)
        uid = _uuid(node["uuid"])
        if uid <= previous:
            raise BundleError()
        previous = uid
        _text(node["name"], 1024, nonblank=True)
        _text(node["summary"], 32768)
        _labels(node["labels"])
        _sha(node["attributes_sha256"])
        _ids(node["episode_ids"])
        if not _ids(node["evidence_ids"]) <= evidence:
            raise BundleError()
        by_id[uid] = node

    included, previous = set(actors), ""
    for edge in edges:
        _fields(edge, _EDGE)
        uid = _uuid(edge["uuid"])
        endpoints = {_uuid(edge["source_node_uuid"]), _uuid(edge["target_node_uuid"])}
        if uid <= previous or not endpoints <= by_id.keys() or not endpoints & actors:
            raise BundleError()
        previous = uid
        _text(edge["name"], 1024)
        _text(edge["fact"], 32768)
        _sha(edge["attributes_sha256"])
        _ids(edge["episode_ids"])
        if not _ids(edge["evidence_ids"]) <= evidence:
            raise BundleError()
        included.update(endpoints)
        for actor in endpoints & actors:
            incident[actor][uid] = {key: edge[key] for key in ("fact", "episode_ids", "evidence_ids")}
    if by_id.keys() != included:
        raise BundleError()
    return by_id, incident


def _match_material(payload, files, evidence):
    nodes, incident = _indexes(payload, evidence)
    config = decode(files["simulation_config.json"])
    grounding = decode(files["source_grounding.json"])
    actors = config["agent_configs"]
    if [actor["entity_uuid"] for actor in actors] != payload["actors"] or grounding.keys() != incident.keys():
        raise BundleError()
    linked = set()
    for actor in actors:
        uid = actor["entity_uuid"]
        node, support = nodes[uid], grounding[uid]
        entity_type = next((label for label in node["labels"] if label not in {"Entity", "Node"}), None)
        if (node["name"] != actor["entity_name"] or entity_type != actor["entity_type"]
                or node["attributes_sha256"] != _attributes_sha256(support["attributes"])
                or any(node[key] != support[key] for key in ("labels", "summary", "episode_ids", "evidence_ids"))):
            raise BundleError()
        expected = incident[uid]
        actual = {fact["edge_uuid"]: {key: fact[key] for key in ("fact", "episode_ids", "evidence_ids")}
                  for fact in support["facts"]}
        if len(actual) != len(support["facts"]) or actual != expected:
            raise BundleError()
        linked.update(node["evidence_ids"])
        for fact in expected.values():
            linked.update(fact["evidence_ids"])
    if any(not any(passage["evidence_id"] in linked for passage in source["passages"])
           for source in payload["sources"]):
        raise BundleError()


def _verify(raw, proof_sha256, ready, files, material_sha256):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_PROOF_BYTES:
        raise BundleError()
    _digest(proof_sha256, raw)
    value = decode(raw)
    _fields(value, "schema_version kind payload payload_sha256")
    _int(value["schema_version"], VERSION, VERSION)
    if value["kind"] != KIND or canonical(value) != raw:
        raise BundleError()
    payload = value["payload"]
    _fields(payload, "scope material_sha256 project preparation preparation_artifact_sha256 sources actors nodes edges")
    _digest(value["payload_sha256"], canonical(payload))
    bound = _bindings(ready, material_sha256)
    if canonical({key: payload[key] for key in bound}) != canonical(bound):
        raise BundleError()
    _match_material(payload, files, _admitted_evidence(ready))
    return payload


def verify_ready_graph_transfer(raw, expected_sha256, *, material, material_sha256):
    """Verify an exact trusted proof pin and its binding to exact READY material.

    Grounding binds selected incident facts but does not itself carry their
    direction. The separately trusted proof pin is mandatory for topology.
    """
    try:
        _sha(expected_sha256)
        if type(raw) is not bytes or len(raw) > MAX_PROOF_BYTES:
            raise BundleError()
        ready, files = verify_ready_material(material, material_sha256)
        checked = _verify(raw, expected_sha256, ready, files, material_sha256)
        # The exact material digest already pins this marker. Do not add it
        # to the raw graph payload or infer it from any graph row.
        if "source_context" in ready:
            checked["source_context"] = ready["source_context"]
        return checked
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError, OverflowError):
        raise BundleError() from None


def export_ready_graph_transfer(preparations, projects, sources, bindings, *, principal, project_id,
                                revision, operation_id, plan_sha256, artifact_sha256,
                                material, material_sha256):
    """Export the complete directed incidence of an owned, generated READY plan."""
    try:
        authorized, authority = _ready_export_inputs(
            preparations, projects, sources, bindings, principal=principal, project_id=project_id,
            revision=revision, operation_id=operation_id, plan_sha256=plan_sha256, artifact_sha256=artifact_sha256,
        )
        ready, files = verify_ready_material(material, material_sha256)
        if canonical(ready) != canonical(authorized):
            raise BundleError("bundle_denied")
        payload = {**_bindings(ready, material_sha256), **_directed_slice(authority[1], ready)}
        raw = canonical({"schema_version": VERSION, "kind": KIND, "payload": payload,
                         "payload_sha256": hashlib.sha256(canonical(payload)).hexdigest()})
        _verify(raw, hashlib.sha256(raw).hexdigest(), ready, files, material_sha256)
        _recheck_ready_export(preparations, projects, bindings, authorized, authority)
        return raw
    except BundleError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError, OverflowError):
        raise BundleError("bundle_denied") from None
