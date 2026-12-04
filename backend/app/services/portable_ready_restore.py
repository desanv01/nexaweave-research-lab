"""Trusted operator restore for one owned, source-layer portable READY graph."""

from hashlib import sha256
from time import monotonic
from uuid import NAMESPACE_URL, UUID, uuid5

import psycopg

from nexaweave_execution.preparation_contracts import PreparationAuthorityError, selected_document_envelope
from nexaweave_execution.preparation_store import transaction
from nexaweave_knowledge.contracts import KnowledgeScope
from nexaweave_knowledge.operations import (
    Busy, Conflict as ScopeConflict, Ledger, LedgerError, NotFound as ScopeNotFound, Tombstoned,
)
from nexaweave_storage.portable_ready_material import _provider_labels, verify_ready_material
from nexaweave_storage.portable_ready_projection import project_ready_material
from nexaweave_storage.research_bundle import canonical, decode
from nexaweave_storage.research_import import (
    ResearchImportStore, _lock_owned_project, _match_ready_sources, prepare_import, verify_persisted_retained_lineage,
)
from nexaweave_storage.store import Conflict, NotFound, StorageError
from nexaweave_storage.validation import uuid_value

from .durable_preparation_host import DurablePreparationHost
from .portable_ready_publication import (
    _projected_plan_request, _publish_portable_ready, _require_restored_ready_reconstruction,
)
from .portable_ready_target_graph_write import (
    _preflight_target_rows, _verified_artifacts, verify_restored_target_graph, write_target_ready_graph,
)
from .portable_ready_target_mapping import _expected_target_mapping
from .preparation_client import PreparationError, encoded, sha


def _operation_identity(principal, display_graph_id, target_scope, expected_revision, **pins):
    for pin in pins.values():
        sha(pin)
    return canonical(dict(principal=principal, display_graph_id=display_graph_id, scope=target_scope,
                          expected_revision=expected_revision, **pins))


def _operation_id(identity):
    return uuid5(NAMESPACE_URL, 'nexaweave:portable-ready-restore:v2:' + identity.decode('utf-8'))


def portable_ready_restore_operation_id(*, principal, display_graph_id, target_scope, expected_revision,
                                        retained_sha256, material_sha256, proof_sha256, attributes_sha256,
                                        reconstruction_sha256):
    """Bind the explicit retry ID even when only retained import has committed."""
    return _operation_id(_operation_identity(
        principal, display_graph_id, target_scope, expected_revision,
        retained_sha256=retained_sha256, material_sha256=material_sha256, proof_sha256=proof_sha256,
        attributes_sha256=attributes_sha256, reconstruction_sha256=reconstruction_sha256,
    ))


def _check_existing_operation(conn, host, plan, operation, material_sha256):
    host.store._lock_operation(conn, operation)
    if conn.execute(
        'SELECT 1 FROM mf_preparation.seed_pairs WHERE alternate_operation_id=%s', (operation,),
    ).fetchone() is not None:
        raise PreparationError('conflict')
    existing = conn.execute(
        'SELECT p.operation_id,p.principal,p.project_id,p.project_revision,p.display_graph_id,'
        'r.project_id,r.transfer_sha256,r.retained_artifact_sha256 '
        'FROM mf_preparation.plans p LEFT JOIN mf_preparation.restored_ready r ON r.operation_id=p.operation_id '
        'WHERE p.operation_id=%s OR (r.project_id=%s AND r.transfer_sha256=%s)',
        (operation, plan.target_project_id, material_sha256),
    ).fetchall()
    exact = (operation, plan.principal, plan.target_project_id, plan.expected_revision,
             host.display_graph_id, plan.target_project_id, material_sha256, plan.artifact_sha256)
    if existing and existing != [exact]:
        raise PreparationError('conflict')


def _admit_ready_restore_sources(plan, ready):
    source_context = ready.get('source_context')
    supported_versions = (2, 3) if source_context is None else (2, 3, 4)
    if plan.bundle_version not in supported_versions or len(ready['sources']) != 1:
        raise PreparationError('invalid_request')
    payload = plan.payload
    if plan.bundle_version == 4 and 'evidence_links' not in payload:
        raise PreparationError('invalid_request')
    _match_ready_sources(payload, ready['project'], ready['sources'], source_context=source_context)
    if source_context is None:
        return
    # Pins have already been matched. UUID remapping preserves the envelope size.
    retained = {source['source_revision']: source for source in payload['sources']}
    snapshots = []
    for selector in ready['sources']:
        revision = selector['source_revision']
        source = retained[revision]
        excerpts = {passage['evidence_id']: passage['excerpt'] for passage in source['passages']}
        snapshots.append(dict(
            source_revision=revision, source_name=source['name'], source_sha256=selector['text_sha256'],
            byte_length=selector['byte_length'], codepoint_length=selector['codepoint_length'],
            passages=[dict(passage, excerpt=excerpts[passage['evidence_id']]) for passage in selector['passages']],
        ))
    selected_document_envelope(snapshots)


def _preflight_ready_projection(material, material_sha256, target, provider, mapping):
    # A full-width UTC timestamp exercises the output limits before the import
    # clock exists. These bytes are discarded and never enter publication.
    projected = project_ready_material(
        material, material_sha256, target=dict(target, restored_at='2000-01-01T00:00:00.000001+00:00'),
        provider=provider, lineage=mapping.lineage,
    )
    config = decode(dict(projected.files)['simulation_config.json'])
    revisions = [mapping.lineage['sources'][source['source_revision']]
                 for source in mapping.lineage['retained_selectors']]
    _projected_plan_request(projected.provenance, config, revisions)


def restore_portable_ready(host, *, graph_driver, principal, display_graph_id, target_scope, expected_revision,
                           operation_id, retained, retained_sha256, material, material_sha256, proof, proof_sha256,
                           attributes, attributes_sha256, reconstruction, reconstruction_sha256):
    """Import retained sources, reconstruct the graph, and publish one cold READY row.

    The trusted operator supplies the host's admitted Neo4j driver and an exact
    operation ID computed with portable_ready_restore_operation_id. The store
    and graph commit independently, and exact same-identity replay reconciles
    either committed step. The resulting row does not dispatch or launch.
    """
    if (not isinstance(host, DurablePreparationHost) or not callable(getattr(graph_driver, 'session', None))
            or type(target_scope) is not dict or type(expected_revision) is not int
            or not 1 <= expected_revision <= 2_147_483_647):
        raise PreparationError('invalid_request')
    check = host._source_check(monotonic() + 30)
    try:
        scope = KnowledgeScope.model_validate_json(encoded(target_scope))
        scope_wire = scope.model_dump(mode='json')
        settings = host.reader._settings
        if (principal != host.principal or display_graph_id != host.display_graph_id
                or encoded(target_scope) != encoded(scope_wire) or scope_wire != host.scope_dto
                or scope.layer.value != 'source' or scope.run_id is not None or scope.branch_id is not None
                or (settings.principal, settings.display_graph_id, settings.scope)
                != (principal, display_graph_id, scope_wire)):
            raise PreparationError('conflict')
        if type(operation_id) not in (str, UUID):
            raise PreparationError('invalid_request')
        operation = uuid_value(operation_id)
        identity = _operation_identity(
            principal, display_graph_id, scope_wire, expected_revision,
            retained_sha256=retained_sha256, material_sha256=material_sha256,
            proof_sha256=proof_sha256, attributes_sha256=attributes_sha256,
            reconstruction_sha256=reconstruction_sha256,
        )
        if operation != _operation_id(identity):
            raise PreparationError('conflict')
        identity_sha256 = sha256(identity).hexdigest()
        provider = dict(model=host.model_name, base_url=host.base_url)
        if any(type(value) is not str or not value.strip() for value in provider.values()):
            raise PreparationError('invalid_request')
        _provider_labels(dict(llm_model=provider['model'], llm_base_url=provider['base_url']))

        # Validate and cross-bind every external artifact before opening a store.
        graph_artifacts = dict(material=material, material_sha256=material_sha256, proof=proof,
                               proof_sha256=proof_sha256, attributes=attributes, attributes_sha256=attributes_sha256)
        directed, attribute_rows, rebuilt = _verified_artifacts(
            reconstruction, reconstruction_sha256, **graph_artifacts)
        ready, _ = verify_ready_material(material, material_sha256)
        source_context = ready.get('source_context')
        if directed.get('source_context') != source_context:
            raise PreparationError('conflict')
        plan = prepare_import(retained, principal, scope.project_id, expected_revision, retained_sha256)
        _admit_ready_restore_sources(plan, ready)
        target_identity = {key: scope_wire[key] for key in ('workspace_id', 'project_id', 'graph_id')}
        target_identity.update(display_graph_id=display_graph_id, revision=expected_revision)
        expected = _expected_target_mapping(directed, proof_sha256, plan, target_identity, operation)
        _preflight_target_rows(directed, attribute_rows, rebuilt, expected, plan, scope.group_id, identity_sha256)
        target = dict(target_identity, operation_id=str(operation), simulation_id='sim_' + operation.hex)
        _preflight_ready_projection(material, material_sha256, target, provider, expected)
        check()
        _require_restored_ready_reconstruction(host)
        claim = getattr(host.store, 'claim_restored_ready_reconstruction', None)
        if not callable(claim):
            raise PreparationError('preparation_unavailable')

        connect = host.store._connect
        # Keep the owned live scope stable during retained import. The graph
        # writer acquires its own exclusive fence once this shared fence exits.
        with Ledger(connect).read_scope(scope):
            with transaction(connect) as conn:
                binding = host.bindings.resolve_for_write(conn, principal, display_graph_id, scope)
                _check_existing_operation(conn, host, plan, operation, material_sha256)
                _, workspace = _lock_owned_project(conn, plan)
                if workspace != scope.workspace_id:
                    raise PreparationError('conflict')
                check()
                claim(conn, import_plan=plan, graph_id=scope.graph_id, operation_id=operation,
                      material_sha256=material_sha256, reconstruction_sha256=reconstruction_sha256,
                      identity_sha256=identity_sha256)
            # Commit the owned operation identity before the independent import.
            check()
            imported = ResearchImportStore(connect).import_bundle(
                retained, principal, scope.project_id, expected_revision, retained_sha256)
            with transaction(connect) as conn:
                lineage = verify_persisted_retained_lineage(
                    conn, plan, ready_project=ready['project'], ready_sources=ready['sources'],
                    source_context=source_context)
                if lineage.receipt != imported or lineage.target_workspace_id != scope.workspace_id:
                    raise PreparationError('conflict')
        check()
        graph_inputs = dict(graph_artifacts, binding=binding, import_plan=plan, operation_id=operation,
                            reconstruction=reconstruction, reconstruction_sha256=reconstruction_sha256)
        mapping = write_target_ready_graph(connect, graph_driver, **graph_inputs)
        if mapping != expected:
            raise PreparationError('conflict')
        check()
        # The persisted import clock is stable across interrupted attempts.
        target['restored_at'] = imported.imported_at.isoformat()
        projection = project_ready_material(material, material_sha256, target=target,
                                            provider=provider, lineage=mapping.lineage)

        def verify_reconstruction():
            check()
            observed = verify_restored_target_graph(connect, graph_driver, reader=host.reader, **graph_inputs)
            if observed != mapping:
                raise PreparationError('conflict')
            check()
            return binding

        return _publish_portable_ready(host, transfer=material, transfer_sha256=material_sha256,
                                       import_plan=plan, projection=projection,
                                       reconstruction_sha256=reconstruction_sha256,
                                       verify_reconstruction=verify_reconstruction)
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
    except (LedgerError, StorageError, OSError, psycopg.Error):
        raise PreparationError('preparation_unavailable') from None
    except (Conflict, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        raise PreparationError('conflict') from None
