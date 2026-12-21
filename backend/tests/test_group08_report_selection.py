"""Selected preparation remains the authority for report, tool, turn and export."""
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace
from uuid import UUID

import pytest

from app.services.connected_report_client import ReportError, digest, encoded
from app.services.connected_report_context import (freeze_context, native_evidence, selected_coverage,
                                                    validate_context, validate_references)
from app.services.connected_report_tools import connected_instruction, lexical_selector, source_passages
from app.services.durable_followup_host import _check_selected_history, FollowupError
from app.services.durable_report_host import DurableReportHost
from app.services.evidence_challenge import run_challenge
from app.services.prepared_profile_inspection import PreparationReadAuthority
from nexaweave_execution.preparation_contracts import selected_document_envelope
from test_connected_report_sources import freezer_fixture, uid


def _fixture(tmp_path, monkeypatch):
    f = freezer_fixture(tmp_path, monkeypatch)
    revision = f.payload['source_revisions'][0]
    f.payload['source_revisions'] = [revision]
    first, excluded, last = 'First page: Friday.', 'FORBIDDEN' * 5000, 'Final change: Saturday.'
    value = '\n\n'.join((first, excluded, last))
    source = f.rows[revision]
    source.text, source.byte_length, source.codepoint_length = value, len(value.encode()), len(value)
    source.text_sha256 = sha256(value.encode()).hexdigest()
    passages = []
    for key, page, excerpt in ((8, 1, first), (33, 2, 'FORBIDDEN'), (34, 12, last)):
        start = value.index(excerpt)
        passages.append(SimpleNamespace(project_id=source.project_id, source_revision=source.source_revision,
            evidence_id=UUID(int=key), start=start, end=start+len(excerpt), excerpt=excerpt, page=page,
            excerpt_sha256=sha256(excerpt.encode()).hexdigest()))
    source.passages = tuple(passages)
    ids = [uid(34), uid(8)]
    selection = dict(schema_version=1, kind='selected_passages',
                     sources=[dict(source_revision=revision, evidence_ids=ids)])
    prep = PreparationReadAuthority()
    prep.root = tmp_path
    f.observations.launch.preparation = prep
    f.calls.clear()

    def owned(revisions, *, expected_revision, check, validate_record, selected):
        assert selected and list(revisions) == [revision] and expected_revision == f.project.revision
        f.calls.append(revision)
        validate_record(f.scope, f.project, 0, source)
        return f.scope, f.project, (source,)

    prep._owned_sources = owned
    graph = f.context['graph']
    node = graph['nodes'][0]
    node.update(evidence_ids=ids, name='Friday', summary='FORBIDDEN', attributes={'other': 'FORBIDDEN'})
    pinned = deepcopy(graph)
    pinned['nodes'][0].update(summary='', attributes={})
    graph['nodes'].append(dict(node, uuid=uid(99), evidence_ids=[uid(33), uid(34)]))
    graph['node_count'] = 2
    snapshots = [prep._selected_source_snapshot(source, ids, lambda: None)]
    metadata = {k: snapshots[0][k] for k in ('source_revision', 'source_name', 'source_sha256')}
    options = dict(source_context=selection, max_agents=1)
    request = dict(schema_version=2, operation_id=str(f.prep.operation_id), source_revision=revision,
                   source_revisions=[revision], options=options)
    public = dict(schema_version=2, display_graph_id='display-1', scope=f.scope.model_dump(),
        project_revision=1, operation_id=request['operation_id'], source=metadata, sources=[metadata],
        options=options, actors=[dict(source_entity_uuid=node['uuid'], name='Friday', labels=['Person'])],
        projection_sha256=digest(pinned), plan_sha256='a'*64)
    f.prep.frozen = dict(public=public, plan_identity={}, request=request, graph=pinned,
                         sources=snapshots, source_text=selected_document_envelope(snapshots))
    f.source = source
    return f


def _freeze(f):
    return freeze_context(f.observations, f.reader, f.payload)


def test_exact_reordered_selection_survives_prompt_tool_history_and_export(tmp_path, monkeypatch):
    f = _fixture(tmp_path, monkeypatch)
    with _freeze(f) as context:
        assert f.calls == f.payload['source_revisions'] * 2
        assert context['binding']['reference_keys'][:2] == ['source:' + uid(34), 'source:' + uid(8)]
        assert context['graph']['node_count'] == 1 and not context['graph']['nodes'][0]['summary']
        assert 'text' not in context['sources'][0]
        assert selected_coverage(context) == [dict(source_revision=str(f.source.source_revision),
            included_pages=[12, 1], excluded_codepoint_ranges=[[f.source.passages[0].end, f.source.passages[-1].start]])]
        selected = '[[source:' + uid(34) + ']]'
        excluded = '[[source:' + uid(33) + ']]'
        assert source_passages(context, {'references': [selected]})[0]['page'] == 12
        with pytest.raises(ReportError):
            source_passages(context, {'references': [excluded]})
        with pytest.raises(ReportError):
            validate_references(excluded, context, require_native=False)
        with pytest.raises(FollowupError):
            _check_selected_history(context, [dict(question='What changed?', answer_prefix=excluded)])
        results = lexical_selector(context)(graph_id='display-1', bound_scope=context['binding']['scope'],
            query='FORBIDDEN', scope='both', limit=10)
        assert not any(item['score'] for item in results)
        archive = native_evidence(context, digest(context))
        for language in ('en', 'ms', 'zh'):
            guidance = connected_instruction(context, language)
            assert 'Distinguish a proposal' in guidance and 'attachment is missing' in guidance
        for document in (context, archive, connected_instruction(context, 'en')):
            assert 'FORBIDDEN' not in str(document) and uid(33) not in str(document)
        native = '[[' + context['binding']['reference_keys'][-1] + ']]'
        row = SimpleNamespace(frozen=dict(context=context, identity=dict(context_sha256=digest(context))))
        output = {'native_evidence.json': encoded(archive), 'full_report.md': (selected + ' ' + native).encode()}
        DurableReportHost._verify_selected_archive(row, output)
        archive['sources'][0]['passages'][0]['excerpt'] = 'FORBIDDEN'
        output['native_evidence.json'] = encoded(archive)
        with pytest.raises(ReportError):
            DurableReportHost._verify_selected_archive(row, output)


@pytest.mark.parametrize('change', ['text', 'excerpt', 'order', 'graph', 'mixed', 'excess'])
def test_worker_rejects_widened_context(tmp_path, monkeypatch, change):
    with _freeze(_fixture(tmp_path, monkeypatch)) as context:
        if change == 'text':
            context['sources'][0]['text'] = 'FORBIDDEN'
        elif change == 'excerpt':
            context['sources'][0]['passages'][0]['excerpt'] = 'FORBIDDEN'
        elif change == 'order':
            context['source_context']['sources'][0]['evidence_ids'].reverse()
        elif change == 'graph':
            context['graph']['nodes'][0]['summary'] = 'FORBIDDEN'
        elif change == 'mixed':
            context['graph']['nodes'][0]['evidence_ids'].append(uid(33))
        else:
            context['binding']['reference_keys'].append('source:' + uid(33))
        with pytest.raises(ReportError):
            validate_context(context)


def test_revoked_source_or_changed_graph_prevents_reopen(tmp_path, monkeypatch):
    f = _fixture(tmp_path, monkeypatch)
    with _freeze(f):
        pass
    # Change a field with literal support so it changes the admitted projection.
    f.context['graph']['nodes'][0]['summary'] = 'Final change: Saturday.'
    with pytest.raises(ReportError), _freeze(f):
        pytest.fail('graph drift admitted')
    f.context['graph']['nodes'][0]['summary'] = 'FORBIDDEN'
    def revoked(*args, **kwargs):
        raise ReportError('unauthorized')
    f.observations.launch.preparation._owned_sources = revoked
    with pytest.raises(ReportError, match='unauthorized'), _freeze(f):
        pytest.fail('revoked authorization admitted')


def test_challenge_checks_permission_before_each_source_and_event_lookup(tmp_path, monkeypatch):
    with _freeze(_fixture(tmp_path, monkeypatch)) as context:
        keys = context['binding']['reference_keys']
        prose = '[[%s]] [[%s]]' % (keys[0], keys[-1])
        identity = dict(options=dict(question='[Evidence] ' + prose + ' What changed?'))
        calls = []
        def revoke():
            calls.append(1)
            if len(calls) == 2:
                raise FollowupError('conflict')
        with pytest.raises(FollowupError):
            run_challenge(identity, context, prose, object(), authorize_tool=revoke)
        assert len(calls) == 2


def test_activity_selection_keeps_required_parent_and_refuses_lost_parent(tmp_path, monkeypatch):
    f = _fixture(tmp_path, monkeypatch)
    selection = dict(launch_version=1, seq=2, platform_index=1, platform='twitter',
                     round=1, event_id=uid(71), sha256='1'*64)
    event = dict(selection, action='CREATE_COMMENT', outcome='committed', graph_state='verified',
                 data=dict(post_id=4), actor_id=1, kind='action')
    parent = dict(platform='twitter', action='CREATE_POST', data=dict(post_id=4))
    proof = dict(event=event, dependencies=[parent], episode_id=uid(72), fingerprint='2'*64, graph_sha256='3'*64)
    journal = SimpleNamespace(proof=lambda *args: proof, position=lambda *args: (1, dict(twitter=2, reddit=0)))
    f.observations.launch.activity = SimpleNamespace(authorize=lambda row: None, driver=object(), journal=journal)
    f.observations._read_page = lambda ref: (None, f.row, None, None)
    f.observations.scope_dto = f.scope.model_dump()
    f.payload.update(activity=selection, native_windows=[dict(platform='twitter', offset=1, count=1)])
    with _freeze(f) as context:
        assert 'CREATE_POST' in context['native_records']['twitter'][0]['raw_json']
        assert 'FORBIDDEN' not in connected_instruction(context, 'en')
        assert context['binding']['reference_keys'][2].startswith('native:twitter:1:')
    proof['dependencies'].clear()
    with pytest.raises(ReportError), _freeze(f):
        pytest.fail('missing parent accepted')
