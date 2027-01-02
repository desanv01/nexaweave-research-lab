"""Two-clock admission, bounded graph reads and installed native receipt checks."""
from datetime import UTC, datetime, timedelta, timezone
from hashlib import sha256
import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from nexaweave_knowledge import investigation_history as history
from nexaweave_knowledge.contracts import FactResult, KnowledgeScope, Layer
from nexaweave_knowledge.operations import CompletionReceipt


T = datetime(2026, 2, 1, tzinfo=UTC)
STEP = timedelta(microseconds=1)
RECORDED = T - timedelta(days=5)
CORRECTION = T + timedelta(days=7)


@pytest.fixture
def case():
    scope = KnowledgeScope(workspace_id=uuid4(), project_id=uuid4(), graph_id=uuid4(), layer=Layer.source)
    eid, episode = uuid4(), str(uuid4())
    fact = FactResult(scope=scope, provider_id=str(uuid4()), kind='edge', name='OPERATES',
                      source_node_id=str(uuid4()), target_node_id=str(uuid4()), fact='A operates B.',
                      episode_ids=(episode,), created_at=RECORDED, valid_at=RECORDED,
                      invalid_at=T, expired_at=CORRECTION)
    citation = SimpleNamespace(evidence_id=eid, project_id=scope.project_id, source_recorded_at=RECORDED)
    return SimpleNamespace(scope=scope, eid=eid, episode=episode, fact=fact, citation=citation,
                           markers={episode: (RECORDED, (eid,), None)})


def read(case, *, effective=T, known=CORRECTION, allowed=None, **updates):
    return history._document(case.fact.model_copy(update=updates), case.markers, effective,
                             known, allowed, lambda key: case.citation)


@pytest.mark.parametrize('delta', [-STEP, timedelta(0), STEP])
def test_half_open_effective_and_inclusive_recording_cutoff(case, delta):
    earlier = read(case, known=CORRECTION - STEP)
    assert earlier['invalid_at'] is None and earlier['expired_at'] is None
    assert '2026-02' not in json.dumps(earlier)
    ending = read(case, effective=T + delta)
    if delta < timedelta(0):
        assert ending['invalid_at'] == T.isoformat() and ending['expired_at'] == CORRECTION.isoformat()
    else:
        assert ending == 'excluded'
    assert (read(case, known=CORRECTION + delta) == 'excluded') == (delta >= timedelta(0))
    assert (read(case, effective=RECORDED + delta) == 'excluded') == (delta < timedelta(0))
    assert (read(case, known=RECORDED + delta) == 'excluded') == (delta < timedelta(0))


def test_scope_dates_and_missing_proof(case):
    valid = T.astimezone(timezone(timedelta(hours=8)))
    assert read(case, effective=valid, known=CORRECTION) == 'excluded'
    assert read(case, effective=RECORDED, expired_at=None) == 'unknown'
    assert read(case, effective=RECORDED, valid_at=None) == 'unknown'
    assert read(case, effective=None, known=T, valid_at=None)['valid_at'] is None
    assert read(case, known=T, created_at=None) == 'unknown'
    assert read(case, known=T, created_at=T.replace(tzinfo=None)) == 'unknown'
    assert read(case, known=T, allowed=set()) == 'excluded'
    assert read(case, known=T, allowed={str(case.eid)})['evidence_ids'] == [str(case.eid)]
    case.citation.source_recorded_at = T + STEP
    assert read(case, known=T) == 'excluded'
    case.citation.source_recorded_at = T
    case.citation.project_id = uuid4()
    assert read(case, known=T) == 'unknown'
    case.markers[case.episode] = (T + STEP, (case.eid,), None)
    assert read(case, known=T) == 'excluded'
    case.markers.clear()
    assert read(case, known=T) == 'unknown'


def test_receipt_binding_and_drift(case):
    fingerprint = 'a' * 64
    receipt = CompletionReceipt(case.scope.group_id, UUID(case.episode), fingerprint, (case.eid,))
    content = 'Retained text'
    digest = sha256(content.encode()).hexdigest()
    row = dict(id=case.episode, status='complete', recorded=T, evidence=[str(case.eid)],
               fingerprint=fingerprint, content=content, description=digest, digest=digest)
    stored = (fingerprint, receipt.json_value())
    assert history._marker(row, case.scope, stored) == (T, (case.eid,), digest)
    assert history._marker(row, case.scope, None) is None
    for change in (dict(status='pending'), dict(content='altered'), dict(fingerprint='b' * 64),
                   dict(recorded=None), dict(evidence=[str(uuid4())]), dict(evidence=[None])):
        assert history._marker(dict(row, **change), case.scope, stored) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('size', [500, 501])
async def test_real_page_bound_and_pre_resolution_filter(case, size, monkeypatch):
    monkeypatch.setattr(history, '_receipts', lambda *_: {})
    group = case.scope.group_id
    seen = []

    class Driver:
        async def execute_query(self, query, *, parameters_, routing_):
            assert routing_ == 'r'
            if query == history._EPISODES:
                assert parameters_['ids'] == [case.episode] and parameters_['group'] == group
                return [dict(id=case.episode, status='complete', recorded=T,
                             evidence=[str(case.eid)], fingerprint=None, digest=None)], None, None
            assert parameters_['group_id'] == group
            start = UUID(parameters_['cursor']).int if parameters_['cursor'] else 0
            rows = [dict(row_group=group, source_id=case.fact.source_node_id, source_group=group,
                         target_id=case.fact.target_node_id, target_group=group,
                         properties=dict(group_id=group, uuid=str(UUID(int=i)), created_at=T,
                                         valid_at=T, episodes=[case.episode], fact='A operates B.'))
                    for i in range(start + 1, min(size, start + parameters_['limit']) + 1)]
            return rows, None, None

    async def run(allowed):
        return await history.scan(scope=case.scope, driver=Driver(), connection=None,
                                  principal='owner', effective=T, known=T, round_number=None,
                                  platform=None, allowed=allowed, check=lambda: None,
                                  resolve=lambda eid: seen.append(eid) or case.citation)

    denied = await run(set())
    assert not seen and denied['coverage']['excluded'] == 500 and not denied['edges']
    result = await run({str(case.eid)})
    assert seen == [case.eid]
    assert result['coverage'] == dict(scanned=500, eligible=500, pages=5, excluded=0,
                                      pending=0, unknown=0, truncated=size > 500)
    assert len(result['edges']) == 500 and not result['events']
    json.dumps(result)


def test_observations_pin_identity_but_allow_recorded_supersession(case, monkeypatch):
    from contextlib import nullcontext
    from nexaweave_knowledge import investigation as service
    from nexaweave_knowledge.evidence_research import ResearchFailure
    old = dict(history._edge(case.fact, {case.eid}), layer='source', display_graph_id='graph')
    new = dict(old, invalid_at=T.isoformat(), expired_at=CORRECTION.isoformat())
    records = [(old['provider_id'], service.digest(old), old)]
    db = SimpleNamespace(execute=lambda *_: SimpleNamespace(fetchall=lambda: records))
    monkeypatch.setattr(service, '_transaction', lambda _: nullcontext(db))
    settings = SimpleNamespace(connection=None, principal='owner')

    def verify(edge, cutoff=CORRECTION):
        service._verify_observed(settings, case.scope, 'graph', [edge], cutoff)

    verify(new)
    records.append((new['provider_id'], service.digest(new), new))
    verify(old, CORRECTION - STEP)
    for altered in (old, dict(new, fact='Invented relationship'),
                    dict(new, target_node_id=str(uuid4())), dict(new, valid_at=T.isoformat())):
        with pytest.raises(ResearchFailure):
            verify(altered)


@pytest.mark.asyncio
async def test_current_claim_cannot_restore_shared_superseded_text(case, monkeypatch):
    changed = case.fact.model_copy(update=dict(provider_id=str(uuid4()), invalid_at=None, expired_at=None))

    async def page(*args, **kw):
        return SimpleNamespace(facts=[case.fact, changed], next_cursor=None)

    async def markers(*args):
        return case.markers

    monkeypatch.setattr(history._Pages, 'page', page)
    monkeypatch.setattr(history, '_markers', markers)
    result = await history.scan(scope=case.scope, driver=object(), connection=None,
                                principal='owner', effective=T, known=CORRECTION, round_number=None,
                                platform=None, allowed=None, check=lambda: None,
                                resolve=lambda _: case.citation)
    assert not result['edges']
    assert result['coverage']['excluded'] == result['coverage']['unknown'] == 1


@pytest.mark.asyncio
async def test_reindexing_a_passage_cannot_revive_a_known_supersession(case, monkeypatch):
    from nexaweave_knowledge import investigation as service
    from nexaweave_knowledge.investigation_contract import Investigation

    other_episode, corrected_episode, west_episode = (str(uuid4()) for _ in range(3))
    corrected_id = uuid4()
    case.markers[other_episode] = (RECORDED, (case.eid,), None)
    case.markers[corrected_episode] = (CORRECTION, (corrected_id,), None)
    case.markers[west_episode] = (CORRECTION, (case.eid, corrected_id), None)
    corrected = SimpleNamespace(evidence_id=corrected_id, project_id=case.scope.project_id,
                                source_recorded_at=CORRECTION)
    original = case.fact.model_copy(update=dict(fact="East capacity 40 seats.", name="CAPACITY"))
    reindexed = original.model_copy(update=dict(provider_id=str(uuid4()), episode_ids=(other_episode,),
                                                invalid_at=None, expired_at=None))
    revision = reindexed.model_copy(update=dict(provider_id=str(uuid4()), episode_ids=(corrected_episode,),
                                               created_at=CORRECTION, valid_at=T, fact="East capacity 32 seats."))
    west = revision.model_copy(update=dict(provider_id=str(uuid4()), fact="West capacity 25 seats.",
                                           episode_ids=(west_episode,)))

    async def page(*args, **kwargs):
        return SimpleNamespace(facts=[reindexed, revision, original, west], next_cursor=None)

    async def markers(*args):
        return case.markers

    monkeypatch.setattr(history._Pages, 'page', page)
    monkeypatch.setattr(history, '_markers', markers)

    async def at(effective, known, allowed=None, obsolete=None):
        return await history.scan(scope=case.scope, driver=object(), connection=None,
                                  principal='owner', effective=effective, known=known, round_number=None,
                                  platform=None, allowed=allowed, check=lambda: None, obsolete=obsolete,
                                  resolve={case.eid: case.citation, corrected_id: corrected}.get)

    obsolete = set()
    current = await at(T, CORRECTION, obsolete=obsolete)
    assert current == await at(T, CORRECTION)
    assert [e['fact'] for e in current['edges']] == [original.fact, revision.fact, west.fact]
    assert current['coverage']['unknown'] == 0
    assert obsolete == {(reindexed.provider_id, str(case.eid))}
    settings = SimpleNamespace(display_graph_id="archive")
    project = SimpleNamespace(project_id=case.scope.project_id, revision=1)
    edges = [dict(e, display_graph_id="archive", layer="source") for e in current["edges"]]
    citations = {str(case.eid): dict(evidence_id=str(case.eid), excerpt=original.fact),
                 str(corrected_id): dict(evidence_id=str(corrected_id), excerpt=revision.fact + " " + west.fact)}
    snapshot = (edges, [current["coverage"]], [], citations)
    before = service.digest(snapshot)
    for question, expected in (("East capacity", revision), ("West capacity", west),
                               ("What is the current East capacity?", revision),
                               ("How many seats are available in East now?", revision)):
        req = Investigation(schema_version=4, operation="investigate", display_graph_id="archive",
                            displays=("archive",), operation_id=uuid4(), project_revision=1,
                            recorded_before=CORRECTION, valid_at=T, text=question, method="graph")
        answer = service._result(settings, project, req, CORRECTION, T, CORRECTION, snapshot,
                                 0, lambda: None, obsolete=obsolete)
        assert answer["status"] == "evidence"
        assert [hit["evidence_id"] for hit in answer["hits"]] == [str(corrected_id)]
        assert [edge["fact"] for edge in answer["edges"]] == [expected.fact]
        assert service.digest(snapshot) == before
    restricted = await at(T, CORRECTION, {str(case.eid)}, obsolete=obsolete)
    assert all((e["provider_id"], str(case.eid)) in obsolete for e in restricted["edges"])
    for effective, known in ((T - STEP, CORRECTION), (T, CORRECTION - STEP)):
        stale = set()
        earlier = await at(effective, known, obsolete=stale)
        assert not stale
        assert {e['fact'] for e in earlier['edges']} == {original.fact}
        assert earlier['coverage']['unknown'] == 0
