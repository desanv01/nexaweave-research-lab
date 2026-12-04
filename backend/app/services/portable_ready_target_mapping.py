"""Derive and verify portable READY mappings against an owned target read."""

from dataclasses import dataclass
from uuid import NAMESPACE_URL, uuid5

from nexaweave_storage.portable_ready_bundle import _sha
from nexaweave_storage.portable_ready_graph_transfer import _attributes_sha256, verify_ready_graph_transfer
from nexaweave_storage.portable_ready_projection import _rebind_sources
from nexaweave_storage.research_bundle import BundleError
from nexaweave_storage.research_import import VerifiedRetainedLineage, _match_ready_sources, remap_id
from nexaweave_storage.validation import uuid_value

from .durable_preparation_host import validate_graph
from .portable_ready_graph import _same_ids, _validate_retained, _validate_target
from .preparation_client import PreparationError

_SCOPE = ('workspace_id', 'project_id', 'revision', 'graph_id', 'display_graph_id')
_KINDS = {'node', 'edge', 'episode'}


@dataclass(frozen=True)
class VerifiedTargetGraphMapping:
    lineage: dict
    nodes: tuple[tuple[str, str], ...]
    episodes: tuple[tuple[str, str], ...]


def target_graph_uuid(kind, original_id, *, target_graph_id, proof_sha256):
    """Stable UUID contract for a trusted rehydrator with an exact proof pin."""
    if type(kind) is not str or kind not in _KINDS:
        raise BundleError()
    _sha(proof_sha256)
    try:
        graph, original = uuid_value(target_graph_id), uuid_value(original_id)
    except ValueError:
        raise BundleError() from None
    return str(uuid5(NAMESPACE_URL, f'nexaweave:portable-ready-target:v1:{graph}:{proof_sha256}:{kind}:{original}'))


def _verify_refs(original, actual, episodes, evidence):
    if (not _same_ids([episodes[uid] for uid in original['episode_ids']], actual['episodes'])
            or not _same_ids([evidence[uid] for uid in original['evidence_ids']], actual['evidence_ids'])
            or _attributes_sha256(actual['attributes']) != original['attributes_sha256']):
        raise BundleError()


def _check_readback(graph, proof, nodes, edges, episodes, evidence, display):
    graph = validate_graph(graph, display)
    by_node = {row['uuid']: row for row in graph['nodes']}
    by_edge = {row['uuid']: row for row in graph['edges']}
    selected = {nodes[uid] for uid in proof['actors']}
    if (set(edges.values()) & by_node.keys() or set(nodes.values()) & by_edge.keys()
            or set(episodes.values()) & (by_node.keys() | by_edge.keys())):
        raise BundleError()

    actual_incident = {edge['uuid'] for edge in graph['edges']
                       if edge['source_node_uuid'] in selected or edge['target_node_uuid'] in selected}
    if actual_incident != set(edges.values()):
        raise BundleError()
    for original in proof['nodes']:
        actual = by_node[nodes[original['uuid']]]
        if (actual['name'] != original['name'] or actual['summary'] != original['summary']
                or not _same_ids(actual['labels'], original['labels'])):
            raise BundleError()
        _verify_refs(original, actual, episodes, evidence)
    for original in proof['edges']:
        actual = by_edge[edges[original['uuid']]]
        if (actual['source_node_uuid'] != nodes[original['source_node_uuid']]
                or actual['target_node_uuid'] != nodes[original['target_node_uuid']]
                or actual['name'] != original['name'] or actual['fact'] != original['fact']):
            raise BundleError()
        _verify_refs(original, actual, episodes, evidence)


def _map_target_graph(checked, proof_sha256, target, operation_id, retained_pin, sources, evidence):
    operation = str(uuid_value(operation_id))
    origin = checked['project']
    target_ids = {target[key] for key in ('workspace_id', 'project_id', 'graph_id')} | {operation}
    if (len(target_ids) != 4
            or any(target[key] == origin[key] for key in _SCOPE if key != 'revision')
            or operation == checked['preparation']['operation_id']):
        raise BundleError()

    def derive(kind, originals):
        return {uid: target_graph_uuid(kind, uid, target_graph_id=target['graph_id'],
                                       proof_sha256=proof_sha256) for uid in sorted(originals)}

    nodes = derive('node', {row['uuid'] for row in checked['nodes']})
    edges = derive('edge', {row['uuid'] for row in checked['edges']})
    selected = set(checked['actors'])
    projection_episodes = {uid for row in checked['nodes'] if row['uuid'] in selected
                           for uid in row['episode_ids']}
    projection_episodes.update(uid for row in checked['edges'] for uid in row['episode_ids'])
    all_episodes = projection_episodes | {uid for row in checked['nodes'] for uid in row['episode_ids']}
    episodes = derive('episode', all_episodes)
    _sha(retained_pin)
    for kind, mapping in (('source', sources), ('passage', evidence)):
        if any(str(remap_id(target['project_id'], kind, retained_pin, key)) != value
               for key, value in mapping.items()):
            raise BundleError()
    old_ids = {origin[key] for key in ('workspace_id', 'project_id', 'graph_id')}
    old_ids.add(checked['preparation']['operation_id'])
    old_ids.update(nodes, edges, episodes, sources, evidence)
    destinations = [*nodes.values(), *edges.values(), *episodes.values(), *sources.values(), *evidence.values()]
    if (target_ids & old_ids or len(destinations) != len(set(destinations))
            or set(destinations) & (target_ids | old_ids)):
        raise BundleError()

    lineage = {
        'origin_scope': {key: origin[key] for key in _SCOPE}, 'target_scope': target,
        'retained_artifact_sha256': retained_pin, 'retained_selectors': checked['sources'],
        'graph': {origin['graph_id']: target['graph_id']}, 'sources': sources, 'evidence': evidence,
        'entities': {uid: nodes[uid] for uid in checked['actors']}, 'edges': edges,
        'episodes': {uid: episodes[uid] for uid in sorted(projection_episodes)},
    }
    return VerifiedTargetGraphMapping(lineage, tuple(nodes.items()), tuple(episodes.items()))


def _expected_target_mapping(checked, proof_sha256, plan, target, operation_id):
    """Derive candidate IDs from admitted bytes, without asserting persisted lineage."""
    selected = _match_ready_sources(plan.payload, checked['project'], checked['sources'],
                                    source_context=checked.get('source_context'))
    retained_pin = plan.artifact_sha256
    sources = {uid: str(remap_id(plan.target_project_id, 'source', retained_pin, uid)) for uid, _ in selected}
    evidence = {uid: str(remap_id(plan.target_project_id, 'passage', retained_pin, uid))
                for _, passages in selected for uid in passages}
    return _map_target_graph(checked, proof_sha256, target, operation_id, retained_pin, sources, evidence)


def _derive_target_mapping(checked, proof_sha256, retained, principal, project, binding,
                           operation_id, expected_revision):
    if type(retained) is not VerifiedRetainedLineage:
        raise BundleError()
    scope = binding.scope.model_dump(mode='json')
    target = dict(workspace_id=str(project.workspace_id), project_id=str(project.project_id),
                  revision=expected_revision, graph_id=scope['graph_id'],
                  display_graph_id=binding.display_graph_id)
    _validate_target(target, principal, project, binding)
    retained_pin = retained.receipt.artifact_sha256
    mapped = _map_target_graph(checked, proof_sha256, target, operation_id, retained_pin,
                               dict(retained.sources), dict(retained.evidence))
    source_context = checked.get('source_context')
    provenance = {
        'origin': {'project': checked['project']}, 'target': target, 'lineage': mapped.lineage,
        'retained_artifact_sha256': retained_pin,
        'sources': _rebind_sources(checked['sources'], mapped.lineage, source_context=source_context),
    }
    if source_context is not None:
        provenance['source_context'] = source_context
    _validate_retained(provenance, retained, project)
    return mapped


def verify_target_ready_mapping(proof, proof_sha256, *, material, material_sha256, retained,
                                principal, project, binding, operation_id, expected_revision, graph):
    """Verify a complete, bounded graph read under the caller's live source fence.

    Project, binding and retained lineage must come from the same current
    target authority. Keep that authority through projection and publication.
    The graph DTO's display ID alone cannot prove custody.
    """
    try:
        checked = verify_ready_graph_transfer(proof, proof_sha256, material=material,
                                              material_sha256=material_sha256)
        mapping = _derive_target_mapping(checked, proof_sha256, retained, principal, project, binding,
                                         operation_id, expected_revision)
        _check_readback(graph, checked, dict(mapping.nodes), mapping.lineage['edges'], dict(mapping.episodes),
                        mapping.lineage['evidence'], binding.display_graph_id)
        return mapping
    except (PreparationError, ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
        raise BundleError('bundle_denied') from None
