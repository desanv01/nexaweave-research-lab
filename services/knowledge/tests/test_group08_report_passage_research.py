"""Whole and explicit passage scans never rely on graph recall or user-provided excerpts."""
from dataclasses import replace
from hashlib import sha256
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from nexaweave_knowledge.evidence_dispatcher import EvidenceCommandDispatcher
from nexaweave_knowledge.evidence_research import ResearchFailure
from nexaweave_knowledge.research_cli import parse_request
from nexaweave_storage.source import PassageRecord, SourceRecord
from test_evidence_research import Harness, NOW


def _case():
    h = Harness()
    chunks = ['Library opening Friday.', 'WITHHELD diversion.', 'Reading ' * 2000,
              '新的开放时间 Saturday.']
    text = '\n\n'.join(chunks)
    values = []
    for i, excerpt in enumerate(chunks, 1):
        start = text.index(excerpt)
        values.append(PassageRecord(uuid4(), h.revision, h.scope.project_id, start,
            start + len(excerpt), i, excerpt, sha256(excerpt.encode()).hexdigest()))
    h.record = SourceRecord(h.scope.project_id, h.revision, 'Calendar', text, sha256(text.encode()).hexdigest(),
                           len(text.encode()), len(text), NOW, tuple(values))
    h.reads = 0
    def read(owner, project, revisions, *, validate_record):
        assert owner == 'owner' and project == h.scope.project_id and revisions == (h.revision,)
        assert h.scope.group_id in h.active
        h.reads += 1
        validate_record(0, h.record)
        return (h.record,)
    h.service._sources = SimpleNamespace(get_sources=read)
    h.service._trusted_scope = h.scope
    h.payload = dict(schema_version=3, operation='passage_search', display_graph_id='source',
        text='开放时间', sources=[dict(source_revision=str(h.revision),
                                   source_sha256=h.record.text_sha256, evidence_ids=None)])
    return h


def _request(h):
    return parse_request(json.dumps(h.payload).encode())


@pytest.mark.asyncio
async def test_read_dispatch_returns_late_exact_citation_and_no_graph_io():
    h = _case()
    settings = SimpleNamespace(scope=h.scope, principal='owner', display_graph_id='source')
    api = EvidenceCommandDispatcher(settings, research=h.service, dossier=object())
    wire = dict(version=1, request_id=str(uuid4()), scope=h.scope.model_dump(mode='json'),
                method='research', payload=h.payload)
    reply = json.loads(await api.dispatch(json.dumps(wire).encode(), principal='owner'))
    result = reply['result']
    assert result['rank_basis'] == 'lexical_bm25' and result['ranker_id'] == 'bm25-nfkc-v1'
    assert result['top_k'] == 10 and result['truncated'] is False
    hit, = result['hits']
    citation = hit['citation']
    assert citation['declared_page'] == 4 and citation['start'] == h.record.passages[-1].start
    assert citation['excerpt'] == h.record.text[citation['start']:citation['end']]
    assert result['sources'][0]['admitted_passages'] == 4
    assert result['sources'][0]['uncovered_codepoints'] == 0
    assert h.opened == 0 and h.reads == 2 and not h.active


@pytest.mark.asyncio
async def test_half_million_characters_and_retention_gap_reported():
    h = _case()
    text = 'a' * 499993 + ' needle'
    rows = tuple(PassageRecord(uuid4(), h.revision, h.scope.project_id, i, i + 10000, None,
        text[i:i+10000], sha256(text[i:i+10000].encode()).hexdigest()) for i in range(0, len(text), 10000))
    checksum = sha256(text.encode()).hexdigest()
    h.record = replace(h.record, text=text, text_sha256=checksum, byte_length=len(text),
                       codepoint_length=len(text), passages=rows[:3] + rows[4:])
    h.payload['sources'][0]['source_sha256'] = checksum
    h.payload['text'] = 'needle'
    result = await h.service.research(_request(h))
    assert result.hits[0].citation.end == 500000
    assert result.sources[0].uncovered_codepoints == 10000
    assert result.sources[0].admitted_codepoints == 490000


@pytest.mark.asyncio
async def test_reordered_selection_controls_both_rankers_and_identical_cosine_ties():
    h = _case()
    wanted = h.record.passages[-1], h.record.passages[0]
    h.payload['sources'][0]['evidence_ids'] = [str(item.evidence_id) for item in wanted]
    h.payload['text'] = 'diversion'
    result = await h.service.research(_request(h))
    assert not result.hits and result.sources[0].admitted_passages == 2
    h.payload['rank_basis'] = 'local_embedding'
    with pytest.raises(ResearchFailure):
        await h.service.research(_request(h))
    def rank(query, excerpts, *, deadline):
        assert query == 'diversion' and excerpts == tuple(item.excerpt for item in wanted)
        return [0.75, 0.75]
    h.service._local_ranker, h.service._ranker_id = rank, 'pinned-fixture'
    result = await h.service.research(_request(h))
    assert [item.citation.evidence_id for item in result.hits] == [p.evidence_id for p in wanted]
    assert 'WITHHELD' not in result.model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize('reason', ['stale', 'unknown', 'wrong_scope', 'bad_excerpt', 'revoked', 'changed', 'bad_score'])
async def test_untrusted_or_changed_authority_rejects_result(reason):
    h = _case()
    calls = []
    def rank(query, excerpts, *, deadline):
        calls.append(1)
        if reason == 'revoked':
            h.owner = 'foreign'
        if reason == 'changed':
            h.record = replace(h.record, name='changed')
        return [float('nan') if reason == 'bad_score' else 0.0] * len(excerpts)
    h.payload['rank_basis'] = 'local_embedding'
    h.service._local_ranker, h.service._ranker_id = rank, 'fixture'
    if reason == 'stale':
        h.payload['sources'][0]['source_sha256'] = '0'*64
    if reason == 'unknown':
        h.payload['sources'][0]['evidence_ids'] = [str(uuid4())]
    if reason == 'wrong_scope':
        h.service._trusted_scope = h.scope.model_copy(update={'graph_id': uuid4()})
    if reason == 'bad_excerpt':
        h.record = replace(h.record, passages=(replace(h.record.passages[0], excerpt='untrusted'),))
    with pytest.raises(ResearchFailure):
        await h.service.research(_request(h))
    assert bool(calls) == (reason in ('revoked', 'changed', 'bad_score'))
    assert not h.active and h.opened == 0


@pytest.mark.asyncio
async def test_two_ranges_in_one_passage_are_separate_and_never_reveal_the_gap():
    h = _case()
    p = h.record.passages[0]
    src = h.payload['sources'][0]
    src.update(evidence_ids=[str(p.evidence_id)] * 2, intervals=[[16, 22], [0, 7]])
    h.payload['text'] = 'Library Friday opening'
    result = await h.service.research(_request(h))
    assert sorted(c.citation.excerpt for c in result.hits) == ['Friday', 'Library']
    assert result.sources[0].admitted_codepoints == 13
    src['intervals'] = [[0, 7], [6, 8]]
    with pytest.raises(ResearchFailure):
        _request(h)
    src['intervals'] = [[0, 7], [16, p.end + 1]]
    with pytest.raises(ResearchFailure):
        await h.service.research(_request(h))


@pytest.mark.parametrize('change', ['implicit', 'empty', 'duplicate', 'client_excerpt', 'layer'])
def test_strict_request_requires_explicit_unique_choice(change):
    h = _case()
    source = h.payload['sources'][0]
    if change == 'implicit':
        del source['evidence_ids']
    if change == 'empty':
        source['evidence_ids'] = []
    if change == 'duplicate':
        source['evidence_ids'] = [str(uuid4())] * 2
    if change == 'client_excerpt':
        source['text'] = 'untrusted'
    if change == 'layer':
        h.payload['scope'] = dict(layer='simulation')
    with pytest.raises(ResearchFailure):
        _request(h)
