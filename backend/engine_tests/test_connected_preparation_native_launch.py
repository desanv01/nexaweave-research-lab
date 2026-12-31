"""Actual new U07c publication → PG/Temporal → owned both-platform OASIS.

Scripted inherited rich persona/config and CAMEL responses, zero paid calls.
No replacement prepared files or unrelated experiment-manifest run.
"""
import asyncio
import json
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
from itertools import islice
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4
import pytest
from nexaweave_execution.temporal_preparation_host import TemporalPreparationHost
from nexaweave_execution.temporal_native_host import TemporalNativeHost,NativeWorkflowRef
from nexaweave_execution.native_run_store import NativeRunStore
from nexaweave_execution.native_launch_store import NativeLaunchStore
from nexaweave_execution.native_launch_contracts import NativeBudgetReceipt
from test_provider_neutral_preparation import ScriptedChat
from test_preparation_store import real_host,request,reference as preparation_reference
from test_native_launch_store import factory,migrate_all,launch_host,declaration
from test_native_launch_api import reference
from test_temporal_connected_launch import loopback_client,temporal_bridge
from native_twitter_fresh_fixture import _checkpoint_post, _scripted_checkpoint_twitter_backends

pytestmark=[pytest.mark.postgres,pytest.mark.native_launch_engine]


class RichConnectedChat(ScriptedChat):
    """Inherited generators still interpret/validate all fields and write files."""
    def create(self,**kwargs):
        reply=super().create(**kwargs)
        prompt=kwargs['messages'][-1]['content']
        if 'agent_configs' in prompt:
            payload={'agent_configs':[{'agent_id':index,'activity_level':1.0,'posts_per_hour':1.0,
                'comments_per_hour':0.0,'active_hours':list(range(24)),'response_delay_min':0,'response_delay_max':0,
                'sentiment_bias':0,'stance':'neutral','influence_weight':1.0} for index in range(2)]}
        elif 'total_simulation_hours' in prompt:
            payload={'total_simulation_hours':1,'minutes_per_round':60,'agents_per_hour_min':2,
                'agents_per_hour_max':2,'peak_hours':[0],'off_peak_hours':[],'morning_hours':[0],'work_hours':[0]}
        elif 'hot_topics' in prompt:
            payload={'hot_topics':['技术'],'narrative_direction':'offline connected discussion',
                     'initial_posts':[{'content':'Synthetic connected opening','poster_type':'Person'}]}
        else:
            payload={'bio':'技术观察者','persona':'Synthetic rich participant observes technology and social evidence.',
                     'age':32,'gender':'nonbinary','mbti':'INTJ','country':'MY'}
        reply.choices[0].message.content=json.dumps(payload,ensure_ascii=False)
        return reply


class CheckpointConnectedChat(RichConnectedChat):
    def create(self, **kwargs):
        reply = super().create(**kwargs)
        message = reply.choices[0].message
        payload = json.loads(message.content)
        if 'agent_configs' in payload:
            for actor in payload['agent_configs']:
                actor['active_hours'] = [0, 1]
        elif 'total_simulation_hours' in payload:
            payload.update(total_simulation_hours=2, agents_per_hour_min=1, agents_per_hour_max=1,
                           peak_hours=[0, 1], peak_activity_multiplier=1.0,
                           off_peak_activity_multiplier=1.0)
        elif 'initial_posts' in payload:
            payload['initial_posts'].append({
                'content': 'Second synthetic connected opening', 'poster_type': 'Organization',
            })
        message.content = json.dumps(payload, ensure_ascii=False)
        return reply


def _checkpoint_reference(dto):
    assert dto['schema_version'] in (2, 3)
    return {'schema_version': dto['schema_version'], 'launch_id': dto['request']['run_id'], 'launch_sha256': dto['launch_sha256']}


def _checkpoint_http(monkeypatch, host, observations):
    from app import create_app
    from app.services.knowledge_read_facade import ReadHostSettings
    from app.services.native_launch_facade import NativeLaunchFacade
    from app.services.native_observations_client import ENVELOPE_OVERHEAD, RESULT_BYTES
    from app.services.native_observations_facade import NativeObservationsFacade

    monkeypatch.setenv('NEXAWEAVE_APP_MODE', 'research_local')
    monkeypatch.delenv('FLASK_HOST', raising=False)
    monkeypatch.delenv('NEXAWEAVE_ALLOWED_ORIGINS', raising=False)
    settings = ReadHostSettings('python', 'read_bootstrap.py', '0123456789abcdef' * 4,
                                'owner', host.display_graph_id, host.scope_dto, {})
    monkeypatch.setattr(ReadHostSettings, 'from_config', classmethod(lambda _cls, _config: settings))

    class ObservedLaunchFacade(NativeLaunchFacade):
        def execute(self, method, graph_id, payload):
            try:
                return super().execute(method, graph_id, payload)
            except Exception as exc:
                if method.startswith('actors:'):
                    # Do not print paths, payloads, local variables or exception text.
                    import traceback
                    cause = exc.__context__ or exc
                    frames = traceback.extract_tb(cause.__traceback__)[-8:]
                    reason = next((tag for tag in ('restored owner refused', 'restored owner not ready')
                                   if tag in getattr(exc, '__notes__', ())), 'unspecified')
                    print('actor_failure', method, type(cause).__name__, getattr(cause, 'winerror', None),
                          reason, [(Path(f.filename).name, f.name, f.lineno) for f in frames], flush=True)
                raise

    client = create_app(
        native_launch_facade=ObservedLaunchFacade(settings, host=host),
        native_observations_facade=NativeObservationsFacade(settings, host=observations),
    ).test_client()
    headers = {'Authorization': 'Bearer ' + settings.token}

    async def post(method, payload, *, status=200, code=None, request_headers=None):
        response = await asyncio.to_thread(client.post, f'/api/native-launch/{method}/{host.display_graph_id}',
                                           json=payload, headers=headers if request_headers is None else request_headers)
        assert response.status_code == status, (method, response.status_code, response.json.get('error'))
        if code is not None:
            assert response.json == {'success': False, 'error': {'code': code}}
            return None
        assert response.headers['Cache-Control'] == 'no-store'
        if method == 'interview':
            assert len(response.get_data()) <= 4096
        if method == 'actors/download':
            assert response.headers['Content-Disposition'].startswith('attachment;')
            return response.data
        return response.json['data']

    async def page(payload, *, refused=()):
        response = await asyncio.to_thread(
            client.post, f'/api/native-observations/page/{host.display_graph_id}', json=payload, headers=headers,
        )
        assert response.mimetype == 'application/json'
        assert response.headers['Cache-Control'] == 'no-store'
        assert len(response.get_data()) <= RESULT_BYTES + ENVELOPE_OVERHEAD
        body = response.json
        if refused:
            status_by_code = {'conflict': 409, 'not_found': 404, 'invalid_reply': 502, 'evidence_invalid': 502}
            assert any(
                response.status_code == status_by_code[code] and body == {'success': False, 'error': {'code': code}}
                for code in refused
            ), (response.status_code, body)
            return None
        assert response.status_code == 200 and body == {'success': True, 'data': body['data']}
        return body['data']

    return post, page


def _live_reddit(**kwargs):
    from test_durable_native_launch import scripted_native_backends
    return {'reddit': scripted_native_backends(**kwargs)['reddit']}


def _interview_twitter_backends(**kwargs):
    from test_durable_native_launch import scripted_native_backends

    return {'twitter': scripted_native_backends(**kwargs)['twitter']}


def _assert_same_actor_operation(first, duplicate):
    """The receipt stays frozen while a live session's admission window shrinks."""
    from datetime import datetime

    if first['mode'] != 'live':
        assert duplicate == first and first['timing'] is None
        return
    before, after = first['timing'], duplicate['timing']
    assert duplicate == {**first, 'timing': after}
    assert after == {**before, **{key: after[key] for key in
                     ('server_time', 'remaining_ms', 'available', 'admissible', 'reason')}}
    assert datetime.fromisoformat(after['server_time']) >= datetime.fromisoformat(before['server_time'])
    assert 0 <= after['remaining_ms'] <= before['remaining_ms']
    for clock in (before, after):
        assert clock['session_id'] == first['context_sha256']
        assert clock['available'] is (clock['remaining_ms'] > 0)
        assert clock['admissible'] is (clock['remaining_ms'] >= clock['required_ms'])
        assert clock['reason'] == ('session_closed' if not clock['available'] else
                                   None if clock['admissible'] else 'short_window')


async def _partial_cases(http, host, source, roster, slots):
    from threading import Event

    calls = []
    original = host.actor_responder
    started, release = Event(), Event()

    def paused(body):
        calls.append(body)
        started.set()
        assert release.wait(15)
        return 'This reply arrived after cancellation.'

    def payload(question):
        return dict(operation_id=str(uuid4()), source=source, mode='live', kind='survey', language='en',
                    recipients=slots, questions=[question], predecessor_sha256=None,
                    context_sha256=roster['context_sha256'])

    async def planned(question):
        message = payload(question)
        result = await http('actors/plan', message)
        assert result['operation_id'] == message['operation_id'] and result['state'] == 'planned'
        await http('actors/plan', {**message, 'recipients': list(reversed(slots))}, status=409, code='conflict')
        return {key: result[key] for key in ('operation_id', 'plan_sha256')}

    balance = host.budget.status(host.principal, host.account_id).remaining_microusd
    try:
        first_question = 'Did you see the notice?'
        key = await planned(first_question)
        host.actor_responder = paused
        work = asyncio.create_task(http('actors/start', key))
        try:
            assert await asyncio.to_thread(started.wait, 12)
            assert (await http('actors/start', key))['state'] == 'running'
            assert (await http('actors/cancel', key))['cancel_requested']
        finally:
            release.set()
            terminal = await work
        assert terminal['state'] == 'cancelled' and len(calls) == 1
        result = await http('actors/read', key)
        assert [item['state'] for item in result['slots']] == ['uncertain', 'cancelled', 'cancelled']
        assert all(item['answer'] is None for item in result['slots'])
        assert result['slots'][0]['request_reference'] and terminal['held_microusd'] == 0

        # Re-entering the same intent with a fresh ID recovers the original receipt.
        duplicate = await http('actors/plan', payload(first_question))
        _assert_same_actor_operation(terminal, duplicate)
        assert len(calls) == 1

        # Simulate an interrupted sender for a distinct intent, before its first request.
        key = await planned('Which notice did you see?')
        from nexaweave_execution.actor_store import ActorStore
        from app.services.actor_allowance import Allowance
        journal = ActorStore(host.connect)
        owner = host.principal, host.scope_dto
        saved = journal.get(*owner, **key)
        allowance = Allowance(host, saved)
        row = allowance.reserve(host.budget)
        active, won = journal.claim(*owner, **key, attempt_id=str(row.attempt_id))
        assert won
        host.budget.start(*allowance.key, row.attempt_id)
        recovered = await http('actors/status', key)
        assert recovered['held_microusd'] == 0 and recovered['state'] == 'partial'
        _assert_same_actor_operation(recovered, await http('actors/start', key))
        assert len(calls) == 1
        assert host.budget.status(host.principal, host.account_id).remaining_microusd == balance

        # Content substitution and access loss cannot trigger a new request.
        path = host.preparation.root / 'actor_results' / (key['operation_id'] + '.json')
        raw = path.read_bytes()
        try:
            path.write_bytes(raw[:-1])
            await http('actors/download', key, status=409, code='conflict')
        finally:
            path.write_bytes(raw)
        assert await http('actors/download', key) == raw
        assert len(calls) == 1
    finally:
        host.actor_responder = original


async def _question_actors(http, host, source, mode, calls):
    from app.services.preparation_client import digest
    roster = await http('actors/roster', dict(source=source, mode=mode))
    people = {(r['platform'], r['agent_id']): {k: r[k] for k in ('platform', 'agent_id', 'entity_id')}
              for r in roster['roster']}
    slots = ([people['reddit', 1], people['twitter', 0], people['reddit', 0]]
             if len(people) == 4 else list(people.values()))
    async def ask(kind, recipients, questions, previous=None):
        payload = dict(operation_id=str(uuid4()), source=source, mode=mode, kind=kind, language='en',
                       recipients=recipients, questions=questions, predecessor_sha256=previous,
                       context_sha256=roster['context_sha256'])
        plan = await http('actors/plan', payload)
        key = {k: plan[k] for k in ('operation_id', 'plan_sha256')}
        count = len(calls)
        status = await http('actors/start', key)
        assert status['state'] == 'completed' and status['answered'] == len(recipients), status['state']
        _assert_same_actor_operation(status, await http('actors/start', key))
        assert len(calls) == count + len(recipients)
        result = await http('actors/read', key)
        assert digest(result) == status['artifact_sha256']
        assert [slot['entity_id'] for slot in result['slots']] == [r['entity_id'] for r in recipients]
        for slot, recipient in zip(result['slots'], recipients, strict=True):
            assert all(slot[k] == v for k, v in recipient.items())
            assert slot['trace']['position'] == slot['trace']['before'] + 1
            assert slot['trace']['command_id'] == slot['command_id']
        return key, status['artifact_sha256']
    survey, checksum = await ask('survey', slots, ['What did you see?', 'What changed?'])
    assert len({c['messages'][-1]['content'] for c in calls[-len(slots):]}) == 1
    _, prior = await ask('interview', slots[:1], ['What did you notice?'])
    await ask('interview', slots[:1], ['What about that?', ], prior)
    assert calls[-1]['messages'][-2]['role'] == 'assistant'
    await ask('batch', slots[:2], ['First question', 'Second question'])
    assert calls[-2]['messages'][-1]['content'] != calls[-1]['messages'][-1]['content']
    if mode == 'live':
        if len(slots) == 3:
            await _partial_cases(http, host, source, roster, slots)
        await http('actors/finish', dict(source=source))
    return survey, checksum


async def question_checkpoint(host, dto, monkeypatch):
    from nexaweave_execution.actor_store import migrate
    with host.connect() as conn:
        migrate(conn)
    calls = []
    def respond(body):
        calls.append(body)
        return '1. Observed a message.\n2. No later information.'
    host.actor_responder = respond
    with monkeypatch.context() as patch:
        http, _ = _checkpoint_http(patch, host, None)
        key, checksum = await _question_actors(http, host, reference(dto), 'restored', calls)
        assert sha256(await http('actors/download', key)).hexdigest() == checksum
    assert host.store.get(host.principal, dto['request']['run_id']).state == 'planned'


@pytest.mark.asyncio
@pytest.mark.parametrize('interview', [False, True, 'actors', 'live-twitter', 'live-reddit'],
                         ids=['paired', 'twitter-interview', 'actors', 'live-twitter', 'live-reddit'])
async def test_new_inherited_ready_artifacts_run_actual_both_platforms_through_pg_temporal(factory,tmp_path,monkeypatch,interview):
    monkeypatch.chdir(tmp_path)
    migrate_all(factory)
    single = interview.split('-')[1] if isinstance(interview, str) and interview.startswith('live-') else None
    actors = isinstance(interview, str)
    if actors:
        from nexaweave_execution.actor_store import migrate
        with factory() as conn:
            migrate(conn)
        interview = False
    temporal=await loopback_client()
    chat=RichConnectedChat()
    prep,scope,retained,_,_,transport=real_host(factory,tmp_path,cap=20,chat=chat)
    prep_temporal=TemporalPreparationHost(client=temporal,task_queue='mf-connected-prep-'+uuid4().hex,
                                       trusted_host=prep,allow_dispatch=lambda:True)
    loop=asyncio.get_running_loop();prep.scheduler=prep_temporal.scheduler_for(loop)
    prompt, answer = 'PRIVATE_TWITTER_QUESTION_20c9', 'PRIVATE_TWITTER_ANSWER_25d8'
    if interview:
        from app.services.durable_native_launch_host import DurableNativeLaunchHost
        from app.services.native_launch_models import BoundedNativeModelFactory
        from test_durable_native_launch import LIMITS

        model = BoundedNativeModelFactory(('twitter',), dict(LIMITS), _interview_twitter_backends,
                                          cooperative_transport=True, transport_timeout_seconds=1)
        host = DurableNativeLaunchHost(preparation_host=prep, connection_factory=factory,
            runtime_sha256='c'*64, model_label='scripted', limits=LIMITS, model_factory=model,
            account_id=prep.account_id, ceiling_microusd=4, authorize=lambda: True,
            audited_scripted_interview=answer)
        http, _ = _checkpoint_http(monkeypatch, host, None)
    else:
        host=launch_host(prep,factory)
    record_activity = not actors and not interview
    if record_activity:
        from app.services.run_activity import ActivityService
        from nexaweave_execution.activity_journal import migrate as migrate_activity
        with factory() as conn:
            migrate_activity(conn)
        host.activity = ActivityService(host, None)
    if actors:
        if single:
            host.model_factory = replace(host.model_factory, platforms=(single,),
                                         backend_factory=_interview_twitter_backends if single == 'twitter' else _live_reddit)
        calls = []
        def respond(body):
            calls.append(body)
            return '1. The library was open.\n2. I saw a timetable.'
        host.actor_responder = respond
        http, _ = _checkpoint_http(monkeypatch, host, None)
    created=[]
    def construct(native_request):
        supervisor=host.supervisor_factory(native_request);created.append(supervisor);return supervisor
    native=TemporalNativeHost(client=temporal,task_queue='mf-connected-oasis-'+uuid4().hex,
        trusted_principal='owner',supervisor_factory=construct,allow_dispatch=lambda:True)
    host.attach_temporal(native,temporal_bridge(native,loop))
    row=None
    try:
        async with prep_temporal.worker(),native.worker():
            payload=request(retained)
            payload['options'].update(types=['Person','Organization'],max_agents=2,max_rounds=1)
            if record_activity:
                payload['options']['execution_controls'] = dict(
                    schema_version=1, ranked=True, recommendation_presets={
                        'twitter': 'balanced_random', 'reddit': 'compact_popularity'},
                    initial_follows={'twitter': [dict(follower_agent_id=0, followee_agent_id=1)]},
                    agent_activity=[dict(agent_id=0, probability_percent=100,
                                         timezone_offset_minutes=30, active_hours=[0])])
            if interview:
                payload['options']['platforms'] = ['twitter']
            if single:
                payload['options']['platforms'] = [single]
            planned=await asyncio.to_thread(prep.plan,payload)
            await asyncio.to_thread(prep.start,preparation_reference(planned))
            prep_row=prep.store.get('owner',planned['operation_id'])
            await asyncio.wait_for(temporal.get_workflow_handle(prep_row.dispatch.workflow_id).result(),60)
            ready=await asyncio.to_thread(prep.status,preparation_reference(planned))
            assert ready['state']=='ready' and len(ready['actors'])==2 and ready['simulation_executed'] is False
            root=prep.root/ready['receipt']['simulation_id']
            original={file['name']:(root/file['name']).read_bytes() for file in ready['receipt']['files']}
            if not interview and single != 'twitter':
                profiles=json.loads(original['reddit_profiles.json'])
                assert len(profiles)==2 and all(profile['age']==32 and profile['country']=='MY' for profile in profiles)
            proposal = declaration(planned)
            if actors:
                proposal['retain_actors'] = True
            dto=await asyncio.to_thread(host.plan,proposal)
            assert dto['preparation']['artifact_sha256']==ready['receipt']['artifact_sha256']
            assert not created and not (root/'.native_prepared_start_claim').exists()
            await asyncio.to_thread(host.start,reference(dto))
            row=host.store.get('owner',dto['request']['run_id'])
            native_end = monotonic() + 180
            if actors:
                while True:
                    endpoint = host.actor_owners.get(row.run_id)
                    if endpoint and endpoint.ready():
                        break
                    assert monotonic() < native_end and not (endpoint and endpoint.closed), (
                        endpoint.failure if endpoint else 'owner not created')
                    await asyncio.sleep(.1)
                key, checksum = await _question_actors(http, host, reference(dto), 'live', calls)
            if interview:
                # Use the actual supervisor's one-shot readiness before the protected post.
                while not created or not created[0].interview_ready:
                    assert monotonic() < native_end and (not created or not created[0]._outcome.is_set())
                    await asyncio.sleep(0.05)
                local_run = await asyncio.to_thread(NativeRunStore(factory).get, 'owner', row.run_id)
                assert local_run.state.value == 'running' and local_run.child is not None
                driver = created[0].coordinator.driver
                owned = driver._owned
                assert owned.child == local_run.child and owned.private_reader is not None
                command = {**reference(dto), 'command_id': str(uuid4()), 'platform': 'twitter',
                           'agent_id': 0, 'prompt': prompt}
                await http('interview', command, status=401, code='unauthorized', request_headers={})
                await http('interview', command, status=403, code='origin_denied',
                           request_headers={'Origin': 'https://foreign.invalid'})
                await http('interview', {**command, 'agent_id': 499}, status=400, code='invalid_request')
                result = await http('interview', command)
                assert result == {**{key: value for key, value in command.items() if key != 'prompt'},
                    'display_graph_id': host.display_graph_id, 'scope': host.scope_dto,
                    'attempt_id': str(local_run.attempt_id), 'instance_id': str(local_run.child.instance_id),
                    'request_fingerprint': row.request.fingerprint, 'response': answer}
                # Prove the public response was fenced by durable completion and
                # ordinary closure before awaiting any Temporal result.
                visible = NativeRunStore(factory).get('owner', row.run_id)
                assert visible.state.value == 'completed' and not visible.cancel_requested
                assert visible.child == local_run.child and visible.attempt_id == local_run.attempt_id
                visible_receipt = visible.receipt
                assert visible_receipt.outcome == 'completed'
                assert visible_receipt.request_fingerprint == row.request.fingerprint
                saved = NativeLaunchStore(factory).get('owner', row.run_id)
                assert saved.state == 'completed' and saved.receipt == visible_receipt.to_wire()
                with factory() as conn:
                    budget = host.budget._row(conn, host.account_id, row.run_id)
                assert budget.state.value == 'settled' and budget.attempt_id == row.budget_attempt_id
                assert budget.receipt.launch_sha256 == row.launch_sha256
                assert budget.receipt.native_receipt == visible_receipt
                owner = created[0]._snapshot(refresh=False)
                assert not owner.cleanup_pending and not owner.thread_alive
                assert not created[0]._interview_fenced
                assert driver._closed and driver._owned is None
                assert owned.pipe.closed and owned.private_pipe.closed
                assert not owned.reader.thread.is_alive() and not owned.private_reader.thread.is_alive()
            receipt=await asyncio.wait_for(native.result(row.request,NativeWorkflowRef(**row.workflow)),
                                           max(0, native_end - monotonic()))
            assert receipt.outcome=='completed'
            if interview:
                assert receipt == visible_receipt
            actual=NativeRunStore(factory).get('owner',row.run_id)
            assert actual.receipt==receipt and actual.request==row.request
            final=await asyncio.to_thread(host.status,reference(dto))
            assert final['state']=='completed' and final['receipt']==receipt.to_wire()
            if record_activity:
                from app.services.native_observations_host import NativeObservationsHost
                observations = NativeObservationsHost(launch_host=host)
                records = []
                while True:
                    page = observations.activity(dict(reference(dto), after=len(records), limit=5))
                    records.extend(page['events'])
                    assert len(records) == page['next']
                    if page['next'] == page['latest']:
                        break
                assert records and [v['seq'] for v in records] == list(range(1, len(records) + 1))
                assert page['coverage']['pending'] == len(records)
                for platform in row.request.platforms:
                    lane = [e for e in records if e['platform'] == platform]
                    assert [e['platform_index'] for e in lane] == list(range(len(lane)))
                    assert any(e['kind'] == 'selection' and e['actor_id'] == 0 for e in lane)
                    with sqlite3.connect(root / (platform + '_simulation.db')) as db:
                        actual_posts = db.execute('SELECT post_id,user_id,content FROM post ORDER BY post_id').fetchall()
                    assert actual_posts == sorted((e['data']['post_id'], e['actor_id'], e['data']['content'])
                                                  for e in lane if e['action'] == 'CREATE_POST'
                                                  and e['outcome'] == 'committed')
            assert NativeLaunchStore(factory).get('owner',row.run_id).receipt==receipt.to_wire()
            with factory() as conn:reservation=host.budget._row(conn,host.account_id,row.run_id)
            assert type(reservation.receipt) is NativeBudgetReceipt and reservation.receipt.native_receipt==receipt
            assert host.budget.status('owner',host.account_id).accounted_ceiling_microusd==8
            if actors:
                cold = launch_host(prep, factory, enabled=False)
                read, _ = _checkpoint_http(monkeypatch, cold, None)
                raw = await read('actors/download', key)
                assert sha256(raw).hexdigest() == checksum
                assert json.loads(raw)['audience']['unique_actors'] == 2
                assert len(created) == 1
            for platform in row.request.platforms:
                with sqlite3.connect(root/(platform+'_simulation.db')) as db:
                    assert db.execute('SELECT COUNT(*) FROM user').fetchone()[0]==2
                    posts=[value[0] for value in db.execute('SELECT content FROM post')]
                    assert any(post.startswith('Scripted connected native post ') for post in posts)
                lines=(root/platform/'actions.jsonl').read_text(encoding='utf-8').splitlines()
                assert lines and all(type(json.loads(line)) is dict for line in lines)
            assert all((root/name).read_bytes()==data for name,data in original.items())
            assert (root/'.native_prepared_start_claim').is_file()
            local=await native.retry_cleanup(row.request)
            assert not local.cleanup_pending and not local.owner_thread_alive
            if interview:
                assert created[0]._interview_fenced
                await http('interview', command, status=503, code='native_launch_unavailable')
                with factory() as conn:
                    operations = conn.execute(
                        'SELECT operation_id FROM mf_execution.reservations WHERE account_id=%s',
                        (host.account_id,),
                    ).fetchall()
                assert {str(item[0]) for item in operations} == {str(prep_row.operation_id), str(row.run_id)}
                history = await temporal.get_workflow_handle(row.workflow['workflow_id'],
                    run_id=row.workflow['temporal_run_id']).fetch_history()
                retained = [history.to_json().encode(), repr((actual, reservation,
                    NativeLaunchStore(factory).get('owner', row.run_id))).encode()]
                retained += [(root/name).read_bytes() for name in (*original,
                    'twitter_simulation.db', 'twitter/actions.jsonl')]
                assert not any(marker.encode() in blob for marker in (prompt, answer) for blob in retained)
            recovered=await asyncio.to_thread(host.start,reference(dto))
            assert recovered['receipt']==receipt.to_wire() and len(created)==1
            assert all((root/name).read_bytes()==data for name,data in original.items())
    finally:
        for supervisor in created:assert await asyncio.to_thread(supervisor.close,20)
        if row is not None:
            local=await native.retry_cleanup(row.request)
            assert not local.cleanup_pending and not local.owner_thread_alive


@pytest.mark.asyncio
@pytest.mark.parametrize('cancel_in_flight', [False, True], ids=['completed', 'cancelled'])
async def test_generated_twitter_checkpoint_and_continuation_through_protected_http(
        factory, tmp_path, monkeypatch, cancel_in_flight):
    from app.services.durable_native_launch_host import DurableNativeLaunchHost
    from app.services.native_launch_models import BoundedNativeModelFactory
    from app.services.native_observations_host import NativeObservationsHost
    from native_twitter_fresh_fixture import (
        _DB_LIMIT, _LOG_LIMIT, _PROFILE_LIMIT, _RECEIPT_LIMIT, _RESTORE_OUTPUTS,
        _captured_checkpoint, _captured_owners, _events, _gated_checkpoint_twitter_backends,
        _restored_wait_marker,
    )
    from nexaweave_execution.native_owned_binding import _manifest
    from nexaweave_execution.native_run_contracts import NativeRunDenied, RunState
    from nexaweave_execution.native_twitter_checkpoint_binding import (
        NativeRestoredTwitterFactory, NativeTwitterCaptureFactory,
    )
    from nexaweave_storage.store import ProjectStore
    from test_durable_native_launch import LIMITS
    from test_native_round_capture import _artifact, _native_rows, _read_bounded
    from native_twitter_fork_witness import assert_fresh_child_identity, qualify_fork

    monkeypatch.chdir(tmp_path)
    migrate_all(factory)
    deadline = monotonic() + 240

    def remaining(limit):
        seconds = min(limit, deadline - monotonic() - 20)
        assert seconds > 0, 'connected checkpoint deadline reached its cleanup reserve'
        return seconds

    temporal = await loopback_client()
    prep, scope, retained, _, _, _ = real_host(factory, tmp_path, cap=20, chat=CheckpointConnectedChat())
    prep_temporal = TemporalPreparationHost(client=temporal, task_queue='mf-checkpoint-prep-' + uuid4().hex,
                                            trusted_host=prep, allow_dispatch=lambda: True)
    loop = asyncio.get_running_loop()
    prep.scheduler = prep_temporal.scheduler_for(loop)
    backends = _gated_checkpoint_twitter_backends if cancel_in_flight else _scripted_checkpoint_twitter_backends
    model = BoundedNativeModelFactory(('twitter',), dict(LIMITS), backends, cooperative_transport=True)
    host = DurableNativeLaunchHost(preparation_host=prep, connection_factory=factory, runtime_sha256='c' * 64,
        model_label='scripted checkpoint', limits=LIMITS, model_factory=model, account_id=prep.account_id,
        ceiling_microusd=4, authorize=lambda: True)
    created = {}
    exited = {}
    reaped = {}

    def construct(request):
        supervisor = host.supervisor_factory(request)
        assert request.run_id not in created
        created[request.run_id] = supervisor
        driver = supervisor.coordinator.driver
        genuine_observe = driver.observe

        def observe(req, attempt, child):
            result = genuine_observe(req, attempt, child)
            if result.status == 'completed':
                owned = driver._owned
                assert owned is not None and owned.child == child
                assert owned.process.pid == child.process_id and owned.process.exitcode == 0
                assert req.run_id not in exited
                exited[req.run_id] = (child, result.receipt)
            return result

        driver.observe = observe
        if cancel_in_flight and request.source_run_id is not None:
            genuine_cancel = driver.cancel

            def cancel(req, attempt, child):
                owned = driver._owned
                assert owned is not None and owned.request == req
                assert owned.child == child and owned.attempt == attempt
                assert owned.sent_go and owned.process.pid == child.process_id and owned.process.is_alive()
                result = genuine_cancel(req, attempt, child)
                assert result.status == 'cancelled' and not owned.process.is_alive()
                assert owned.process.exitcode is not None
                assert req.run_id not in reaped
                reaped[req.run_id] = owned, result.receipt
                return result

            driver.cancel = cancel
        return supervisor

    native = TemporalNativeHost(client=temporal, task_queue='mf-checkpoint-oasis-' + uuid4().hex,
        trusted_principal='owner', supervisor_factory=construct, allow_dispatch=lambda: True)
    temporal_call = temporal_bridge(native, loop)
    dispatched = []

    def call(method, request, ref):
        if method == 'start':
            dispatched.append(request.run_id)
        return temporal_call(method, request, ref)

    host.attach_temporal(native, call)
    observations = NativeObservationsHost(launch_host=host)
    post, observations_page = _checkpoint_http(monkeypatch, host, observations)
    reader_roots = []
    real_page = observations.reader.page

    @contextmanager
    def traced_page(root, *args, **kwargs):
        reader_roots.append(root)
        with real_page(root, *args, **kwargs) as result:
            yield result

    monkeypatch.setattr(observations.reader, 'page', traced_page)

    async def read_page(ref, *, offset=0, refused=()):
        payload = {**ref, 'platform': 'twitter', 'offset': offset, 'limit': 3}
        return await asyncio.wait_for(observations_page(payload, refused=refused), remaining(20))

    async def settled_launch(dto, row, outcome):
        ref = _checkpoint_reference(dto)
        receipt = await asyncio.wait_for(native.result(row.request, NativeWorkflowRef(**row.workflow)), remaining(180))
        assert receipt.outcome == outcome
        cleanup = await asyncio.wait_for(native.retry_cleanup(row.request), remaining(20))
        assert not cleanup.cleanup_pending and not cleanup.owner_thread_alive
        final = await asyncio.wait_for(post('status', ref), remaining(30))
        saved = NativeRunStore(factory).get('owner', row.run_id)
        assert saved.state == RunState(outcome) and saved.request == row.request and saved.receipt == receipt
        assert final['state'] == outcome and final['receipt'] == receipt.to_wire()
        assert final['checkpoint'] == dto['checkpoint'] and _checkpoint_reference(final) == ref
        assert final['cleanup'] == {'known': True, 'pending': False, 'owner_thread_alive': False}
        settled = host.store.get('owner', row.run_id)
        assert settled.workflow == row.workflow and settled.receipt == receipt.to_wire()
        with factory() as conn:
            reservation = host.budget._row(conn, host.account_id, row.run_id)
        assert reservation.attempt_id == settled.budget_attempt_id == row.budget_attempt_id
        assert type(reservation.receipt) is NativeBudgetReceipt
        assert reservation.receipt.attempt_id == reservation.attempt_id
        assert reservation.receipt.launch_sha256 == settled.launch_sha256
        assert reservation.receipt.native_receipt == receipt
        driver = created[row.run_id].coordinator.driver
        assert driver._closed and driver._owned is None
        return saved, driver._factory, reservation

    async def launch(dto):
        ref = _checkpoint_reference(dto)
        await asyncio.wait_for(post('start', ref), remaining(30))
        row = host.store.get('owner', ref['launch_id'])
        saved, driver_factory, reservation = await settled_launch(dto, row, 'completed')
        assert exited[row.run_id] == (saved.child, saved.receipt)
        return saved, driver_factory, reservation

    async def cancel_restored(dto, producer):
        ref = _checkpoint_reference(dto)
        start = await asyncio.wait_for(post('start', ref), remaining(30))
        row = host.store.get('owner', ref['launch_id'])
        assert row.dispatch_claimed and row.workflow is not None and row.budget_attempt_id is not None
        assert row.request.source_run_id == producer.request.run_id
        assert dispatched == [producer.request.run_id, row.run_id]

        stages = ('no-supervisor', 'no-owned-child', 'pre-GO',
                  'post-GO', 'post-GO-live', 'post-GO-exited')
        stage = 0

        async def wait_for_gate():
            nonlocal stage
            while True:
                supervisor = created.get(row.run_id)
                if supervisor is not None:
                    stage = max(stage, 1)
                    driver = supervisor.coordinator.driver
                    try:
                        owned = driver._owned
                        if owned is not None:
                            stage = max(stage, 2)
                            if owned.sent_go:
                                stage = max(stage, 3)
                                stage = max(stage, 4 if owned.process.exitcode is None else 5)
                    except Exception:
                        # Teardown can race sampling. Keep the furthest observation.
                        pass
                    continuation = driver._factory
                    marker = _restored_wait_marker(Path(continuation.child_dir))
                    try:
                        with marker.open('rb') as stream:
                            token = stream.read(32)
                    except FileNotFoundError:
                        token = b''
                    if token:
                        return token
                await asyncio.sleep(0.025)

        try:
            token = await asyncio.wait_for(wait_for_gate(), remaining(180))
        except asyncio.TimeoutError as error:
            error.add_note(f'checkpoint_restore_stage={stages[stage]}')
            raise
        active = NativeRunStore(factory).get('owner', row.run_id)
        assert active.state == RunState.running and active.request == row.request
        assert active.attempt_id is not None and active.child is not None and active.receipt is None
        assert not active.cancel_requested
        assert_fresh_child_identity(active.child, producer.child)
        assert token == f'{active.child.process_id}\n'.encode('ascii')

        cancelled = await asyncio.wait_for(post('cancel', ref), remaining(10))
        assert cancelled['cancel_requested'] and _checkpoint_reference(cancelled) == ref
        saved, continuation, reservation = await settled_launch(dto, row, 'cancelled')
        assert saved.cancel_requested and saved.attempt_id == active.attempt_id and saved.child == active.child
        assert saved.receipt.run_id == row.run_id and saved.receipt.attempt_id == active.attempt_id
        assert saved.receipt.instance_id == active.child.instance_id
        assert saved.receipt.request_fingerprint == row.request.fingerprint
        owned, receipt = reaped[row.run_id]
        assert owned.child == active.child and receipt == saved.receipt
        assert owned.pipe.closed and not owned.reader.thread.is_alive()
        assert set(reaped) == {row.run_id} and set(exited) == {producer.request.run_id}

        for response in (start, cancelled):
            assert set(response) == set(dto) and response['checkpoint'] == dto['checkpoint']
            assert Path(continuation.child_dir).name not in json.dumps(response)
        return saved, continuation, reservation

    async def refuse_competing(dto):
        competing_ref = _checkpoint_reference(dto)
        await post('start', competing_ref, status=409, code='conflict')
        declined = host.store.get('owner', competing_ref['launch_id'])
        assert not declined.dispatch_claimed and declined.workflow is None and declined.budget_attempt_id is None
        with pytest.raises(NativeRunDenied):
            NativeRunStore(factory).get('owner', declined.run_id)

    try:
        async with prep_temporal.worker(), native.worker():
            payload = request(retained)
            payload['options'].update(platforms=['twitter'], types=['Person', 'Organization'], max_agents=2, max_rounds=1)
            planned = await asyncio.to_thread(prep.plan, payload)
            await asyncio.to_thread(prep.start, preparation_reference(planned))
            prep_row = prep.store.get('owner', planned['operation_id'])
            await asyncio.wait_for(temporal.get_workflow_handle(prep_row.dispatch.workflow_id).result(), remaining(60))
            ready = await asyncio.to_thread(prep.status, preparation_reference(planned))
            assert ready['state'] == 'ready' and len(ready['actors']) == 2 and ready['simulation_executed'] is False
            root = prep.root / ready['receipt']['simulation_id']
            originals = {file['name']: _read_bounded(root / file['name'], _PROFILE_LIMIT)
                         for file in ready['receipt']['files']}
            config = json.loads(originals['simulation_config.json'])
            assert len(config['agent_configs']) == 2 and len(config['event_config']['initial_posts']) == 2
            assert config['time_config']['total_simulation_hours'] == 2
            assert config['time_config']['minutes_per_round'] == 60
            assert host.budget.status('owner', host.account_id).accounted_ceiling_microusd == 4

            capture_dto = await post('plan', {**declaration(planned), 'schema_version': 2,
                                               'checkpoint': {'mode': 'capture'}})
            assert capture_dto['checkpoint'] == {'mode': 'capture'} and capture_dto['request']['schema_version'] == 1
            assert capture_dto['request']['platforms'] == ['twitter'] and capture_dto['request']['max_rounds'] == 1
            assert capture_dto['preparation']['artifact_sha256'] == ready['receipt']['artifact_sha256']
            assert not created and not (root / '.native_prepared_start_claim').exists()
            producer, capture, capture_budget = await launch(capture_dto)
            assert type(capture) is NativeTwitterCaptureFactory
            producer_pid = producer.child.process_id
            assert producer_pid != os.getpid()
            checkpoint = Path(capture.checkpoint_dir)
            lineage_path = Path(capture.lineage_dir) / 'lineage.json'
            assert checkpoint.parent == root.parent and lineage_path.parent.parent == root.parent
            assert len({root, checkpoint, lineage_path.parent}) == 3
            lineage_raw = _read_bounded(lineage_path, _RECEIPT_LIMIT)
            evidence = sha256(lineage_raw).hexdigest()
            assert evidence == producer.receipt.evidence_sha256
            lineage = json.loads(lineage_raw)
            assert lineage['producer_pid'] == producer_pid and lineage['anchors'] == capture.anchors
            assert lineage['anchors']['run_id'] == str(producer.request.run_id)
            assert lineage['anchors']['project_id'] == str(scope.project_id)
            assert lineage['anchors']['simulation_id'] == root.name
            assert lineage['prepared'] == {
                'artifact_sha256': producer.request.artifact_sha256,
                'config_sha256': sha256(originals['simulation_config.json']).hexdigest(),
                'profile_sha256': sha256(originals['twitter_profiles.csv']).hexdigest(),
                'source_grounding_sha256': sha256(originals['source_grounding.json']).hexdigest(),
            }
            database, memory, log, manifest, _, limits, pins = _captured_checkpoint(
                checkpoint, lineage, originals['simulation_config.json'],
            )
            _, frames = zip(*_captured_owners(memory, lineage['owners']), strict=True)
            producer_db, producer_log = root / 'twitter_simulation.db', root / 'twitter' / 'actions.jsonl'
            limits.update({producer_db: _DB_LIMIT, producer_log: _LOG_LIMIT, lineage_path: _RECEIPT_LIMIT})
            for path in (producer_db, producer_log, lineage_path):
                pins[path] = _artifact(path, limits[path])
            source_rows = _native_rows(database)
            assert _native_rows(producer_db) == source_rows
            _, old_trace, old_posts, _ = source_rows
            assert len(old_posts) == 3 and old_posts[-1][2] == _checkpoint_post(producer_pid, None)
            prefix = _read_bounded(log, _LOG_LIMIT)
            assert _read_bounded(producer_log, _LOG_LIMIT).startswith(prefix)
            assert _events(prefix)[-1]['event_type'] == 'round_end'
            assert host.budget.status('owner', host.account_id).accounted_ceiling_microusd == 8

            checkpoint_intent = {'mode': 'continue', 'source_run_id': str(producer.request.run_id),
                                 'checkpoint_sha256': evidence}
            continue_dto, competing_dto = [await post('plan', {**declaration(planned), 'schema_version': 2,
                                                               'checkpoint': checkpoint_intent}) for _ in range(2)]
            assert continue_dto['checkpoint'] == checkpoint_intent
            assert continue_dto['request']['schema_version'] == 2
            assert continue_dto['request']['source_run_id'] == checkpoint_intent['source_run_id']
            assert continue_dto['request']['checkpoint_sha256'] == evidence
            if not cancel_in_flight:
                await question_checkpoint(host, continue_dto, monkeypatch)
            # A missing receipt must leave the same continuation admissible.
            parked_lineage = lineage_path.with_suffix('.fixture')
            lineage_path.rename(parked_lineage)
            try:
                continue_ref = _checkpoint_reference(continue_dto)
                await post('start', continue_ref, status=409, code='conflict')
                unclaimed = host.store.get('owner', continue_ref['launch_id'])
                assert unclaimed.state == 'planned' and not unclaimed.dispatch_claimed
                assert unclaimed.budget_attempt_id is None
                assert dispatched == [producer.request.run_id]
                assert host.budget.status('owner', host.account_id).accounted_ceiling_microusd == 8
            finally:
                parked_lineage.rename(lineage_path)
            if cancel_in_flight:
                restored, continuation, restore_budget = await cancel_restored(continue_dto, producer)
            else:
                restored, continuation, restore_budget = await launch(continue_dto)
            assert type(continuation) is NativeRestoredTwitterFactory
            assert restored.request.source_run_id == producer.request.run_id
            assert_fresh_child_identity(restored.child, producer.child)
            assert restore_budget.attempt_id != capture_budget.attempt_id
            assert continuation.expected_producer_pid == producer_pid
            assert continuation.expected_lineage_sha256 == evidence
            child_dir = Path(continuation.child_dir)
            assert child_dir.parent == root.parent and child_dir not in {root, checkpoint, lineage_path.parent}
            assert {path.name for path in islice(child_dir.iterdir(), 3)} == set(_RESTORE_OUTPUTS)
            child_db, child_log = child_dir / 'native.sqlite3', child_dir / 'actions.jsonl'
            if cancel_in_flight:
                assert not child_db.samefile(database) and not child_db.samefile(producer_db)
                assert sha256(_read_bounded(child_db, _DB_LIMIT)).hexdigest() == manifest['database_sha256']
                assert _read_bounded(child_log, _LOG_LIMIT) == prefix
                await read_page(continue_ref, refused=('conflict',))
                assert not reader_roots
                accounted = host.budget.status('owner', host.account_id).accounted_ceiling_microusd
                assert 8 <= accounted <= 12
                for method in ('start', 'status'):
                    replay = await asyncio.wait_for(post(method, continue_ref), remaining(30))
                    assert set(replay) == set(continue_dto) and replay['cancel_requested']
                    assert replay['state'] == 'cancelled' and replay['receipt'] == restored.receipt.to_wire()
                    assert _checkpoint_reference(replay) == continue_ref and replay['checkpoint'] == checkpoint_intent
                    assert replay['cleanup'] == {'known': True, 'pending': False, 'owner_thread_alive': False}
                    assert child_dir.name not in json.dumps(replay)
                await asyncio.wait_for(refuse_competing(competing_dto), remaining(30))
                assert dispatched == [producer.request.run_id, restored.request.run_id]
                assert set(created) == set(dispatched)
                with factory() as conn:
                    assert host.budget._row(conn, host.account_id, producer.request.run_id) == capture_budget
                    assert host.budget._row(conn, host.account_id, restored.request.run_id) == restore_budget
                assert host.budget.status('owner', host.account_id).accounted_ceiling_microusd == accounted
                assert {path: _artifact(path, limit) for path, limit in limits.items()} == pins
                assert {name: _read_bounded(root / name, _PROFILE_LIMIT) for name in originals} == originals
                assert (root / '.native_prepared_start_claim').is_file() and not (root / 'reddit_simulation.db').exists()
                assert monotonic() < deadline
                return
            assert _manifest(child_dir, _RESTORE_OUTPUTS, _DB_LIMIT) == restored.receipt.evidence_sha256
            child_pins = {child_db: _artifact(child_db, _DB_LIMIT), child_log: _artifact(child_log, _LOG_LIMIT)}
            assert sum(pin[0] for pin in (*pins.values(), *child_pins.values())) <= 160 * 1024 * 1024
            assert not child_db.samefile(database) and not child_db.samefile(producer_db)
            _, trace, posts, recommendations = _native_rows(child_db)
            assert posts[:len(old_posts)] == old_posts and trace[:len(old_trace)] == old_trace
            (post_id, owner, content, tick), = posts[len(old_posts):]
            assert post_id > old_posts[-1][0] and content == _checkpoint_post(restored.child.process_id, frames)
            assert type(tick) is int and tick == manifest['engine_clock']['after_step']
            (_, trace_owner, _, info, trace_tick), = (row for row in trace[len(old_trace):] if row[2] == 'create_post')
            assert trace_owner == owner and trace_tick == tick
            assert json.loads(info)['post_id'] == post_id and json.loads(info)['content'] == content
            assert len(recommendations) == 4 and all(value != post_id for _, value in recommendations)
            child_raw_log = _read_bounded(child_log, _LOG_LIMIT)
            assert child_raw_log.startswith(prefix)
            first, action, last = _events(child_raw_log[len(prefix):])
            assert first == {'round': 2, 'event_type': 'round_start', 'simulated_hour': 1}
            assert action['action_type'] == 'CREATE_POST' and action['success'] is True
            assert action['agent_id'] == owner and action['action_args']['content'] == content
            assert action['action_args']['post_id'] == post_id
            assert last == {'round': 2, 'event_type': 'round_end', 'actions_count': 1}

            for dto, saved in ((capture_dto, producer), (continue_dto, restored)):
                ref = _checkpoint_reference(dto)
                assert (await post('start', ref))['receipt'] == saved.receipt.to_wire()
                assert (await post('status', ref))['receipt'] == saved.receipt.to_wire()
            await refuse_competing(competing_dto)
            assert dispatched == [producer.request.run_id, restored.request.run_id]
            assert set(created) == set(exited) == set(dispatched)
            with factory() as conn:
                assert host.budget._row(conn, host.account_id, producer.request.run_id) == capture_budget
                assert host.budget._row(conn, host.account_id, restored.request.run_id) == restore_budget
            assert host.budget.status('owner', host.account_id).accounted_ceiling_microusd == 12
            assert {path: _artifact(path, limit) for path, limit in limits.items()} == pins
            assert {child_db: _artifact(child_db, _DB_LIMIT), child_log: _artifact(child_log, _LOG_LIMIT)} == child_pins
            assert {name: _read_bounded(root / name, _PROFILE_LIMIT) for name in originals} == originals
            assert (root / '.native_prepared_start_claim').is_file() and not (root / 'reddit_simulation.db').exists()
            assert monotonic() < deadline

            run_ids = [producer.request.run_id, restored.request.run_id]
            native_before = [host.native.get('owner', run_id) for run_id in run_ids]
            launches_before = [host.store.get('owner', run_id) for run_id in run_ids]
            capture_ref = _checkpoint_reference(capture_dto)
            crossed = {**continue_ref, 'launch_sha256': capture_ref['launch_sha256']}
            assert crossed['launch_sha256'] != continue_ref['launch_sha256']
            await read_page(capture_ref, refused=('conflict',))
            await read_page(crossed, refused=('conflict', 'not_found'))
            assert not reader_roots

            offset = len(_events(prefix))
            observed = await read_page(continue_ref, offset=offset)
            assert reader_roots == [child_dir]
            assert observed['schema_version'] == 2 and observed['platform'] == 'twitter'
            assert observed['offset'] == offset and observed['limit'] == 3
            observed_launch = observed['launch']
            assert _checkpoint_reference(observed_launch) == continue_ref
            assert observed_launch['state'] == 'completed' and observed_launch['request'] == continue_dto['request']
            assert observed_launch['checkpoint'] == checkpoint_intent and not observed_launch['cancel_requested']
            assert observed_launch['receipt'] == restored.receipt.to_wire()
            assert observed_launch['cleanup'] == {'known': False, 'pending': None, 'owner_thread_alive': None}
            assert observed['manifest'] == {
                'schema_version': 1,
                'files': [{'name': path.name, 'size': child_pins[path][0], 'sha256': child_pins[path][1]}
                          for path in (child_db, child_log)],
            }
            raw_lines = child_raw_log[len(prefix):].splitlines()
            assert len(raw_lines) == 3 and observed['total_records'] == offset + 3 and observed['next_offset'] is None
            assert observed['records'] == [
                {'index': index, 'record_sha256': sha256(raw).hexdigest(), 'raw_json': raw.decode('utf-8')}
                for index, raw in enumerate(raw_lines, offset)
            ]
            assert json.loads(observed['records'][1]['raw_json'])['action_args']['content'] == content
            all_events = _events(child_raw_log)
            action_records = [record for record in all_events if type(record.get('action_type')) is str]
            assert observed['counts'] == {
                'event_records': sum(type(record.get('event_type')) is str for record in all_events),
                'action_records': len(action_records),
                'successful_action_records': sum(record.get('success') is True for record in action_records),
                'failed_action_records': sum(record.get('success') is False for record in action_records),
            }
            public = json.dumps(observed)
            for private in (child_dir.name, checkpoint.name, lineage_path.parent.name,
                            '"process_id"', '"owner_id"'):
                assert private not in public

            # A completed receipt can coexist with cancellation intent on either durable row.
            completed_launch, completed_native = launches_before[-1], native_before[-1]
            assert completed_launch.state == 'completed' and completed_native.state == RunState.completed
            assert completed_launch.cancel_requested is completed_native.cancel_requested is False
            for store, baseline in ((host.store, completed_launch), (host.native, completed_native)):
                genuine_get = store.get
                overridden = []

                def get_with_cancel_requested(*args, **kwargs):
                    row = genuine_get(*args, **kwargs)
                    if row.request.run_id != restored.request.run_id:
                        return row
                    assert row == baseline
                    overridden.append(row)
                    return replace(row, cancel_requested=True)

                with monkeypatch.context() as cancel_flag:
                    cancel_flag.setattr(store, 'get', get_with_cancel_requested)
                    await read_page(continue_ref, offset=offset, refused=('conflict',))
                assert overridden == [baseline] and reader_roots == [child_dir]

            cancelled_reply = dict(observed, launch=dict(observed_launch, cancel_requested=True))
            received = []

            def injected_page(payload):
                received.append(payload)
                return cancelled_reply

            with monkeypatch.context() as reply_probe:
                reply_probe.setattr(observations, 'page', injected_page)
                await read_page(continue_ref, offset=offset, refused=('invalid_reply',))
            assert received == [{**continue_ref, 'platform': 'twitter', 'offset': offset, 'limit': 3}]
            assert reader_roots == [child_dir]

            # Keep valid JSON, file size and path while breaking the receipt hash.
            byte_offset = child_raw_log.index(b'round_start', len(prefix))
            tampered = child_raw_log[:byte_offset] + b'R' + child_raw_log[byte_offset + 1:]
            try:
                with child_log.open('r+b') as stream:
                    stream.seek(byte_offset)
                    assert stream.write(b'R') == 1
                assert len(tampered) == len(child_raw_log)
                assert _read_bounded(child_log, _LOG_LIMIT) == tampered
                await read_page(continue_ref, offset=offset, refused=('evidence_invalid',))
            finally:
                with child_log.open('r+b') as stream:
                    stream.seek(byte_offset)
                    assert stream.write(b'r') == 1
            assert _read_bounded(child_log, _LOG_LIMIT) == child_raw_log
            assert reader_roots == [child_dir, child_dir]

            fork_id = await qualify_fork(
                post, launch, remaining, host, planned, capture, producer, continuation, restored, dispatched,
            )

            projects = ProjectStore(factory)
            project = projects.get('owner', scope.project_id)
            assert project.revision == restored.request.project_revision
            advanced = []

            @contextmanager
            def revoke_during_read(output, *args, **kwargs):
                with traced_page(output, *args, **kwargs) as result:
                    # The real reader has verified the hashes and still owns its descriptors.
                    assert result['manifest'] == observed['manifest'] and result['records'] == observed['records']
                    revised = projects.update(
                        'owner', scope.project_id, project.revision, project.snapshot, project.evidence,
                    )
                    assert revised.revision == project.revision + 1
                    advanced.append(revised)
                    yield result

            stale_refusal = ('conflict', 'not_found')
            with monkeypatch.context() as mid_read:
                mid_read.setattr(observations.reader, 'page', revoke_during_read)
                await read_page(continue_ref, offset=offset, refused=stale_refusal)
            assert len(advanced) == 1 and projects.get('owner', scope.project_id) == advanced[0]
            await read_page(continue_ref, offset=offset, refused=stale_refusal)
            assert reader_roots == [child_dir, child_dir, child_dir]

            assert dispatched == [*run_ids, fork_id]
            assert set(created) == set(exited) == set(dispatched) and not reaped
            assert [host.native.get('owner', run_id) for run_id in run_ids] == native_before
            assert [host.store.get('owner', run_id) for run_id in run_ids] == launches_before
            with factory() as conn:
                assert host.budget._row(conn, host.account_id, producer.request.run_id) == capture_budget
                assert host.budget._row(conn, host.account_id, restored.request.run_id) == restore_budget
            assert host.budget.status('owner', host.account_id).accounted_ceiling_microusd == 16
            assert monotonic() < deadline
    finally:
        for supervisor in created.values():
            assert await asyncio.to_thread(supervisor.close, 20)
