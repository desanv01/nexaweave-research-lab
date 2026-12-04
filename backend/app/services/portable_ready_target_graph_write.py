"""Restore an exact portable READY graph under the owned target scope fence."""

from contextlib import nullcontext
from datetime import datetime, timezone
from hashlib import sha256
from time import monotonic

from neo4j.exceptions import DriverError, Neo4jError
from nexaweave_knowledge.bindings import BindingRecord, ScopeBindingStore
from nexaweave_knowledge.graph_reads import RESTORED_LABEL_ORDER_TAG, _clean_attributes
from nexaweave_knowledge.operations import Busy, Ledger, LedgerError, _read_lock_key, _transaction, _validated_scope
from nexaweave_storage import ProjectStore
from nexaweave_storage.portable_ready_graph_transfer import verify_ready_graph_transfer
from nexaweave_storage.research_bundle import BundleError, canonical
from nexaweave_storage.research_import import ImportPlan, verify_persisted_retained_lineage
from nexaweave_storage.store import Conflict, NotFound, StorageError
from nexaweave_storage.validation import uuid_value

from .knowledge_reader import KnowledgeReadError
from .portable_ready_target_mapping import _check_readback, _derive_target_mapping
from .preparation_client import PreparationError, labels as validate_labels

_CLOCKS = ('created_at', 'valid_at', 'invalid_at', 'expired_at')
_CREATE = (
    """UNWIND $rows AS row
       CREATE (n:Entity)
       SET n = row.properties SET n:$(row.labels)
       RETURN count(n) AS written""",
    """UNWIND $rows AS row
       CREATE (n:Episodic) SET n = row.properties
       RETURN count(n) AS written""",
    """UNWIND $rows AS row
       CREATE (n:MiroFishIngest) SET n = row.properties
       RETURN count(n) AS written""",
    """UNWIND $rows AS row
       MATCH (a:Episodic {uuid:row.source, group_id:$group_id}),
             (b:Entity {uuid:row.target, group_id:$group_id})
       CREATE (a)-[r:MENTIONS]->(b) SET r = row.properties
       RETURN count(r) AS written""",
    """UNWIND $rows AS row
       MATCH (a:Entity {uuid:row.source, group_id:$group_id}),
             (b:Entity {uuid:row.target, group_id:$group_id})
       CREATE (a)-[r:RELATES_TO]->(b) SET r = row.properties
       RETURN count(r) AS written""",
)
_READ_NODES = """
MATCH (n) WHERE n.group_id = $group_id OR n.uuid IN $ids
RETURN labels(n) AS labels, properties(n) AS properties LIMIT $limit
"""
_READ_EDGES = """
MATCH (a)-[r]->(b)
WHERE a.group_id = $group_id OR b.group_id = $group_id OR r.group_id = $group_id
   OR r.uuid IN $ids
RETURN type(r) AS kind, a.uuid AS source, b.uuid AS target,
       properties(r) AS properties LIMIT $limit
"""


def _instant(value):
    if value is None:
        return None
    clock = datetime.fromisoformat(value)
    if clock.utcoffset() is None:
        raise BundleError()
    return clock.astimezone(timezone.utc)


def _check_property_values(properties):
    for value in properties.values():
        items = value if type(value) is list else [value]
        if items and (type(items[0]) not in (bool, int, float, str)
                      or any(type(item) is not type(items[0]) for item in items)
                      or any(type(item) is int and not -(2**63) <= item < 2**63 for item in items)):
            raise BundleError()


def _properties(uuid, group_id, fields, clocks, attributes):
    if _clean_attributes(attributes) != attributes:
        raise BundleError()
    _check_property_values(attributes)
    return {**attributes, 'uuid': uuid, 'group_id': group_id, **fields,
            **{key: _instant(clocks[key]) for key in _CLOCKS if key in clocks}}


def _episode_properties(row, source, episode_id, lineage, group_id, identity):
    selector = row['selector']
    revision = source['source_revision']
    if row['source_revision'] != revision or selector['source_revision'] != revision:
        raise BundleError()
    source_passages = source['passages']
    if selector['kind'] == 'whole':
        content = source['text']
        admitted = [passage['evidence_id'] for passage in source_passages]
    elif selector['kind'] == 'passage':
        passage, = (item for item in source_passages if item['evidence_id'] == selector['evidence_id'])
        if any(selector[key] != passage[key] for key in ('start', 'end', 'excerpt_sha256')):
            raise BundleError()
        content = passage['excerpt']
        if content != source['text'][passage['start']:passage['end']]:
            raise BundleError()
        admitted = [passage['evidence_id']]
    else:
        raise BundleError()
    if (row['evidence_ids'] != admitted
            or sha256(content.encode('utf-8')).hexdigest() != row['content_sha256']):
        raise BundleError()
    evidence_ids = [lineage['evidence'][item] for item in admitted]
    body = dict(uuid=episode_id, group_id=group_id, name=row['name'], source=row['source_id'],
                content=content, source_description=row['content_sha256'],
                created_at=_instant(row['created_at']), valid_at=_instant(row['valid_at']))
    fingerprint = sha256(canonical({'authority': identity, 'origin': row, 'episode_id': episode_id,
                                    'evidence_ids': evidence_ids})).hexdigest()
    marker = dict(uuid=episode_id, group_id=group_id, status='complete',
                  sha256=row['content_sha256'], fingerprint=fingerprint, evidence_ids=evidence_ids,
                  asserted_valid_at=_instant(row['asserted_valid_at']), restore_sha256=identity,
                  origin_fingerprint=row['fingerprint'], source_revision=lineage['sources'][revision])
    return body, marker


def _rows_for_target(directed, attributes, reconstruction, mapped, plan, group_id, identity):
    # Take content only from the admitted import plan. Live graph writes
    # additionally verify those bytes against the locked owned target rows.
    expected_sources = {row['source_revision']: row for row in plan.payload['sources']}
    episodes, markers = [], []
    episode_map = dict(mapped.episodes)
    origin_evidence = {}
    episode_edges = {uuid: [] for uuid in episode_map.values()}
    for row in reconstruction['episodes']:
        source = expected_sources[row['selector']['source_revision']]
        body, marker = _episode_properties(row, source, episode_map[row['uuid']], mapped.lineage, group_id, identity)
        body['entity_edges'] = episode_edges[body['uuid']]
        episodes.append(dict(properties=body, labels=['Episodic']))
        markers.append(dict(properties=marker, labels=['MiroFishIngest']))
        origin_evidence[row['uuid']] = set(row['evidence_ids'])
    nodes, mentions, edges = [], [], []
    node_map, edge_map = dict(mapped.nodes), mapped.lineage['edges']
    for category in ('nodes', 'edges'):
        clocks = reconstruction['node_clocks' if category == 'nodes' else 'edge_clocks']
        for row, attr, clock in zip(directed[category], attributes[category], clocks, strict=True):
            if row['uuid'] != attr['uuid'] or row['uuid'] != clock['uuid'] or not row['episode_ids']:
                raise BundleError()
            if set().union(*(origin_evidence[uid] for uid in row['episode_ids'])) != set(row['evidence_ids']):
                raise BundleError()
            mapped_episodes = [episode_map[uid] for uid in row['episode_ids']]
            if category == 'nodes':
                labels = row['labels']
                if 'Entity' not in labels or {'Episodic', 'MiroFishIngest'} & set(labels):
                    raise BundleError()
                validate_labels([label for label in labels if label not in {'Entity', 'Node'}])
                node = node_map[row['uuid']]
                # The reserved labels property stays out of graph attributes.
                fields = {'name': row['name'], 'summary': row['summary'],
                          'labels': [RESTORED_LABEL_ORDER_TAG, *labels]}
                properties = _properties(node, group_id, fields, clock, attr['attributes'])
                nodes.append(dict(labels=labels, properties=properties))
                mentions.extend(dict(kind='MENTIONS', source=episode, target=node,
                                     properties={'group_id': group_id}) for episode in mapped_episodes)
            else:
                edge = edge_map[row['uuid']]
                properties = _properties(edge, group_id, {'name': row['name'], 'fact': row['fact'],
                                         'episodes': mapped_episodes}, clock, attr['attributes'])
                edges.append(dict(kind='RELATES_TO', source=node_map[row['source_node_uuid']],
                                  target=node_map[row['target_node_uuid']], properties=properties))
                for episode in mapped_episodes:
                    episode_edges[episode].append(edge)
    return nodes, episodes, markers, mentions, edges


def _normal_properties(values, clocks):
    result = {key: value for key, value in values.items() if value is not None}
    for key in clocks:
        value = result.get(key)
        if hasattr(value, 'to_native'):
            if value.nanosecond % 1000:
                raise BundleError()
            result[key] = value.to_native()
        if result.get(key) is not None:
            clock = result[key]
            if not isinstance(clock, datetime) or clock.utcoffset() is None:
                raise BundleError()
            result[key] = clock.astimezone(timezone.utc).isoformat()
    _check_property_values(result)
    return result


def _row_keys(rows):
    result = []
    for row in rows:
        content = dict(row)
        labels = content.get('labels', ())
        clocks = (*_CLOCKS, 'asserted_valid_at') if 'MiroFishIngest' in labels else _CLOCKS
        content['properties'] = _normal_properties(content['properties'], clocks)
        if 'labels' in content:
            content['labels'] = sorted(labels)
        result.append(canonical(content))
    return sorted(result)


def _target_row_keys(expected):
    nodes, episodes, markers, mentions, edges = expected
    return _row_keys(nodes + episodes + markers), _row_keys(mentions + edges)


def _preflight_target_rows(directed, attributes, reconstruction, mapped, plan, group_id, identity):
    """Exercise the exact writer's row and property framing without a driver."""
    _target_row_keys(_rows_for_target(directed, attributes, reconstruction, mapped, plan, group_id, identity))


def _graph_transaction(driver, group_id, expected, *, write, check_fence):
    nodes, episodes, markers, mentions, edges = expected
    all_nodes, all_edges = nodes + episodes + markers, mentions + edges
    ids = [row['properties']['uuid'] for row in nodes + episodes + edges]
    expected_keys = _target_row_keys(expected)
    with driver.session() as session, session.begin_transaction(timeout=5) as tx:
        def readback():
            return (_row_keys(tx.run(_READ_NODES, group_id=group_id, ids=ids, limit=len(all_nodes) + 1)),
                    _row_keys(tx.run(_READ_EDGES, group_id=group_id, ids=ids, limit=len(all_edges) + 1)))

        actual = readback()
        if actual != expected_keys:
            if not write or any(actual):
                raise BundleError('bundle_denied')
            for query, rows in zip(_CREATE, expected, strict=True):
                if rows:
                    result = tx.run(query, group_id=group_id, rows=rows).single(strict=True)
                    if result['written'] != len(rows):
                        raise BundleError()
            if readback() != expected_keys:
                raise BundleError('bundle_denied')
        check_fence()
        tx.commit()


def _verified_artifacts(reconstruction, reconstruction_sha256, *, proof, proof_sha256, material,
                        material_sha256, attributes, attributes_sha256):
    # Imported here so the standalone mapping remains usable independently.
    from nexaweave_storage.portable_ready_graph_rehydration import (
        verify_ready_graph_attributes, verify_ready_graph_reconstruction,
    )

    inputs = dict(proof=proof, proof_sha256=proof_sha256, material=material, material_sha256=material_sha256)
    rebuilt = verify_ready_graph_reconstruction(
        reconstruction, reconstruction_sha256, attributes=attributes, attributes_sha256=attributes_sha256, **inputs)
    directed = verify_ready_graph_transfer(proof, proof_sha256, material=material, material_sha256=material_sha256)
    attribute_rows = verify_ready_graph_attributes(attributes, attributes_sha256, **inputs)
    return directed, attribute_rows, rebuilt


def _restore_target(connect, driver, *, binding, import_plan, operation_id, reconstruction, reconstruction_sha256,
                    proof, proof_sha256, material, material_sha256, attributes, attributes_sha256, reader):
    try:
        if (type(binding) is not BindingRecord or type(import_plan) is not ImportPlan
                or binding.principal != import_plan.principal or binding.scope.project_id != import_plan.target_project_id
                or binding.scope.layer.value != 'source' or binding.scope.run_id is not None
                or binding.scope.branch_id is not None):
            raise BundleError('bundle_denied')
        scope, principal, display = _validated_scope(binding.scope), binding.principal, binding.display_graph_id
        operation = str(uuid_value(operation_id))
        checked, attribute_rows, rebuilt = _verified_artifacts(
            reconstruction, reconstruction_sha256, proof=proof, proof_sha256=proof_sha256, material=material,
            material_sha256=material_sha256, attributes=attributes, attributes_sha256=attributes_sha256)
        ledger = Ledger(connect)
        with (ledger.read_scope(scope) if reader is not None else nullcontext()):
            graph = None
            if reader is not None:
                with reader.parent_verification_session(deadline=monotonic() + 15):
                    graph = reader.graph_data(display)
            with _transaction(connect) as conn:
                if reader is None:
                    if conn.execute('SELECT pg_try_advisory_xact_lock(%s)',
                                    (_read_lock_key(scope.group_id),)).fetchone() != (True,):
                        raise Busy('knowledge scope read admission busy')
                    ledger._scope(conn, scope)
                    if ledger._admission(conn, scope) is not None:
                        raise Busy('knowledge scope write admission busy')
                bindings = ScopeBindingStore(connect)
                if bindings.resolve_for_write(conn, principal, display, scope) != binding:
                    raise BundleError('bundle_denied')
                retained = verify_persisted_retained_lineage(
                    conn, import_plan, ready_project=checked['project'], ready_sources=checked['sources'],
                    source_context=checked.get('source_context'))
                project = ProjectStore(lambda: nullcontext(conn)).get(principal, scope.project_id)
                mapped = _derive_target_mapping(checked, proof_sha256, retained, principal, project, binding,
                                                operation, import_plan.expected_revision)
                identity = sha256(canonical({'kind': 'portable_ready_target_graph_v1', 'operation_id': operation,
                    'principal': principal, 'target': mapped.lineage['target_scope'],
                    'reconstruction_sha256': reconstruction_sha256,
                    'retained_provenance_sha256': retained.receipt.provenance_sha256})).hexdigest()
                expected = _rows_for_target(checked, attribute_rows, rebuilt, mapped, import_plan,
                                            scope.group_id, identity)
                def check_fence():
                    if conn.execute('SELECT 1').fetchone() != (1,):
                        raise BundleError('bundle_denied')

                _graph_transaction(driver, scope.group_id, expected, write=reader is None, check_fence=check_fence)
                if reader is not None:
                    node_ids = dict(mapped.nodes)
                    _check_readback(graph, checked, node_ids, mapped.lineage['edges'], dict(mapped.episodes),
                                    mapped.lineage['evidence'], display)
                    nodes_by_id = {row['uuid']: row for row in graph['nodes']}
                    if any(nodes_by_id[node_ids[node['uuid']]]['labels'] != node['labels'] for node in checked['nodes']):
                        raise BundleError('bundle_denied')
                    for category, clocks, mapping in (('nodes', rebuilt['node_clocks'], node_ids),
                            ('edges', rebuilt['edge_clocks'], mapped.lineage['edges'])):
                        observed = {row['uuid']: row for row in graph[category]}
                        if (set(observed) != set(mapping.values()) or any(
                                _instant(observed[mapping[row['uuid']]][key]) != _instant(row[key])
                                for row in clocks for key in _CLOCKS if key in row)):
                            raise BundleError('bundle_denied')
            return mapped
    except BundleError:
        raise
    except (DriverError, Neo4jError, LedgerError, Conflict, NotFound, StorageError, KnowledgeReadError, PreparationError,
            ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
        raise BundleError('bundle_denied') from None


def write_target_ready_graph(connect, driver, **inputs):
    """Commit an exact fresh or replayed graph under the exclusive target fence."""
    return _restore_target(connect, driver, reader=None, **inputs)


def verify_restored_target_graph(connect, driver, *, reader, **inputs):
    """Reverify exact graph and marker data using a protected bound reader.

    A publishing caller can hold its own outer shared scope fence across
    this read and publication. Run this before taking publication row locks.
    """
    settings, binding = getattr(reader, '_settings', None), inputs.get('binding')
    if (settings is None or type(binding) is not BindingRecord or settings.principal != binding.principal
            or settings.display_graph_id != binding.display_graph_id
            or settings.scope != binding.scope.model_dump(mode='json')):
        raise BundleError('bundle_denied')
    return _restore_target(connect, driver, reader=reader, **inputs)
