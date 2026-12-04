"""Focused restored READY DTO and bounded read authority case."""

from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from types import SimpleNamespace
from uuid import UUID

import pytest

from app import create_app
from app.services.durable_preparation_host import DurablePreparationHost
from app.services.knowledge_preparation_facade import KnowledgePreparationFacade
from app.services.knowledge_read_facade import ReadHostSettings
from app.services.preparation_client import PreparationError, digest, file_names, validate_result
from nexaweave_execution import preparation_store as storage
from nexaweave_execution.preparation_contracts import document_envelope
from nexaweave_knowledge.bindings import ScopeBindingStore
from nexaweave_knowledge.contracts import KnowledgeScope
from nexaweave_storage.research_bundle import canonical
from nexaweave_storage.research_import import _receipt_digest


def uid(number):
    return str(UUID(int=number))


def pin(raw):
    return sha256(raw).hexdigest()


def test_restored_ready_status_and_start_require_exact_cold_authority(monkeypatch):
    owner, display = 'owner', 'target_graph'
    workspace, project, graph, operation, revision = uid(1), uid(2), uid(3), uid(4), 3
    scope = dict(schema_version=1, workspace_id=workspace, project_id=project, graph_id=graph,
                 layer='source', run_id=None, branch_id=None)
    source = dict(source_revision=uid(5), source_name='Retained', source_sha256=pin(b'A'))
    passage = dict(evidence_id=uid(6), start=0, end=1, page=None, excerpt_sha256=pin(b'A'))
    snapshot = dict(source, text='A', passages=[dict(passage, excerpt='A')])
    options = dict(types=None, max_agents=2, seed=7, platforms=['reddit'], max_rounds=1,
                   simulation_requirement='A retained question')
    actors = [dict(source_entity_uuid=uid(n), name='Actor ' + str(n), labels=['Person']) for n in (9, 8)]
    frozen_graph = dict(graph_id=display, nodes=[
        dict(uuid=actor['source_entity_uuid'], name=actor['name'], labels=actor['labels'],
             evidence_ids=[passage['evidence_id']]) for actor in actors
    ], edges=[])
    identity = dict(schema_version=2, display_graph_id=display, scope=scope, project_revision=revision,
                    operation_id=operation, source=source, sources=[source], options=options,
                    actors=actors, projection_sha256=digest(frozen_graph))
    public = dict(identity, plan_sha256=digest(identity))
    request = dict(schema_version=2, operation_id=operation, source_revision=source['source_revision'],
                   source_revisions=[source['source_revision']], options=options)
    frozen = dict(public=public, plan_identity=identity, request=request, sources=[snapshot],
                  source_text=document_envelope([snapshot]), graph=frozen_graph)
    plan = public['plan_sha256']
    files = [dict(name=name, size=1, sha256=pin(b'x')) for name in file_names(options['platforms'])]
    simulation = 'sim_' + UUID(operation).hex
    receipt = dict(simulation_id=simulation, files=files,
                   artifact_sha256=digest({'schema_version': 1, 'files': files}))
    row = storage.PreparationRecord(UUID(operation), owner, UUID(project), revision, display, 'a' * 64, plan,
        frozen, 'ready', 'ready', 100, None, None, False, receipt, None)
    now = datetime(2026, 11, 21, tzinfo=timezone.utc)
    origin = dict(workspace_id=uid(10), project_id=uid(11), graph_id=uid(12), revision=2, project_sha256='b' * 64)
    retained, payload, transfer = 'c' * 64, 'd' * 64, 'e' * 64
    imported = {'origin_project': {**origin, 'digest': origin['project_sha256']},
                'sources': [dict(source_revision=uid(15), imported_source_revision=uid(5),
                    passages=[dict(evidence_id=uid(16), imported_evidence_id=uid(6))])]}
    import_digest = _receipt_digest(
        SimpleNamespace(target_project_id=UUID(project), artifact_sha256=retained, payload_sha256=payload),
        2, now, imported,
    )
    provenance = dict(
        schema_version=1, kind='mirofish_restored_ready_projection', transfer_sha256=transfer,
        retained_artifact_sha256=retained, origin={'project': origin},
        target=dict(workspace_id=workspace, project_id=project, graph_id=graph, display_graph_id=display,
                    revision=revision, operation_id=operation, simulation_id=simulation, restored_at=now.isoformat()),
        target_artifact_sha256=receipt['artifact_sha256'],
        lineage=dict(graph={origin['graph_id']: graph}, sources={uid(15): uid(5)}, evidence={uid(16): uid(6)},
                     entities={}, edges={}, episodes={}),
        sources=[dict(source_revision=uid(5), text_sha256=source['source_sha256'], byte_length=1,
                      codepoint_length=1, passages=[passage])],
        native_controls={key: options[key] for key in ('platforms', 'seed', 'max_rounds')},
    )
    authority = dict(
        schema_version=1, kind='mirofish_restored_ready_authority', projection=provenance,
        projection_sha256=pin(canonical(provenance)), target_principal=owner, target_plan_sha256=plan,
        retained_import_provenance_sha256=import_digest,
    )
    proof_sha = pin(canonical(authority))
    proof = (UUID(operation), None, UUID(project), transfer, retained, receipt['artifact_sha256'], proof_sha, authority,
             payload, UUID(origin['project_id']), origin['revision'], 2, now, imported, import_digest)
    selected = {'proof': proof, 'revision': revision, 'scope': True, 'changed_text': False}
    active = False

    class Connection:
        def execute(self, sql, params=()):
            assert active
            if sql.startswith('SELECT to_regclass'):
                result = (True,)
            elif 'FROM mf_app.projects' in sql:
                assert params == (owner, UUID(project)) and 'FOR SHARE' in sql
                result = UUID(workspace), selected['revision']
            else:
                assert 'mf_app.research_imports' in sql and params == (owner, UUID(operation))
                result = selected['proof']
            return SimpleNamespace(fetchone=lambda: result)

    connection = Connection()

    @contextmanager
    def transaction(factory):
        nonlocal active
        assert factory() is connection and not active
        active = True
        try:
            yield connection
        finally:
            active = False

    def binding(_store, conn, principal, graph_id, expected):
        assert active and conn is connection
        assert (principal, graph_id, expected.model_dump(mode='json')) == (owner, display, scope)
        if not selected['scope']:
            from nexaweave_knowledge.operations import Conflict
            raise Conflict('fixture binding conflict')

    def get(conn, principal, op, *, lock=False):
        assert active and conn is connection
        if (principal, UUID(str(op))) != (owner, UUID(operation)):
            raise storage.PreparationAuthorityError('not_found')
        return row

    owned_scope = KnowledgeScope.model_validate_json(canonical(scope))

    def resolve(principal, graph_id):
        assert (principal, graph_id) == (owner, display)
        bound = owned_scope if selected['scope'] else owned_scope.model_copy(update={'graph_id': UUID(uid(19))})
        return SimpleNamespace(scope=bound, principal=owner, display_graph_id=display)

    def project_record(principal, project_id):
        assert (principal, project_id) == (owner, UUID(project))
        return SimpleNamespace(project_id=UUID(project), workspace_id=UUID(workspace),
                               principal=owner, revision=selected['revision'])

    def source_record(principal, project_id, source_revision):
        assert (principal, project_id, source_revision) == (owner, UUID(project), UUID(source['source_revision']))
        retained_text = 'B' if selected['changed_text'] else 'A'
        return SimpleNamespace(project_id=UUID(project), source_revision=source_revision,
                               name=source['source_name'], text=retained_text, codepoint_length=1,
                               text_sha256=pin(retained_text.encode()), passages=(SimpleNamespace(
                                   **dict(passage, evidence_id=UUID(passage['evidence_id']), excerpt='A')),))

    def forbidden(*args, **kwargs):
        pytest.fail('cold read reached authorization, dispatch or artifacts')

    monkeypatch.setattr(storage, 'transaction', transaction)
    monkeypatch.setattr(ScopeBindingStore, 'resolve_for_write', binding)
    store = storage.PreparationStore(lambda: connection)
    monkeypatch.setattr(store, '_get', get)
    host = object.__new__(DurablePreparationHost)
    host.principal, host.display_graph_id, host.scope_dto, host.store = owner, display, scope, store
    host.bindings = SimpleNamespace(resolve=resolve)
    host.projects = SimpleNamespace(get=project_record)
    host.sources = SimpleNamespace(get_source=source_record)
    host.authorization = host._artifacts = host.scheduler = forbidden
    host.budget = SimpleNamespace(reserve_prepared=forbidden)
    payload_ref = dict(schema_version=1, operation_id=operation, plan_sha256=plan)
    token = '0123456789abcdef' * 4
    settings = ReadHostSettings('python', 'read_bootstrap.py', token, owner, display, scope, {})
    host.settings = settings
    monkeypatch.setenv('NEXAWEAVE_APP_MODE', 'research_local')
    monkeypatch.delenv('FLASK_HOST', raising=False)
    monkeypatch.delenv('NEXAWEAVE_ALLOWED_ORIGINS', raising=False)
    monkeypatch.setattr(ReadHostSettings, 'from_config', classmethod(lambda cls, config: settings))
    app = create_app(preparation_facade=KnowledgePreparationFacade(settings, host=host))
    client = app.test_client()
    prefix = f'/api/preparation/{display}/'
    authenticated = {'Authorization': 'Bearer ' + token}

    def post(method, payload=payload_ref, headers=authenticated):
        response = client.post(prefix + method, json=payload, headers=headers)
        assert response.headers['Cache-Control'] == 'no-store'
        return response

    def refused(method, code, status_code, payload=payload_ref, headers=authenticated):
        response = post(method, payload, headers)
        assert response.status_code == status_code, response.json
        assert response.json == {'success': False, 'error': {'code': code}}

    status_response = post('status')
    start_response = post('start')
    assert status_response.status_code == start_response.status_code == 200
    assert status_response.json['success'] is True and start_response.json == status_response.json
    status = status_response.json['data']
    assert status['ready_origin'] == {'kind': 'portable_restore', 'provenance_sha256': proof_sha}
    assert status['actors'] == actors and status['plan_sha256'] == plan

    for change in (
        {'model_calls_started': True}, {'ready_origin': {'kind': 'portable_restore', 'provenance_sha256': 'Z' * 64}},
        {'state': 'preparing', 'receipt': None, 'progress': {'stage': 'reading', 'completed': 1, 'total': 100}},
        {'receipt': dict(receipt, artifact_sha256='0' * 64)},
    ):
        with pytest.raises(PreparationError, match='^invalid_reply$'):
            validate_result(dict(status, **change), display, scope, payload_ref, 'status')

    generated = dict(status, model_calls_started=True)
    generated.pop('ready_origin')
    with pytest.raises(PreparationError, match='^invalid_reply$'):
        validate_result(generated, display, scope, payload_ref, 'status')
    generated['actors'] = sorted(actors, key=lambda actor: actor['source_entity_uuid'])
    identity = dict(public, actors=generated['actors'])
    identity.pop('plan_sha256')
    generated['plan_sha256'] = digest(identity)
    assert validate_result(generated, display, scope, dict(payload_ref, plan_sha256=generated['plan_sha256']),
                           'status') == generated

    for method in ('status', 'start'):
        refused(method, 'unauthorized', 401, headers={})
        refused(method, 'not_found', 404, dict(payload_ref, operation_id=uid(20)))
        refused(method, 'conflict', 409, dict(payload_ref, plan_sha256='0' * 64))
        selected['changed_text'] = True
        refused(method, 'conflict', 409)
        selected['changed_text'] = False
        selected['scope'] = False
        refused(method, 'conflict', 409)
        selected['scope'] = True
        selected['revision'] = revision + 1
        refused(method, 'conflict', 409)
        selected['revision'] = revision
        selected['proof'] = None
        refused(method, 'conflict', 409)
        selected['proof'] = proof

    origin_read = store.restored_ready_origin

    def revise_after_origin(*args):
        durable_origin = origin_read(*args)
        selected['revision'] = revision + 1
        return durable_origin

    with monkeypatch.context() as changed:
        changed.setattr(store, 'restored_ready_origin', revise_after_origin)
        refused('status', 'conflict', 409)
    selected['revision'] = revision

    for proof_override, error in (
        ((None, UUID(uid(13)), *proof[2:]), 'conflict'),
        ((*proof[:6], '0' * 64, *proof[7:]), 'preparation_uncertain'),
        ((*proof[:-1], '0' * 64), 'preparation_uncertain'),
    ):
        selected['proof'] = proof_override
        with pytest.raises(storage.PreparationAuthorityError, match=f'^{error}$'):
            store.restored_ready_origin(row, scope)
    selected['proof'] = proof
    selected['revision'] += 1
    with pytest.raises(storage.PreparationAuthorityError, match='^conflict$'):
        store.restored_ready_origin(row, scope)
    selected['revision'] = revision
    selected['scope'] = False
    with pytest.raises(storage.PreparationAuthorityError, match='^conflict$'):
        store.restored_ready_origin(row, scope)
