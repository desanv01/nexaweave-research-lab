"""Main-owned fresh rich publication -> actual PGTemporal/OASIS seed fidelity."""
import asyncio
from contextlib import closing
from copy import deepcopy
import json
import sqlite3
from uuid import uuid4

import pytest

pytestmark=[pytest.mark.postgres,pytest.mark.native_seed_temporal]

SEEDS=[('Person','相同技术 seed\n<script>literal</script> 🚀'),
       ('Organization','Organisation seed B'),
       ('Person','相同技术 seed\n<script>literal</script> 🚀'),
       ('Organization','Organisation seed D'),('Person','Final same-actor seed E')]
_DELAY = 'twitter_to_reddit_seed_delay_rounds'


@pytest.fixture(scope='module')
def factory():
    from test_native_launch_store import factory as actual_factory
    return actual_factory.__wrapped__()


@pytest.mark.asyncio
async def test_generated_interleaved_repeated_seeds_preserved_with_actual_receipt_and_no_replay(factory,tmp_path,monkeypatch):
    await _seed_fidelity(factory, tmp_path, monkeypatch, rounds=1, bridge={'twitter_to_reddit_seed_index': 2})


@pytest.mark.asyncio
@pytest.mark.native_seed_delay
@pytest.mark.parametrize('bridge', [
    pytest.param({'twitter_to_reddit_seed_index': 2, _DELAY: 1}, id='before-reddit-round-two'),
    pytest.param({}, id='transfer-disabled'),
])
async def test_two_round_seed_bridge_and_disabled_control(factory, tmp_path, monkeypatch, bridge):
    await _seed_fidelity(factory, tmp_path, monkeypatch, rounds=2, bridge=bridge)


@pytest.mark.asyncio
@pytest.mark.native_seed_delay
@pytest.mark.parametrize('source,enabled,delay,transform', [
    ('twitter', False, 0, 'verbatim'),
    ('twitter', True, 1, 'verbatim'),
    ('reddit', True, 0, 'quote'),
])
async def test_first_introduction(factory, tmp_path, monkeypatch, source, enabled, delay, transform):
    # The third fixture is deliberately a repeat, so use the unique fourth
    # announcement to establish actual first introduction to a platform.
    policy = dict(source=source, distribution='source_only', seed_index=3,
                  enabled=enabled, delay_rounds=delay, transform=transform)
    await _seed_fidelity(factory, tmp_path, monkeypatch, rounds=2, bridge={'information_bridge': policy})


@pytest.mark.asyncio
@pytest.mark.native_live_bridge
@pytest.mark.parametrize('enabled', [False, True])
async def test_paired_live_delivery_with_same_initial_allocation(factory, tmp_path, monkeypatch, enabled):
    live = dict(enabled=enabled, direction='both', events=['CREATE_POST'], actors=None,
                delay_rounds=1, max_per_round=2, max_hops=2, transform='quote')
    await _seed_fidelity(factory, tmp_path, monkeypatch, rounds=2, bridge={'dynamic_bridge': live})


async def _live_evidence(host, dto, reference, root, expected, live):
    from app.services.native_observations_host import NativeObservationsHost
    observations = NativeObservationsHost(launch_host=host)
    views, delivered, originals = [], {}, {}
    for platform in ('twitter', 'reddit'):
        payload = dict(reference(dto), platform=platform, offset=0, limit=3)
        view = (await asyncio.to_thread(observations.page, payload))['propagation']
        views.append(view)
        assert view['dynamic_bridge'] == live
        records = [json.loads(line) for line in (root/platform/'actions.jsonl').read_text(encoding='utf-8').splitlines()]
        posts = [row for row in records if row.get('action_type') == 'CREATE_POST']
        assert [(r['agent_id'], r['action_args']['content']) for r in posts if r['round'] == 0] == expected
        first = [row for row in posts if row['round'] == 1]
        assert first and all('propagation' not in r['action_args'] for r in first)
        originals[platform] = {r['action_args']['post_id']: (r['agent_id'], r['action_args']['content']) for r in first}
        copies = [r for r in posts if 'propagation' in r['action_args']]
        delivered[platform] = [r['action_args']['propagation'] for r in copies]
        assert bool(copies) is live['enabled']
        path = root/(platform+'_simulation.db')
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)) as db:
            decisions = [records.index(r) for r in posts if r['round'] == 2 and 'propagation' not in r['action_args']]
            assert decisions
            for row in copies:
                rec = row['action_args']['propagation']
                assert rec['source_round'] == 1 and rec['due_round'] == rec['delivery_round'] == row['round'] == 2
                assert records.index(row) < min(decisions) and rec['status'] == 'delivered'
                assert rec['destination'] == platform and rec['source'] != platform
                assert rec['actor_id'] == row['agent_id'] and rec['content'] == row['action_args']['content']
                assert db.execute('SELECT user_id,content FROM post WHERE post_id=?',
                                  (rec['post_id'],)).fetchone() == (row['agent_id'], rec['content'])
    assert views[0] == views[1]
    links = [item for copies in delivered.values() for item in copies]
    assert len({r['id'] for r in links}) == len(links)
    assert sum(r['status'] == 'delivered' for r in views[0]['records']) == len(links)
    for rec in links:
        assert originals[rec['source']][rec['source_object_id']] == (rec['actor_id'], rec['original'])
        assert rec['original'] in rec['content']
    if live['enabled']:
        assert all(len(delivered[d]) == min(len(originals[s]), live['max_per_round'])
                   for s, d in (('twitter', 'reddit'), ('reddit', 'twitter')))
    else:
        assert views[0]['total'] == 0


async def _seed_fidelity(factory, tmp_path, monkeypatch, *, rounds, bridge):
    from test_connected_preparation_native_launch import RichConnectedChat
    from test_preparation_store import real_host,request,reference as prep_ref
    from test_native_launch_store import migrate_all,launch_host,declaration
    from test_native_launch_api import reference
    from test_temporal_connected_launch import loopback_client,temporal_bridge
    from app.services.preparation_client import PreparationError, validate_payload
    from nexaweave_execution.temporal_preparation_host import TemporalPreparationHost
    from nexaweave_execution.temporal_native_host import TemporalNativeHost,NativeWorkflowRef
    from nexaweave_execution.native_run_store import NativeRunStore
    from nexaweave_execution.native_launch_store import NativeLaunchStore
    from nexaweave_execution.native_launch_contracts import NativeBudgetReceipt

    class SeedChat(RichConnectedChat):
        def create(self,**kwargs):
            response=super().create(**kwargs)
            if 'hot_topics' in kwargs['messages'][-1]['content']:
                response.choices[0].message.content=json.dumps(dict(hot_topics=['技术'],
                    narrative_direction='Offline seed fidelity',initial_posts=[
                        dict(poster_type=kind,content=content) for kind,content in SEEDS]),ensure_ascii=False)
            elif rounds > 1 and 'total_simulation_hours' in kwargs['messages'][-1]['content']:
                message = response.choices[0].message
                schedule = json.loads(message.content)
                schedule.update(total_simulation_hours=rounds, peak_hours=list(range(rounds)))
                message.content = json.dumps(schedule)
            return response

    monkeypatch.chdir(tmp_path)
    migrate_all(factory)
    temporal=await loopback_client()
    chat=SeedChat()
    prep,_,retained,_,_,_=real_host(factory,tmp_path,cap=20,chat=chat)
    old_alias=tmp_path/'seed-bridge-old-config.json'
    original_freeze=prep._freeze_seed_bridge
    captured=[]

    def retain_old_config(root,opts):
        path=root/'simulation_config.json'
        old_alias.hardlink_to(path)
        assert old_alias.samefile(path)
        captured.append((path,old_alias.read_bytes()))
        original_freeze(root,opts)

    if bridge:
        monkeypatch.setattr(prep,'_freeze_seed_bridge',retain_old_config)
    prep_temporal=TemporalPreparationHost(client=temporal,task_queue='mf-seed-prep-'+uuid4().hex,
        trusted_host=prep,allow_dispatch=lambda:True)
    loop=asyncio.get_running_loop();prep.scheduler=prep_temporal.scheduler_for(loop)
    host=launch_host(prep,factory);created=[]
    def construct(native_request):
        supervisor=host.supervisor_factory(native_request);created.append(supervisor);return supervisor
    native=TemporalNativeHost(client=temporal,task_queue='mf-seed-native-'+uuid4().hex,
        trusted_principal='owner',supervisor_factory=construct,allow_dispatch=lambda:True)
    host.attach_temporal(native,temporal_bridge(native,loop));row=None
    try:
        async with prep_temporal.worker(),native.worker():
            payload=request(retained)
            payload['options'].update(types=['Person','Organization'],max_agents=2,max_rounds=rounds, **bridge)
            if bridge:
                for bad_options in ({'twitter_to_reddit_seed_index': True}, {'twitter_to_reddit_seed_index': -1},
                                    {'twitter_to_reddit_seed_index': 2.0}, {'platforms': ['reddit']}):
                    bad=deepcopy(payload)
                    bad['options'].update(bad_options)
                    with pytest.raises(PreparationError,match='^invalid_request$'):
                        validate_payload('plan',bad)
            if _DELAY in bridge:
                orphan = deepcopy(payload)
                del orphan['options']['twitter_to_reddit_seed_index']
                outside = deepcopy(payload)
                outside['options'][_DELAY] = rounds
                for bad in (orphan, outside):
                    with pytest.raises(PreparationError, match='^invalid_request$'):
                        validate_payload('plan', bad)
            planned=await asyncio.to_thread(prep.plan,payload)
            assert planned['options']==payload['options']
            await asyncio.to_thread(prep.start,prep_ref(planned))
            prep_row=prep.store.get('owner',planned['operation_id'])
            await asyncio.wait_for(temporal.get_workflow_handle(prep_row.dispatch.workflow_id).result(),60)
            ready=await asyncio.to_thread(prep.status,prep_ref(planned))
            assert ready['state']=='ready' and ready['simulation_executed'] is False
            assert ready['plan_sha256']==planned['plan_sha256'] and ready['options']==planned['options']
            root=prep.root/ready['receipt']['simulation_id']
            inputs={file['name']:(root/file['name']).read_bytes() for file in ready['receipt']['files']}
            config=json.loads(inputs['simulation_config.json'])
            bridge_keys = ('twitter_to_reddit_seed_index', _DELAY, 'information_bridge', 'dynamic_bridge')
            assert {key: config[key] for key in bridge_keys if key in config} == bridge
            assert all(type(config[key]) is int for key in bridge if key not in ('information_bridge', 'dynamic_bridge'))
            if bridge:
                assert len(captured)==1
                replaced,old_bytes=captured[0]
                assert not old_alias.samefile(replaced) and old_alias.read_bytes()==old_bytes
                assert replaced.read_bytes()==inputs['simulation_config.json']
                old_config=json.loads(old_bytes)
                assert all(key not in old_config for key in bridge_keys)
                assert config=={**old_config, **bridge}
            if rounds > 1:
                time = config['time_config']
                assert time['total_simulation_hours'] * 60 // time['minutes_per_round'] >= rounds
            posts=config['event_config']['initial_posts']
            assert [(p['poster_type'],p['content']) for p in posts]==SEEDS
            ids=[p['poster_agent_id'] for p in posts]
            assert ids[0]==ids[2]==ids[4] and ids[1]==ids[3] and ids[0]!=ids[1]
            expected=list(zip(ids,[content for _,content in SEEDS]))
            dto=await asyncio.to_thread(host.plan,declaration(planned))
            assert not created and not (root/'.native_prepared_start_claim').exists()
            await asyncio.to_thread(host.start,reference(dto))
            row=host.store.get('owner',dto['request']['run_id'])
            receipt=await asyncio.wait_for(native.result(row.request,NativeWorkflowRef(**row.workflow)),180)
            assert receipt.outcome=='completed'
            assert NativeRunStore(factory).get('owner',row.run_id).receipt==receipt
            final=await asyncio.to_thread(host.status,reference(dto))
            assert final['state']=='completed' and final['receipt']==receipt.to_wire()
            assert NativeLaunchStore(factory).get('owner',row.run_id).receipt==receipt.to_wire()
            assert row.request.artifact_sha256==ready['receipt']['artifact_sha256']
            assert row.request.platforms == ('twitter', 'reddit') and row.request.max_rounds == rounds
            with factory() as conn:
                reservation=host.budget._row(conn,host.account_id,row.run_id)
                budget_ops=conn.execute('SELECT operation_id FROM mf_execution.reservations WHERE account_id=%s',
                                        (host.account_id,)).fetchall()
            assert set(budget_ops)=={(prep_row.operation_id,),(row.run_id,)}
            assert type(reservation.receipt) is NativeBudgetReceipt and reservation.receipt.native_receipt==receipt
            assert host.budget.status('owner',host.account_id).accounted_ceiling_microusd==8
            policy = bridge.get('information_bridge')
            live = bridge.get('dynamic_bridge')
            if live:
                await _live_evidence(host, dto, reference, root, expected, live)
            source = policy['source'] if policy else 'twitter'
            destination = 'reddit' if source == 'twitter' else 'twitter'
            ordinal = policy['seed_index'] if policy else 2
            enabled = policy['enabled'] if policy else bool(bridge)
            delay = policy['delay_rounds'] if policy else bridge.get(_DELAY, 0)
            actor, text = expected[ordinal]
            if policy and policy['transform'] == 'quote':
                text = f'[via {source} by {actor}]\n{text}'
            source_posts=source_trace=None
            seed_text = {content for _, content in SEEDS}
            for platform in (() if live else (source, destination)):
                path=root/(platform+'_simulation.db')
                assert path.is_file()
                transfer_round = (delay + 1 if delay else 0) if platform == destination and enabled else None
                platform_seeds = list(expected)
                if platform == destination and policy and policy['distribution'] == 'source_only':
                    platform_seeds.pop(ordinal)
                if transfer_round == 0:
                    platform_seeds.append((actor, text))
                count=len(platform_seeds)
                with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
                    rows=db.execute('SELECT post_id,user_id,content,created_at FROM post ORDER BY post_id').fetchall()
                    trace=db.execute("SELECT rowid,user_id,info FROM trace WHERE action='create_post' ORDER BY rowid").fetchall()
                actual=[(actor,json.loads(info)['post_id'],json.loads(info)['content']) for _,actor,info in trace]
                assert actual==[(r[1],r[0],r[2]) for r in rows]
                assert [(r[1],r[2]) for r in rows[:count]]==platform_seeds
                assert len(rows)>count
                if platform=='twitter':
                    # Preserve the immediate case's existing Twitter clock check.
                    assert {str(r[3]) for r in rows[:count]}=={'0'}
                    if rounds == 1:
                        assert {str(r[3]) for r in rows[count:]}=={'1'}
                if platform == source:
                    source_posts,source_trace=rows,trace
                    assert rows[0][0]!=rows[2][0] and trace[0][0]!=trace[2][0]
                records=[json.loads(line) for line in (root/platform/'actions.jsonl').read_text(encoding='utf-8').splitlines()]
                posts = [r for r in records if r.get('action_type') == 'CREATE_POST']
                seeds = [r for r in posts if r['round'] == 0]
                assert len(seeds)==count and all(r['success'] is True for r in seeds)
                assert [(r['agent_id'],r['action_args']['content']) for r in seeds]==platform_seeds
                assert [json.loads(r['result'])['post_id'] for r in seeds]==[r[0] for r in rows[:count]]
                assert [(r['agent_id'], r['action_args']['content']) for r in posts] == [(r[1], r[2]) for r in rows]
                transfers = [r for r in records if 'seed_transfer' in r.get('action_args', {})]
                assert len(transfers) == int(transfer_round is not None)
                if transfer_round is not None:
                    transfer, = transfers
                    at = posts.index(transfer)
                    assert transfer['round'] == transfer_round and transfer['success'] is True
                    assert (transfer['agent_id'], transfer['action_args']['content']) == (actor, text)
                    assert json.loads(transfer['result'])['post_id'] == rows[at][0]
                    link = {'source_ordinal': ordinal, source+'_post_id': source_posts[ordinal][0],
                            source+'_trace_id': source_trace[ordinal][0], destination+'_post_id': rows[at][0],
                            destination+'_trace_id': trace[at][0]}
                    if policy:
                        link.update(source_platform=source, destination_platform=destination,
                                    transformation=policy['transform'])
                    assert transfer['action_args']['seed_transfer'] == link
                    if transfer_round == 0:
                        assert transfer == seeds[-1]
                    else:
                        # Reddit's database clock is wall time. Bind the round
                        # from log order, durable post ID and trace row instead.
                        ended_one, = [i for i, r in enumerate(records)
                                      if r.get('round') == 1 and r.get('event_type') == 'round_end']
                        decisions = [i for i, r in enumerate(records) if r.get('round') == 2 and
                                     'action_type' in r and r is not transfer]
                        assert decisions and ended_one < records.index(transfer) < decisions[0]
                        assert at == count + sum(r['round'] == 1 for r in posts)
                normal = [r for r in posts if r['round'] > 0 and r not in transfers]
                assert {r['round'] for r in normal} == set(range(1, rounds + 1))
                assert all(r['action_args']['content'].startswith('Scripted connected native post ')
                           and r['action_args']['content'] not in seed_text for r in normal)
                for marker in ('round_start', 'round_end'):
                    assert [r['round'] for r in records if r.get('event_type') == marker] == list(range(rounds + 1))
                for end in (r for r in records if r.get('event_type') == 'round_end'):
                    assert end['actions_count'] == sum(
                        r.get('round') == end['round'] and 'action_type' in r for r in records)
                    if end['round'] == 0:
                        assert end['actions_count'] == count
            if policy:
                from app.services.native_observations_host import NativeObservationsHost
                observations = NativeObservationsHost(launch_host=host)
                payload = dict(reference(dto), platform=destination, offset=0, limit=3)
                page = await asyncio.to_thread(observations.page, payload)
                view = page['bridge_evidence']
                assert view['information_bridge'] == policy
                assert view['initial_availability'][destination]['available'] is False
                assert view['delivery']['delivered'] is enabled
                if enabled:
                    with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)) as db:
                        feeds = db.execute("SELECT rowid,user_id,info FROM trace "
                            "WHERE action='refresh' AND rowid > ? ORDER BY rowid",
                            (view['provenance'][destination+'_trace_id'],)).fetchall()
                    target = view['provenance'][destination+'_post_id']
                    appearances = [(tid, uid) for tid, uid, raw in feeds
                                   if any(item['post_id'] == target for item in json.loads(raw)['posts'])]
                    assert feeds and view['observed_exposure']['refreshes'] == len(feeds)
                    assert view['observed_exposure']['appearances'] == len(appearances)
                    first = view['observed_exposure']['first']
                    if appearances:
                        assert (first['trace_id'], first['agent_id']) == appearances[0]
                    else:
                        assert first is None
                else:
                    assert view['observed_exposure'] is None
                second = await asyncio.to_thread(observations.page, dict(payload, platform=source))
                assert page['bridge_evidence'] == second['bridge_evidence']
            assert all((root/name).read_bytes()==data for name,data in inputs.items())
            assert (root/'.native_prepared_start_claim').is_file()
            local=await native.retry_cleanup(row.request)
            assert not local.cleanup_pending and not local.owner_thread_alive and len(created)==1
            outputs={name:(root/name).read_bytes() for platform in ('twitter','reddit')
                for name in (platform+'_simulation.db',platform+'/actions.jsonl')}
            recovered=await asyncio.to_thread(host.start,reference(dto))
            assert recovered['receipt']==receipt.to_wire() and len(created)==1
            assert all((root/name).read_bytes()==data for name,data in {**inputs,**outputs}.items())
            if bridge:
                assert old_alias.read_bytes()==old_bytes
            with factory() as conn:
                assert set(conn.execute('SELECT operation_id FROM mf_execution.reservations WHERE account_id=%s',
                    (host.account_id,)).fetchall())==set(budget_ops)
    finally:
        for supervisor in created:assert await asyncio.to_thread(supervisor.close,20)
        if row is not None:
            local=await native.retry_cleanup(row.request)
            assert not local.cleanup_pending and not local.owner_thread_alive
