"""Unit coverage for cold projections and their protected launch boundary."""
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from app.services.durable_native_launch_host import DurableNativeLaunchHost
from app.services.durable_preparation_host import DurablePreparationHost
from app.services.experiment_variants import prepare
from app.services.native_launch_client import NativeLaunchError, validate_payload
from app.services.preparation_client import PreparationError, digest, encoded
from nexaweave_execution.native_launch_store import ControlledMember
from nexaweave_execution.preparation_store import PreparationRecord, _record


def _fixture(root, platforms, *, poster=0, hours=4):
    project, operation, revision = uuid4(), uuid4(), str(uuid4())
    scope = {'project_id': str(project)}
    source = SimpleNamespace(name='hours', text='notice', text_sha256=hashlib.sha256(b'notice').hexdigest())
    actors = [dict(source_entity_uuid=str(uuid4()), name=name, labels=['Person'])
              for name in ('Library', 'Resident', 'Volunteer')]
    nodes = [dict(uuid=a['source_entity_uuid'], name=a['name'], labels=a['labels'],
                  summary='notice', attributes={}, episodes=[], evidence_ids=[]) for a in actors]
    graph = dict(nodes=nodes, edges=[])
    options = dict(types=['Person'], max_agents=3, seed=11, platforms=platforms,
                   max_rounds=3, simulation_requirement='Weekend hours')
    options['execution_controls'] = dict(
        schema_version=1, ranked=False, recommendation_presets={},
        initial_follows={p: [dict(follower_agent_id=0, followee_agent_id=i) for i in (1, 2)]
                         for p in platforms},
        agent_activity=[dict(agent_id=i, probability_percent=50) for i in range(3)])
    if len(platforms) == 2:
        options['dynamic_bridge'] = dict(enabled=True, direction='both', events=['CREATE_POST'],
                                         actors=None, delay_rounds=1, max_per_round=1,
                                         max_hops=1, transform='verbatim')
    request = dict(schema_version=1, operation_id=str(operation), source_revision=revision, options=options)
    identity = dict(schema_version=1, operation_id=str(operation), display_graph_id='display',
                    project_revision=1, scope=scope, projection_sha256=digest(graph), actors=actors,
                    options=options, source=dict(source_name=source.name, source_sha256=source.text_sha256,
                                                source_revision=revision))
    public = dict(identity, plan_sha256=digest(identity))
    frozen = dict(public=public, request=request, plan_identity=identity, graph=graph, source_text=source.text)
    donor = PreparationRecord(operation, 'owner', project, 1, 'display', digest(request), digest(identity),
                              frozen, 'ready', 'ready', 100, uuid4(), uuid4(), True, None, None)
    host = object.__new__(DurablePreparationHost)
    host.root, host.principal, host.display_graph_id, host.scope_dto = root, 'owner', 'display', scope
    host.account_id = uuid4()
    host._owned = lambda *args, **kwargs: (scope, None, source)
    simulation = 'sim_' + operation.hex
    folder = root / simulation
    folder.mkdir()
    base = dict(simulation_id=simulation, project_id=str(project), graph_id='display')
    state = dict(base, status='ready', profiles_count=3, entities_count=3,
                 config_generated=True, profiles_generated=True,
                 enable_twitter='twitter' in platforms, enable_reddit='reddit' in platforms)
    config = dict(base, simulation_requirement=options['simulation_requirement'],
                  time_config=dict(total_simulation_hours=hours, minutes_per_round=60),
                  event_config=dict(initial_posts=[dict(poster_agent_id=poster, content='Sunday')]),
                  agent_configs=[dict(agent_id=i, entity_uuid=actor['source_entity_uuid'],
                                      entity_name=actor['name'], entity_type='Person') for i, actor in enumerate(actors)])
    grounding = {n['uuid']: dict(source_entity_uuid=n['uuid'], labels=n['labels'], attributes={},
                                 summary='notice', episode_ids=[], evidence_ids=[], facts=[]) for n in nodes}
    for platform in platforms:
        config[platform + '_config'] = {'enabled': True}
    (folder / 'state.json').write_bytes(encoded(state))
    (folder / 'simulation_config.json').write_bytes(encoded(config))
    (folder / 'source_grounding.json').write_bytes(encoded(grounding))
    if 'twitter' in platforms:
        rows = ['user_id,name,username,user_char,description'] + [
            f"{i},{a['name']},user{i},bio role{i},bio" for i, a in enumerate(actors)]
        (folder / 'twitter_profiles.csv').write_bytes(('\r\n'.join(rows) + '\r\n').encode())
    if 'reddit' in platforms:
        (folder / 'reddit_profiles.json').write_bytes(encoded([
            dict(user_id=i, name=a['name'], username=f'user{i}', bio='bio', persona=f'role{i}')
            for i, a in enumerate(actors)]))
    host._freeze_seed_bridge(folder, options)
    donor = replace(donor, receipt=host._artifacts(donor, folder))
    saved = {}

    def issue(_donor, _account, _scope, _key, _specs, members, publish):
        for row, _ in members:
            ready = replace(row, receipt=publish(row, replay=row.operation_id in saved))
            assert saved.setdefault(ready.operation_id, ready) == _record(tuple(vars(ready).values()))

    host.store = SimpleNamespace(issue_controlled_variants=issue,
                                 get=lambda principal, operation, plan: saved[UUID(operation)])
    return SimpleNamespace(preparation=host, account_id=host.account_id), donor, saved


_BASE = dict(actors=2, rounds=3, seed=11, model='scripted')


@pytest.mark.parametrize('platforms', [['twitter'], ['reddit'], ['twitter', 'reddit']])
def test_repeats_and_nested_populations_preserve_profiles_controls_and_source(tmp_path, platforms):
    launch, donor, saved = _fixture(tmp_path, platforms)
    original = deepcopy(donor)
    key = str(uuid4())
    specs = [_BASE, _BASE, dict(_BASE, actors=3), dict(_BASE, rounds=2, seed=23)]
    plans = prepare(launch, donor, key, specs)
    assert len(saved) == len({p['launch_id'] for p in plans}) == 4
    assert plans == prepare(launch, donor, key, specs)
    assert original == donor
    source = tmp_path / donor.receipt['simulation_id']
    original_config = json.loads((source / 'simulation_config.json').read_bytes())
    for plan, spec in zip(plans, specs, strict=True):
        validate_payload('plan', plan)
        variant = saved[UUID(plan['preparation']['operation_id'])]
        assert not variant.model_calls_started and variant.attempt_id is variant.budget_attempt_id is None
        assert variant.frozen['graph'] == donor.frozen['graph']
        assert variant.frozen['public']['actors'] == donor.frozen['public']['actors'][:spec['actors']]
        request, _ = launch.preparation.bind_native(
            dict(plan['preparation'], schema_version=1), run_id=UUID(plan['launch_id']),
            runtime_sha256='a' * 64, model_factory=dict)
        assert request.seed == spec['seed'] and request.max_rounds == spec['rounds']
        path = tmp_path / request.simulation_id
        config = json.loads((path / 'simulation_config.json').read_bytes())
        assert config['agent_configs'] == original_config['agent_configs'][:spec['actors']]
        for field in ('time_config', 'event_config', 'dynamic_bridge'):
            assert config.get(field) == original_config.get(field)
        controls = config['execution_controls']
        assert controls['agent_activity'] == original_config['execution_controls']['agent_activity'][:spec['actors']]
        for edges in controls['initial_follows'].values():
            assert [edge['followee_agent_id'] for edge in edges] == list(range(1, spec['actors']))
        if 'twitter' in platforms:
            assert (path / 'twitter_profiles.csv').read_bytes().splitlines(keepends=True) == (
                source / 'twitter_profiles.csv').read_bytes().splitlines(keepends=True)[:spec['actors'] + 1]
        if 'reddit' in platforms:
            assert json.loads((path / 'reddit_profiles.json').read_bytes()) == json.loads(
                (source / 'reddit_profiles.json').read_bytes())[:spec['actors']]
    changed = path / 'simulation_config.json'
    changed.chmod(0o644)
    changed.write_bytes(changed.read_bytes() + b' ')
    with pytest.raises(PreparationError, match='preparation_uncertain'):
        prepare(launch, donor, key, specs)


@pytest.mark.parametrize('bad', [dict(actors=4), dict(actors=True), dict(seed=False), dict(rounds=25),
                                dict(seed=-1), dict(model=' '), dict(undeclared=True)])
def test_invalid_factor_is_rejected_before_publication(tmp_path, bad):
    launch, donor, saved = _fixture(tmp_path, ['twitter'])
    with pytest.raises(PreparationError, match='invalid_request'):
        prepare(launch, donor, str(uuid4()), [_BASE, dict(_BASE, **bad)])
    assert not saved


@pytest.mark.parametrize('settings', [dict(poster=2), dict(hours=2)])
def test_refuse_lost_seed_post_or_unreachable_horizon(tmp_path, settings):
    launch, donor, saved = _fixture(tmp_path, ['reddit'], **settings)
    with pytest.raises(PreparationError, match='conflict'):
        prepare(launch, donor, str(uuid4()), [_BASE, _BASE])
    assert not saved


def test_bound_id_account_model_and_internal_start_only():
    prep = SimpleNamespace(operation_id=uuid4(), model_calls_started=False)
    member = ControlledMember(uuid4(), 2, uuid4(), 11, uuid4(), 'scripted')
    launch = object.__new__(DurableNativeLaunchHost)
    launch.store = SimpleNamespace(bound_member=lambda operation: member)
    launch.account_id, launch.model_label = member.account_id, member.model_label
    launch._preparation = lambda descriptor: (prep, None)
    launch._row = lambda payload: SimpleNamespace(state='planned')
    launch._current = lambda row: (prep, None)
    plan = dict(schema_version=1, launch_id=str(member.launch_id),
                preparation=dict(operation_id=str(prep.operation_id), plan_sha256='a' * 64))
    with pytest.raises(NativeLaunchError, match='conflict'):
        launch.plan(dict(plan, launch_id=str(uuid4())))
    launch.account_id = uuid4()
    with pytest.raises(NativeLaunchError, match='conflict'):
        launch.plan(plan)
    launch.account_id, launch.model_label = member.account_id, 'other'
    with pytest.raises(NativeLaunchError, match='conflict'):
        launch.plan(plan)
    launch.model_label = member.model_label
    start = dict(schema_version=1, launch_id=str(member.launch_id), launch_sha256='b' * 64)
    with pytest.raises(NativeLaunchError, match='conflict'):
        launch.start(start)
    with pytest.raises(NativeLaunchError, match='invalid_request'):
        launch.start(dict(start, controlled=True))
    launch.authorization = lambda row: dict(model_calls_enabled=False)
    with pytest.raises(NativeLaunchError, match='model_calls_disabled'):
        launch.start(start, controlled=True)
