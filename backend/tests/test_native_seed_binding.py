"""Main-owned SDK-cold factory gate: seed refusal precedes model construction."""
import json
from uuid import uuid4

import pytest


class ModelFactoryReached(Exception):
    pass


@pytest.mark.parametrize("target", ["state.json", "simulation_config.json"])
def test_structurally_valid_replacement_after_manifest_is_rejected(tmp_path, monkeypatch, target):
    from nexaweave_execution import native_owned_binding as binding

    root, factory, request, calls, original = prepared_binding(tmp_path, [])
    read = binding._regular_bound_file

    def replace_after_read(directory, name, limit):
        raw = read(directory, name, limit)
        if name == target and raw == original[target]:
            (root / name).write_bytes(raw + b" ")
        return raw

    monkeypatch.setattr(binding, "_regular_bound_file", replace_after_read)
    with pytest.raises(ValueError, match="changed owned native file"):
        factory.create_session(request)
    assert not calls


def test_each_ancestor_checked_once_per_open_including_windows_reparse(tmp_path, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace
    import stat
    from nexaweave_execution import native_owned_binding as binding

    root = tmp_path.resolve()
    folder = root / "twitter"
    folder.mkdir()
    path = folder / "actions.jsonl"
    path.write_bytes(b"{}")
    original = Path.lstat
    seen = []
    junction = False

    def lstat(item):
        seen.append(item)
        if junction and item == folder:
            return SimpleNamespace(st_mode=stat.S_IFDIR, st_reparse_tag=0xA0000003,
                                   st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return original(item)

    monkeypatch.setattr(Path, "lstat", lstat)
    assert binding._regular_bound_file(root, "twitter/actions.jsonl", 2) == b"{}"
    assert seen == [*reversed(path.parents), path]
    junction = True
    with pytest.raises(ValueError, match="invalid owned native file"):
        binding._regular_bound_file(root, "twitter/actions.jsonl", 2)
    with pytest.raises(ValueError):
        binding._regular_bound_file(folder, "../twitter/actions.jsonl", 2)


def prepared_binding(tmp_path, posts, actors=None, *, config_fields=None, max_rounds=1):
    from nexaweave_execution.native_owned_binding import NativeOwnedSessionFactory, _manifest
    from nexaweave_execution.native_run_contracts import NativeRunRequest
    root = tmp_path / 'prepared'
    root.mkdir()
    state = dict(status='ready', graph_id='seed-graph', simulation_id='seed-sim',
                 enable_twitter=True, enable_reddit=True)
    config = dict(graph_id='seed-graph', simulation_id='seed-sim',
                  agent_configs=actors if actors is not None else [dict(agent_id=0), dict(agent_id=1)])
    if posts is not None:
        config['event_config'] = dict(initial_posts=posts)
    if config_fields is not None:
        config.update(config_fields)
    names = ('state.json', 'simulation_config.json', 'source_grounding.json',
             'twitter_profiles.csv', 'reddit_profiles.json')
    data = {'state.json': state, 'simulation_config.json': config,
            'source_grounding.json': {}, 'reddit_profiles.json': []}
    for name, value in data.items():
        (root/name).write_bytes(json.dumps(value, ensure_ascii=True).encode('ascii'))
    (root/'twitter_profiles.csv').write_bytes(b'user_id,name\n0,Alpha\n1,Beta\n')
    original = {name: (root/name).read_bytes() for name in names}
    project = uuid4()
    calls = []
    def models():
        calls.append('constructed')
        raise ModelFactoryReached()
    factory = NativeOwnedSessionFactory(str(root.resolve()), 'seed-graph', 'seed-sim',
        'owner', str(project), 1, ('twitter','reddit'), 7, max_rounds, 'b'*64, models)
    request = NativeRunRequest.from_wire(dict(schema_version=1,principal='owner',
        project_id=project,project_revision=1,simulation_id='seed-sim',run_id=uuid4(),
        artifact_sha256=_manifest(root.resolve(),names,2*1024*1024),runtime_sha256='b'*64,
        platforms=('twitter','reddit'),seed=7,max_rounds=max_rounds))
    return root, factory, request, calls, original


@pytest.mark.parametrize('posts', [None, [], [
    {'poster_agent_id':0,'content':'相同 seed\n技术 <script>literal</script>'},
    {'poster_agent_id':1,'content':'seed B'},
    {'poster_agent_id':0,'content':'相同 seed\n技术 <script>literal</script>'},
    {'poster_agent_id':1,'content':'seed D'},
    {'poster_agent_id':0,'content':'最後 🚀'}]], ids=['absent','empty','interleaved-repeated'])
def test_admitted_seed_batch_reaches_factory_without_mutating_inputs(tmp_path, posts):
    root, factory, request, calls, original = prepared_binding(tmp_path, posts)
    with pytest.raises(ModelFactoryReached):
        factory.create_session(request)
    assert calls == ['constructed']
    assert not (root/'.native_prepared_start_claim').exists()
    assert {p.name for p in root.iterdir()} == set(original)
    assert all((root/name).read_bytes()==value for name,value in original.items())


@pytest.mark.parametrize('bad', [
    None, [], {}, {'content':'missing actor'}, {'poster_agent_id':0},
    {'poster_agent_id':True,'content':'bool'}, {'poster_agent_id':-1,'content':'negative'},
    {'poster_agent_id':0.0,'content':'float'}, {'poster_agent_id':2,'content':'unadmitted'},
    {'poster_agent_id':'0','content':'string'}, {'poster_agent_id':0,'content':False},
    {'poster_agent_id':0,'content':'\ud800'}, {'poster_agent_id':0,'content':'\udfff'},
], ids=['null','array','empty-object','no-actor','no-content','bool-id','negative-id',
        'float-id','unknown-id','string-id','bool-content','high-surrogate','low-surrogate'])
def test_later_malformed_seed_rejected_before_model_factory_or_native_claim(tmp_path, bad):
    posts=[{'poster_agent_id':0,'content':'valid earlier seed'},bad]
    root, factory, request, calls, original = prepared_binding(tmp_path, posts)
    with pytest.raises(ValueError):
        factory.create_session(request)
    assert calls == []
    assert not (root/'.native_prepared_start_claim').exists()
    assert {p.name for p in root.iterdir()} == set(original)
    assert all((root/name).read_bytes()==value for name,value in original.items())


@pytest.mark.parametrize('actors', [[{'agent_id':True},{'agent_id':1}],
    [{'agent_id':0},{'agent_id':0}], [{'agent_id':0},{'agent_id':2}]],
    ids=['bool-actor','duplicate-actor','noncontiguous-actor'])
def test_nonempty_plan_requires_actual_contiguous_admitted_actor_ids(tmp_path, actors):
    root,factory,request,calls,original=prepared_binding(tmp_path,[{'poster_agent_id':0,'content':'seed'}],actors)
    with pytest.raises(ValueError):
        factory.create_session(request)
    assert calls == [] and not (root/'.native_prepared_start_claim').exists()
    assert all((root/name).read_bytes()==value for name,value in original.items())


_POLICY = dict(source='reddit', distribution='source_only', seed_index=1,
               enabled=True, delay_rounds=1, transform='quote')
_CLOCK = dict(total_simulation_hours=1, minutes_per_round=30)
_POSTS = [dict(poster_agent_id=0, content='same'), dict(poster_agent_id=1, content='same')]


@pytest.mark.parametrize('policy', [
    _POLICY,
    dict(_POLICY, source='twitter', distribution='shared', delay_rounds=0, transform='verbatim'),
    dict(_POLICY, enabled=False, delay_rounds=0),
])
def test_information_bridge_bound_from_plan_to_ready(tmp_path, policy):
    from dataclasses import replace

    from app.services.durable_preparation_host import DurablePreparationHost
    from app.services.preparation_client import validate_payload
    from nexaweave_execution.native_owned_binding import _manifest
    from nexaweave_execution.native_seed_contracts import validate_bridge_binding

    source = str(uuid4())
    options = dict(types=None, max_agents=2, seed=7, platforms=['twitter', 'reddit'],
                   max_rounds=2, simulation_requirement='Compare accounts', information_bridge=policy)
    plan = validate_payload('plan', dict(schema_version=2, operation_id=str(uuid4()),
                            source_revision=source, source_revisions=[source], options=options))
    assert plan['options'] == options and plan['options']['information_bridge'] is not policy
    root, factory, request, calls, original = prepared_binding(
        tmp_path, _POSTS, config_fields={'time_config': _CLOCK}, max_rounds=2)
    DurablePreparationHost._freeze_seed_bridge(root, plan['options'])
    request = replace(request, artifact_sha256=_manifest(root, tuple(original), 2 * 1024 * 1024))
    factory.validate(request)
    config = json.loads((root / 'simulation_config.json').read_bytes())
    assert config['information_bridge'] == policy
    assert config['event_config']['initial_posts'] == _POSTS and calls == []
    validate_bridge_binding(options, config)
    config['information_bridge']['seed_index'] = 0
    with pytest.raises(ValueError):
        validate_bridge_binding(options, config)
    del config['information_bridge']
    with pytest.raises(ValueError):
        validate_bridge_binding(options, config)


@pytest.mark.parametrize('change', [
    {'seed_index': True}, {'seed_index': -1}, {'seed_index': 1.0}, {'enabled': 1},
    {'source': 'other'}, {'transform': 'rewrite'}, {'distribution': 'destination_only'},
    {'delay_rounds': False}, {'delay_rounds': -1}, {'delay_rounds': 24},
    {'enabled': False}, {'extra': None},
])
def test_information_bridge_strict_policy(change):
    from nexaweave_execution.native_seed_contracts import information_bridge

    with pytest.raises(ValueError):
        information_bridge(dict(_POLICY, **change), ('twitter', 'reddit'))


def test_information_bridge_requires_one_paired_policy():
    from app.services.preparation_client import options

    valid = dict(types=None, max_agents=2, seed=7, platforms=['twitter', 'reddit'],
                 max_rounds=2, simulation_requirement='Compare accounts', information_bridge=_POLICY)
    assert options(valid, 1) == valid
    for change in ({'platforms': ['twitter']}, {'platforms': ['reddit', 'twitter']},
                   {'max_rounds': 1}, {'twitter_to_reddit_seed_index': 0},
                   {'twitter_to_reddit_seed_delay_rounds': 1}, {'reddit_checkpoint': {}},
                   {'information_bridge': None}, {'information_bridge': {}}):
        with pytest.raises(ValueError):
            options(dict(valid, **change), 2)


@pytest.mark.parametrize('change', [
    {'information_bridge': dict(_POLICY, seed_index=2)},
    {'time_config': dict(_CLOCK, minutes_per_round=60)},
    {'information_bridge': dict(_POLICY, enabled=False, delay_rounds=0),
     'time_config': dict(_CLOCK, minutes_per_round=61)},
    {'twitter_to_reddit_seed_index': 0},
])
def test_information_bridge_refuses_invalid_generated_controls_before_models(tmp_path, change):
    fields = {'information_bridge': _POLICY, 'time_config': _CLOCK, **change}
    root, factory, request, calls, original = prepared_binding(
        tmp_path, _POSTS, config_fields=fields, max_rounds=2)
    with pytest.raises(ValueError):
        factory.create_session(request)
    assert calls == [] and not (root / '.native_prepared_start_claim').exists()
    assert all((root / name).read_bytes() == data for name, data in original.items())


_LIVE = dict(enabled=True, direction='both', events=['CREATE_POST', 'QUOTE_POST'],
             actors=[0, 1], delay_rounds=1, max_per_round=8, max_hops=2, transform='summary')


@pytest.mark.parametrize('policy', [
    _LIVE,
    dict(_LIVE, enabled=False, direction='twitter_to_reddit', actors=None, transform='commentary'),
    dict(_LIVE, direction='reddit_to_twitter', events=['CREATE_COMMENT', 'REPOST'],
         actors=[1], transform='paraphrase'),
])
def test_dynamic_bridge_freezes_without_seed_posts(tmp_path, policy):
    from dataclasses import replace

    from app.services.durable_preparation_host import DurablePreparationHost
    from app.services.preparation_client import validate_payload
    from nexaweave_execution.dynamic_bridge_contract import validate_dynamic_bridge_binding
    from nexaweave_execution.native_owned_binding import _manifest
    from nexaweave_execution.native_seed_contracts import BRIDGE_FIELDS

    source = str(uuid4())
    options = dict(types=None, max_agents=2, seed=7, platforms=['twitter', 'reddit'],
                   max_rounds=2, simulation_requirement='Follow activity', dynamic_bridge=policy)
    plan = validate_payload('plan', dict(schema_version=2, operation_id=str(uuid4()),
                            source_revision=source, source_revisions=[source], options=options))
    root, factory, request, calls, original = prepared_binding(
        tmp_path, [], config_fields={'time_config': _CLOCK}, max_rounds=2)
    DurablePreparationHost._freeze_seed_bridge(root, plan['options'])
    config = json.loads((root / 'simulation_config.json').read_bytes())
    assert config['dynamic_bridge'] == policy and not set(BRIDGE_FIELDS).intersection(config)
    assert config['event_config']['initial_posts'] == []
    factory.validate(replace(request, artifact_sha256=_manifest(root, tuple(original), 2 * 1024 * 1024)))
    assert calls == []
    validate_dynamic_bridge_binding(options, config)
    config['dynamic_bridge']['enabled'] = not policy['enabled']
    with pytest.raises(ValueError):
        validate_dynamic_bridge_binding(options, config)
    del config['dynamic_bridge']
    with pytest.raises(ValueError):
        validate_dynamic_bridge_binding(options, config)


@pytest.mark.parametrize('change', [
    {'enabled': 1}, {'direction': 'all'}, {'events': []}, {'events': ['REPOST', 'CREATE_POST']},
    {'events': ['CREATE_POST', 'CREATE_POST']}, {'events': ['LIKE_POST']}, {'actors': []},
    {'actors': [False]}, {'actors': [1, 0]}, {'actors': [0, 0]}, {'actors': [-1]}, {'actors': [2]},
    {'delay_rounds': True}, {'delay_rounds': 0}, {'delay_rounds': 2},
    {'max_per_round': 9}, {'max_per_round': 0}, {'max_hops': False}, {'max_hops': 9},
    {'transform': 'rewrite'}, {'extra': None},
])
def test_dynamic_bridge_rejects_invalid_policy(change):
    from nexaweave_execution.dynamic_bridge_contract import dynamic_bridge

    with pytest.raises(ValueError):
        dynamic_bridge(dict(_LIVE, **change), ('twitter', 'reddit'), max_rounds=2, actor_count=2)


def test_dynamic_bridge_pins_selected_actors_and_excludes_seed_controls():
    from app.services.durable_preparation_host import DurablePreparationHost
    from app.services.preparation_client import PreparationError, options
    from nexaweave_execution.dynamic_bridge_contract import dynamic_bridge

    valid = dict(types=None, max_agents=2, seed=7, platforms=['twitter', 'reddit'],
                 max_rounds=2, simulation_requirement='Follow activity', dynamic_bridge=_LIVE)
    assert options(valid, 1) == valid
    detached = dynamic_bridge(_LIVE, valid['platforms'], max_rounds=2, actor_count=2)
    assert detached == _LIVE
    assert detached['actors'] is not _LIVE['actors'] and detached['events'] is not _LIVE['events']
    with pytest.raises(PreparationError) as error:
        DurablePreparationHost._check_selected_actors(valid, [object()])
    assert error.value.code == 'invalid_request'
    for change in ({'platforms': ['twitter']}, {'max_rounds': 1}, {'information_bridge': _POLICY},
                   {'twitter_to_reddit_seed_index': 0}, {'twitter_to_reddit_seed_delay_rounds': 1},
                   {'reddit_checkpoint': {}}, {'dynamic_bridge': None}):
        with pytest.raises(ValueError):
            options(dict(valid, **change), 2)


@pytest.mark.parametrize('change', [
    {'time_config': dict(_CLOCK, minutes_per_round=60)},
    {'time_config': dict(_CLOCK, total_simulation_hours=True)},
    {'agent_configs': [dict(agent_id=0)]},
    {'agent_configs': [dict(agent_id=False), dict(agent_id=1)]},
    {'information_bridge': _POLICY},
])
def test_dynamic_bridge_rechecks_generated_inputs_before_models(tmp_path, change):
    fields = {'dynamic_bridge': dict(_LIVE, enabled=False), 'time_config': _CLOCK, **change}
    root, factory, request, calls, original = prepared_binding(
        tmp_path, [], config_fields=fields, max_rounds=2)
    with pytest.raises(ValueError):
        factory.create_session(request)
    assert calls == [] and not (root / '.native_prepared_start_claim').exists()
    assert all((root / name).read_bytes() == data for name, data in original.items())


def test_paired_checkpoint_round_keeps_omission_distinct_from_explicit_one(tmp_path):
    from app.services.durable_preparation_host import DurablePreparationHost
    from app.services.preparation_client import digest, validate_payload
    from nexaweave_execution.paired_checkpoint_options import (
        paired_checkpoint_round, validate_paired_checkpoint_binding,
    )

    options = dict(types=None, max_agents=2, seed=7, platforms=['twitter', 'reddit'],
                   max_rounds=2, simulation_requirement='Resume together')
    request = dict(schema_version=1, source_revision=str(uuid4()), operation_id=str(uuid4()), options=options)
    assert validate_payload('plan', request) == request
    root, _, _, _, original = prepared_binding(tmp_path, [], config_fields={'time_config': _CLOCK}, max_rounds=2)
    DurablePreparationHost._freeze_seed_bridge(root, options)
    path = root / 'simulation_config.json'
    assert path.read_bytes() == original[path.name]
    config = json.loads(path.read_bytes())
    assert paired_checkpoint_round(config, 2) == 1 and 'paired_checkpoint_round' not in config
    explicit = dict(options, paired_checkpoint_round=1)
    assert digest(validate_payload('plan', dict(request, options=explicit))) != digest(request)
    with pytest.raises(ValueError):
        validate_paired_checkpoint_binding(explicit, config)
    DurablePreparationHost._freeze_seed_bridge(root, explicit)
    config = json.loads(path.read_bytes())
    assert config['paired_checkpoint_round'] == 1
    with pytest.raises(ValueError):
        validate_paired_checkpoint_binding(options, config)


@pytest.mark.parametrize('count,horizon,cut', [(2, 3, 2), (8, 24, 23)])
def test_paired_checkpoint_frozen_live_controls(tmp_path, count, horizon, cut):
    from dataclasses import replace

    from app.services.durable_preparation_host import DurablePreparationHost
    from app.services.preparation_client import validate_payload
    from nexaweave_execution.native_owned_binding import _manifest
    from nexaweave_execution.paired_checkpoint_options import validate_paired_checkpoint_binding

    source = str(uuid4())
    options = dict(types=None, max_agents=count, seed=7, platforms=['twitter', 'reddit'],
                   max_rounds=horizon, simulation_requirement='Resume live activity',
                   paired_checkpoint_round=cut, dynamic_bridge=_LIVE)
    plan = validate_payload('plan', dict(schema_version=2, operation_id=str(uuid4()),
                            source_revision=source, source_revisions=[source], options=options))
    actors = [dict(agent_id=i) for i in range(count)]
    clock = dict(total_simulation_hours=horizon, minutes_per_round=60)
    root, factory, native, calls, original = prepared_binding(
        tmp_path, _POSTS, actors, config_fields={'time_config': clock}, max_rounds=horizon)
    DurablePreparationHost._freeze_seed_bridge(root, plan['options'])
    config = json.loads((root / 'simulation_config.json').read_bytes())
    assert config['paired_checkpoint_round'] == cut and config['dynamic_bridge'] == _LIVE
    assert config['event_config']['initial_posts'] == _POSTS
    assert native.schema_version == 1 and 'paired_checkpoint_round' not in native.to_wire()
    factory.validate(replace(native, artifact_sha256=_manifest(root, tuple(original), 2 * 1024 * 1024)))
    assert calls == []
    for changed in (1, True, None):
        with pytest.raises(ValueError):
            validate_paired_checkpoint_binding(options, dict(config, paired_checkpoint_round=changed))


def test_paired_checkpoint_plan_refuses_invalid_cut_or_profile():
    from app.services.durable_preparation_host import DurablePreparationHost
    from app.services.preparation_client import PreparationError, options

    valid = dict(types=None, max_agents=2, seed=7, platforms=['twitter', 'reddit'],
                 max_rounds=3, simulation_requirement='Resume together', paired_checkpoint_round=2)
    for cut in (None, False, True, 0, -1, 2.0, '2', 3, 24):
        with pytest.raises(ValueError):
            options(dict(valid, paired_checkpoint_round=cut), 2)
    for changed in ({'platforms': ['twitter']}, {'platforms': ['reddit', 'twitter']},
                    {'max_agents': 1}, {'max_agents': 9}, {'max_rounds': 1},
                    {'twitter_to_reddit_seed_index': 0}, {'twitter_to_reddit_seed_delay_rounds': 1},
                    {'information_bridge': dict(_POLICY, enabled=False, delay_rounds=0)},
                    {'reddit_checkpoint': {}}, {'execution_controls': {}}):
        with pytest.raises(ValueError):
            options(dict(valid, **changed), 2)
    with pytest.raises(PreparationError) as error:
        DurablePreparationHost._check_selected_actors(valid, [object()])
    assert error.value.code == 'invalid_request'


@pytest.mark.parametrize('changed', [
    {'time_config': _CLOCK}, {'time_config': dict(_CLOCK, minutes_per_round=True)},
    {'time_config': dict(_CLOCK, total_simulation_hours=169)}, {'time_config': None},
    {'agent_configs': [dict(agent_id=0)]}, {'agent_configs': [dict(agent_id=i) for i in range(9)]},
    {'agent_configs': [dict(agent_id=False), dict(agent_id=1)]},
    {'agent_configs': [dict(agent_id=1), dict(agent_id=0)]},
    {'agent_configs': [dict(agent_id=0), dict(agent_id=2)]},
    {'execution_controls': {}}, {'paired_checkpoint_round': True},
])
def test_paired_checkpoint_refuses_invalid_generated_inputs_before_models(tmp_path, changed):
    fields = {'paired_checkpoint_round': 1, 'time_config': dict(_CLOCK, minutes_per_round=20), **changed}
    root, factory, request, calls, original = prepared_binding(tmp_path, [], config_fields=fields, max_rounds=3)
    with pytest.raises(ValueError):
        factory.create_session(request)
    assert calls == [] and not (root / '.native_prepared_start_claim').exists()
    assert all((root / name).read_bytes() == data for name, data in original.items())
