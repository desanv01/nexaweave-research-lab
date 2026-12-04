"""Focused host publication with the graph and source contract left intact."""

from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from uuid import UUID

import pytest

from app.services import portable_ready_publication as publication
from app.services.durable_preparation_host import DurablePreparationHost, validate_graph
from app.services.preparation_client import PreparationError, digest
from nexaweave_execution.preparation_contracts import selected_document_envelope
from nexaweave_storage.research_bundle import canonical, decode
from nexaweave_storage.research_import import ImportPlan
from nexaweave_storage.source import PassageRecord, SourceRecord
from test_portable_ready_graph import candidate, inputs


def test_portable_ready_publication_preserves_graph_fence_through_commit_and_replay(
        inputs, tmp_path, monkeypatch):
    projection = inputs['projection']
    files = dict(projection.files)
    config = decode(files['simulation_config.json'])
    config['simulation_requirement'] = 'Restore a retained two-actor scenario'
    files['simulation_config.json'] = canonical(config)
    projection = candidate(files, projection.provenance)
    retained = inputs['retained']
    binding, project = inputs['binding'], inputs['project']
    graph = deepcopy(inputs['graph'])
    principal, display = inputs['principal'], binding.display_graph_id
    scope = binding.scope
    target = projection.provenance['target']
    pin = 'd' * 64
    plan = ImportPlan(principal, project.project_id, project.revision,
                      retained.receipt.artifact_sha256, 'e' * 64, '{}', '{}')
    ready = {'project': projection.provenance['origin']['project'],
             'sources': [{'fixture': 'selectors from the exact verified transfer'}]}
    source_id = UUID(retained.sources[0][1])
    selectors = projection.provenance['sources'][0]['passages']
    passages = tuple(
        PassageRecord(UUID(item['evidence_id']), source_id, project.project_id,
                      item['start'], item['end'], item['page'], char, item['excerpt_sha256'])
        for item, char in zip(selectors, 'AB', strict=True)
    )
    source = SourceRecord(project.project_id, source_id, 'Retained text', 'AB',
                          projection.provenance['sources'][0]['text_sha256'], 2, 2,
                          binding.created_at, passages)
    events, proofs = [], []
    active = dict(guard=False, transaction=False, operation=False, replay=False, refuse=False)

    class Connection:
        def execute(self, query, parameters):
            assert 'mf_preparation.restored_ready' in query and parameters == (UUID(target['operation_id']),)
            assert active['guard'] and active['transaction'] and active['operation']
            return SimpleNamespace(fetchone=lambda: (1,) if active['replay'] else None)

    connection = Connection()

    class GraphGuard:
        def __init__(self, factory):
            assert factory() is connection

        @contextmanager
        def read_scope(self, expected):
            assert expected == scope and not active['guard']
            active['guard'] = True
            events.append('guard-acquired')
            try:
                yield
            finally:
                assert not active['transaction']
                events.append('guard-released')
                active['guard'] = False

    @contextmanager
    def transaction(factory):
        with factory() as borrowed:
            assert borrowed is connection and active['guard'] and not active['transaction']
            active['transaction'] = True
            active['operation'] = False
            try:
                yield borrowed
            except BaseException:
                events.append('rollback')
                raise
            else:
                if active['operation']:
                    events.append('publication-committed')
                    active['replay'] = True
            finally:
                active['transaction'] = False
                active['operation'] = False

    def resolve(conn, owner, graph_id, expected):
        assert conn is connection and (owner, graph_id, expected) == (principal, display, scope)
        assert active['guard'] and active['transaction']
        events.append('binding-verified')
        return binding

    @contextmanager
    def verification_session(*, deadline, tick):
        assert active['guard'] and not active['transaction']
        assert deadline > 0
        tick()
        yield

    def read_graph(graph_id):
        assert graph_id == display and active['guard'] and not active['transaction']
        events.append('graph-read')
        return graph

    def lock_operation(conn, operation):
        assert conn is connection and UUID(str(operation)) == UUID(target['operation_id'])
        assert active['guard'] and active['transaction']
        active['operation'] = True
        events.append('operation-locked')

    def verify_retained(conn, admitted, **selectors):
        assert conn is connection and admitted is plan and active['operation']
        assert selectors == {'ready_project': ready['project'], 'ready_sources': ready['sources'],
                             'source_context': None}
        events.append('retained-verified')
        return retained

    class Projects:
        def __init__(self, lend):
            with lend() as conn:
                assert conn is connection

        def get(self, owner, project_id):
            assert active['transaction'] and active['guard'] and active['operation']
            assert (owner, project_id) == (principal, project.project_id)
            events.append('project-verified')
            return project

    def read_source(conn, owner, project_id, revision):
        assert conn is connection and active['guard'] and active['operation']
        assert (owner, project_id, revision) == (principal, project.project_id, source_id)
        return source

    def verify_projection(transfer, expected, submitted):
        assert (transfer, expected, submitted) == (b'exact transfer', pin, projection)
        assert not active['guard']
        return ready, projection

    def insert(conn, *, import_plan, ready, transfer_sha256, projection, frozen):
        assert conn is connection and active['operation'] and active['guard']
        assert import_plan is plan and transfer_sha256 == pin
        assert frozen['graph'] == validate_graph(graph, display)
        assert frozen['public']['projection_sha256'] == digest(frozen['graph'])
        assert frozen['public']['plan_sha256'] == digest(frozen['plan_identity'])
        assert frozen['public']['options']['simulation_requirement'] == config['simulation_requirement']
        assert frozen['request']['source_revisions'] == [str(source_id)]
        assert frozen['sources'][0]['text'] == 'AB'
        assert frozen['sources'][0]['passages'][1]['evidence_id'] == str(passages[1].evidence_id)
        assert 'AB' in frozen['source_text']
        proof = SimpleNamespace(
            receipt=projection.receipt, plan_sha256=frozen['public']['plan_sha256'],
            state='ready', stage='ready', completed=100, model_calls_started=False,
            attempt_id=None, budget_attempt_id=None,
        )
        proofs.append((projection, proof))
        events.append('row-staged')
        return proof

    def artifact_reader(row, path):
        assert active['guard'] and active['transaction'] and active['operation']
        assert path == tmp_path / target['simulation_id'] and row is proofs[-1][1]
        events.append('artifact-verified')
        return row.receipt

    def publish_artifacts(root, projection, *, verify, check, replay=False):
        assert active['guard'] and active['transaction'] and active['operation']
        assert root == tmp_path and projection == proofs[-1][0] and active['replay'] is replay
        events.append('artifact-replay' if replay else 'artifact-new')
        check()
        receipt = verify(Path(root) / target['simulation_id'])
        return {} if active['refuse'] else receipt

    host = object.__new__(DurablePreparationHost)
    host.principal, host.display_graph_id, host.scope_dto = principal, display, scope.model_dump(mode='json')
    host.bindings = SimpleNamespace(resolve_for_write=resolve)
    host.reader = SimpleNamespace(
        _settings=SimpleNamespace(principal=principal, display_graph_id=display, scope=host.scope_dto),
        parent_verification_session=verification_session, graph_data=read_graph,
    )
    host.root = tmp_path
    host.store = SimpleNamespace(_connect=lambda: connection, _lock_operation=lock_operation,
                                 publish_restored_ready=insert)
    host._artifacts = artifact_reader
    writer = ModuleType('app.services.portable_ready_artifact_publication')
    writer.publish_ready_artifacts = publish_artifacts
    monkeypatch.setitem(sys.modules, writer.__name__, writer)
    monkeypatch.setattr(publication, 'Ledger', GraphGuard)
    monkeypatch.setattr(publication, 'transaction', transaction)
    monkeypatch.setattr(publication, 'ProjectStore', Projects)
    monkeypatch.setattr(publication.SourceStore, '_read_source', staticmethod(read_source))
    monkeypatch.setattr(publication, '_verified_projection', verify_projection)
    monkeypatch.setattr(publication, 'verify_persisted_retained_lineage', verify_retained)

    def run():
        return publication.publish_portable_ready(
            host, transfer=b'exact transfer', transfer_sha256=pin, import_plan=plan, projection=projection,
        )

    def assert_committed(kind):
        assert events == [
            'guard-acquired', 'binding-verified', 'graph-read', 'binding-verified', 'operation-locked',
            'retained-verified', 'project-verified', 'row-staged', kind, 'artifact-verified',
            'binding-verified', 'project-verified', 'publication-committed', 'guard-released',
        ]

    first = run()
    assert_committed('artifact-new')
    events.clear()
    assert run() == first
    assert_committed('artifact-replay')

    events.clear()
    active['refuse'] = True
    with pytest.raises(PreparationError, match='^conflict$'):
        run()
    assert events[-3:] == ['artifact-verified', 'rollback', 'guard-released']

    events.clear()
    graph['nodes'][-1]['summary'] = 'Changed authoritative actor'
    with pytest.raises(PreparationError, match='^conflict$'):
        run()
    assert events[-3:] == ['project-verified', 'rollback', 'guard-released']
    assert not list(tmp_path.iterdir())


def test_selected_ready_publication_refuses_crossed_context_and_freezes_exact_windows(inputs, monkeypatch):
    legacy = inputs['projection']
    retained = inputs['retained']
    binding, project = inputs['binding'], inputs['project']
    scope, principal = binding.scope, inputs['principal']
    provenance = legacy.provenance
    source_id = UUID(retained.sources[0][1])
    first, last = [UUID(item['evidence_id']) for item in provenance['sources'][0]['passages']]
    text = 'A' + 'x' * 33000 + '猫'
    source_bytes = text.encode('utf-8')

    def window(evidence_id, start, page):
        excerpt = text[start:start + 1]
        return PassageRecord(evidence_id, source_id, project.project_id, start, start + 1, page,
                             excerpt, sha256(excerpt.encode('utf-8')).hexdigest())

    windows = (window(first, 0, 1), window(UUID(int=98765), 1, 2), window(last, len(text) - 1, 3))
    source = SourceRecord(project.project_id, source_id, 'Owned Unicode source', text,
                          sha256(source_bytes).hexdigest(), len(source_bytes), len(text),
                          binding.created_at, windows)
    selector = dict(source_revision=str(source_id), text_sha256=source.text_sha256,
                    byte_length=source.byte_length, codepoint_length=source.codepoint_length,
                    passages=[dict(evidence_id=str(item.evidence_id), start=item.start, end=item.end,
                                   page=item.page, excerpt_sha256=item.excerpt_sha256)
                              for item in (windows[-1], windows[0])])
    marker = dict(schema_version=1, kind='selected_passages')
    provenance.update(schema_version=2, source_context=marker, sources=[selector])
    files = dict(legacy.files)
    config = decode(files['simulation_config.json'])
    config['simulation_requirement'] = 'Restore the exact selected Unicode windows'
    files['simulation_config.json'] = canonical(config)
    projection = candidate(files, provenance)
    ready = dict(project=provenance['origin']['project'], sources=[], source_context=marker)
    plan = ImportPlan(principal, project.project_id, project.revision,
                      retained.receipt.artifact_sha256, 'e' * 64, '{}', '{}')

    def forbidden():
        pytest.fail('store reached before selected publication admission')

    host = object.__new__(DurablePreparationHost)
    host.principal = principal
    host.display_graph_id = binding.display_graph_id
    host.store = SimpleNamespace(_connect=forbidden, require_restored_ready_reconstruction=forbidden)
    monkeypatch.setattr(publication, 'verify_ready_material', lambda *args: (ready, {}))
    monkeypatch.setattr(publication, 'project_ready_material', lambda *args, **kwargs: projection)
    for submitted, reconstruction in (
        (candidate(files, dict(provenance, source_context=dict(marker, schema_version=2))),
         dict(reconstruction_sha256='f' * 64, verify_reconstruction=forbidden)),
        (projection, {}),
    ):
        with pytest.raises(PreparationError, match='^conflict$'):
            publication._publish_portable_ready(
                host, transfer=b'exact transfer', transfer_sha256='d' * 64, import_plan=plan,
                projection=submitted, **reconstruction,
            )

    connection = object()

    def read_source(conn, owner, project_id, revision):
        assert (conn, owner, project_id, revision) == (connection, principal, project.project_id, source_id)
        return source

    monkeypatch.setattr(publication.SourceStore, '_read_source', staticmethod(read_source))
    graph = validate_graph(inputs['graph'], binding.display_graph_id)
    qualified = publication.QualifiedReadyGraph(projection, digest(graph))
    frozen = publication._frozen_preparation(host, connection, plan, qualified, retained, graph, scope, lambda: None)
    selection = dict(marker, sources=[dict(source_revision=str(source_id), evidence_ids=[str(last), str(first)])])
    assert frozen['request']['options']['source_context'] == frozen['public']['options']['source_context'] == selection
    snapshot, = frozen['sources']
    assert [(item['evidence_id'], item['excerpt']) for item in snapshot['passages']] == [
        (str(last), '猫'), (str(first), 'A'),
    ]
    assert (snapshot['source_sha256'], snapshot['byte_length'], snapshot['codepoint_length']) == (
        source.text_sha256, source.byte_length, source.codepoint_length,
    )
    assert 'text' not in snapshot and frozen['source_text'] == selected_document_envelope([snapshot])
    assert frozen['public']['plan_sha256'] == digest(frozen['plan_identity'])

    drifted = deepcopy(provenance)
    drifted['sources'][0]['passages'][0]['page'] += 1
    qualified = publication.QualifiedReadyGraph(candidate(files, drifted), digest(graph))
    with pytest.raises(PreparationError, match='^conflict$'):
        publication._frozen_preparation(host, connection, plan, qualified, retained, graph, scope, lambda: None)
