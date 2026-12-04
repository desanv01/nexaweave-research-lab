"""Trusted cold portable READY publication with one source graph fence."""

from contextlib import nullcontext
from pathlib import Path
from time import monotonic
from uuid import UUID

import psycopg

from nexaweave_execution.preparation_contracts import (
    PreparationAuthorityError, document_envelope, selected_document_envelope, validate_preparation_sources,
)
from nexaweave_execution.preparation_store import transaction
from nexaweave_knowledge.contracts import KnowledgeScope
from nexaweave_knowledge.operations import (
    Busy, Conflict as ScopeConflict, Ledger, LedgerError, NotFound as ScopeNotFound, Tombstoned,
)
from nexaweave_storage import ProjectStore, SourceStore
from nexaweave_storage.portable_ready_bundle import MAX_FILE_BYTES
from nexaweave_storage.portable_ready_material import verify_ready_material
from nexaweave_storage.portable_ready_projection import TargetReadyProjection, project_ready_material
from nexaweave_storage.research_bundle import decode
from nexaweave_storage.research_import import ImportPlan, MAX_PROVENANCE_BYTES, verify_persisted_retained_lineage
from nexaweave_storage.store import Conflict, NotFound, StorageError

from .durable_preparation_host import DurablePreparationHost, validate_graph
from .knowledge_reader import KnowledgeReadError
from .portable_ready_graph import QualifiedReadyGraph, qualify_portable_ready_graph
from .preparation_client import PreparationError, digest, encoded, sha, validate_payload


def _verified_projection(transfer, transfer_sha256, projection):
    if (type(projection) is not TargetReadyProjection or type(projection.files) is not tuple
            or not 4 <= len(projection.files) <= 5
            or type(projection._provenance_json) is not bytes
            or not 0 < len(projection._provenance_json) <= MAX_PROVENANCE_BYTES
            or type(projection._receipt_json) is not bytes
            or not 0 < len(projection._receipt_json) <= MAX_PROVENANCE_BYTES):
        raise PreparationError('invalid_request')
    if any(type(file) is not tuple or len(file) != 2 or type(file[0]) is not str
           or type(file[1]) is not bytes or not 0 < len(file[1]) <= MAX_FILE_BYTES
           for file in projection.files):
        raise PreparationError('invalid_request')
    ready, _ = verify_ready_material(transfer, transfer_sha256)
    provenance = projection.provenance
    source_context = ready.get('source_context')
    if (provenance.get('source_context') != source_context
            or provenance.get('schema_version') != (2 if source_context is not None else 1)
            or ('source_context' in provenance) != (source_context is not None)):
        raise PreparationError('conflict')
    target, origin = provenance['target'], ready['project']
    config = decode(dict(projection.files)['simulation_config.json'])
    scope_keys = ('workspace_id', 'project_id', 'revision', 'graph_id', 'display_graph_id')
    lineage = {
        **provenance['lineage'], 'retained_artifact_sha256': provenance['retained_artifact_sha256'],
        'origin_scope': {key: origin[key] for key in scope_keys},
        'target_scope': {key: target[key] for key in scope_keys},
        'retained_selectors': ready['sources'],
    }
    exact = project_ready_material(
        transfer, transfer_sha256, target=target, lineage=lineage,
        provider={'model': config['llm_model'], 'base_url': config['llm_base_url']},
    )
    if exact != projection:
        raise PreparationError('conflict')
    return ready, exact


def _owned_graph(host, check, deadline):
    settings = host.reader._settings
    if (settings.principal, settings.display_graph_id, settings.scope) != (
            host.principal, host.display_graph_id, host.scope_dto):
        raise PreparationError('conflict')
    with host.reader.parent_verification_session(deadline=deadline, tick=check):
        graph = validate_graph(host.reader.graph_data(host.display_graph_id), host.display_graph_id)
    check()
    return graph


def _projected_plan_request(provenance, config, source_revisions):
    options = dict(provenance['native_controls'], types=None, max_agents=len(config['agent_configs']),
                   simulation_requirement=config['simulation_requirement'])
    source_context = provenance.get('source_context')
    if source_context is not None:
        options['source_context'] = dict(source_context, sources=[
            dict(source_revision=source['source_revision'],
                 evidence_ids=[passage['evidence_id'] for passage in source['passages']])
            for source in provenance['sources']
        ])
    return validate_payload('plan', dict(
        schema_version=2, operation_id=provenance['target']['operation_id'], options=options,
        source_revision=source_revisions[0], source_revisions=source_revisions,
    ))


def _frozen_preparation(host, conn, plan, qualified, retained, graph, scope, check):
    projection = qualified.projection
    provenance = projection.provenance
    source_revisions = [revision for _, revision in retained.sources]
    if not source_revisions or qualified.graph_sha256 != digest(graph):
        raise PreparationError('conflict')
    config = decode(dict(projection.files)['simulation_config.json'])
    request = _projected_plan_request(provenance, config, source_revisions)
    selection = request['options'].get('source_context')
    snapshots = []
    for index, revision in enumerate(source_revisions):
        check()
        source = SourceStore._read_source(conn, host.principal, plan.target_project_id, UUID(revision))
        if str(source.source_revision) != revision or source.project_id != plan.target_project_id:
            raise PreparationError('conflict')
        if selection is None:
            snapshots.append(host._source_snapshot(source, check))
            continue
        selector = provenance['sources'][index]
        snapshot = host._selected_source_snapshot(source, selection['sources'][index]['evidence_ids'], check)
        actual = {key: snapshot[key] for key in ('source_revision', 'byte_length', 'codepoint_length')}
        actual['text_sha256'] = snapshot['source_sha256']
        actual['passages'] = [{key: value for key, value in passage.items() if key != 'excerpt'}
                              for passage in snapshot['passages']]
        if actual != selector:
            raise PreparationError('conflict')
        snapshots.append(snapshot)
    metadata = [
        {key: snapshot[key] for key in ('source_revision', 'source_name', 'source_sha256')}
        for snapshot in snapshots
    ]
    nodes = {node['uuid']: node for node in graph['nodes']}
    actors = []
    for actor in config['agent_configs']:
        check()
        node = nodes[actor['entity_uuid']]
        actors.append(dict(source_entity_uuid=node['uuid'], name=node['name'],
                           labels=[label for label in node['labels'] if label not in {'Entity', 'Node'}]))
    target = provenance['target']
    identity = dict(schema_version=2, display_graph_id=host.display_graph_id, scope=scope.model_dump(mode='json'),
                    project_revision=plan.expected_revision, operation_id=request['operation_id'],
                    source=metadata[0], sources=metadata, options=request['options'], actors=actors,
                    projection_sha256=qualified.graph_sha256)
    source_text = document_envelope(snapshots) if selection is None else selected_document_envelope(snapshots)
    frozen = dict(public=dict(identity, plan_sha256=digest(identity)), plan_identity=identity, request=request,
                  source_text=source_text, graph=graph, sources=snapshots)
    validate_preparation_sources(frozen, check)
    return frozen


def publish_portable_ready(host, *, transfer, transfer_sha256, import_plan, projection):
    """Publish a proven target READY row using the host's existing owner settings.

    The trusted caller supplies an exact transfer pin, a previously admitted
    retained ImportPlan and its deterministic target projection. The returned
    PreparationRecord is internal authority data for trusted callers.
    """
    return _publish_portable_ready(host, transfer=transfer, transfer_sha256=transfer_sha256,
                                   import_plan=import_plan, projection=projection)


def _require_restored_ready_reconstruction(host):
    require_capability = getattr(host.store, 'require_restored_ready_reconstruction', None)
    if not callable(require_capability):
        raise PreparationError('preparation_unavailable')
    require_capability()


def _publish_portable_ready(host, *, transfer, transfer_sha256, import_plan, projection,
                            reconstruction_sha256=None, verify_reconstruction=None):
    from .portable_ready_artifact_publication import publish_ready_artifacts

    if not isinstance(host, DurablePreparationHost) or type(import_plan) is not ImportPlan:
        raise PreparationError('invalid_request')
    deadline = monotonic() + 15
    check = host._source_check(deadline)
    try:
        store_options = {}
        if reconstruction_sha256 is not None:
            if not callable(verify_reconstruction):
                raise PreparationError('invalid_request')
            sha(reconstruction_sha256)
            store_options['reconstruction_sha256'] = reconstruction_sha256
        elif verify_reconstruction is not None:
            raise PreparationError('invalid_request')
        ready, projection = _verified_projection(transfer, transfer_sha256, projection)
        source_context = ready.get('source_context')
        if source_context is not None and reconstruction_sha256 is None:
            raise PreparationError('conflict')
        if reconstruction_sha256 is not None:
            config = decode(dict(projection.files)['simulation_config.json'])
            if (config['llm_model'], config['llm_base_url']) != (host.model_name, host.base_url):
                raise PreparationError('conflict')
        provenance = projection.provenance
        target = provenance['target']
        scope = KnowledgeScope.model_validate_json(encoded(host.scope_dto))
        operation = UUID(target['operation_id'])
        if (scope.layer.value != 'source' or scope.run_id is not None or scope.branch_id is not None
                or import_plan.principal != host.principal or import_plan.target_project_id != scope.project_id
                or import_plan.artifact_sha256 != provenance['retained_artifact_sha256']
                or target['workspace_id'] != str(scope.workspace_id) or target['project_id'] != str(scope.project_id)
                or target['graph_id'] != str(scope.graph_id) or target['display_graph_id'] != host.display_graph_id
                or target['revision'] != import_plan.expected_revision):
            raise PreparationError('conflict')

        check()
        if reconstruction_sha256 is not None:
            _require_restored_ready_reconstruction(host)
        connect = host.store._connect
        connection = connect()

        def lend():
            return nullcontext(connection)

        # The ledger owns this session and releases its shared advisory lock
        # only after the publication transaction on that same session commits.
        with Ledger(lambda: connection).read_scope(scope):
            if verify_reconstruction is not None:
                verified_binding = verify_reconstruction()
                check()
            with transaction(lend) as conn:
                binding = host.bindings.resolve_for_write(conn, host.principal, host.display_graph_id, scope)
                if verify_reconstruction is not None and verified_binding != binding:
                    raise PreparationError('conflict')
            # The graph reader takes its own read admission per page. Finish
            # its read before the publication transaction takes row locks.
            graph = _owned_graph(host, check, deadline)
            with transaction(lend) as conn:
                check()
                if host.bindings.resolve_for_write(conn, host.principal, host.display_graph_id, scope) != binding:
                    raise PreparationError('conflict')
                host.store._lock_operation(conn, operation)
                retained = verify_persisted_retained_lineage(
                    conn, import_plan, ready_project=ready['project'], ready_sources=ready['sources'],
                    source_context=source_context,
                )
                projects = ProjectStore(lend)
                project = projects.get(host.principal, import_plan.target_project_id)
                qualified = qualify_portable_ready_graph(
                    projection, retained=retained, principal=host.principal, project=project,
                    binding=binding, graph=graph,
                )
                if type(qualified) is not QualifiedReadyGraph:
                    raise PreparationError('conflict')
                frozen = _frozen_preparation(host, conn, import_plan, qualified, retained, graph, scope, check)
                replay = conn.execute(
                    'SELECT 1 FROM mf_preparation.restored_ready WHERE operation_id=%s',
                    (operation,),
                ).fetchone() is not None
                row = host.store.publish_restored_ready(
                    conn, import_plan=import_plan, ready=ready, transfer_sha256=transfer_sha256,
                    projection=qualified.projection, frozen=frozen, **store_options,
                )
                if (row.state != 'ready' or row.stage != 'ready' or row.completed != 100
                        or row.model_calls_started is not False or row.attempt_id is not None
                        or row.budget_attempt_id is not None or row.receipt != qualified.projection.receipt
                        or row.plan_sha256 != frozen['public']['plan_sha256']):
                    raise PreparationError('preparation_uncertain')

                def verify(root):
                    check()
                    if not isinstance(root, Path):
                        raise PreparationError('preparation_failed')
                    receipt = host._artifacts(row, root)
                    if receipt != row.receipt:
                        raise PreparationError('conflict')
                    check()
                    return receipt

                check()
                receipt = publish_ready_artifacts(host.root, qualified.projection, verify=verify, check=check, replay=replay)
                if (receipt != row.receipt
                        or host.bindings.resolve_for_write(conn, host.principal, host.display_graph_id, scope) != binding
                        or projects.get(host.principal, import_plan.target_project_id) != project):
                    raise PreparationError('conflict')
                check()
        return row
    except PreparationError:
        raise
    except PreparationAuthorityError as error:
        raise PreparationError(error.code) from None
    except Busy:
        raise PreparationError('busy') from None
    except (NotFound, ScopeNotFound):
        raise PreparationError('not_found') from None
    except Tombstoned:
        raise PreparationError('tombstoned') from None
    except ScopeConflict:
        raise PreparationError('conflict') from None
    except (KnowledgeReadError, LedgerError, StorageError):
        raise PreparationError('preparation_unavailable') from None
    except (Conflict, ValueError, KeyError, TypeError, UnicodeError, OverflowError, RecursionError):
        raise PreparationError('conflict') from None
    except (OSError, psycopg.Error):
        raise PreparationError('preparation_unavailable') from None
