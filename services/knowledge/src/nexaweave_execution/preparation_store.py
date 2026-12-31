"""PostgreSQL frozen plans and one-shot attempt fences; explicit own migration."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
from importlib.resources import files
import hashlib
import json
import re
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb
from nexaweave_storage.transaction_settings import apply_runtime_settings
from .dynamic_bridge_contract import (
    DYNAMIC_BRIDGE, TRANSFER_FIELDS, dynamic_bridge_option, validate_dynamic_bridge_binding,
)
from .native_seed_contracts import INFORMATION_BRIDGE, information_bridge_option, validate_bridge_binding
from .paired_checkpoint_options import (
    PAIRED_CHECKPOINT_ROUND, paired_checkpoint_option, validate_paired_checkpoint_binding,
)
from .preparation_contracts import (PreparationAuthorityError, PreparationDispatch, PreparedBudgetReceipt,
    digest, identifier, sha, validate_preparation_sources)


@contextmanager
def transaction(factory):
    try:
        with factory() as conn:
            with conn.transaction():
                apply_runtime_settings(conn, (
                    "SET LOCAL statement_timeout='5s'",
                    "SET LOCAL lock_timeout='2s'",
                    "SET LOCAL idle_in_transaction_session_timeout='10s'",
                    "SET LOCAL search_path=pg_catalog",
                ))
                yield conn
    except psycopg.Error:
        raise PreparationAuthorityError('preparation_unavailable') from None


def _catalog(conn, *, legacy=False, restored=False):
    queries = (
        "SELECT c.relname,c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='mf_preparation' AND c.relkind='r' ORDER BY c.relname",
        "SELECT c.relname,a.attnum,a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,pg_get_expr(d.adbin,d.adrelid) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_attribute a ON a.attrelid=c.oid LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum WHERE n.nspname='mf_preparation' AND c.relkind='r' AND a.attnum>0 AND NOT a.attisdropped ORDER BY c.relname,a.attnum",
        "SELECT c.relname,x.conname,x.contype,pg_get_constraintdef(x.oid,true),x.condeferrable,x.condeferred FROM pg_constraint x JOIN pg_class c ON c.oid=x.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='mf_preparation' AND c.relkind='r' ORDER BY c.relname,x.conname",
        "SELECT t.relname,i.relname,pg_get_indexdef(i.oid) FROM pg_index x JOIN pg_class t ON t.oid=x.indrelid JOIN pg_class i ON i.oid=x.indexrelid JOIN pg_namespace n ON n.oid=t.relnamespace WHERE n.nspname='mf_preparation' AND t.relkind='r' ORDER BY t.relname,i.relname")
    catalog = [conn.execute(q).fetchall() for q in queries]
    if legacy:
        catalog = [[row for row in records if row[0] != 'seed_pairs'] for records in catalog]
    if restored:
        catalog.append(conn.execute(
            "SELECT p.proname,pg_get_functiondef(p.oid) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
            "WHERE n.nspname='mf_preparation' AND p.prokind='f' ORDER BY p.proname,p.oid"
        ).fetchall())
        catalog.append(conn.execute(
            "SELECT c.relname,t.tgname,t.tgenabled,pg_get_triggerdef(t.oid,true) FROM pg_trigger t "
            "JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname='mf_preparation' AND NOT t.tgisinternal ORDER BY c.relname,t.tgname"
        ).fetchall())
    return hashlib.sha256(json.dumps(catalog, default=str, separators=(',', ':')).encode()).hexdigest()


def _require_restored_catalog(conn, rows, versions):
    if ([row[:2] for row in rows] != versions
            or rows[-1][2] != _chained_catalog(_catalog(conn, restored=True), rows[:-1])):
        raise PreparationAuthorityError('preparation_unavailable')


def migrate(connection, *, seed_ensembles=False, restored_ready=False, restored_ready_reconstruction=False,
            controlled_variants=False):
    """Verify the preparation schema and opt into additive authority as requested."""
    try:
        restored_ready_reconstruction = restored_ready_reconstruction or controlled_variants
        restored_ready = restored_ready or restored_ready_reconstruction
        migrations = files('nexaweave_execution').joinpath('migrations')
        original = migrations.joinpath('preparations_0001.sql').read_text('utf-8')
        additive = migrations.joinpath('preparations_0002.sql').read_text('utf-8')
        checksum = hashlib.sha256(original.encode()).hexdigest()
        additive_checksum = hashlib.sha256(additive.encode()).hexdigest()
        with connection.transaction():
            connection.execute("SET LOCAL statement_timeout='10s'")
            connection.execute("SET LOCAL lock_timeout='5s'")
            connection.execute("SET LOCAL search_path=pg_catalog")
            connection.execute('SELECT pg_advisory_xact_lock(720105, 7)')
            if not connection.execute("SELECT to_regnamespace('mf_preparation') IS NOT NULL").fetchone()[0]:
                connection.execute(original)
                connection.execute('INSERT INTO mf_preparation.schema_migrations VALUES(1,%s,%s)', (checksum, _catalog(connection)))
            if not connection.execute("SELECT to_regclass('mf_preparation.schema_migrations') IS NOT NULL").fetchone()[0]:
                raise PreparationAuthorityError('preparation_unavailable')
            rows = connection.execute('SELECT version,checksum,schema_checksum FROM mf_preparation.schema_migrations ORDER BY version').fetchall()
            versions = [(1, checksum), (2, additive_checksum)]
            if len(rows) >= 3 or seed_ensembles or restored_ready:
                ensemble = migrations.joinpath('preparations_0003.sql').read_text('utf-8')
                ensemble_checksum = hashlib.sha256(ensemble.encode()).hexdigest()
                versions.append((3, ensemble_checksum))
            if len(rows) >= 4 or restored_ready:
                restoration = migrations.joinpath('preparations_0004.sql').read_text('utf-8')
                restoration_checksum = hashlib.sha256(restoration.encode()).hexdigest()
                versions.append((4, restoration_checksum))
            if len(rows) >= 5 or restored_ready_reconstruction:
                reconstruction = migrations.joinpath('preparations_0005.sql').read_text('utf-8')
                reconstruction_checksum = hashlib.sha256(reconstruction.encode()).hexdigest()
                versions.append((5, reconstruction_checksum))

            if len(rows) >= 6 or controlled_variants:
                variants = migrations.joinpath('preparations_0006.sql').read_text('utf-8')
                variants_checksum = hashlib.sha256(variants.encode()).hexdigest()
                versions.append((6, variants_checksum))
            if len(rows) >= 4:
                _require_restored_catalog(connection, rows, versions[:len(rows)])
            else:
                catalog = _catalog(connection)
                if len(rows) == 3:
                    if ([row[:2] for row in rows] != versions[:3]
                            or rows[2][2] != _chained_catalog(catalog, rows[:2])):
                        raise PreparationAuthorityError('preparation_unavailable')
                else:
                    if rows == [(1, checksum, catalog)]:
                        connection.execute(additive)
                        catalog = _catalog(connection)
                        connection.execute('INSERT INTO mf_preparation.schema_migrations VALUES(2,%s,%s)',
                                           (additive_checksum, catalog))
                        rows.append((2, additive_checksum, catalog))
                    elif rows != [(1, checksum, _catalog(connection, legacy=True)), (2, additive_checksum, catalog)]:
                        raise PreparationAuthorityError('preparation_unavailable')
                    if seed_ensembles or restored_ready:
                        connection.execute(ensemble)
                        chained = _chained_catalog(_catalog(connection), rows)
                        connection.execute('INSERT INTO mf_preparation.schema_migrations VALUES(3,%s,%s)',
                                           (ensemble_checksum, chained))
                        rows.append((3, ensemble_checksum, chained))
                if restored_ready:
                    connection.execute(restoration)
                    chained = _chained_catalog(_catalog(connection, restored=True), rows)
                    connection.execute('INSERT INTO mf_preparation.schema_migrations VALUES(4,%s,%s)',
                                       (restoration_checksum, chained))
                    rows.append((4, restoration_checksum, chained))
            if restored_ready_reconstruction and len(rows) < 5:
                connection.execute(reconstruction)
                chained = _chained_catalog(_catalog(connection, restored=True), rows)
                connection.execute('INSERT INTO mf_preparation.schema_migrations VALUES(5,%s,%s)',
                                   (reconstruction_checksum, chained))
                rows.append((5, reconstruction_checksum, chained))
            if controlled_variants and len(rows) < 6:
                connection.execute(variants)
                connection.execute('INSERT INTO mf_preparation.schema_migrations VALUES(6,%s,%s)',
                                   (variants_checksum, _chained_catalog(_catalog(connection, restored=True), rows)))
    except (OSError, psycopg.Error):
        raise PreparationAuthorityError('preparation_unavailable') from None


def _chained_catalog(catalog, prior):
    return digest({'catalog_sha256': catalog, 'prior_migrations': [list(row) for row in prior]})


_RESTORED_AUTHORITY_FIELDS = {
    'schema_version', 'kind', 'projection', 'projection_sha256', 'target_principal',
    'target_plan_sha256', 'retained_import_provenance_sha256',
}
_RECONSTRUCTION_PIN = re.compile('[0-9a-f]{64}')
_RECONSTRUCTION_CLAIM_COLUMNS = (
    'project_id,operation_id,principal,project_revision,graph_id,'
    'retained_sha256,material_sha256,reconstruction_sha256,identity_sha256'
)


def _valid_reconstruction_pin(value):
    return type(value) is str and _RECONSTRUCTION_PIN.fullmatch(value) is not None


def _reconstruction_claim(conn, project, operation):
    return conn.execute(
        f'SELECT {_RECONSTRUCTION_CLAIM_COLUMNS} FROM mf_preparation.restored_ready_reconstruction_claims '
        'WHERE project_id=%s OR operation_id=%s',
        (project, operation),
    ).fetchall()


def _reserved_restore_operation(conn, operations):
    return (conn.execute(
        "SELECT to_regclass('mf_preparation.restored_ready_reconstruction_claims') IS NOT NULL",
    ).fetchone()[0] and conn.execute(
        'SELECT 1 FROM mf_preparation.restored_ready_reconstruction_claims WHERE operation_id=ANY(%s)',
        (list(operations),),
    ).fetchone() is not None)


def _require_matching_restore_claim(conn, row, retained, material, reconstruction, *, code):
    expected = (row.project_id, row.operation_id, row.principal, row.project_revision,
                identifier(row.frozen['public']['scope']['graph_id']), retained, material, reconstruction)
    saved = _reconstruction_claim(conn, row.project_id, row.operation_id)
    if len(saved) != 1 or saved[0][:-1] != expected or not _valid_reconstruction_pin(saved[0][-1]):
        raise PreparationAuthorityError(code)


def _validate_restored_authority_shape(authority):
    version = authority.get('schema_version') if type(authority) is dict else None
    if type(version) is not int or version not in (1, 2):
        raise ValueError
    fields = _RESTORED_AUTHORITY_FIELDS
    if version == 2:
        fields = fields | {'reconstruction_sha256'}
    if (set(authority) != fields or authority['kind'] != 'mirofish_restored_ready_authority'
            or version == 2 and not _valid_reconstruction_pin(authority['reconstruction_sha256'])):
        raise ValueError


@dataclass(frozen=True)
class PreparationRecord:
    operation_id: object
    principal: str
    project_id: object
    project_revision: int
    display_graph_id: str
    request_sha256: str
    plan_sha256: str
    frozen: dict
    state: str
    stage: str
    completed: int
    attempt_id: object
    budget_attempt_id: object
    model_calls_started: bool
    receipt: dict | None
    error_code: str | None

    @property
    def dispatch(self):
        if self.attempt_id is None:
            raise PreparationAuthorityError('conflict')
        return PreparationDispatch(self.operation_id, self.attempt_id, self.plan_sha256)


_COLUMNS = ','.join(PreparationRecord.__dataclass_fields__)


def _quota_floor(options):
    controls = options.get('execution_controls', {})
    if type(controls) is not dict or controls.get('positive_quota_floor', True) is not True:
        raise ValueError
    return 'positive_quota_floor' in controls


def _record(row):
    if row is None:
        raise PreparationAuthorityError('not_found')
    result = PreparationRecord(*row)
    try:
        public = result.frozen['public']
        request = result.frozen['request']
        options = public.get('options', {}) if type(public) is dict else {}
        requested = request.get('options', {}) if type(request) is dict else {}
        _quota_floor(options)
        if any(key in options or key in requested
               for key in (INFORMATION_BRIDGE, DYNAMIC_BRIDGE, PAIRED_CHECKPOINT_ROUND, 'execution_controls')):
            information_bridge_option(options, options['platforms'], max_rounds=options['max_rounds'])
            if DYNAMIC_BRIDGE in options:
                dynamic_bridge_option(options, len(public['actors']))
            if PAIRED_CHECKPOINT_ROUND in options:
                paired_checkpoint_option(options, len(public['actors']))
            if (digest(requested) != digest(options)
                    or digest(result.frozen['plan_identity']['options']) != digest(options)):
                raise ValueError
        if (digest(result.frozen['plan_identity']) != result.plan_sha256
                or digest(result.frozen['graph']) != public['projection_sha256']
                or result.plan_sha256 != public['plan_sha256']
                or str(result.operation_id) != public['operation_id']
                or str(result.project_id) != public['scope']['project_id']
                or result.project_revision != public['project_revision']
                or result.display_graph_id != public['display_graph_id']
                or result.frozen['plan_identity'] != {k: v for k, v in public.items() if k != 'plan_sha256'}
                or result.request_sha256 != digest(result.frozen['request'])):
            raise ValueError
        if (public['schema_version'] == 2 or 'sources' in result.frozen
                or type(result.frozen['request']) is dict and result.frozen['request'].get('schema_version') == 2):
            validate_preparation_sources(result.frozen)
        elif hashlib.sha256(result.frozen['source_text'].encode('utf-8')).hexdigest() != public['source']['source_sha256']:
            raise ValueError
        sha(result.plan_sha256); identifier(result.operation_id)
    except (KeyError, TypeError, ValueError, UnicodeError):
        raise PreparationAuthorityError('preparation_uncertain') from None
    return result


def _restored_projection_context(projection, options):
    from nexaweave_storage.research_bundle import canonical

    fields = {'schema_version', 'kind', 'transfer_sha256', 'retained_artifact_sha256',
              'origin', 'target', 'target_artifact_sha256', 'lineage', 'sources', 'native_controls'}
    if type(projection) is not dict or type(projection.get('schema_version')) is not int:
        raise ValueError
    if projection['schema_version'] == 1 and set(projection) == fields and 'source_context' not in options:
        return None
    if projection['schema_version'] == 2 and set(projection) == fields | {'source_context'}:
        marker = {'schema_version': 1, 'kind': 'selected_passages'}
        selection = options['source_context']
        if (canonical(projection['source_context']) == canonical(marker)
                and canonical({key: selection[key] for key in marker}) == canonical(marker)):
            return marker
    raise ValueError


def _restored_candidate(plan, ready, transfer_sha256, projection, frozen):
    from nexaweave_storage.portable_ready_bundle import MAX_FILE_BYTES, _validate_receipt
    from nexaweave_storage.portable_ready_material import MAX_MATERIAL_BYTES
    from nexaweave_storage.portable_ready_projection import TargetReadyProjection
    from nexaweave_storage.research_bundle import canonical, decode
    from nexaweave_storage.research_import import ImportPlan, MAX_PROVENANCE_BYTES

    if type(plan) is not ImportPlan or type(projection) is not TargetReadyProjection:
        raise PreparationAuthorityError('invalid_request')
    try:
        raw = json.dumps(frozen, ensure_ascii=True, allow_nan=False, separators=(',', ':'))
        if len(raw) > 16 * 1024 * 1024:
            raise PreparationAuthorityError('result_too_large')
        frozen = json.loads(raw)
        public = frozen['public']
        if type(public['schema_version']) is not int or public['schema_version'] != 2:
            raise ValueError
        operation = identifier(public['operation_id'])
        receipt, provenance = projection.receipt, projection.provenance
        options = public['options']
        source_context = _restored_projection_context(provenance, options)
        if (len(projection._provenance_json) > MAX_PROVENANCE_BYTES
                or hashlib.sha256(canonical(provenance)).hexdigest() != sha(projection.provenance_sha256)
                or ('source_context' in ready) != (source_context is not None)
                or canonical(ready.get('source_context')) != canonical(source_context)
                or provenance['kind'] != 'mirofish_restored_ready_projection'
                or provenance['transfer_sha256'] != sha(transfer_sha256)
                or provenance['retained_artifact_sha256'] != plan.artifact_sha256
                or provenance['target_artifact_sha256'] != receipt['artifact_sha256']):
            raise ValueError
        origin = ready['preparation']
        if provenance['origin'] != {
            'project': ready['project'], 'operation_id': origin['operation_id'],
            'plan_sha256': origin['plan_sha256'], 'projection_sha256': origin['projection_sha256'],
            'artifact_sha256': ready['receipt']['artifact_sha256'],
        }:
            raise ValueError
        target = provenance['target']
        if (set(target) != {'workspace_id', 'project_id', 'revision', 'graph_id', 'display_graph_id',
                            'operation_id', 'simulation_id', 'restored_at'}
                or set(provenance['lineage']) != {'graph', 'sources', 'evidence', 'entities', 'edges', 'episodes'}):
            raise ValueError
        expected_scope = {'schema_version': 1, 'workspace_id': target['workspace_id'],
            'project_id': str(plan.target_project_id), 'graph_id': target['graph_id'],
            'layer': 'source', 'run_id': None, 'branch_id': None}
        identifier(target['workspace_id'])
        identifier(target['graph_id'])
        if (canonical(public['scope']) != canonical(expected_scope)
                or target['project_id'] != str(plan.target_project_id)
                or target['operation_id'] != str(operation) or target['simulation_id'] != receipt['simulation_id']
                or type(target['revision']) is not int or target['revision'] != plan.expected_revision
                or type(public['project_revision']) is not int
                or public['project_revision'] != target['revision']
                or public['display_graph_id'] != target['display_graph_id']):
            raise ValueError
        controls = {key: options[key] for key in ('platforms', 'seed', 'max_rounds')}
        for key in (*TRANSFER_FIELDS, PAIRED_CHECKPOINT_ROUND, 'execution_controls'):
            if key in options:
                controls[key] = options[key]
        if (canonical(provenance['native_controls']) != canonical(controls)
                or canonical({key: controls[key] for key in ('platforms', 'seed', 'max_rounds')})
                   != canonical({key: origin[key] for key in ('platforms', 'seed', 'max_rounds')})):
            raise ValueError
        _validate_receipt(receipt, str(operation), controls['platforms'])
        if (type(projection.files) is not tuple or len(projection.files) != len(receipt['files'])
                or sum(pin['size'] for pin in receipt['files']) > MAX_MATERIAL_BYTES):
            raise ValueError
        for member, pin in zip(projection.files, receipt['files']):
            if (type(member) is not tuple or len(member) != 2 or member[0] != pin['name']
                    or type(member[1]) is not bytes or not 0 < len(member[1]) <= MAX_FILE_BYTES
                    or pin['size'] != len(member[1])
                    or pin['sha256'] != hashlib.sha256(member[1]).hexdigest()):
                raise ValueError
        config = decode(dict(projection.files)['simulation_config.json'])
        if _quota_floor(config) != _quota_floor(options):
            raise ValueError
        validate_bridge_binding(options, config)
        validate_dynamic_bridge_binding(options, config)
        validate_paired_checkpoint_binding(options, config)
        if (config['simulation_requirement'] != options['simulation_requirement']
                or [(actor['entity_uuid'], actor['entity_name']) for actor in config['agent_configs']]
                   != [(actor['source_entity_uuid'], actor['name']) for actor in public['actors']]):
            raise ValueError
        row = _record((operation, plan.principal, plan.target_project_id, target['revision'],
                       target['display_graph_id'], digest(frozen['request']), public['plan_sha256'],
                       frozen, 'ready', 'ready', 100, None, None, False, receipt, None))
        return row, provenance, source_context
    except (KeyError, TypeError, ValueError, UnicodeError, OverflowError, RecursionError):
        raise PreparationAuthorityError('conflict') from None


def _verify_selected_restored_sources(row, projection, retained):
    from nexaweave_storage.research_bundle import canonical

    by_target = {source['imported_source_revision']: source for source in retained['sources']}
    selection = row.frozen['request']['options']['source_context']['sources']
    sources, evidence, selectors = {}, {}, []
    for selected, snapshot in zip(selection, row.frozen['sources']):
        revision = selected['source_revision']
        source = by_target[revision]
        if (snapshot['source_name'] != source['name'] or snapshot['source_sha256'] != source['text_sha256']
                or snapshot['byte_length'] != source['byte_length']
                or snapshot['codepoint_length'] != source['codepoint_length']):
            raise ValueError
        sources[source['source_revision']] = revision
        by_evidence = {item['imported_evidence_id']: item for item in source['passages']}
        passages = []
        fields = ('start', 'end', 'page', 'excerpt_sha256')
        for evidence_id, window in zip(selected['evidence_ids'], snapshot['passages']):
            item = by_evidence[evidence_id]
            passage = {key: item[key] for key in fields}
            if canonical(passage) != canonical({key: window[key] for key in fields}):
                raise ValueError
            evidence[item['evidence_id']] = evidence_id
            passages.append(dict(passage, evidence_id=evidence_id))
        selectors.append({
            'source_revision': revision, 'text_sha256': source['text_sha256'],
            'byte_length': source['byte_length'], 'codepoint_length': source['codepoint_length'],
            'passages': passages,
        })
    if (projection['lineage']['sources'] != sources or projection['lineage']['evidence'] != evidence
            or canonical(projection['sources']) != canonical(selectors)):
        raise ValueError
    return tuple(sources.items()), tuple(evidence.items())


def _verify_restored_sources(row, provenance, admitted, verified, *, source_context):
    sources, evidence = dict(verified.sources), dict(verified.evidence)
    if (str(verified.target_workspace_id) != provenance['target']['workspace_id']
            or row.project_revision != verified.target_revision
            or provenance['lineage']['sources'] != sources or provenance['lineage']['evidence'] != evidence):
        raise PreparationAuthorityError('conflict')
    if source_context is not None:
        ordered = _verify_selected_restored_sources(row, provenance, verified.receipt.provenance)
        if ordered != (verified.sources, verified.evidence):
            raise ValueError
        return
    retained = {source['source_revision']: source for source in admitted.payload['sources']}
    snapshots, selectors = [], []
    for source_id, target_id in verified.sources:
        source = retained[source_id]
        passages = [
            {**{key: passage[key] for key in ('start', 'end', 'page', 'excerpt', 'excerpt_sha256')},
             'evidence_id': evidence[passage['evidence_id']]} for passage in source['passages']
        ]
        snapshots.append({'source_revision': target_id, 'source_name': source['name'],
                          'source_sha256': source['text_sha256'], 'text': source['text'], 'passages': passages})
        selectors.append({'source_revision': target_id, 'text_sha256': source['text_sha256'],
                          'byte_length': source['byte_length'], 'codepoint_length': source['codepoint_length'],
                          'passages': [{key: value for key, value in passage.items() if key != 'excerpt'}
                                       for passage in passages]})
    if row.frozen['sources'] != snapshots or provenance['sources'] != selectors:
        raise PreparationAuthorityError('conflict')


def _restored_origin(row, saved):
    """Validate the stored cold READY authority without returning its private material."""
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from nexaweave_storage.portable_ready_bundle import _validate_receipt
    from nexaweave_storage.research_bundle import _timestamp, canonical
    from nexaweave_storage.research_import import MAX_PROVENANCE_BYTES, _receipt_digest

    if saved is None or saved[0] is None:
        raise PreparationAuthorityError('conflict')
    (restored, ensemble, project_id, transfer, retained, artifact, provenance_sha256, authority,
     payload_sha256, origin_id, origin_revision, imported_revision, imported_at,
     imported, imported_sha256) = saved
    public = row.frozen['public']
    scope = public['scope']
    try:
        if (restored != row.operation_id or ensemble is not None or project_id != row.project_id
                or public['schema_version'] != 2 or row.state != 'ready' or row.stage != 'ready'
                or row.completed != 100 or row.error_code is not None or row.model_calls_started is not False
                or row.attempt_id is not None or row.budget_attempt_id is not None
                or (artifact != row.receipt['artifact_sha256'])):
            raise ValueError
        _validate_receipt(row.receipt, str(row.operation_id), public['options']['platforms'])
        _validate_restored_authority_shape(authority)
        if (authority['target_principal'] != row.principal
                or authority['target_plan_sha256'] != row.plan_sha256
                or authority['retained_import_provenance_sha256'] != sha(imported_sha256)):
            raise ValueError
        authority_raw = canonical(authority)
        if (len(authority_raw) > MAX_PROVENANCE_BYTES
                or hashlib.sha256(authority_raw).hexdigest() != sha(provenance_sha256)):
            raise ValueError
        projection = authority['projection']
        options = public['options']
        source_context = _restored_projection_context(projection, options)
        if ((source_context is not None and authority['schema_version'] != 2)
                or projection['kind'] != 'mirofish_restored_ready_projection'
                or hashlib.sha256(canonical(projection)).hexdigest() != sha(authority['projection_sha256'])
                or projection['transfer_sha256'] != sha(transfer)
                or projection['retained_artifact_sha256'] != sha(retained)
                or projection['target_artifact_sha256'] != sha(artifact)):
            raise ValueError
        target, origin = projection['target'], projection['origin']['project']
        stamp = target['restored_at']
        _timestamp(stamp)
        if target != {
            'operation_id': str(row.operation_id), 'simulation_id': row.receipt['simulation_id'],
            'workspace_id': scope['workspace_id'], 'project_id': str(row.project_id),
            'revision': row.project_revision, 'graph_id': scope['graph_id'],
            'display_graph_id': row.display_graph_id, 'restored_at': stamp,
        } or type(target['revision']) is not int or datetime.fromisoformat(stamp).utcoffset() != timezone.utc.utcoffset(None):
            raise ValueError
        controls = {key: options[key] for key in ('platforms', 'seed', 'max_rounds')}
        for key in (*TRANSFER_FIELDS, PAIRED_CHECKPOINT_ROUND, 'execution_controls'):
            if key in options:
                controls[key] = options[key]
        if canonical(projection['native_controls']) != canonical(controls):
            raise ValueError

        prior_origin = imported['origin_project']
        receipt_identity = SimpleNamespace(target_project_id=row.project_id, artifact_sha256=retained,
                                           payload_sha256=sha(payload_sha256))
        if (type(imported_revision) is not int or not 1 <= imported_revision <= row.project_revision
                or type(imported_at) is not datetime or imported_at.utcoffset() is None
                or str(origin_id) != origin['project_id'] or origin_revision != origin['revision']
                or any(prior_origin[key] != origin[key] for key in ('workspace_id', 'project_id', 'revision'))
                or prior_origin['digest'] != origin['project_sha256']
                or _receipt_digest(receipt_identity, imported_revision, imported_at.astimezone(timezone.utc),
                                   imported) != imported_sha256):
            raise ValueError
        lineage = projection['lineage']
        if (type(lineage) is not dict or set(lineage) != {'graph', 'sources', 'evidence', 'entities', 'edges', 'episodes'}
                or lineage['graph'] != {origin['graph_id']: scope['graph_id']}):
            raise ValueError
        if source_context is not None:
            _verify_selected_restored_sources(row, projection, imported)
            return {'kind': 'portable_restore', 'provenance_sha256': provenance_sha256}
        retained_sources = {item['source_revision']: item['imported_source_revision'] for item in imported['sources']}
        retained_evidence = {p['evidence_id']: p['imported_evidence_id']
                             for item in imported['sources'] for p in item['passages']}
        if (lineage['sources'] != retained_sources or lineage['evidence'] != retained_evidence):
            raise ValueError
        expected = []
        for source in row.frozen['sources']:
            expected.append({
                'source_revision': source['source_revision'], 'text_sha256': source['source_sha256'],
                'byte_length': len(source['text'].encode('utf-8')), 'codepoint_length': len(source['text']),
                'passages': [{key: p[key] for key in ('evidence_id', 'start', 'end', 'page', 'excerpt_sha256')}
                             for p in source['passages']],
            })
        if canonical(projection['sources']) != canonical(expected):
            raise ValueError
    except (ValueError, TypeError, KeyError, UnicodeError, AttributeError, OverflowError, RecursionError):
        raise PreparationAuthorityError('preparation_uncertain') from None
    return {'kind': 'portable_restore', 'provenance_sha256': provenance_sha256}


def _restored_row_exists(conn, row):
    # Keep normal v1-v3 calls independent of the optional restored table.
    return (row.state == 'ready' and not row.model_calls_started
            and conn.execute("SELECT to_regclass('mf_preparation.restored_ready') IS NOT NULL").fetchone()[0]
            and conn.execute('SELECT 1 FROM mf_preparation.restored_ready WHERE operation_id=%s',
                             (row.operation_id,)).fetchone() is not None)


class PreparationStore:
    def __init__(self, connection_factory):
        if not callable(connection_factory):
            raise PreparationAuthorityError('invalid_request')
        self._connect = connection_factory

    @staticmethod
    def _get(conn, principal, operation_id, lock=False):
        return _record(conn.execute(f'SELECT {_COLUMNS} FROM mf_preparation.plans WHERE principal=%s AND operation_id=%s' + (' FOR UPDATE' if lock else ''), (principal, identifier(operation_id))).fetchone())

    def get(self, principal, operation_id, plan_sha256=None):
        with transaction(self._connect) as conn:
            row = self._get(conn, principal, operation_id)
            if plan_sha256 is not None and row.plan_sha256 != sha(plan_sha256):
                raise PreparationAuthorityError('conflict')
            return row

    def require_restored_ready_reconstruction(self):
        """Verify v5 or its controlled extension without upgrading the schema."""
        try:
            migrations = files('nexaweave_execution').joinpath('migrations')
            with transaction(self._connect) as conn:
                rows = conn.execute(
                    'SELECT version,checksum,schema_checksum FROM mf_preparation.schema_migrations '
                    'ORDER BY version LIMIT 7'
                ).fetchall()
                versions = []
                for version in range(1, 7 if len(rows) == 6 else 6):
                    sql = migrations.joinpath(f'preparations_{version:04}.sql').read_text('utf-8')
                    versions.append((version, hashlib.sha256(sql.encode()).hexdigest()))
                _require_restored_catalog(conn, rows, versions)
        except (OSError, UnicodeError):
            raise PreparationAuthorityError('preparation_unavailable') from None

    def claim_restored_ready_reconstruction(self, conn, *, import_plan, graph_id, operation_id,
                                            material_sha256, reconstruction_sha256, identity_sha256):
        """Reserve one exact restore in the caller's owned target transaction."""
        from psycopg.pq import TransactionStatus
        from nexaweave_storage.research_import import ImportPlan, _lock_owned_project
        from nexaweave_storage.store import Conflict, NotFound

        if (conn.info.transaction_status != TransactionStatus.INTRANS or type(import_plan) is not ImportPlan
                or type(import_plan.expected_revision) is not int or not 1 <= import_plan.expected_revision <= 2_147_483_647
                or not all(_valid_reconstruction_pin(value) for value in (
                    import_plan.artifact_sha256, material_sha256, reconstruction_sha256, identity_sha256,
                ))):
            raise PreparationAuthorityError('invalid_request')
        operation, graph = identifier(operation_id), identifier(graph_id)
        project = import_plan.target_project_id
        identity = (project, operation, import_plan.principal, import_plan.expected_revision, graph,
                    import_plan.artifact_sha256, material_sha256, reconstruction_sha256, identity_sha256)
        try:
            with conn.transaction():
                self._lock_operation(conn, operation)
                _lock_owned_project(conn, import_plan)
                saved = _reconstruction_claim(conn, project, operation)
                if saved:
                    if saved != [identity]:
                        raise PreparationAuthorityError('conflict')
                    return
                occupied, = conn.execute(
                    'SELECT EXISTS(SELECT 1 FROM mf_app.source_revisions WHERE project_id=%s) '
                    'OR EXISTS(SELECT 1 FROM mf_app.research_imports WHERE target_project_id=%s) '
                    'OR EXISTS(SELECT 1 FROM mf_preparation.plans WHERE project_id=%s OR operation_id=%s) '
                    'OR EXISTS(SELECT 1 FROM mf_preparation.seed_pairs WHERE alternate_operation_id=%s)',
                    (project, project, project, operation, operation),
                ).fetchone()
                if occupied:
                    raise PreparationAuthorityError('conflict')
                conn.execute(
                    f'INSERT INTO mf_preparation.restored_ready_reconstruction_claims ({_RECONSTRUCTION_CLAIM_COLUMNS}) '
                    'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)', identity,
                )
        except NotFound:
            raise PreparationAuthorityError('not_found') from None
        except (Conflict, psycopg.errors.UniqueViolation):
            raise PreparationAuthorityError('conflict') from None
        except psycopg.Error:
            raise PreparationAuthorityError('preparation_unavailable') from None

    def restored_ready_origin(self, expected, scope_wire):
        """Verify current ownership and exact immutable READY provenance in a bounded transaction."""
        from nexaweave_knowledge.bindings import ScopeBindingStore
        from nexaweave_knowledge.contracts import KnowledgeScope
        from nexaweave_knowledge.operations import Conflict, LedgerError, NotFound, Tombstoned

        try:
            scope = KnowledgeScope.model_validate_json(json.dumps(scope_wire, allow_nan=False))
            if (type(expected) is not PreparationRecord or scope.model_dump(mode='json') != scope_wire
                    or scope.layer.value != 'source' or scope.run_id is not None or scope.branch_id is not None
                    or scope.project_id != expected.project_id or expected.frozen['public']['scope'] != scope_wire
                    or expected.state != 'ready' or expected.model_calls_started is not False):
                raise PreparationAuthorityError('conflict')
            with transaction(self._connect) as conn:
                if not conn.execute("SELECT to_regclass('mf_preparation.restored_ready') IS NOT NULL").fetchone()[0]:
                    raise PreparationAuthorityError('conflict')
                ScopeBindingStore(self._connect).resolve_for_write(
                    conn, expected.principal, expected.display_graph_id, scope,
                )
                project = conn.execute(
                    'SELECT workspace_id,current_revision FROM mf_app.projects '
                    'WHERE principal=%s AND project_id=%s FOR SHARE',
                    (expected.principal, expected.project_id),
                ).fetchone()
                if project is None:
                    raise PreparationAuthorityError('not_found')
                if project != (scope.workspace_id, expected.project_revision):
                    raise PreparationAuthorityError('conflict')
                row = self._get(conn, expected.principal, expected.operation_id, lock=True)
                if row != expected:
                    raise PreparationAuthorityError('conflict')
                saved = conn.execute(
                    'SELECT p.restored_ready_id,p.seed_ensemble_id,r.project_id,r.transfer_sha256,'
                    'r.retained_artifact_sha256,r.artifact_sha256,r.provenance_sha256,r.provenance,'
                    'i.payload_sha256,i.origin_project_id,i.origin_revision,i.target_revision,i.imported_at,'
                    'i.provenance,i.provenance_sha256 '
                    'FROM mf_preparation.plans p LEFT JOIN mf_preparation.restored_ready r '
                    'ON r.operation_id=p.restored_ready_id LEFT JOIN mf_app.research_imports i '
                    'ON i.target_project_id=r.project_id AND i.artifact_sha256=r.retained_artifact_sha256 '
                    'WHERE p.principal=%s AND p.operation_id=%s',
                    (expected.principal, expected.operation_id),
                ).fetchone()
                origin = _restored_origin(row, saved)
                authority = saved[7]
                if authority['schema_version'] == 2:
                    _require_matching_restore_claim(
                        conn, row, saved[4], saved[3], authority['reconstruction_sha256'],
                        code='preparation_uncertain',
                    )
                return origin
        except Tombstoned:
            raise PreparationAuthorityError('tombstoned') from None
        except NotFound:
            raise PreparationAuthorityError('not_found') from None
        except (Conflict, ValueError, KeyError, TypeError):
            raise PreparationAuthorityError('conflict') from None
        except LedgerError:
            raise PreparationAuthorityError('preparation_unavailable') from None

    def preparation_terms(self, principal, operation, plan_sha256):
        with transaction(self._connect) as conn:
            row = conn.execute('SELECT principal,plan_sha256,terms_sha256 FROM mf_spending.preparation_terms '
                               'WHERE operation_id=%s', (operation,)).fetchone()
            if row and row[:2] != (principal, plan_sha256):
                raise PreparationAuthorityError('conflict')
            return row[2] if row else None

    def put(self, principal, frozen, *, hosted_terms=None):
        # Detach caller memory and require finite bounded JSON before persistence.
        raw = json.dumps(frozen, ensure_ascii=True, allow_nan=False, separators=(',', ':'))
        if len(raw) > 16 * 1024 * 1024:
            raise PreparationAuthorityError('result_too_large')
        frozen = json.loads(raw)
        public = frozen['public']
        operation = identifier(public['operation_id'])
        project = identifier(public['scope']['project_id'])
        request_hash = digest(frozen['request'])
        with transaction(self._connect) as conn:
            self._lock_operation(conn, operation)
            if _reserved_restore_operation(conn, (operation,)):
                raise PreparationAuthorityError('conflict')
            if conn.execute('SELECT 1 FROM mf_preparation.seed_pairs WHERE alternate_operation_id=%s',
                            (operation,)).fetchone() is not None:
                raise PreparationAuthorityError('conflict')
            inserted = conn.execute('INSERT INTO mf_preparation.plans(operation_id,principal,project_id,project_revision,display_graph_id,request_sha256,plan_sha256,frozen,state,stage,completed) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,\'planned\',\'planned\',0) ON CONFLICT DO NOTHING',
                         (operation, principal, project, public['project_revision'], public['display_graph_id'], request_hash, public['plan_sha256'], Jsonb(frozen)))
            row = self._get(conn, principal, operation)
            if row.request_sha256 != request_hash or _restored_row_exists(conn, row):
                raise PreparationAuthorityError('conflict')
            if hosted_terms is not None:
                if inserted.rowcount == 1:
                    conn.execute("INSERT INTO mf_spending.preparation_terms VALUES(%s,%s,%s,%s)",
                                 (operation, principal, row.plan_sha256, hosted_terms))
                elif not conn.execute("SELECT 1 FROM mf_spending.preparation_terms WHERE operation_id=%s "
                                      "AND principal=%s AND plan_sha256=%s AND terms_sha256=%s",
                                      (operation, principal, public['plan_sha256'], hosted_terms)).fetchone():
                    raise PreparationAuthorityError('conflict')
            return row

    @staticmethod
    def _lock_operation(conn, operation):
        # Plan, alternate publication and restore claims share an operation namespace.
        conn.execute("SELECT pg_advisory_xact_lock(720105, hashtext(%s))", (str(operation),))

    def publish_restored_ready(self, conn, *, import_plan, ready, transfer_sha256, projection, frozen,
                               reconstruction_sha256=None):
        """Persist one cold READY row and its proven lineage in the caller's transaction.

        The caller supplies the installed verifier's target projection and fully
        frozen target graph/source inputs. It owns graph authority, the staged
        files and the outer transaction, including standard timeout settings.
        A verified reconstruction pin selects version two of the stored authority.
        The savepoint rolls back this store operation on any refusal.
        """
        from psycopg.pq import TransactionStatus
        from nexaweave_storage.research_bundle import canonical
        from nexaweave_storage.research_import import MAX_PROVENANCE_BYTES, verify_persisted_retained_lineage
        from nexaweave_storage.store import Conflict, NotFound, StorageError

        if (conn.info.transaction_status != TransactionStatus.INTRANS
                or reconstruction_sha256 is not None and not _valid_reconstruction_pin(reconstruction_sha256)):
            raise PreparationAuthorityError('invalid_request')
        row, provenance, source_context = _restored_candidate(import_plan, ready, transfer_sha256, projection, frozen)
        if source_context is not None and reconstruction_sha256 is None:
            raise PreparationAuthorityError('conflict')
        operation = row.operation_id
        try:
            with conn.transaction():
                self._lock_operation(conn, operation)
                if reconstruction_sha256 is None and _reserved_restore_operation(conn, (operation,)):
                    raise PreparationAuthorityError('conflict')
                verified = verify_persisted_retained_lineage(
                    conn, import_plan, ready_project=ready['project'], ready_sources=ready['sources'],
                    source_context=source_context)
                _verify_restored_sources(row, provenance, import_plan, verified, source_context=source_context)
                authority = {'schema_version': 1, 'kind': 'mirofish_restored_ready_authority',
                             'projection': provenance, 'projection_sha256': projection.provenance_sha256,
                             'target_principal': row.principal, 'target_plan_sha256': row.plan_sha256,
                             'retained_import_provenance_sha256': verified.receipt.provenance_sha256}
                if reconstruction_sha256 is not None:
                    _require_matching_restore_claim(
                        conn, row, import_plan.artifact_sha256, transfer_sha256, reconstruction_sha256,
                        code='conflict',
                    )
                    authority.update(schema_version=2, reconstruction_sha256=reconstruction_sha256)
                encoded = canonical(authority)
                if (len(encoded) > MAX_PROVENANCE_BYTES
                        or len(json.dumps(authority, ensure_ascii=False, allow_nan=False).encode('utf-8')) > MAX_PROVENANCE_BYTES):
                    raise PreparationAuthorityError('result_too_large')
                identity = (operation, row.project_id, transfer_sha256, import_plan.artifact_sha256,
                            row.receipt['artifact_sha256'], hashlib.sha256(encoded).hexdigest())
                saved = conn.execute(
                    'SELECT operation_id,project_id,transfer_sha256,retained_artifact_sha256,artifact_sha256,'
                    'provenance_sha256,provenance FROM mf_preparation.restored_ready WHERE operation_id=%s '
                    'OR (project_id=%s AND transfer_sha256=%s) FOR UPDATE',
                    identity[:3]).fetchall()
                if saved:
                    if len(saved) != 1 or saved[0][:5] != identity[:5]:
                        raise PreparationAuthorityError('conflict')
                    # An existing key with a different frozen plan or target
                    # provenance is a conflicting request, not an idempotent replay.
                    try:
                        _validate_restored_authority_shape(saved[0][-1])
                    except ValueError:
                        raise PreparationAuthorityError('preparation_uncertain') from None
                    if hashlib.sha256(canonical(saved[0][-1])).hexdigest() != saved[0][-2]:
                        raise PreparationAuthorityError('preparation_uncertain')
                    if saved[0][:-1] != identity or canonical(saved[0][-1]) != encoded:
                        raise PreparationAuthorityError('conflict')
                    if self._get(conn, row.principal, operation, True) != row:
                        raise PreparationAuthorityError('preparation_uncertain')
                    return row

                if conn.execute(
                    'SELECT operation_id FROM mf_preparation.plans WHERE operation_id=%s '
                    'UNION ALL SELECT alternate_operation_id FROM mf_preparation.seed_pairs '
                    'WHERE alternate_operation_id=%s', (operation, operation),
                ).fetchone() is not None:
                    raise PreparationAuthorityError('conflict')
                conn.execute(
                    'INSERT INTO mf_preparation.plans(operation_id,principal,project_id,project_revision,'
                    'display_graph_id,request_sha256,plan_sha256,frozen,state,stage,completed,receipt,restored_ready_id) '
                    "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'ready','ready',100,%s,%s)",
                    (operation, row.principal, row.project_id, row.project_revision, row.display_graph_id,
                     row.request_sha256, row.plan_sha256, Jsonb(row.frozen), Jsonb(row.receipt), operation))
                conn.execute(
                    'INSERT INTO mf_preparation.restored_ready(operation_id,project_id,transfer_sha256,'
                    'retained_artifact_sha256,artifact_sha256,provenance_sha256,provenance) '
                    'VALUES(%s,%s,%s,%s,%s,%s,%s)', (*identity, Jsonb(authority)))
                if self._get(conn, row.principal, operation, True) != row:
                    raise PreparationAuthorityError('preparation_uncertain')
                return row
        except NotFound:
            raise PreparationAuthorityError('not_found') from None
        except (Conflict, psycopg.errors.UniqueViolation):
            raise PreparationAuthorityError('conflict') from None
        except StorageError:
            raise PreparationAuthorityError('preparation_uncertain') from None
        except psycopg.Error:
            raise PreparationAuthorityError('preparation_unavailable') from None
        except (KeyError, TypeError, ValueError, UnicodeError, OverflowError, RecursionError):
            raise PreparationAuthorityError('conflict') from None

    def issue_seed_pair(self, donor, account_id, scope, payload, alternate_frozen, publish):
        """Validate donor authority and commit one immutable relation and receipt."""
        operation = identifier(alternate_frozen['public']['operation_id'])
        key = identifier(payload['idempotency_key'])
        request_hash = digest(payload)
        raw = json.dumps(alternate_frozen, ensure_ascii=True, allow_nan=False, separators=(',', ':'))
        if len(raw) > 16 * 1024 * 1024:
            raise PreparationAuthorityError('result_too_large')
        alternate_frozen = json.loads(raw)
        with transaction(self._connect) as conn:
            # Serialize key conflicts across donors before obtaining either row.
            conn.execute("SELECT pg_advisory_xact_lock(720106, hashtext(%s))", (str(key),))
            self._lock_operation(conn, operation)
            if _reserved_restore_operation(conn, (operation,)):
                raise PreparationAuthorityError('conflict')
            self._lock_settled_seed_donor(conn, donor, account_id, scope)
            saved = conn.execute(
                'SELECT principal,idempotency_key,donor_operation_id,alternate_operation_id,request_sha256,alternate_frozen,receipt '
                'FROM mf_preparation.seed_pairs WHERE (principal=%s AND idempotency_key=%s) OR donor_operation_id=%s',
                (donor.principal, key, donor.operation_id)).fetchall()
            identity = (donor.principal, key, donor.operation_id, operation, request_hash, alternate_frozen)
            if saved:
                if len(saved) != 1 or saved[0][:-1] != identity:
                    raise PreparationAuthorityError('conflict')
                receipt = publish(replay=True)
                if receipt != saved[0][-1]:
                    raise PreparationAuthorityError('preparation_uncertain')
                return receipt
            if conn.execute('SELECT 1 FROM mf_preparation.plans WHERE operation_id=%s', (operation,)).fetchone():
                raise PreparationAuthorityError('conflict')
            receipt = publish(replay=False)
            conn.execute(
                'INSERT INTO mf_preparation.seed_pairs(principal,idempotency_key,donor_operation_id,alternate_operation_id,'
                'request_sha256,alternate_frozen,receipt) VALUES(%s,%s,%s,%s,%s,%s,%s)',
                (*identity[:-1], Jsonb(alternate_frozen), Jsonb(receipt)))
            return receipt

    @staticmethod
    def _prepared_budget(conn, row, account_id, scope):
        from .budget import BudgetLedger

        account = BudgetLedger._account(conn, row.principal, account_id, lock=True)
        prior = BudgetLedger._row(conn, account_id, row.operation_id)
        fingerprint = hashlib.sha256(('prepared_budget_v1:' + row.plan_sha256).encode('ascii')).hexdigest()
        if (account[2] != row.project_id or prior is None or prior.attempt_id != row.budget_attempt_id
                or prior.fingerprint != fingerprint or prior.scope_group_id != scope.group_id
                or prior.episode_id != scope.episode_uuid(row.operation_id) or prior.evidence_ids):
            raise PreparationAuthorityError('conflict')
        return prior

    def _lock_settled_seed_donor(self, conn, donor, account_id, scope):
        from .budget import ReservationState

        if self._get(conn, donor.principal, donor.operation_id, True) != donor:
            raise PreparationAuthorityError('conflict')
        project = conn.execute(
            'SELECT current_revision FROM mf_app.projects WHERE principal=%s AND project_id=%s FOR UPDATE',
            (donor.principal, donor.project_id)).fetchone()
        if project is None or project[0] != donor.project_revision:
            raise PreparationAuthorityError('conflict')
        prior = self._prepared_budget(conn, donor, account_id, scope)
        expected = PreparedBudgetReceipt(donor.operation_id, donor.budget_attempt_id,
                                         prior.fingerprint, donor.receipt['artifact_sha256'])
        if prior.state != ReservationState.settled or prior.receipt != expected:
            raise PreparationAuthorityError('conflict')

    def issue_seed_ensemble(self, donor, account_id, scope, payload, ensemble_id, members, publish):
        key = identifier(payload['idempotency_key'])
        identity = (ensemble_id, donor.principal, key, identifier(account_id), donor.operation_id, digest(payload))
        expected_members = [
            (ordinal, variant.operation_id, launch_id, variant.frozen['public']['options']['seed'])
            for ordinal, (variant, launch_id) in enumerate(members, 1)
        ]
        operations = tuple(member[1] for member in expected_members)
        if len(operations) != 2 or len(set(operations)) != 2 or donor.operation_id in operations:
            raise PreparationAuthorityError('conflict')
        if any(len(json.dumps(variant.frozen, ensure_ascii=True, allow_nan=False,
                              separators=(',', ':'))) > 16 * 1024 * 1024 for variant, _ in members):
            raise PreparationAuthorityError('result_too_large')
        with transaction(self._connect) as conn:
            conn.execute("SELECT pg_advisory_xact_lock(720106, hashtext(%s))", (str(key),))
            for operation in sorted(operations):
                self._lock_operation(conn, operation)
            if _reserved_restore_operation(conn, operations):
                raise PreparationAuthorityError('conflict')
            self._lock_settled_seed_donor(conn, donor, account_id, scope)
            saved = conn.execute(
                'SELECT ensemble_id,principal,idempotency_key,account_id,donor_operation_id,request_sha256,receipt '
                'FROM mf_preparation.seed_ensembles WHERE (principal=%s AND idempotency_key=%s) '
                'OR donor_operation_id=%s',
                (donor.principal, key, donor.operation_id)).fetchall()
            if saved:
                if len(saved) != 1 or saved[0][:-1] != identity:
                    raise PreparationAuthorityError('conflict')
                actual_members = conn.execute(
                    'SELECT ordinal,operation_id,launch_id,seed FROM mf_preparation.seed_ensemble_members '
                    'WHERE ensemble_id=%s ORDER BY ordinal', (ensemble_id,)).fetchall()
                if actual_members != expected_members:
                    raise PreparationAuthorityError('preparation_uncertain')
                result = publish(replay=True)
                if result != saved[0][-1]:
                    raise PreparationAuthorityError('preparation_uncertain')
                for (variant, _), member in zip(members, result['members'], strict=True):
                    if self._get(conn, donor.principal, variant.operation_id) != replace(variant, receipt=member['receipt']):
                        raise PreparationAuthorityError('preparation_uncertain')
                return result
            if conn.execute(
                'SELECT operation_id FROM mf_preparation.plans WHERE operation_id=ANY(%s) '
                'UNION ALL SELECT alternate_operation_id FROM mf_preparation.seed_pairs '
                'WHERE alternate_operation_id=ANY(%s)', (list(operations), list(operations)),
            ).fetchone():
                raise PreparationAuthorityError('conflict')
            result = publish(replay=False)
            conn.execute(
                'INSERT INTO mf_preparation.seed_ensembles('
                'ensemble_id,principal,idempotency_key,account_id,donor_operation_id,request_sha256,receipt) '
                'VALUES(%s,%s,%s,%s,%s,%s,%s)', (*identity, Jsonb(result)))
            for (variant, _), member, metadata in zip(members, result['members'], expected_members, strict=True):
                conn.execute(
                    'INSERT INTO mf_preparation.plans(operation_id,principal,project_id,project_revision,'
                    'display_graph_id,request_sha256,plan_sha256,frozen,state,stage,completed,receipt,seed_ensemble_id) '
                    "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'ready','ready',100,%s,%s)",
                    (variant.operation_id, variant.principal, variant.project_id,
                     variant.project_revision, variant.display_graph_id, variant.request_sha256,
                     variant.plan_sha256, Jsonb(variant.frozen), Jsonb(member['receipt']), ensemble_id))
                conn.execute(
                    'INSERT INTO mf_preparation.seed_ensemble_members(ensemble_id,ordinal,operation_id,launch_id,seed) '
                    'VALUES(%s,%s,%s,%s,%s)', (ensemble_id, *metadata))
            return result

    def issue_controlled_variants(self, donor, account_id, scope, experiment_id, specs, members, publish):
        """Commit all cold bindings together, or verify a complete prior publication."""
        key = identifier(experiment_id)
        identity = (key, donor.principal, identifier(account_id), donor.operation_id,
                    donor.plan_sha256, donor.receipt['artifact_sha256'], digest(specs))
        operations = [variant.operation_id for variant, _ in members]
        if (not 2 <= len(members) <= 16 or len(members) != len(specs)
                or len(set(operations)) != len(members) or donor.operation_id in operations
                or len({launch for _, launch in members}) != len(members)):
            raise PreparationAuthorityError('conflict')
        metadata = []
        for ordinal, ((variant, launch), spec) in enumerate(zip(members, specs, strict=True), 1):
            public = variant.frozen['public']
            if (variant.principal != donor.principal or variant.project_id != donor.project_id
                    or variant.project_revision != donor.project_revision
                    or variant.display_graph_id != donor.display_graph_id
                    or public['scope'] != donor.frozen['public']['scope']
                    or public['options']['seed'] != spec['seed'] or public['options']['max_rounds'] != spec['rounds']
                    or len(public['actors']) != spec['actors']
                    or public['actors'] != donor.frozen['public']['actors'][:spec['actors']]):
                raise PreparationAuthorityError('conflict')
            if len(json.dumps(variant.frozen, ensure_ascii=True, allow_nan=False,
                              separators=(',', ':'))) > 16 * 1024 * 1024:
                raise PreparationAuthorityError('result_too_large')
            metadata.append((ordinal, variant.operation_id, launch, spec['seed'], spec['model']))
        with transaction(self._connect) as conn:
            conn.execute("SELECT pg_advisory_xact_lock(720107, hashtext(%s))", (str(key),))
            for operation in sorted(operations):
                self._lock_operation(conn, operation)
            if _reserved_restore_operation(conn, operations):
                raise PreparationAuthorityError('conflict')
            self._lock_settled_seed_donor(conn, donor, account_id, scope)
            saved = conn.execute(
                'SELECT experiment_id,principal,account_id,donor_operation_id,donor_plan_sha256,'
                'donor_artifact_sha256,request_sha256 FROM mf_preparation.controlled_variants '
                'WHERE experiment_id=%s', (key,)).fetchone()
            if saved is not None:
                if saved != identity:
                    raise PreparationAuthorityError('conflict')
                actual = conn.execute(
                    'SELECT ordinal,operation_id,launch_id,seed,model_label FROM mf_preparation.controlled_members '
                    'WHERE experiment_id=%s ORDER BY ordinal', (key,)).fetchall()
                if actual != metadata:
                    raise PreparationAuthorityError('preparation_uncertain')
            else:
                if conn.execute(
                    'SELECT operation_id FROM mf_preparation.plans WHERE operation_id=ANY(%s) '
                    'UNION ALL SELECT alternate_operation_id FROM mf_preparation.seed_pairs '
                    'WHERE alternate_operation_id=ANY(%s)', (operations, operations),
                ).fetchone():
                    raise PreparationAuthorityError('conflict')
                conn.execute(
                    'INSERT INTO mf_preparation.controlled_variants(experiment_id,principal,account_id,'
                    'donor_operation_id,donor_plan_sha256,donor_artifact_sha256,request_sha256) '
                    'VALUES(%s,%s,%s,%s,%s,%s,%s)', identity)
            for (variant, _), fields in zip(members, metadata, strict=True):
                receipt = publish(variant, replay=saved is not None)
                if saved is None:
                    conn.execute(
                        'INSERT INTO mf_preparation.plans(operation_id,principal,project_id,project_revision,'
                        'display_graph_id,request_sha256,plan_sha256,frozen,state,stage,completed,receipt,controlled_id) '
                        "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'ready','ready',100,%s,%s)",
                        (variant.operation_id, variant.principal, variant.project_id,
                         variant.project_revision, variant.display_graph_id, variant.request_sha256,
                         variant.plan_sha256, Jsonb(variant.frozen), Jsonb(receipt), key))
                    conn.execute(
                        'INSERT INTO mf_preparation.controlled_members(experiment_id,ordinal,operation_id,'
                        'launch_id,seed,model_label) VALUES(%s,%s,%s,%s,%s,%s)', (key, *fields))
                if self._get(conn, donor.principal, variant.operation_id) != replace(variant, receipt=receipt):
                    raise PreparationAuthorityError('preparation_uncertain')

    def queue(self, principal, operation_id, plan_sha256, budget_attempt_id):
        with transaction(self._connect) as conn:
            row = self._get(conn, principal, operation_id, True)
            if row.plan_sha256 != sha(plan_sha256):
                raise PreparationAuthorityError('conflict')
            if _restored_row_exists(conn, row):
                raise PreparationAuthorityError('conflict')
            if row.state != 'planned':
                return row, False
            # Lock actual authority at dispatch admission, preventing a revision
            # update racing the host's earlier source/binding reauthorization.
            project = conn.execute('SELECT current_revision FROM mf_app.projects WHERE principal=%s AND project_id=%s FOR UPDATE', (principal, row.project_id)).fetchone()
            if project is None or project[0] != row.project_revision:
                raise PreparationAuthorityError('conflict')
            attempt = uuid4()
            conn.execute("UPDATE mf_preparation.plans SET state='queued',stage='queued',attempt_id=%s,budget_attempt_id=%s,updated_at=now() WHERE operation_id=%s", (attempt, identifier(budget_attempt_id), row.operation_id))
            return self._get(conn, principal, row.operation_id), True

    def _lock_dispatch_authority(self, conn, expected, scope):
        from nexaweave_knowledge.bindings import ScopeBindingStore
        from nexaweave_knowledge.operations import LedgerError

        if (scope.project_id != expected.project_id
                or scope.model_dump(mode='json') != expected.frozen['public']['scope']):
            raise PreparationAuthorityError('conflict')
        try:
            ScopeBindingStore(self._connect).resolve_for_write(
                conn, expected.principal, expected.display_graph_id, scope)
        except LedgerError:
            raise PreparationAuthorityError('conflict') from None
        project = conn.execute(
            'SELECT workspace_id,current_revision FROM mf_app.projects '
            'WHERE principal=%s AND project_id=%s FOR SHARE',
            (expected.principal, expected.project_id)).fetchone()
        if (project != (scope.workspace_id, expected.project_revision)
                or self._get(conn, expected.principal, expected.operation_id, True) != expected):
            raise PreparationAuthorityError('conflict')

    def recover_publication(self, expected, account_id, scope, verify):
        """Finish only the missing READY write after the original owner settled."""
        from .budget import ReservationState

        if (expected.state not in {'preparing', 'uncertain'} or not expected.model_calls_started
                or expected.receipt is not None or expected.attempt_id is None or expected.budget_attempt_id is None):
            raise PreparationAuthorityError('conflict')
        with transaction(self._connect) as conn:
            self._lock_dispatch_authority(conn, expected, scope)
            prior = self._prepared_budget(conn, expected, account_id, scope)
            if prior.state != ReservationState.settled or type(prior.receipt) is not PreparedBudgetReceipt:
                raise PreparationAuthorityError('conflict')
            # No provider, scheduling or file writes. Validate the publication
            # while the exact attempt and its existing settlement are fenced.
            receipt = verify()
            if prior.receipt != PreparedBudgetReceipt(expected.operation_id, expected.budget_attempt_id,
                                                       prior.fingerprint, sha(receipt['artifact_sha256'])):
                raise PreparationAuthorityError('conflict')
            conn.execute("UPDATE mf_preparation.plans SET state='ready',stage='ready',completed=100,"
                         "receipt=%s,error_code=NULL,updated_at=now() WHERE operation_id=%s AND attempt_id=%s",
                         (Jsonb(receipt), expected.operation_id, expected.attempt_id))
            return self._get(conn, expected.principal, expected.operation_id)

    def claim(self, principal, dispatch, *, account_id=None, ceiling=None):
        from nexaweave_knowledge.contracts import KnowledgeScope
        from .budget import ReservationState

        dispatch = PreparationDispatch.from_wire(dispatch)
        with transaction(self._connect) as conn:
            row = self._get(conn, principal, dispatch.operation_id)
            if (row.plan_sha256 != dispatch.plan_sha256 or row.attempt_id != dispatch.attempt_id
                    or row.state != 'queued' or row.model_calls_started or row.budget_attempt_id is None):
                raise PreparationAuthorityError('conflict')
            scope = KnowledgeScope.model_validate_json(json.dumps(row.frozen['public']['scope']))
            self._lock_dispatch_authority(conn, row, scope)
            if account_id is not None or ceiling is not None:
                prior = self._prepared_budget(conn, row, account_id, scope)
                if prior.state != ReservationState.reserved or prior.ceiling_microusd != ceiling:
                    raise PreparationAuthorityError('conflict')
            conn.execute("UPDATE mf_preparation.plans SET state='preparing',stage='reading',updated_at=now() WHERE operation_id=%s", (row.operation_id,))
            return self._get(conn, principal, row.operation_id)

    def update(self, principal, dispatch, *, state='preparing', stage='reading', completed=0,
               calls_started=False, receipt=None, error_code=None):
        dispatch = PreparationDispatch.from_wire(dispatch)
        if (state not in {'preparing', 'ready', 'failed', 'cancelled', 'uncertain'}
                or type(completed) is not int or not 0 <= completed <= 100
                or stage not in {'reading', 'generating_profiles', 'generating_config', 'publishing', 'ready', 'failed', 'cancelled', 'uncertain'}
                or (state == 'ready') != (receipt is not None)):
            raise PreparationAuthorityError('invalid_request')
        with transaction(self._connect) as conn:
            row = self._get(conn, principal, dispatch.operation_id, True)
            if row.state != 'preparing' or row.attempt_id != dispatch.attempt_id or row.plan_sha256 != dispatch.plan_sha256:
                raise PreparationAuthorityError('conflict')
            if state == 'ready' and (not row.model_calls_started or completed != 100 or stage != 'ready' or error_code is not None):
                raise PreparationAuthorityError('conflict')
            conn.execute('UPDATE mf_preparation.plans SET state=%s,stage=%s,completed=%s,model_calls_started=%s,receipt=%s,error_code=%s,updated_at=now() WHERE operation_id=%s',
                         (state, stage, completed, row.model_calls_started or calls_started, Jsonb(receipt) if receipt else None, error_code, row.operation_id))
            return self._get(conn, principal, row.operation_id)
