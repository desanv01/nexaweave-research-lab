"""Derive fresh controlled native inputs from one settled READY publication."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import csv
import io
from uuid import UUID, uuid5

from .native_recording_contracts import strict_json
from .preparation_client import (PreparationError, digest, encoded, integer, text, uuid_string,
                                 validate_payload, validate_receipt)


def _validate_specs(experiment_id, specs, population):
    try:
        uuid_string(experiment_id)
        if type(specs) is not list or not 2 <= len(specs) <= 16:
            raise ValueError
        for spec in specs:
            if type(spec) is not dict or set(spec) != {'actors', 'rounds', 'seed', 'model'}:
                raise ValueError
            integer(spec['actors'], 1, population)
            integer(spec['rounds'], 1, 24)
            integer(spec['seed'], 0, 4294967295)
            text(spec['model'], 128)
        return deepcopy(specs)
    except (ValueError, TypeError, KeyError):
        raise PreparationError('invalid_request') from None


def _project_controls(controls, count):
    # Restrict the existing activity table and directed topology. Never
    # substitute an actor or add a replacement edge to the surviving graph.
    controls['agent_activity'] = [a for a in controls['agent_activity'] if a['agent_id'] < count]
    for platform, edges in controls['initial_follows'].items():
        controls['initial_follows'][platform] = [
            e for e in edges if e['follower_agent_id'] < count and e['followee_agent_id'] < count]


def _variant(donor, experiment_id, ordinal, spec, check):
    from nexaweave_execution.preparation_contracts import validate_preparation_sources

    # Neither the settings nor a mutable display name identify a replicate.
    namespace = UUID(experiment_id)
    operation = uuid5(namespace, f'nexaweave:controlled-preparation:v1:{ordinal}')
    launch = uuid5(namespace, f'nexaweave:controlled-launch:v1:{ordinal}')
    public = deepcopy(donor.frozen['public'])
    public['operation_id'] = str(operation)
    count = spec['actors']
    public['actors'] = public['actors'][:count]
    options = public['options']
    options.update(max_agents=count, max_rounds=spec['rounds'], seed=spec['seed'])
    if 'execution_controls' in options:
        _project_controls(options['execution_controls'], count)
    request = validate_payload('plan', dict(donor.frozen['request'], operation_id=str(operation), options=options))
    identity = {k: v for k, v in public.items() if k != 'plan_sha256'}
    public['plan_sha256'] = digest(identity)
    # Keep the full immutable graph and sources, including the evidence for
    # nonparticipating entities. Only the simulation roster is restricted.
    frozen = dict(donor.frozen, public=public, request=request, plan_identity=identity)
    if public['schema_version'] == 2:
        validate_preparation_sources(frozen, check)
    variant = replace(donor, operation_id=operation, request_sha256=digest(request), frozen=frozen,
                      plan_sha256=public['plan_sha256'], receipt=None, model_calls_started=False,
                      attempt_id=None, budget_attempt_id=None)
    return variant, launch


def _project_file(variant, name, raw):
    from nexaweave_execution.native_seed_contracts import bridge_clock_rounds, validate_native_seed_plan

    public = variant.frozen['public']
    actors, options = public['actors'], public['options']
    count = len(actors)
    if name == 'twitter_profiles.csv':
        # Use the CSV parser's record boundaries so quotes and embedded
        # newlines survive without rewriting any retained loader field.
        stream = io.StringIO(raw.decode('utf-8'), newline='')
        reader = csv.reader(stream, strict=True)
        for _ in range(count + 1):
            if next(reader, None) is None:
                raise ValueError
        return stream.getvalue()[:stream.tell()].encode('utf-8')
    data = strict_json(raw)
    if name == 'reddit_profiles.json':
        from .native_reddit_profiles import validate_reddit_profile
        for index, actor in enumerate(actors):
            validate_reddit_profile(data[index], index, actor['name'])
        return raw if len(data) == count else encoded(data[:count])
    if name == 'source_grounding.json':
        retained = {actor['source_entity_uuid']: data[actor['source_entity_uuid']] for actor in actors}
        return raw if len(data) == count else encoded(retained)
    data['simulation_id'] = 'sim_' + variant.operation_id.hex
    if name == 'state.json':
        if data.get('current_round', 0) != 0:
            raise ValueError
        data['entities_count'] = data['profiles_count'] = count
        if 'entity_types' in data:
            labels = {label for actor in actors for label in actor['labels']}
            data['entity_types'] = [label for label in data['entity_types'] if label in labels]
        if 'preparation_id' in data:
            data['preparation_id'] = str(variant.operation_id)
    elif name == 'simulation_config.json':
        if (bridge_clock_rounds(data) < options['max_rounds']
                or data.get('simulation_requirement') != options['simulation_requirement']
                or ('execution_controls' in data) != ('execution_controls' in options)
                or {'seed', 'max_rounds'}.intersection(data)):
            raise ValueError
        data['agent_configs'] = data['agent_configs'][:count]
        for index, (agent, actor) in enumerate(zip(data['agent_configs'], actors, strict=True)):
            if (type(agent['agent_id']) is not int or agent['agent_id'] != index
                    or agent['entity_uuid'] != actor['source_entity_uuid']
                    or agent['entity_name'] != actor['name']):
                raise ValueError
        if 'execution_controls' in data:
            _project_controls(data['execution_controls'], count)
        # Never drop or reassign an initial post owned by an excluded actor.
        validate_native_seed_plan(data)
    else:
        raise ValueError
    return encoded(data)


def prepare(launch, donor, experiment_id, specs):
    """Return ordered v1 Plan declarations. No model calls, reservations or starts."""
    host = launch.preparation
    public = donor.frozen['public']
    options = public['options']
    specs = _validate_specs(experiment_id, specs, len(public['actors']))
    if (donor.state != 'ready' or donor.stage != 'ready' or donor.completed != 100
            or donor.receipt is None or donor.error_code is not None or donor.model_calls_started is not True
            or donor.attempt_id is None or donor.budget_attempt_id is None
            or launch.account_id is None or launch.account_id != host.account_id
            or donor.principal != host.principal or donor.display_graph_id != host.display_graph_id
            or public['scope'] != host.scope_dto or 'reddit_checkpoint' in options
            or digest(options) != digest(donor.frozen['request']['options'])):
        raise PreparationError('conflict')
    check = host._source_check()

    def authorize():
        check()
        scope, _, retained = host._owned_row(donor, expected_revision=donor.project_revision, check=check)
        if public['schema_version'] == 1 and (
                retained.name != public['source']['source_name']
                or retained.text_sha256 != public['source']['source_sha256']
                or retained.text != donor.frozen['source_text']):
            raise PreparationError('conflict')
        check()
        return scope

    try:
        scope = authorize()
        validate_receipt(donor.receipt, str(donor.operation_id), options['platforms'])
        validate_payload('plan', donor.frozen['request'])
        members = [_variant(donor, experiment_id, ordinal, spec, check)
                   for ordinal, spec in enumerate(specs, 1)]

        def publish(variant, *, replay):
            if variant is members[0][0] and authorize() != scope:
                raise PreparationError('conflict')
            receipt = host._publish_seed_alternate(
                donor, variant, replay=replay, check=check, project_file=_project_file)
            if variant is members[-1][0] and authorize() != scope:
                raise PreparationError('conflict')
            return receipt

        host.store.issue_controlled_variants(donor, launch.account_id, scope, experiment_id, specs, members, publish)
    except (KeyError, IndexError, TypeError, ValueError, csv.Error, OSError, RecursionError):
        raise PreparationError('conflict') from None
    return [dict(schema_version=1, launch_id=str(run_id),
                 preparation=dict(operation_id=str(row.operation_id), plan_sha256=row.plan_sha256))
            for row, run_id in members]
