"""Disposable PostgreSQL and Neo4j witness for authoritative episode restoration."""

import asyncio
from dataclasses import replace
from datetime import datetime
import os
from pathlib import Path
from uuid import uuid4

from neo4j import GraphDatabase
from psycopg.conninfo import conninfo_to_dict
import pytest

from nexaweave_execution.preparation_store import migrate as migrate_preparations
from nexaweave_knowledge.bindings import ScopeBindingStore
from nexaweave_knowledge.contracts import KnowledgeScope, Layer
from nexaweave_knowledge.graph_reads import RESTORED_LABEL_ORDER_TAG
from nexaweave_knowledge.operations import Ledger
from nexaweave_storage import ProjectStore, SourceStore
from nexaweave_storage.research_bundle import BundleError, canonical, decode, export_bundle
from nexaweave_storage.research_import import ResearchImportStore, prepare_import, remap_id
from test_evidence_research_integration import retained_graph
from test_portable_ready_bundle import ready, sha, uid
import test_portable_ready_episode_export as episode_fixture
from test_research_import_postgres import OWNER, target as make_target
from test_source_bridge_postgres import factory

pytestmark = [pytest.mark.postgres, pytest.mark.neo4j]


def _installed_read_settings(monkeypatch, scope, display):
    from app.services.knowledge_read_facade import ReadHostSettings

    python, bootstrap = os.getenv("KNOWLEDGE_PYTHON"), os.getenv("KNOWLEDGE_BOOTSTRAP_SCRIPT")
    if not python or not bootstrap or not Path(python).is_absolute() or not Path(python).is_file():
        pytest.fail("Main must supply the qualified installed knowledge interpreter and read bootstrap", pytrace=False)
    bootstrap = Path(bootstrap)
    session = bootstrap.with_name("read_session_bootstrap.py")
    if (not bootstrap.is_absolute() or bootstrap.name != "read_bootstrap.py"
            or "site-packages" not in bootstrap.parts or not bootstrap.is_file() or not session.is_file()
            or bootstrap.is_symlink() or session.is_symlink()):
        pytest.fail("The qualified profile must include the installed read and session bootstraps", pytrace=False)
    pg = conninfo_to_dict(os.environ["PROJECT_STORE_POSTGRES_TEST_DSN"])
    with monkeypatch.context() as scoped:
        for key, value in {
            "KNOWLEDGE_READ_TOKEN": "0123456789abcdef" * 4,
            "KNOWLEDGE_PRINCIPAL": OWNER, "KNOWLEDGE_DISPLAY_GRAPH_ID": display,
            "KNOWLEDGE_BOUND_SCOPE_JSON": scope.model_dump_json(),
            "KNOWLEDGE_PG_HOST": pg["host"], "KNOWLEDGE_PG_PORT": pg["port"],
            "KNOWLEDGE_PG_DATABASE": pg["dbname"], "KNOWLEDGE_PG_USER": pg["user"],
            "KNOWLEDGE_PG_PASSWORD": pg["password"], "KNOWLEDGE_NEO4J_URI": "bolt://127.0.0.1:17687",
            "KNOWLEDGE_NEO4J_USER": "neo4j", "KNOWLEDGE_NEO4J_PASSWORD": os.environ["KNOWLEDGE_TEST_PASSWORD"],
        }.items():
            scoped.setenv(key, value)
        return ReadHostSettings.from_config({})


@pytest.mark.asyncio
async def test_portable_ready_target_graph_write_replays_with_isolation(retained_graph, ready, tmp_path, monkeypatch):
    from app.services.knowledge_read_facade import KnowledgeReadFacade
    from app.services.knowledge_reader import KnowledgeReadError
    from app.services.portable_ready_target_graph_write import write_target_ready_graph, verify_restored_target_graph

    connect = retained_graph['factory']
    with connect() as connection:
        migrate_preparations(connection)

    suffix = uuid4().hex
    primary, secondary = 'RestorePrimary_' + suffix, 'RestoreSecondary_' + suffix
    actor_labels = ['Entity', primary, secondary]
    prepare_files = episode_fixture.prepare_files

    def prepare_multilabel_files(preparation, root):
        # Supply the labels before the origin fixture saves READY and exports
        # the artifacts. The origin fixture adds Entity for a persisted READY.
        blobs, directory = prepare_files(preparation, root)
        state, config, grounding = (decode(blobs[name]) for name in
                                    ('state.json', 'simulation_config.json', 'source_grounding.json'))
        state['entity_types'] = [primary]
        config['agent_configs'][0]['entity_type'] = primary
        grounding[uid(7)]['labels'] = [primary, secondary]
        blobs.update({'state.json': canonical(state), 'simulation_config.json': canonical(config),
                      'source_grounding.json': canonical(grounding)})
        for name, content in blobs.items():
            (directory / name).write_bytes(content)
        return blobs, directory

    monkeypatch.setattr(episode_fixture, 'prepare_files', prepare_multilabel_files)
    async with episode_fixture._owned_episode_export(
        retained_graph, ready, tmp_path, attributes={}, persist_ready=True,
    ) as origin:
        reconstruction = await origin.export()
        raw = export_bundle(ProjectStore(connect), SourceStore(connect), origin.project.principal,
                            str(origin.project.project_id), origin.project.revision, [str(origin.revision)],
                            schema_version=2)
        pin = sha(raw)
        project_id, _, current = make_target(connect)
        import_receipt = ResearchImportStore(connect).import_bundle(raw, OWNER, project_id, current.revision, pin)
        plan = prepare_import(raw, OWNER, project_id, current.revision, pin)
        scope = KnowledgeScope(workspace_id=current.workspace_id, project_id=project_id,
                               graph_id=uuid4(), layer=Layer.source)
        display = 'ready_' + scope.graph_id.hex
        binding = ScopeBindingStore(connect).bind(OWNER, display, scope)
        inputs = dict(origin.inputs, reconstruction=reconstruction, reconstruction_sha256=sha(reconstruction),
                      binding=binding, import_plan=plan, operation_id=uuid4())
        target_revision = remap_id(project_id, 'source', pin, origin.revision)
        target_evidence = [str(remap_id(project_id, 'passage', pin, key)) for key in origin.evidence]
        retained = SourceStore(connect).get_source(OWNER, project_id, target_revision)
        assert retained.text == origin.source['text'] and retained.text_sha256 == origin.source['source_sha256']
        assert [str(passage.evidence_id) for passage in retained.passages] == target_evidence

        reader = KnowledgeReadFacade(_installed_read_settings(monkeypatch, scope, display))
        writer = retained_graph['writer']
        other = retained_graph['source'].group_id
        groups = dict(group=scope.group_id, other=other)
        count = ('MATCH (n) WHERE n.group_id IN [$group, $other] '
                 'RETURN n.group_id AS group_id, count(n) AS total ORDER BY group_id')

        async def counts():
            records, _, _ = await writer.execute_query(count, parameters_=groups)
            return {row['group_id']: row['total'] for row in records}

        async def unrelated_fact():
            records, _, _ = await writer.execute_query(
                'MATCH (a:Entity)-[r:RELATES_TO]->(b:Entity) WHERE r.group_id=$group '
                'RETURN a.uuid AS source, b.uuid AS target, properties(r) AS edge',
                parameters_={'group': other},
            )
            record, = records
            return dict(record)

        initial = await counts()
        unchanged_fact = await unrelated_fact()
        assert initial.keys() == {other}
        token_group = 'restore_label_tokens_' + suffix
        try:
            # Allocate the two fresh physical label tokens in reverse role order.
            for label in (secondary, primary):
                await writer.execute_query(
                    'CREATE (n {group_id:$group}) SET n:$($label)',
                    parameters_={'group': token_group, 'label': label},
                )
            with GraphDatabase.driver('bolt://127.0.0.1:17687',
                                      auth=('neo4j', os.environ['KNOWLEDGE_TEST_PASSWORD']),
                                      connection_timeout=3, connection_acquisition_timeout=3) as driver:
                async def restore(**changes):
                    return await asyncio.to_thread(write_target_ready_graph, connect, driver, **dict(inputs, **changes))

                with pytest.raises(BundleError, match='^bundle_denied$'):
                    await restore(binding=replace(binding, principal='foreign'))
                with pytest.raises(BundleError, match='^invalid_bundle$'):
                    await restore(reconstruction=reconstruction + b' ')
                with Ledger(connect).read_scope(scope):
                    with pytest.raises(BundleError, match='^bundle_denied$'):
                        await restore()
                assert await counts() == initial

                mapped = await restore()
                observed = await asyncio.to_thread(
                    verify_restored_target_graph, connect, driver, reader=reader, **inputs,
                )
                assert observed == mapped == await restore()
                assert await counts() == {**initial, scope.group_id: 4}

                episode_id = dict(mapped.episodes)[origin.episode]
                actor_id, neighbor_id = (dict(mapped.nodes)[uid(index)] for index in (7, 9))
                assert episode_id != origin.episode
                episode_rows, _, _ = await writer.execute_query(
                    'MATCH (e:Episodic {group_id:$group,uuid:$episode}), '
                    '(m:MiroFishIngest {group_id:$group,uuid:$episode}) '
                    'RETURN properties(e) AS body, properties(m) AS marker',
                    parameters_={'group': scope.group_id, 'episode': episode_id},
                )
                episode_row, = episode_rows
                body, marker = episode_row['body'], episode_row['marker']
                assert (body['name'], body['source'], body['content'], body['source_description']) == (
                    retained.name, 'text', retained.text, retained.text_sha256,
                )
                assert body['created_at'].to_native() == datetime.fromisoformat(origin.saved_at)
                assert body['valid_at'].to_native() == datetime.fromisoformat(origin.valid_at)
                assert (marker['status'], marker['origin_fingerprint'], marker['source_revision']) == (
                    'complete', origin.fingerprint, str(target_revision),
                )
                assert marker['evidence_ids'] == target_evidence and marker['sha256'] == retained.text_sha256
                assert marker.get('asserted_valid_at') is None

                edge_rows, _, _ = await writer.execute_query(
                    'MATCH (a:Entity {group_id:$group})-[r:RELATES_TO {group_id:$group}]->'
                    '(b:Entity {group_id:$group}) '
                    'RETURN a.uuid AS source, b.uuid AS target, properties(r) AS edge',
                    parameters_={'group': scope.group_id},
                )
                edge_row, = edge_rows
                assert (edge_row['source'], edge_row['target']) == (neighbor_id, actor_id)
                edge = edge_row['edge']
                assert edge['uuid'] == mapped.lineage['edges'][uid(10)]
                assert (edge['name'], edge['fact'], edge['episodes']) == ('SUPPORTS', 'Direct support', [episode_id])
                assert edge['created_at'].to_native() == datetime.fromisoformat(origin.saved_at)
                assert edge['valid_at'].to_native() == datetime.fromisoformat(origin.valid_at)

                actor_key = {'group': scope.group_id, 'uuid': actor_id}
                raw_rows, _, _ = await writer.execute_query(
                    'MATCH (n:Entity {group_id:$group,uuid:$uuid}) RETURN labels(n) AS physical, n.labels AS stored',
                    parameters_=actor_key,
                )
                raw_actor, = raw_rows
                assert raw_actor['stored'] == [RESTORED_LABEL_ORDER_TAG, *actor_labels]
                assert [label for label in raw_actor['physical'] if label != 'Entity'] == [secondary, primary]
                graph = await asyncio.to_thread(reader.graph_data, display)
                actor = next(node for node in graph['nodes'] if node['uuid'] == actor_id)
                assert actor['labels'] == actor_labels
                assert next(label for label in actor['labels'] if label not in {'Entity', 'Node'}) == primary
                assert actor['attributes'] == {}
                assert datetime.fromisoformat(actor['created_at']) == datetime.fromisoformat(origin.saved_at)

                async def set_order(labels):
                    await writer.execute_query(
                        'MATCH (n:Entity {group_id:$group,uuid:$uuid}) SET n.labels=$labels',
                        parameters_=dict(actor_key, labels=[RESTORED_LABEL_ORDER_TAG, *labels]),
                    )

                await set_order(['Entity', secondary, primary])
                with pytest.raises(BundleError, match='^bundle_denied$'):
                    await restore()
                await set_order(['Entity', primary])
                with pytest.raises(KnowledgeReadError):
                    await asyncio.to_thread(reader.graph_data, display)
                await set_order(actor_labels)

                passage = retained.passages[0]
                change_page = 'UPDATE mf_app.passage_evidence SET page=%s WHERE project_id=%s AND evidence_id=%s'
                with connect() as connection:
                    assert connection.execute(change_page, ((passage.page or 0) + 1, project_id,
                                                             passage.evidence_id)).rowcount == 1
                try:
                    with pytest.raises(BundleError, match='^bundle_denied$'):
                        await restore()
                    assert await counts() == {**initial, scope.group_id: 4}
                finally:
                    with connect() as connection:
                        assert connection.execute(change_page, (passage.page, project_id,
                                                                 passage.evidence_id)).rowcount == 1
                assert await restore() == mapped
                assert ResearchImportStore(connect).import_bundle(
                    raw, OWNER, project_id, current.revision, pin,
                ) == import_receipt

                with pytest.raises(BundleError, match='^bundle_denied$'):
                    await restore(operation_id=uuid4())
                await writer.execute_query(
                    'CREATE (n:Entity {group_id:$group,uuid:$uuid})',
                    parameters_={'group': scope.group_id, 'uuid': str(uuid4())},
                )
                with pytest.raises(BundleError, match='^bundle_denied$'):
                    await restore()
                assert await counts() == {**initial, scope.group_id: 5}
        finally:
            await writer.execute_query('MATCH (n) WHERE n.group_id IN $groups DETACH DELETE n',
                                       parameters_={'groups': [scope.group_id, token_group]})
        assert await counts() == initial
        assert await unrelated_fact() == unchanged_fact
        assert await origin.export() == reconstruction
