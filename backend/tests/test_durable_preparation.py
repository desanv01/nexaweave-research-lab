"""Offline inherited generator fixtures. PG durability is qualified separately."""
from copy import deepcopy
from dataclasses import replace
import csv
import hashlib
import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from app.services.durable_preparation_host import DurablePreparationHost, BoundedChat, validate_graph
from app.services.preparation_client import PreparationError, digest, validate_payload
from app.services.knowledge_read_facade import KnowledgeReadFacade, ReadHostSettings
from nexaweave_execution.preparation_store import PreparationRecord, _record
from nexaweave_execution.preparation_contracts import PreparationAuthorityError
from nexaweave_execution.budget import ReservationState
from nexaweave_knowledge.contracts import KnowledgeScope
from test_provider_neutral_preparation import ByteClient, ScriptedChat, SCOPE, uid


def plan_request(source_revision=None):
    return {'schema_version': 1, 'operation_id': str(uuid4()),
            'source_revision': source_revision or str(uuid4()),
            'options': {'types': ['Person'], 'max_agents': 1, 'seed': 7,
                        'platforms': ['twitter', 'reddit'], 'max_rounds': 2,
                        'simulation_requirement': '讨论技术'}}


def status_request(dto):
    return {'schema_version': 1, 'operation_id': dto['operation_id'], 'plan_sha256': dto['plan_sha256']}


class MemoryStore:
    """Pure activity seam; never offered as durable production authority."""
    def __init__(self):
        self.rows = {}

    def get(self, principal, operation, plan_sha256=None):
        key = str(operation)
        if key not in self.rows or self.rows[key].principal != principal:
            raise PreparationAuthorityError('not_found')
        row = self.rows[key]
        if plan_sha256 is not None and row.plan_sha256 != plan_sha256:
            raise PreparationAuthorityError('conflict')
        return row

    def put(self, principal, frozen):
        public = frozen['public']
        row = PreparationRecord(UUID(public['operation_id']), principal, UUID(public['scope']['project_id']),
            public['project_revision'], public['display_graph_id'], digest(frozen['request']),
            public['plan_sha256'], deepcopy(frozen), 'planned', 'planned', 0, None, None, False, None, None)
        _record(tuple(row.__dict__.values()))
        self.rows[public['operation_id']] = row
        return row

    def queue(self, principal, operation, plan_sha256, budget_attempt_id):
        row = self.get(principal, operation, plan_sha256)
        if row.state != 'planned':
            return row, False
        row = replace(row, state='queued', stage='queued', attempt_id=uuid4(), budget_attempt_id=budget_attempt_id)
        self.rows[str(operation)] = row
        return row, True

    def claim(self, principal, dispatch, *, account_id=None, ceiling=None):
        from nexaweave_execution.preparation_contracts import PreparationDispatch
        dispatch = PreparationDispatch.from_wire(dispatch)
        row = self.get(principal, dispatch.operation_id, dispatch.plan_sha256)
        if row.state != 'queued' or row.attempt_id != dispatch.attempt_id:
            raise PreparationAuthorityError('conflict')
        row = replace(row, state='preparing', stage='reading')
        self.rows[str(row.operation_id)] = row
        return row

    def update(self, principal, dispatch, **changes):
        row = self.get(principal, dispatch.operation_id, dispatch.plan_sha256)
        if row.state != 'preparing' or row.attempt_id != dispatch.attempt_id:
            raise PreparationAuthorityError('conflict')
        started = changes.pop('calls_started', False)
        row = replace(row, **changes, model_calls_started=row.model_calls_started or started)
        self.rows[str(row.operation_id)] = row
        return row


class MemoryBudget:
    def __init__(self):
        self.rows, self.starts, self.settles = {}, 0, 0

    def reserve_prepared(self, principal, account, scope, operation, plan, ceiling):
        self.rows.setdefault(str(operation), SimpleNamespace(state=ReservationState.reserved, attempt_id=uuid4()))
        return self.rows[str(operation)]

    def start(self, principal, account, operation, attempt):
        row = self.rows[str(operation)]
        assert row.state == ReservationState.reserved and row.attempt_id == attempt
        row.state = ReservationState.started
        self.starts += 1

    def settle_prepared(self, *args):
        self.settles += 1

    def mark_uncertain(self, principal, account, operation, attempt, code):
        self.rows[str(operation)].state = ReservationState.uncertain

    def release_undispatched(self, principal, account, operation, attempt):
        self.rows[str(operation)].state = ReservationState.released


def offline_host(tmp_path, *, chat=None, authorized=True):
    transport = ByteClient()
    settings = ReadHostSettings('python', 'read_bootstrap.py', 'fixture-token', 'owner', 'display-1', SCOPE, {})
    facade = KnowledgeReadFacade(settings, client_factory=lambda: transport)
    chat = chat or ScriptedChat()
    host = DurablePreparationHost(settings=settings, connection_factory=lambda: None,
        read_facade=facade, artifact_root=tmp_path, account_id=uuid4(), ceiling_microusd=4,
        authorize=lambda: authorized, chat_client_factory=lambda: chat,
        model_name='scripted', base_url='injected://fixture', scheduler=lambda wire: None)
    host.store, host.budget = MemoryStore(), MemoryBudget()
    scope = KnowledgeScope.model_validate_json(json.dumps(SCOPE))
    source = SimpleNamespace(name='retained', text='公开源文', text_sha256=hashlib.sha256('公开源文'.encode()).hexdigest())
    project = SimpleNamespace(revision=1)
    def owned(revision, *, expected_revision=None):
        if expected_revision is not None and project.revision != expected_revision:
            raise PreparationError('conflict')
        return scope, project, source
    host._owned = owned
    return host, chat, transport, project


def multisource_host(tmp_path, *, chat=None, contents=('PDF 原文 😀', 'DOCX 表格 雪')):
    """Real inherited generators, injected authority/projection; no real PG here."""
    host, chat, transport, project = offline_host(tmp_path, chat=chat)
    scope = KnowledgeScope.model_validate_json(json.dumps(SCOPE))
    project.project_id = scope.project_id
    records = {}
    for index, content in enumerate(contents):
        revision, evidence = str(uuid4()), UUID(uid(900 + index))
        passage = SimpleNamespace(evidence_id=evidence, start=0, end=len(content), page=index + 1,
            excerpt=content, excerpt_sha256=hashlib.sha256(content.encode()).hexdigest())
        records[revision] = SimpleNamespace(project_id=scope.project_id, source_revision=UUID(revision),
            name=('PDF original', 'DOCX table')[index] if index < 2 else 'text source %d' % index, text=content,
            text_sha256=hashlib.sha256(content.encode()).hexdigest(), codepoint_length=len(content),
            passages=(passage,))
    def owned(revision, *, expected_revision=None):
        if expected_revision is not None and expected_revision != project.revision:
            raise PreparationError('conflict')
        if revision not in records:
            raise PreparationError('not_found')
        return scope, project, records[revision]
    host._owned = owned

    def owned_sources(revisions, *, expected_revision=None, check=None, validate_record=None):
        retained = []
        for index, revision in enumerate(revisions):
            if check is not None:
                check()
            current_scope, current_project, record = host._owned(revision, expected_revision=expected_revision)
            if check is not None:
                check()
            if (current_scope, current_project) != (scope, project):
                raise PreparationError('conflict')
            if (record.project_id != scope.project_id or str(record.source_revision) != revision
                    or not record.passages or record.codepoint_length > 32768):
                raise PreparationError('invalid_request')
            if validate_record is not None:
                validate_record(current_scope, current_project, index, record)
            retained.append(record)
        return scope, project, tuple(retained)

    host._owned_sources = owned_sources
    original_call = transport.call
    def projected(raw):
        reply = json.loads(original_call(raw))
        for fact in reply['result']['facts']:
            fact['evidence_ids'] = [uid(900 + index) for index in range(len(records))]
        return json.dumps(reply, ensure_ascii=False).encode()
    transport.call = projected
    payload = dict(plan_request(next(iter(records))), schema_version=2, source_revisions=list(records))
    return host, chat, transport, project, records, payload


def test_v2_preparation_complete_envelope_reaches_inherited_config_and_recovery(tmp_path):
    host, chat, transport, project, records, payload = multisource_host(tmp_path)
    planned = host.plan(payload)
    assert planned['schema_version'] == 2 and planned['sources'][0] == planned['source']
    assert [s['source_revision'] for s in planned['sources']] == payload['source_revisions']
    row = host.store.get('owner', payload['operation_id'])
    from nexaweave_execution.preparation_contracts import document_envelope
    assert row.frozen['source_text'] == document_envelope(row.frozen['sources'])
    assert json.loads(row.frozen['source_text'])['sources'][1]['text'] == 'DOCX 表格 雪'
    before_reads = len(transport.calls)
    assert host.plan(payload)['plan_sha256'] == planned['plan_sha256']
    assert len(transport.calls) == before_reads and not chat.calls
    host.start(status_request(planned))
    host.generate(host.store.get('owner', payload['operation_id']).dispatch.to_wire())
    ready = host.status(status_request(planned))
    assert ready['schema_version'] == 2 and ready['state'] == 'ready'
    config_calls = [call['messages'][-1]['content'] for call in chat.calls
                    if any(key in call['messages'][-1]['content'] for key in ('total_simulation_hours', 'hot_topics'))]
    assert len(config_calls) == 2
    assert all(row.frozen['source_text'] in prompt for prompt in config_calls)
    root = tmp_path / ready['receipt']['simulation_id']
    grounding = json.loads((root / 'source_grounding.json').read_bytes())
    assert set(grounding) == {uid(10)} and grounding[uid(10)]['evidence_ids'] == [uid(900), uid(901)]
    request, native = host.bind_native(status_request(planned), run_id=uuid4(), runtime_sha256='a' * 64, model_factory=dict)
    assert request.artifact_sha256 == ready['receipt']['artifact_sha256']
    project.revision = 2
    assert host.status(status_request(planned))['state'] == 'ready'
    with pytest.raises(PreparationError):
        host.bind_native(status_request(planned), run_id=uuid4(), runtime_sha256='a' * 64, model_factory=dict)


def test_v2_selected_passages_keep_long_source_and_graph_within_owned_evidence(tmp_path, monkeypatch):
    from nexaweave_execution.preparation_contracts import selected_document_envelope

    host, chat, _, _ = offline_host(tmp_path)
    scope = KnowledgeScope.model_validate_json(json.dumps(SCOPE))
    project = SimpleNamespace(principal='owner', project_id=scope.project_id, workspace_id=scope.workspace_id,
                              revision=1)
    binding = SimpleNamespace(principal='owner', display_graph_id=host.display_graph_id, scope=scope)
    revision = uuid4()
    first, other, second, foreign = map(uid, (911, 912, 913, 914))
    omitted = 'Unselected window marker'
    content = '保留😀第一段' + '长' * 17000 + omitted + '长' * 17000 + '批准猫第二段'

    def passage(evidence, excerpt, page):
        offset = content.index(excerpt)
        return SimpleNamespace(evidence_id=UUID(evidence), project_id=scope.project_id, source_revision=revision,
                               start=offset, end=offset + len(excerpt), page=page, excerpt=excerpt,
                               excerpt_sha256=hashlib.sha256(excerpt.encode('utf-8')).hexdigest())

    first_window = passage(first, '保留😀第一段', 1)
    second_window = passage(second, '批准猫第二段', 3)
    retained = SimpleNamespace(project_id=scope.project_id, source_revision=revision, name='Long retained document',
                               text=content, text_sha256=hashlib.sha256(content.encode('utf-8')).hexdigest(),
                               byte_length=len(content.encode('utf-8')), codepoint_length=len(content),
                               passages=(first_window, passage(other, omitted, 2), second_window))
    assert retained.codepoint_length > 32768
    host.bindings = SimpleNamespace(resolve=lambda *_: binding)
    host.projects = SimpleNamespace(get=lambda *_: project)

    def get_sources(principal, project_id, revisions, *, validate_record):
        assert (principal, project_id, tuple(revisions)) == ('owner', scope.project_id, (revision,))
        validate_record(0, retained)
        return (retained,)

    host.sources = SimpleNamespace(get_sources=get_sources)
    graph = validate_graph(host.reader.graph_data(host.display_graph_id), host.display_graph_id)
    actor, = [node for node in graph['nodes'] if node['uuid'] == uid(10)]
    neighbor = next(node for node in graph['nodes'] if node is not actor)
    actor.update(evidence_ids=[first, second], episodes=[uid(921), uid(923)], name=omitted,
                 labels=['Entity', 'PrivateType', 'Person'], summary=omitted, attributes={'memo': omitted})
    neighbor.update(evidence_ids=[first], episodes=[uid(921)], name=first_window.excerpt,
                    summary=omitted, attributes={'memo': omitted})
    admitted = dict(graph['edges'][0], source_node_uuid=neighbor['uuid'], target_node_uuid=actor['uuid'],
                    evidence_ids=[first, second], episodes=[uid(921)], name=omitted, fact=first_window.excerpt,
                    attributes={'memo': omitted}, target_node_name=omitted)
    graph['nodes'] += [dict(neighbor, uuid=uid(930 + i), labels=['Entity', 'Organization'],
                            evidence_ids=[evidence], episodes=[uid(940 + i)], summary=marker)
                       for i, (evidence, marker) in enumerate(((other, omitted), (foreign, 'Foreign graph marker')))]
    graph['edges'] = [admitted, dict(admitted, uuid=uid(950), evidence_ids=[first, other],
                                    episodes=[uid(921), uid(940)]),
                      dict(admitted, uuid=uid(951), fact=omitted)]
    graph.update(node_count=len(graph['nodes']), edge_count=len(graph['edges']))
    monkeypatch.setattr(host.reader, 'graph_data', lambda _: graph)
    payload = dict(plan_request(str(revision)), schema_version=2, source_revisions=[str(revision)])
    selection = dict(schema_version=1, kind='selected_passages',
                     sources=[dict(source_revision=str(revision), evidence_ids=[second, first])])
    payload['options']['source_context'] = selection

    invalid = deepcopy(payload)
    invalid['options']['source_context']['sources'][0]['evidence_ids'].append(foreign)
    with pytest.raises(PreparationError, match='^invalid_request$'):
        host.plan(invalid)
    unsupported = deepcopy(payload)
    unsupported['options']['source_context']['sources'][0]['evidence_ids'] = [other]
    with pytest.raises(PreparationError, match='^empty_selection$'):
        host.plan(unsupported)
    large = deepcopy(payload)
    large['options']['simulation_requirement'] = 'x' * 8000
    with pytest.raises(PreparationError, match='^result_too_large$'):
        host.plan(large)
    assert not host.store.rows and not host.budget.rows and not chat.calls

    planned = host.plan(payload)
    row = host.store.get('owner', planned['operation_id'])
    assert planned['options']['source_context'] == selection
    assert row.frozen['request']['options']['source_context'] == selection
    assert planned['projection_sha256'] == digest(row.frozen['graph'])
    snapshot, = row.frozen['sources']
    assert 'text' not in snapshot and snapshot['source_sha256'] == retained.text_sha256
    assert (snapshot['byte_length'], snapshot['codepoint_length']) == (retained.byte_length, retained.codepoint_length)
    assert [(item['evidence_id'], item['start'], item['end'], item['excerpt']) for item in snapshot['passages']] == [
        (str(item.evidence_id), item.start, item.end, item.excerpt) for item in (second_window, first_window)
    ]
    assert row.frozen['source_text'] == selected_document_envelope([snapshot])
    assert planned['actors'] == [dict(source_entity_uuid=uid(10), name=uid(10), labels=['Person'])]
    frozen_actor, frozen_neighbor = row.frozen['graph']['nodes']
    assert frozen_actor['summary'] == '' and frozen_actor['attributes'] == {}
    assert frozen_neighbor['name'] == first_window.excerpt and frozen_neighbor['labels'] == ['Entity', 'Organization']
    assert row.frozen['graph']['edges'] == [dict(uuid=admitted['uuid'], episodes=[uid(921)], evidence_ids=[first],
        source_node_uuid=neighbor['uuid'], target_node_uuid=actor['uuid'], name='SourcePassage', fact=first_window.excerpt)]
    assert host.plan(payload) == planned
    reopened = status_request(planned)

    # A previously frozen raw projection can have a matching digest. Refuse it before reservation.
    stale = deepcopy(row.frozen)
    stale['graph']['nodes'][1]['summary'] = omitted
    stale['public']['projection_sha256'] = digest(stale['graph'])
    stale['plan_identity']['projection_sha256'] = stale['public']['projection_sha256']
    stale['public']['plan_sha256'] = digest(stale['plan_identity'])
    with monkeypatch.context() as patch:
        previous = replace(row, frozen=stale, plan_sha256=stale['public']['plan_sha256'])
        patch.setitem(host.store.rows, planned['operation_id'], previous)
        for read in (host.status, host.start):
            with pytest.raises(PreparationError, match='^conflict$'):
                read(status_request(stale['public']))
        assert not host.budget.rows and not chat.calls

    host.start(reopened)
    host.generate(host.store.get('owner', planned['operation_id']).dispatch.to_wire())
    ready = host.status(reopened)
    assert ready['state'] == 'ready' and ready['options']['source_context'] == selection
    assert host.budget.starts == host.budget.settles == 1
    prompts = [call['messages'][-1]['content'] for call in chat.calls]
    assert any(row.frozen['source_text'] in prompt for prompt in prompts)
    grounding = (tmp_path / ready['receipt']['simulation_id'] / 'source_grounding.json').read_text('utf-8')
    for value in (row.frozen, chat.calls, grounding):
        assert all(marker not in str(value) for marker in (omitted, 'Foreign graph marker', 'PrivateType'))
    second_window.page = 4
    for read in (host.status, host.start):
        with pytest.raises(PreparationError, match='^conflict$'):
            read(reopened)


def test_v2_request_and_fingerprint_preserve_explicit_anchor_and_source_order(tmp_path):
    host, _, _, _, records, payload = multisource_host(tmp_path)
    planned = host.plan(payload)
    for revisions in ([], list(records)[::-1], [payload['source_revision']] * 2, [True]):
        with pytest.raises(PreparationError):
            validate_payload('plan', dict(payload, source_revisions=revisions))
    with pytest.raises(PreparationError):
        validate_payload('plan', dict(payload, schema_version=1))
    from app.services.preparation_client import validate_result
    altered = deepcopy(planned)
    altered['sources'][1]['source_name'] += ' changed'
    with pytest.raises(PreparationError):
        validate_result(altered, host.display_graph_id, SCOPE, payload, 'plan')
    changed = dict(payload, source_revisions=[payload['source_revision']])
    with pytest.raises(PreparationError):
        host.plan(changed)


def test_v2_same_operation_reordered_nonanchor_documents_have_a_distinct_valid_fingerprint(tmp_path):
    from nexaweave_execution.preparation_contracts import document_envelope
    host, _, _, _, records, payload = multisource_host(tmp_path, contents=('PDF A', 'DOCX B', 'text C'))
    planned = host.plan(payload)
    row = host.store.get('owner', payload['operation_id'])
    frozen = deepcopy(row.frozen)
    frozen['sources'][1:] = frozen['sources'][1:][::-1]
    frozen['public']['sources'][1:] = frozen['public']['sources'][1:][::-1]
    frozen['request']['source_revisions'][1:] = frozen['request']['source_revisions'][1:][::-1]
    frozen['source_text'] = document_envelope(frozen['sources'])
    frozen['plan_identity'] = {k: v for k, v in frozen['public'].items() if k != 'plan_sha256'}
    changed_hash = digest(frozen['plan_identity'])
    frozen['public']['plan_sha256'] = changed_hash
    changed = replace(row, frozen=frozen, plan_sha256=changed_hash, request_sha256=digest(frozen['request']))
    assert _record(tuple(changed.__dict__.values())).plan_sha256 == changed_hash != planned['plan_sha256']
    assert frozen['public']['source'] == row.frozen['public']['source']
    assert frozen['graph'] == row.frozen['graph']


@pytest.mark.parametrize('mode', ['disconnected', 'duplicate-evidence', 'aggregate-text', 'envelope', 'aggregate-passages'])
def test_v2_plan_refuses_unused_or_overbudget_sources_without_persistence(tmp_path, mode):
    host, chat, transport, _, records, payload = multisource_host(tmp_path)
    second = records[payload['source_revisions'][1]]
    if mode == 'disconnected':
        original_reader = host.reader
        def projected(_):
            graph = validate_graph(original_reader.graph_data(host.display_graph_id), host.display_graph_id)
            graph['nodes'][0]['evidence_ids'] = [uid(900)]
            graph['edges'][0]['evidence_ids'] = [uid(900)]
            # The unselected Organization retains source2; it is insufficient.
            return graph
        host.reader = SimpleNamespace(graph_data=projected)
    elif mode == 'duplicate-evidence':
        second.passages[0].evidence_id = UUID(uid(900))
    elif mode in ('aggregate-text', 'envelope'):
        for record, size in zip(records.values(), (17000, 17000) if mode == 'aggregate-text' else (16300, 16300)):
            record.text = 'x' * size; record.text_sha256 = hashlib.sha256(record.text.encode()).hexdigest()
            record.passages[0].excerpt = record.text; record.passages[0].end = size
            record.passages[0].excerpt_sha256 = record.text_sha256
    else:
        second.passages = tuple(SimpleNamespace(**dict(second.passages[0].__dict__, evidence_id=uuid4())) for _ in range(100))
    with pytest.raises(PreparationError):
        host.plan(payload)
    assert not host.store.rows and not chat.calls and not host.budget.rows


@pytest.mark.parametrize('when', ['graph', 'persist', 'reply'])
def test_v2_plan_rechecks_every_source_after_fallible_graph_store_and_reply_steps(tmp_path, when):
    host, chat, _, _, records, payload = multisource_host(tmp_path)
    second = payload['source_revisions'][1]
    if when == 'graph':
        original = host.reader.graph_data
        def read(graph_id):
            graph = original(graph_id); records[second].name = 'changed'; return graph
        host.reader.graph_data = read
    elif when == 'persist':
        original = host.store.put
        def put(principal, frozen):
            row = original(principal, frozen); records.pop(second); return row
        host.store.put = put
    else:
        original = host._dto
        def reply(row, method, value):
            result = original(row, method, value); records[second].name = 'changed'; return result
        host._dto = reply
    with pytest.raises(PreparationError):
        host.plan(payload)
    assert not chat.calls and not host.budget.rows


@pytest.mark.parametrize('stage', ['start', 'before-client', 'first-call', 'first-admission', 'publication', 'settle', 'ready'])
def test_v2_all_source_authority_blocks_paid_or_ready_effects_at_each_gate(tmp_path, stage):
    host, chat, _, _, records, payload = multisource_host(tmp_path)
    planned = host.plan(payload)
    second = payload['source_revisions'][1]
    if stage == 'start':
        records.pop(second)
        with pytest.raises(PreparationError): host.start(status_request(planned))
        assert not host.budget.rows and not chat.calls
        return
    host.start(status_request(planned))
    row = host.store.get('owner', payload['operation_id'])
    if stage == 'before-client':
        records.pop(second)
        host.client_factory = lambda: pytest.fail('revoked source reached client construction')
    elif stage == 'first-call':
        def client(): records.pop(second); return chat
        host.client_factory = client
    elif stage == 'first-admission':
        original = host.budget.start
        def begin(*args): original(*args); records.pop(second, None)
        host.budget.start = begin
    elif stage == 'publication':
        original = host._artifacts
        def artifacts(*args):
            receipt = original(*args); records.pop(second, None); return receipt
        host._artifacts = artifacts
    elif stage == 'settle':
        chat.close = lambda: records.pop(second, None)
    else:
        original = host.budget.settle_prepared
        def settle(*args): original(*args); records.pop(second)
        host.budget.settle_prepared = settle
    with pytest.raises(PreparationError): host.generate(row.dispatch.to_wire())
    after = host.store.get('owner', payload['operation_id'])
    assert after.state != 'ready' and after.receipt is None
    if stage in ('before-client', 'first-call'):
        assert not chat.calls and host.budget.starts == host.budget.settles == 0
        assert host.budget.rows[str(row.operation_id)].state == ReservationState.released
    elif stage != 'ready':
        assert host.budget.starts == 1 and host.budget.settles == 0
        if stage == 'first-admission': assert not chat.calls
    else:
        assert host.budget.settles == 1  # Honest post-settlement failure, not rollback.


def test_v2_source_snapshot_corruption_and_stale_status_are_not_hidden_by_anchor(tmp_path):
    host, _, _, _, records, payload = multisource_host(tmp_path)
    planned = host.plan(payload)
    row = host.store.get('owner', payload['operation_id'])
    for mutate in (lambda f: f.update(source_text=f['sources'][0]['text']),
                   lambda f: f['sources'][1]['passages'][0].update(excerpt='corrupt'),
                   lambda f: f['sources'][1].update(source_sha256='0' * 64)):
        frozen = deepcopy(row.frozen); mutate(frozen)
        with pytest.raises(PreparationAuthorityError):
            _record(tuple(replace(row, frozen=frozen).__dict__.values()))
    records[payload['source_revisions'][1]].name = 'changed'
    with pytest.raises(PreparationError): host.status(status_request(planned))


@pytest.mark.parametrize('kind', ['missing', 'foreign', 'revoked'])
def test_v2_plan_missing_foreign_or_revoked_second_source_has_no_model_or_durable_effect(tmp_path, kind):
    host, chat, _, _, records, payload = multisource_host(tmp_path)
    second = payload['source_revisions'][1]
    if kind == 'missing': records.pop(second)
    elif kind == 'foreign': records[second].project_id = uuid4()
    else:
        owned = host._owned
        def denied(revision, **kwargs):
            if revision == second: raise PreparationError('unauthorized')
            return owned(revision, **kwargs)
        host._owned = denied
    with pytest.raises(PreparationError): host.plan(payload)
    assert not host.store.rows and not host.budget.rows and not chat.calls


def test_v2_native_consumers_reauthorize_second_source_before_artifact_or_runtime_access(tmp_path, monkeypatch):
    from app.services.durable_native_launch_host import DurableNativeLaunchHost
    from app.services.native_observations_host import NativeObservationsHost
    host, _, _, _, records, payload = multisource_host(tmp_path)
    planned = host.plan(payload)
    row = host.store.get('owner', payload['operation_id'])
    records.pop(payload['source_revisions'][1])
    host._artifacts = lambda *_: pytest.fail('revoked source reached artifact read')
    with pytest.raises(PreparationError) as caught:
        host.bind_native(status_request(planned), run_id=uuid4(), runtime_sha256='a' * 64, model_factory=dict)
    assert caught.value.code == 'not_found'
    native = object.__new__(DurableNativeLaunchHost)
    native.preparation = host
    with pytest.raises(PreparationError) as caught:
        native._preparation({'operation_id': planned['operation_id'], 'plan_sha256': planned['plan_sha256']})
    assert caught.value.code == 'not_found'
    observed = object.__new__(NativeObservationsHost)
    observed.launch = SimpleNamespace(_row=lambda _: object(), _current=lambda _: (row, None), preparation=host)
    with pytest.raises(PreparationError) as caught:
        observed._authority({'schema_version': 1, 'launch_id': str(uuid4()), 'launch_sha256': 'a' * 64,
            'platform': 'twitter', 'offset': 0, 'limit': 1})
    assert caught.value.code == 'not_found'


@pytest.mark.parametrize('count', [8100, 50000])
def test_complete_document_policy_refuses_before_any_config_call_without_raising_caps(count):
    from app.services.simulation_config_generator import SimulationConfigGenerator
    chat = ScriptedChat()
    generator = SimulationConfigGenerator(chat_client=chat, model_name='scripted', base_url='injected://fixture',
        strict_generation=True, require_complete_document=True)
    with pytest.raises(ValueError):
        generator.generate_config('sim_fixture', 'project', 'graph', 'requirement', 'x' * count, [], True, True)
    assert not chat.calls
    assert (generator.TIME_CONFIG_CONTEXT_LENGTH, generator.EVENT_CONFIG_CONTEXT_LENGTH) == (10000, 8000)


def test_complete_document_policy_is_opt_in_and_legacy_context_truncation_is_unchanged():
    from app.services.simulation_config_generator import SimulationConfigGenerator
    legacy = SimulationConfigGenerator(chat_client=ScriptedChat(), model_name='scripted', base_url='injected://fixture')
    content = 'x' * 50000
    context = legacy._build_context('requirement', content, [])
    assert content not in context and '文档已截断' in context
    strict = SimulationConfigGenerator(chat_client=ScriptedChat(), model_name='scripted', base_url='injected://fixture',
        require_complete_document=True)
    with pytest.raises(ValueError): strict._build_context('requirement', content, [])


def test_three_documents_keep_their_order_after_a_slow_graph_read(tmp_path, monkeypatch):
    from app.services import durable_preparation_host as module
    host, chat, _, _, records, payload = multisource_host(tmp_path, contents=('PDF 40', 'Memo', 'Correction 32'))
    clock = [100.0]
    monkeypatch.setattr(module.time, 'monotonic', lambda: clock[0])
    read = host.reader.graph_data
    def cold_read(graph_id):
        clock[0] += 19
        return read(graph_id)
    host.reader.graph_data = cold_read
    result = host.plan(payload)
    assert [s['source_revision'] for s in result['sources']] == list(records)
    assert result == host.plan(payload)
    assert len(host.store.rows) == 1 and not host.budget.rows and not chat.calls


def test_v2_plan_late_graph_cannot_persist(tmp_path, monkeypatch):
    from app.services import durable_preparation_host as module
    host, chat, _, _, _, payload = multisource_host(tmp_path)
    clock = [100.0]
    monkeypatch.setattr(module.time, 'monotonic', lambda: clock[0])
    read = host.reader.graph_data
    def expired(graph_id):
        clock[0] += 106
        return read(graph_id)
    host.reader.graph_data = expired
    with pytest.raises(PreparationError) as caught:
        host.plan(payload)
    assert caught.value.code == 'timeout' and not host.store.rows and not chat.calls


def test_v2_plan_source_clock_is_shared_and_refuses_late_additional_access(tmp_path, monkeypatch):
    from app.services import durable_preparation_host as module
    host, chat, _, _, records, payload = multisource_host(tmp_path)
    clock = [100.0]
    monkeypatch.setattr(module.time, 'monotonic', lambda: clock[0])
    owned = host._owned
    def slow(revision, **kwargs):
        result = owned(revision, **kwargs)
        if revision == payload['source_revisions'][1]: clock[0] = 116.0
        return result
    host._owned = slow
    with pytest.raises(PreparationError) as caught: host.plan(payload)
    assert caught.value.code == 'timeout' and not host.store.rows and not chat.calls


def test_actual_inherited_generation_and_exact_native_binding(tmp_path):
    host, chat, transport, project = offline_host(tmp_path)
    request = plan_request()
    planned = host.plan(request)
    assert planned['state'] == 'planned' and not chat.calls
    transport.changed = True
    queued = host.start(status_request(planned))
    assert queued['state'] == 'queued' and not queued['model_calls_started']
    row = host.store.get('owner', request['operation_id'])
    heartbeat = []
    result = host.generate(row.dispatch.to_wire(), heartbeat=lambda: heartbeat.append(1))
    assert result['state'] == 'ready' and heartbeat
    ready = host.status(status_request(planned))
    assert ready['receipt']['simulation_id'] == 'sim_' + UUID(request['operation_id']).hex
    assert host.budget.starts == host.budget.settles == 1
    assert len(chat.calls) == 4 and all(call['timeout'] <= 15 and call['max_tokens'] == 4096 for call in chat.calls)
    root = tmp_path / ready['receipt']['simulation_id']
    grounding = json.loads((root / 'source_grounding.json').read_bytes())
    assert grounding[uid(10)]['summary'] == '公开摘要'
    assert grounding[uid(10)]['facts'][0]['fact'] == '艾丽丝认识机构'
    profiles = json.loads((root / 'reddit_profiles.json').read_bytes())
    assert profiles[0]['persona'] == '艾丽丝关注技术与社会。'
    native, factory = host.bind_native(status_request(planned), run_id=uuid4(), runtime_sha256='a' * 64, model_factory=dict)
    assert native.artifact_sha256 == ready['receipt']['artifact_sha256'] and native.seed == 7
    factory.validate(native)
    # A ready historical status is recoverable; native binding reauthorizes
    # BEFORE path operations at the new project revision.
    project.revision = 2
    assert host.status(status_request(planned))['state'] == 'ready'
    with pytest.raises(PreparationError) as denied:
        host.bind_native(status_request(planned), run_id=uuid4(), runtime_sha256='a' * 64, model_factory=dict)
    assert denied.value.code == 'conflict'


def test_duplicate_start_lost_ack_and_frozen_plan_recovery(tmp_path):
    host, chat, transport, _ = offline_host(tmp_path)
    request = plan_request()
    planned = host.plan(request)
    transport.changed = True
    assert host.plan(request)['plan_sha256'] == planned['plan_sha256']
    wires = []
    def lost(wire):
        wires.append(wire)
        raise RuntimeError('PRIVATE_ACK')
    host.scheduler = lost
    with pytest.raises(PreparationError):
        host.start(status_request(planned))
    assert host.status(status_request(planned))['state'] == 'queued'
    assert host.start(status_request(planned))['state'] == 'queued'
    assert len(wires) == 1 and not chat.calls
    with pytest.raises(PreparationError):
        host.generate(wires[0], cancelled=lambda: True)
    assert host.status(status_request(planned))['state'] == 'queued'
    assert not host.budget.starts and not chat.calls
    host.generate(wires[0])
    with pytest.raises(PreparationAuthorityError):
        host.generate(wires[0])
    assert host.budget.starts == 1
    divergent = deepcopy(request)
    divergent['options']['seed'] += 1
    with pytest.raises(PreparationError) as conflict:
        host.plan(divergent)
    assert conflict.value.code == 'conflict'


@pytest.mark.parametrize('mode', ['broken_persona', 'broken_config', 'incomplete'])
def test_inherited_failure_holds_started_budget_and_never_publishes(tmp_path, mode):
    host, chat, _, _ = offline_host(tmp_path, chat=ScriptedChat(**{mode: True}))
    planned = host.plan(plan_request())
    host.start(status_request(planned))
    row = host.store.get('owner', planned['operation_id'])
    with pytest.raises(PreparationError):
        host.generate(row.dispatch.to_wire())
    status = host.status(status_request(planned))
    assert status['state'] == 'uncertain' and status['receipt'] is None and status['model_calls_started']
    assert host.budget.rows[planned['operation_id']].state == ReservationState.uncertain
    assert host.budget.settles == 0 and not (tmp_path / ('sim_' + UUID(planned['operation_id']).hex)).exists()
    assert 'PRIVATE' not in json.dumps(status)


def test_default_denial_and_reauthorization_precede_files(tmp_path):
    host, chat, _, project = offline_host(tmp_path, authorized=False)
    planned = host.plan(plan_request())
    with pytest.raises(PreparationError) as denied:
        host.start(status_request(planned))
    assert denied.value.code == 'model_calls_disabled' and not chat.calls
    assert list(tmp_path.iterdir()) == []
    host.authorize = lambda: True
    host.start(status_request(planned))
    project.revision = 2
    row = host.store.get('owner', planned['operation_id'])
    with pytest.raises(PreparationError):
        host.generate(row.dispatch.to_wire())
    assert not chat.calls and list(tmp_path.iterdir()) == []


def test_corrupt_publication_and_existing_destination_never_grant_ready(tmp_path):
    host, chat, _, _ = offline_host(tmp_path)
    planned = host.plan(plan_request())
    host.start(status_request(planned))
    root = tmp_path / ('sim_' + UUID(planned['operation_id']).hex)
    root.mkdir()
    (root / 'sentinel').write_text('preserve', encoding='utf-8')
    row = host.store.get('owner', planned['operation_id'])
    with pytest.raises(PreparationError):
        host.generate(row.dispatch.to_wire())
    assert host.status(status_request(planned))['state'] == 'uncertain'
    assert (root / 'sentinel').read_text() == 'preserve' and host.budget.settles == 0


def test_bounded_chat_total_calls_and_late_response(monkeypatch):
    import time
    clock = [1.0]
    monkeypatch.setattr(time, 'monotonic', lambda: clock[0])
    calls = []
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: calls.append(kw))))
    first = []
    bounded = BoundedChat(client, checkpoint=lambda: None, first_call=lambda: first.append(1), deadline=5, max_calls=1)
    bounded.create(messages=[])
    with pytest.raises(PreparationError):
        bounded.create(messages=[])
    assert len(calls) == len(first) == 1
    def late(**kw):
        clock[0] = 6
        return None
    client.chat.completions.create = late
    bounded = BoundedChat(client, checkpoint=lambda: None, first_call=lambda: None, deadline=5)
    with pytest.raises(PreparationError):
        bounded.create(messages=[])


def test_frozen_projection_detaches_and_rejects_dangling_edges(tmp_path):
    host, _, _, _ = offline_host(tmp_path)
    graph = host.reader.graph_data('display-1')
    frozen = validate_graph(graph, 'display-1')
    graph['nodes'][0]['attributes']['new'] = 'changed'
    assert not frozen['nodes'][0]['attributes']
    frozen['edges'][0]['source_node_uuid'] = str(uuid4())
    with pytest.raises(PreparationError):
        validate_graph(frozen, 'display-1')


def test_lost_ready_cas_retains_orphan_but_never_grants_binding(tmp_path, monkeypatch):
    host, _, _, _ = offline_host(tmp_path)
    planned = host.plan(plan_request())
    host.start(status_request(planned))
    row = host.store.get('owner', planned['operation_id'])
    original = host.store.update
    def lose_ready(principal, dispatch, **changes):
        if changes.get('state') == 'ready':
            raise PreparationAuthorityError('preparation_unavailable')
        return original(principal, dispatch, **changes)
    monkeypatch.setattr(host.store, 'update', lose_ready)
    with pytest.raises(PreparationError):
        host.generate(row.dispatch.to_wire())
    status = host.status(status_request(planned))
    assert status['state'] == 'uncertain' and status['receipt'] is None
    assert (tmp_path / ('sim_' + UUID(planned['operation_id']).hex) / 'state.json').exists()
    with pytest.raises(PreparationError):
        host.bind_native(status_request(planned), run_id=uuid4(), runtime_sha256='a' * 64, model_factory=dict)


@pytest.mark.parametrize('name', ['state.json', 'simulation_config.json', 'source_grounding.json', 'twitter_profiles.csv', 'reddit_profiles.json'])
def test_corrupt_published_bytes_denied_by_native_binder(tmp_path, name):
    host, _, _, _ = offline_host(tmp_path)
    planned = host.plan(plan_request())
    host.start(status_request(planned))
    row = host.store.get('owner', planned['operation_id'])
    host.generate(row.dispatch.to_wire())
    path = tmp_path / ('sim_' + UUID(planned['operation_id']).hex) / name
    path.chmod(0o644)
    path.write_bytes(b'{}')
    with pytest.raises(PreparationError, match='preparation_uncertain'):
        host.status(status_request(planned))
    with pytest.raises(PreparationError, match='preparation_uncertain'):
        host.start(status_request(planned))
    with pytest.raises((PreparationError, ValueError, TypeError)):
        host.bind_native(status_request(planned), run_id=uuid4(), runtime_sha256='a' * 64, model_factory=dict)


def test_activity_cancellation_after_first_call_holds_ceiling(tmp_path):
    chat = ScriptedChat()
    host, _, _, _ = offline_host(tmp_path, chat=chat)
    planned = host.plan(plan_request())
    host.start(status_request(planned))
    row = host.store.get('owner', planned['operation_id'])
    with pytest.raises(PreparationError):
        host.generate(row.dispatch.to_wire(), cancelled=lambda: bool(chat.calls))
    status = host.status(status_request(planned))
    assert status['state'] == 'uncertain' and status['model_calls_started'] and status['receipt'] is None
    assert host.budget.rows[planned['operation_id']].state == ReservationState.uncertain


def test_unproven_client_cleanup_retains_host_and_denies_ready(tmp_path):
    chat = ScriptedChat()
    closed = []
    def close():
        closed.append(1)
        raise RuntimeError('PRIVATE_CLOSE')
    chat.close = close
    host, _, _, _ = offline_host(tmp_path, chat=chat)
    planned = host.plan(plan_request())
    host.start(status_request(planned))
    row = host.store.get('owner', planned['operation_id'])
    with pytest.raises(PreparationError):
        host.generate(row.dispatch.to_wire())
    assert host.status(status_request(planned))['state'] == 'uncertain'
    assert host.cleanup_state(row.attempt_id) == 'pending'
    assert len(closed) == 1
    before = len(closed)
    assert not host.retry_cleanup(uuid4()) and len(closed) == before
    assert host.drain_cleanup() is False
    chat.close = lambda: closed.append(1)
    before = len(closed)
    assert host.retry_cleanup(row.attempt_id)
    assert host.cleanup_state(row.attempt_id) == 'unknown'
    assert not host.retry_cleanup(row.attempt_id)
    assert host.drain_cleanup() is True and len(chat.calls) == 4
    assert len(closed) == before + 1


class ScriptedBoth(ScriptedChat):
    """Two actual inherited profiles, including the organization prompt path."""
    def create(self, **kwargs):
        if 'agent_configs' in kwargs['messages'][-1]['content']:
            self.calls.append(kwargs)
            data = {'agent_configs': [{'agent_id': i, 'activity_level': 0.5,
                'posts_per_hour': 0.3, 'comments_per_hour': 0.4, 'active_hours': [9, 10],
                'response_delay_min': 5, 'response_delay_max': 20, 'sentiment_bias': 0,
                'stance': 'neutral', 'influence_weight': 1.0} for i in range(2)]}
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(data)), finish_reason='stop')])
        return super().create(**kwargs)


@pytest.mark.parametrize('platforms', [['twitter'], ['reddit'], ['twitter', 'reddit']])
def test_inherited_individual_organization_and_platform_correspondence(tmp_path, platforms):
    host, chat, _, _ = offline_host(tmp_path, chat=ScriptedBoth())
    payload = plan_request()
    payload['options'].update(types=None, max_agents=2, platforms=platforms)
    planned = host.plan(payload)
    assert [a['labels'] for a in planned['actors']] == [['Person'], ['Organization']]
    host.start(status_request(planned))
    row = host.store.get('owner', planned['operation_id'])
    host.generate(row.dispatch.to_wire())
    ready = host.status(status_request(planned))
    expected = ['state.json', 'simulation_config.json', 'source_grounding.json'] + [
        p + '_profiles.' + ('csv' if p == 'twitter' else 'json') for p in platforms]
    assert [f['name'] for f in ready['receipt']['files']] == expected
    assert len(chat.calls) == 5
    root = tmp_path / ready['receipt']['simulation_id']
    config = json.loads((root / 'simulation_config.json').read_bytes())
    assert [a['entity_uuid'] for a in config['agent_configs']] == [uid(10), uid(11)]
    assert set(json.loads((root / 'source_grounding.json').read_bytes())) == {uid(10), uid(11)}


@pytest.mark.parametrize('mutation', ['twitter_name', 'reddit_name', 'swapped_names',
    'duplicate_header', 'foreign_header', 'reordered_header', 'extra_column',
    'twitter_username', 'reddit_username', 'twitter_user_char', 'twitter_description',
    'reddit_bio', 'reddit_persona'])
def test_profile_correspondence_mutations_deny_artifacts_before_publication(tmp_path, monkeypatch, mutation):
    host, _, _, _ = offline_host(tmp_path, chat=ScriptedBoth())
    payload = plan_request()
    payload['options'].update(types=None, max_agents=2)
    planned = host.plan(payload)
    host.start(status_request(planned))
    row = host.store.get('owner', planned['operation_id'])
    original = host._artifacts
    observed = []

    def mutate_before_validation(current, root):
        assert '_attempts' in root.parts
        twitter_path, reddit_path = root / 'twitter_profiles.csv', root / 'reddit_profiles.json'
        with twitter_path.open('r', encoding='utf-8', newline='') as stream:
            twitter = list(csv.reader(stream))
        reddit = json.loads(reddit_path.read_bytes())
        if mutation == 'duplicate_header':
            twitter[0].append('username')
            for item in twitter[1:]:
                item.append(item[2])
        elif mutation == 'foreign_header':
            twitter[0][4] = 'foreign_description'
        elif mutation == 'reordered_header':
            for item in twitter:
                item[3], item[4] = item[4], item[3]
        elif mutation == 'extra_column':
            twitter[1].append('foreign cell')
        elif mutation == 'swapped_names':
            twitter[1][1], twitter[2][1] = twitter[2][1], twitter[1][1]
            reddit[0]['name'], reddit[1]['name'] = reddit[1]['name'], reddit[0]['name']
        elif mutation.startswith('twitter_'):
            column = {'twitter_name': 1, 'twitter_username': 2,
                      'twitter_user_char': 3, 'twitter_description': 4}[mutation]
            twitter[1][column] += ' divergent'
        else:
            field = mutation.removeprefix('reddit_')
            reddit[0][field] += ' divergent'
        with twitter_path.open('w', encoding='utf-8', newline='') as stream:
            csv.writer(stream).writerows(twitter)
        reddit_path.write_text(json.dumps(reddit, ensure_ascii=False), encoding='utf-8')
        with pytest.raises(PreparationError) as denied:
            original(current, root)
        assert denied.value.code == 'preparation_failed'
        observed.append(mutation)
        raise denied.value

    monkeypatch.setattr(host, '_artifacts', mutate_before_validation)
    with pytest.raises(PreparationError):
        host.generate(row.dispatch.to_wire())
    assert observed == [mutation]
    status = host.status(status_request(planned))
    assert status['state'] == 'uncertain' and status['receipt'] is None
    assert host.budget.settles == 0
    assert not (tmp_path / ('sim_' + UUID(planned['operation_id']).hex)).exists()


def test_cross_platform_mapping_uses_inherited_cr_lf_normalization(tmp_path):
    chat = ScriptedChat(persona_fields={'bio': 'line one\r\nline two', 'persona': 'role one\nrole two'})
    host, _, _, _ = offline_host(tmp_path, chat=chat)
    planned = host.plan(plan_request())
    host.start(status_request(planned))
    row = host.store.get('owner', planned['operation_id'])
    host.generate(row.dispatch.to_wire())
    ready = host.status(status_request(planned))
    root = tmp_path / ready['receipt']['simulation_id']
    reddit = json.loads((root / 'reddit_profiles.json').read_bytes())[0]
    with (root / 'twitter_profiles.csv').open('r', encoding='utf-8', newline='') as stream:
        twitter = list(csv.reader(stream))[1]
    from app.services.oasis_profile_generator import OasisProfileGenerator
    profile = SimpleNamespace(name=reddit['name'], user_name=reddit['username'],
                              bio=reddit['bio'], persona=reddit['persona'])
    assert twitter == [str(value) for value in OasisProfileGenerator.twitter_loader_row(profile, 0)]
    assert twitter[4] == 'line one  line two' and twitter[3] == 'line one  line two role one role two'
