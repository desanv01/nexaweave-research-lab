"""Installed round, projection and tamper checks require the backend test profile."""
from datetime import UTC, datetime
import os

import pytest

from nexaweave_knowledge import investigation_history as history
from nexaweave_knowledge.contracts import Layer


@pytest.mark.postgres
@pytest.mark.neo4j
@pytest.mark.skipif(os.getenv('KNOWLEDGE_INTEGRATION') != '1'
                    or os.getenv('PROJECT_STORE_POSTGRES_INTEGRATION') != '1',
                    reason='requires disposable PostgreSQL and Neo4j')
@pytest.mark.asyncio
async def test_native_selection_pending_and_tamper(tmp_path):
    from neo4j import GraphDatabase, AsyncGraphDatabase
    from nexaweave_execution.native_run_contracts import NativeRunReceipt
    from test_activity_journal import active, events, factory
    from test_source_ingestion_http_integration import neo_scope

    connect = factory.__wrapped__()
    state = active.__wrapped__(connect, tmp_path)
    request = state.request
    scope = state.source.model_copy(update=dict(layer=Layer.simulation, run_id=state.run))
    twitter, reddit, comment, second, _ = events()
    saved = state.journal.append_many(*state.append, 1, [twitter, reddit, comment, dict(second, round=2)])
    terminal = NativeRunReceipt(state.run, *state.append[1:], request.fingerprint, 'completed', 'a' * 64)
    completed = state.native.settle('owner', state.run, state.append[1], state.owner, terminal)
    state.host.store.observe('owner', state.run, state.launch.launch_sha256, completed)
    auth = ('neo4j', os.environ['KNOWLEDGE_TEST_PASSWORD'])
    uri = 'bolt://127.0.0.1:17687'

    async def run(platform='twitter', number=1):
        async with AsyncGraphDatabase.driver(uri, auth=auth) as driver:
            return await history.scan(
                scope=scope, connection=connect, principal='owner', effective=None, known=datetime.now(UTC),
                round_number=number, platform=platform, allowed=None, check=lambda: None,
                resolve=lambda _: pytest.fail('native event resolved as a document'), driver=driver,
                native_driver=lambda: GraphDatabase.driver(uri, auth=auth))

    with neo_scope(scope) as writer:
        lag = await run()
        assert lag['coverage']['pending'] == 1 and not lag['events']
        assert state.journal.project(request, state.scope, writer) == 4
        first = await run()
        assert [item['id'] for item in first['events']] == [saved[0]['event_id']]
        assert first['events'][0]['content'] == twitter['data']['content']
        assert first['edges'][0]['evidence_ids'] == [first['events'][0]['evidence']]
        assert first['coverage']['eligible'] == 1 and first['coverage']['excluded'] == 4
        assert [item['id'] for item in (await run(number=2))['events']] == [saved[3]['event_id']]
        replies = await run('reddit')
        assert [item['content'] for item in replies['events']] == [reddit['data']['content'], 'Yes.']
        assert len(replies['edges']) == 3
        for query, original in (
            ("MATCH (m:NexaActivityReceipt {uuid:$id}) SET m.sha256=$value", saved[0]['sha256']),
            ("MATCH ()-[r:RELATES_TO]->() WHERE $id IN r.episodes SET r.fact=$value", 'AUTHORED'),
        ):
            episode = first['events'][0]['episode_id']
            writer.execute_query(query, id=episode, value='changed')
            denied = await run()
            assert denied['coverage']['unknown'] == 1
            assert not denied['edges'] and not denied['events']
            writer.execute_query(query, id=episode, value=original)
            assert await run() == first
