"""Protected PostgreSQL fixture. The final case also uses disposable Neo4j."""
from dataclasses import replace
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest

from nexaweave_execution.activity_journal import ActivityError, ActivityJournal, migrate
from nexaweave_execution.native_run_contracts import NativeChildIdentity, NativeRunReceipt
from nexaweave_execution.native_run_store import NativeRunStore
from nexaweave_knowledge import activity_graph as graph
from nexaweave_knowledge.contracts import Layer
from nexaweave_knowledge.operations import Ledger

pytestmark = pytest.mark.postgres


@pytest.fixture(scope='module')
def factory():
    from test_native_launch_store import factory as native_factory, migrate_all
    connect = native_factory.__wrapped__()
    migrate_all(connect)
    return connect


@pytest.fixture
def active(factory, tmp_path):
    from test_native_launch_store import ready_host, launch_host, declaration
    prep, source, plan = ready_host(factory, tmp_path)
    host = launch_host(prep, factory)
    dto = host.plan(declaration(plan))
    launch = host.store.get('owner', dto['request']['run_id'])
    request = launch.request
    reservation = host.budget.reserve_native('owner', prep.account_id, source, request, launch.launch_sha256, 4)
    _, won = host.store.queue('owner', launch.run_id, launch.launch_sha256, reservation.attempt_id)
    assert won and request.platforms == ('twitter', 'reddit')
    native = NativeRunStore(factory)
    native.register(request)
    owner = uuid4()
    run = native.claim_start('owner', request.run_id, owner)
    child = NativeChildIdentity(uuid4(), 12345, 'f' * 64)
    native.attach('owner', request.run_id, run.attempt_id, owner, child, lease_seconds=120)
    journal = ActivityJournal(factory)
    journal.migrate()
    return SimpleNamespace(journal=journal, native=native, owner=owner, source=source, request=request,
                           host=host, launch=launch,
                           scope=source.model_dump(mode='json'), run=request.run_id,
                           append=(request, run.attempt_id, child.instance_id))


def events():
    def post(platform, trace, target):
        return dict(platform=platform, round=1, actor_id=0, kind='action', action='CREATE_POST',
                    outcome='committed', native_id=trace, simulated_minutes=0,
                    data=dict(post_id=target, content='Open the library on Sundays?'))
    twitter = post('twitter', 1, 1)
    reddit = post('reddit', 1, 1)
    return [twitter, reddit, dict(reddit, action='CREATE_COMMENT', native_id=2,
                                  data=dict(comment_id=5, post_id=1, content='Yes.')),
            post('twitter', 2, 2), dict(reddit, outcome='rejected', native_id=None,
                                       data=dict(reason='invalid_content'))]


def test_catalog_atomic_reentry_and_drift_refusal(factory):
    with factory() as conn:
        installed = "SELECT to_regnamespace('mf_activity') IS NOT NULL"
        before = conn.execute(installed).fetchone()
        with conn.transaction(force_rollback=True):
            migrate(conn)
            assert conn.execute(installed).fetchone() == (True,)
        assert conn.execute(installed).fetchone() == before
        migrate(conn)
        migrate(conn)
        with conn.transaction(force_rollback=True):
            conn.execute('ALTER TABLE mf_activity.events DISABLE TRIGGER activity_identity_guard')
            with pytest.raises(ActivityError, match='migration_mismatch'):
                migrate(conn)
        migrate(conn)


def test_batch_fencing_cold_cursor_duplicates_and_revocation(active, factory):
    journal, request = active.journal, active.request
    payload = events()
    with pytest.raises(ActivityError):
        journal.append(request, uuid4(), active.append[2], 1, payload[0])
    with pytest.raises(ActivityError):
        journal.append(*active.append, 2, payload[0])
    with pytest.raises(ActivityError):
        journal.append_many(*active.append, 1, [payload[0], payload[0]])
    assert journal.page(request, 0, 1)['latest'] == 0
    saved = journal.append_many(*active.append, 1, payload)
    assert journal.append_many(*active.append, 1, payload) == saved
    assert [item['platform_index'] for item in saved] == [0, 0, 1, 1, 2]
    assert len({item['event_id'] for item in saved}) == 5
    assert journal.position(request, 3) == (1, dict(twitter=2, reddit=3))
    with pytest.raises(ActivityError):
        journal.append(*active.append, 1, dict(payload[0], actor_id=1))
    with pytest.raises(ActivityError):
        journal.page(replace(request, principal='foreign'), 0, 1)
    assert active.run not in journal.pending_runs('foreign')
    assert active.run in journal.pending_runs('owner', 50)
    cold = ActivityJournal(factory)
    page = cold.page(request, 1, 2)
    assert page['events'] == saved[1:3] and (page['next'], page['latest']) == (3, 5)
    assert page['counts']['reddit']['rejected'] == 1
    assert page['counts']['twitter']['committed'] == 2
    assert page['coverage'] == dict(eligible=5, verified=0, pending=5, blocked=0, excluded=0,
                                    through=0, oldest_pending_at=saved[0]['recorded_at'])
    with pytest.raises(ActivityError):
        cold.project(request, dict(active.scope, graph_id=str(uuid4())), None)
    Ledger(factory).tombstone_scope(active.source)
    with pytest.raises(ActivityError):
        cold.page(request, 0, 5)
    assert active.run not in cold.pending_runs('owner', 50)


def test_partial_batch_lost_ack_cold_proof_and_drift_hold(active, factory, monkeypatch):
    journal, request = active.journal, active.request
    saved = journal.append_many(*active.append, 1, events())
    terminal = NativeRunReceipt(active.run, *active.append[1:], request.fingerprint, 'completed', 'a' * 64)
    active.native.settle('owner', active.run, active.append[1], active.owner, terminal)
    with pytest.raises(ActivityError):
        journal.append(*active.append, 6, events()[-1])
    observed = {}
    writes = []
    monkeypatch.setattr(graph, 'ensure_constraint', lambda driver: None)

    def reconcile(driver, expected, *, write=False, authorize=None):
        key = expected.nodes[0]['props']['operation_id']
        if key in observed:
            if observed[key] != expected.checksum:
                raise graph.GraphConflict()
            return
        assert write
        authorize()
        observed[key] = expected.checksum
        writes.append(key)
        if len(writes) == 3:
            raise ConnectionError('lost acknowledgement')

    monkeypatch.setattr(graph, 'reconcile', reconcile)
    with pytest.raises(ConnectionError):
        journal.project(request, active.scope, None)
    assert journal.page(request, 0, 5)['coverage']['through'] == 2
    cold = ActivityJournal(factory)
    with pytest.raises(ActivityError):
        cold.verified(request, active.scope, None, 3)
    with pytest.raises(ActivityError):
        cold.project(request, active.scope, None, authorize=lambda: False)
    assert len(writes) == 3
    assert cold.project(request, active.scope, None, limit=2) == 2
    assert len(writes) == 4
    proof = cold.proof(request, active.scope, None, 3)
    assert proof['event'] == dict(saved[2], graph_state='verified')
    assert proof['dependencies'] == [dict(saved[1], graph_state='verified')]
    assert cold.progress(request)['reddit']['through'] == 2
    observed[saved[1]['event_id']] = 'conflict'
    with pytest.raises(ActivityError, match='graph_conflict'):
        cold.proof(request, active.scope, None, 3)
    observed[saved[4]['event_id']] = 'partial'
    with pytest.raises(ActivityError, match='blocked'):
        cold.project(request, active.scope, None)
    coverage = cold.page(request, 0, 5)['coverage']
    assert coverage['through'] == 4 and coverage['blocked'] == 1 and len(writes) == 4


@pytest.mark.neo4j
@pytest.mark.skipif(os.getenv('KNOWLEDGE_INTEGRATION') != '1', reason='requires disposable Neo4j')
def test_installed_neo4j_recover_after_three_commits_and_detect_real_drift(active, factory, monkeypatch):
    from test_source_ingestion_http_integration import neo_scope
    journal, request = active.journal, active.request
    journal.append_many(*active.append, 1, events())
    terminal = NativeRunReceipt(active.run, *active.append[1:], request.fingerprint, 'completed', 'a' * 64)
    completed = active.native.settle('owner', active.run, active.append[1], active.owner, terminal)
    active.host.store.observe('owner', active.run, active.launch.launch_sha256, completed)
    scope = active.source.model_copy(update=dict(layer=Layer.simulation, run_id=active.run))
    with neo_scope(scope) as driver:
        writes = []
        create = graph._create

        def counted(tx, expected):
            writes.append(expected.checksum)
            create(tx, expected)

        monkeypatch.setattr(graph, '_create', counted)
        complete = journal.ledger._finish_completion

        def lose_reply(*args):
            if len(writes) == 3:
                raise ConnectionError('lost after commit')
            return complete(*args)

        monkeypatch.setattr(journal.ledger, '_finish_completion', lose_reply)
        with pytest.raises(ConnectionError):
            journal.project(request, active.scope, driver)
        assert len(writes) == 3
        cold = ActivityJournal(factory)
        with pytest.raises(ActivityError):
            cold.verify_complete(request, active.scope, driver)
        assert cold.project(request, active.scope, driver) == 3
        assert cold.project(request, active.scope, driver) == 0
        assert len(set(writes)) == len(writes) == 5
        assert cold.page(request, 5, 1)['coverage']['through'] == 5
        assert cold.verify_complete(request, active.scope, driver) == 5
        selected = cold.proof(request, active.scope, driver, 3)
        assert selected['dependencies'][0]['seq'] == 2
        result, _, _ = driver.execute_query(
            "MATCH (n {group_id:$group}) RETURN count(CASE WHEN n:Episodic THEN 1 END) AS episodes,"
            "count(CASE WHEN n:NexaActivityReceipt THEN 1 END) AS receipts", group=scope.group_id)
        assert dict(result[0]) == dict(episodes=5, receipts=5)
        driver.execute_query("MATCH (m:NexaActivityReceipt {uuid:$episode,group_id:$group}) "
                             "SET m.sha256='drift'", episode=selected['episode_id'], group=scope.group_id)
        with pytest.raises(ActivityError, match='graph_conflict'):
            cold.verified(request, active.scope, driver, 3)
        with pytest.raises(ActivityError, match='graph_conflict'):
            cold.verify_complete(request, active.scope, driver)



def test_paired_suffix_uses_real_checkpoint_cut_and_original_receipts(factory, tmp_path, monkeypatch):
    """A signed round-one stop wins over the planned round-two upper bound."""
    from time import monotonic

    from app.services.native_paired_checkpoint_bundle import paired_anchors, publish_paired_checkpoint
    from nexaweave_execution.native_run_store import PairedCheckpointMode
    from nexaweave_execution.temporal_native_contracts import native_workflow_id
    from test_durable_preparation import ScriptedBoth
    from test_native_launch_store import declaration, launch_host
    from test_preparation_store import real_host, reference, request

    prep, scope, retained, _, wires, _ = real_host(factory, tmp_path, cap=40, chat=ScriptedBoth())
    payload = request(retained)
    payload['options'].update(types=None, max_agents=2, max_rounds=3, paired_checkpoint_round=2)
    plan = prep.plan(payload)
    prep.start(reference(plan))
    prep.generate(wires[0])
    host = launch_host(prep, factory)
    native = NativeRunStore(factory)
    journal = ActivityJournal(factory, root=tmp_path)
    journal.migrate()
    # This storage case has no native process. Only the compact observation
    # verifier below opens the hash-bound checkpoint and its four members.
    monkeypatch.setattr(host, '_checkpoint_factory', lambda *args, **kwargs: None)
    ledger = {}

    def observe(driver, expected, *, write=False, authorize=None):
        operation = expected.nodes[0]['props']['operation_id']
        if write:
            authorize()
            ledger.setdefault(operation, expected.checksum)
        if ledger.get(operation) != expected.checksum:
            raise graph.GraphConflict()

    monkeypatch.setattr(graph, 'ensure_constraint', lambda driver: None)
    monkeypatch.setattr(graph, 'reconcile', observe)

    def settle(checkpoint, records):
        dto = host.plan(dict(declaration(plan), schema_version=5, checkpoint=checkpoint))
        launch = host.store.get('owner', dto['request']['run_id'])
        req, run = launch.request, launch.run_id
        queued, won = host.store.queue_paired('owner', run, launch.launch_sha256)
        assert won
        host.budget.start('owner', prep.account_id, run, queued.budget_attempt_id)
        host.store.workflow('owner', run, launch.launch_sha256,
                            dict(workflow_id=native_workflow_id(req), native_run_id=str(run),
                                 temporal_run_id=str(uuid4())))
        mode = PairedCheckpointMode(checkpoint['mode'])
        native.register(req, paired_mode=mode)
        owner = uuid4()
        started = native.claim_start('owner', run, owner, paired_mode=mode)
        child = NativeChildIdentity(uuid4(), 12345 if mode is PairedCheckpointMode.CAPTURE else 12346, 'f' * 64)
        native.attach('owner', run, started.attempt_id, owner, child, lease_seconds=120)
        items = journal.append_many(req, started.attempt_id, child.instance_id, 1, records)
        digest = 'b' * 64
        if mode is PairedCheckpointMode.CAPTURE:
            binding = dict(principal='owner', project_id=str(scope.project_id),
                           project_revision=req.project_revision, knowledge_scope=host.scope_dto,
                           producer_run_id=str(run), producer_pid=child.process_id)
            anchors = paired_anchors(tmp_path / req.simulation_id, host.display_graph_id,
                                     req.simulation_id, req.seed, req.max_rounds, req.runtime_sha256, binding)
            digest = publish_paired_checkpoint(
                tmp_path / ('native_paired_checkpoint_' + run.hex), anchors=anchors, completed_round=1,
                runtime_state={'platforms': {p: {'cursor': 3} for p in req.platforms}},
                members={p + ext: b'fixture' for p in req.platforms for ext in ('.sqlite3', '.jsonl')},
                deadline=monotonic() + 5)
        receipt = NativeRunReceipt(run, started.attempt_id, child.instance_id, req.fingerprint, 'completed', digest)
        completed = native.settle('owner', run, started.attempt_id, owner, receipt)
        assert host.store.observe('owner', run, launch.launch_sha256, completed).state == 'completed'
        assert journal.project(req, host.scope_dto, None) == len(items)
        return req, digest, items

    twitter, reddit, comment, *_ = events()
    producer, checksum, prefix = settle({'mode': 'capture'}, [
        dict(twitter, native_id=3), dict(reddit, native_id=3),
        dict(twitter, native_id=4, round=2, data=dict(post_id=2, content='Outside the cut')),
    ])
    delivery = dict(reddit, round=2, native_id=4, kind='transfer',
                    data=dict(post_id=2, content='Transferred', source_platform='twitter',
                              source_action='CREATE_POST', source_trace_id=3, source_object_id=1,
                              source_round=1))
    suffix, _, _ = settle(dict(mode='continue', source_run_id=str(producer.run_id),
                               checkpoint_sha256=checksum), [
        delivery, dict(comment, native_id=5, round=2),
        dict(twitter, native_id=5, round=2, action='LIKE_POST', data={'post_id': 2}),
    ])
    cold = ActivityJournal(factory, root=tmp_path)
    for seq, saved in enumerate(prefix[:2], 1):
        proof = cold.proof(suffix, host.scope_dto, None, seq)
        assert proof['dependencies'] == [dict(saved, graph_state='verified', origin_run_id=str(producer.run_id))]
    assert cold.page(suffix, 0, 10)['latest'] == 3
    with pytest.raises(ActivityError, match='outside_checkpoint'):
        cold.proof(suffix, host.scope_dto, None, 3)
    with pytest.raises(ActivityError):
        cold.proof(suffix, dict(host.scope_dto, graph_id=str(uuid4())), None, 1)
    ledger[prefix[0]['event_id']] = 'changed'
    with pytest.raises(ActivityError, match='graph_conflict'):
        cold.proof(suffix, host.scope_dto, None, 1)
    path = tmp_path / ('native_paired_checkpoint_' + producer.run_id.hex) / 'manifest.json'
    path.write_bytes(path.read_bytes() + b' ')
    with pytest.raises(ActivityError, match='lineage_conflict'):
        cold.proof(suffix, host.scope_dto, None, 2)
