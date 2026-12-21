"""SDK-cold Flask checks for the separate authorized passage mode."""
from hashlib import sha256
from uuid import uuid4

import pytest

from app.services.knowledge_evidence_client import validate_payload
from app.services.knowledge_evidence_facade import _check_passage_result
from app.services.knowledge_transport import KnowledgeInvalidRequest
from test_knowledge_read_app import read_app


def _payload():
    return dict(schema_version=3, operation='passage_search', display_graph_id='display-1',
        text='library', sources=[dict(source_revision=str(uuid4()), source_sha256='a'*64,
                                      evidence_ids=[str(uuid4())])])


def test_graph_only_mode_never_admits_source_library_search(read_app):
    app, transport, token = read_app
    response = app.test_client().post('/api/graph/research/display-1', json=_payload(),
                                      headers={'Authorization': 'Bearer ' + token})
    assert response.status_code == 401


@pytest.mark.parametrize('case', ['implicit', 'empty', 'duplicate', 'foreign', 'text', 'model'])
def test_refuse_implicit_access_or_injected_material(case):
    request = _payload()
    source = request['sources'][0]
    if case == 'implicit':
        del source['evidence_ids']
    elif case == 'empty':
        source['evidence_ids'] = []
    elif case == 'duplicate':
        source['evidence_ids'] *= 2
    elif case == 'foreign':
        request['display_graph_id'] = 'foreign'
    elif case == 'text':
        source['excerpt'] = 'untrusted'
    elif case == 'model':
        request['ranker_id'] = 'untrusted'
    with pytest.raises(KnowledgeInvalidRequest):
        validate_payload('research', request, 'display-1')


@pytest.mark.parametrize('change', ['foreign_id', 'foreign_project', 'stale', 'changed', 'rank', 'count'])
def test_injected_reply_cannot_widen_the_selection(change):
    payload = _payload()
    validate_payload('research', payload, 'display-1')
    requested = payload['sources'][0]
    scope = dict(schema_version=1, project_id=str(uuid4()), workspace_id=str(uuid4()),
                 graph_id=str(uuid4()), layer='source', run_id=None, branch_id=None)
    citation = dict(evidence_id=requested['evidence_ids'][0], project_id=scope['project_id'],
        source_revision=requested['source_revision'], source_name='Calendar', source_sha256='a'*64,
        source_byte_length=15, source_codepoint_length=15, source_recorded_at='2026-01-01T00:00:00Z',
        start=8, end=15, offset_unit='unicode_codepoint', excerpt='library',
        excerpt_sha256=sha256(b'library').hexdigest(), declared_page=12)
    scan = dict(source_revision=requested['source_revision'], source_sha256='a'*64, retained_passages=2,
                admitted_passages=1, matched_passages=1, returned_passages=1,
                retained_codepoints=15, admitted_codepoints=7, uncovered_codepoints=0)
    result = dict(schema_version=3, operation='passage_search', display_graph_id='display-1',
        scope=scope, rank_basis='lexical_bm25', ranker_id='bm25-nfkc-v1', top_k=10,
        sources=[scan], hits=[dict(rank=1, score=0.75, citation=citation)], truncated=False)
    _check_passage_result(result, payload, scope)
    if change == 'foreign_id':
        citation['evidence_id'] = str(uuid4())
    elif change == 'foreign_project':
        citation['project_id'] = str(uuid4())
    elif change == 'stale':
        citation['source_sha256'] = 'b'*64
    elif change == 'changed':
        citation['excerpt'] = 'changed'
    elif change == 'rank':
        result['hits'][0]['rank'] = 2
    else:
        scan['admitted_passages'] = 2
    with pytest.raises(ValueError):
        _check_passage_result(result, payload, scope)
