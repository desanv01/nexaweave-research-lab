"""Verify source bindings, receipts and sealed traces using archive bytes only."""
from collections import Counter, defaultdict
import csv
from datetime import datetime, timezone
import io
import json
from types import SimpleNamespace
from uuid import NAMESPACE_URL, UUID, uuid5

from . import portable_history_rows as db
from .portable_history_files import checksum, decode, prepared_rows, require, verify_native
from .preparation_client import digest, validate_payload


def _prepared_files(row, files):
    from nexaweave_execution.dynamic_bridge_contract import validate_dynamic_bridge_binding
    from nexaweave_execution.native_seed_contracts import validate_bridge_binding
    from nexaweave_execution.paired_checkpoint_options import validate_paired_checkpoint_binding
    from .feed_policy import validate
    from .native_reddit_preparation import validate_reddit_checkpoint_config

    public = row['frozen']['public']
    opts = public['options']
    config = decode(files['simulation_config.json'])
    state = decode(files['state.json'])
    grounding = decode(files['source_grounding.json'])
    for record in (state, config):
        require(record['simulation_id'] == row['receipt']['simulation_id']
                and record['project_id'] == row['project_id'] and record['graph_id'] == row['display_graph_id'])
    for validate_options in (validate, validate_dynamic_bridge_binding, validate_bridge_binding,
                             validate_paired_checkpoint_binding):
        validate_options(opts, config)
    validate_reddit_checkpoint_config(config, opts)
    ids = [actor['source_entity_uuid'] for actor in public['actors']]
    names = [actor['name'] for actor in public['actors']]
    require(state['status'] == 'ready' and state['profiles_count'] == state['entities_count'] == len(ids)
            and state['profiles_generated'] is True and state['config_generated'] is True
            and [p for p in ('twitter', 'reddit') if state.get('enable_' + p) is True] == opts['platforms']
            and [a['entity_uuid'] for a in config['agent_configs']] == ids
            and [a['agent_id'] for a in config['agent_configs']] == list(range(len(ids)))
            and set(grounding) == set(ids))
    graph = row['frozen']['graph']
    nodes = {node['uuid']: node for node in graph['nodes']}
    for key in ids:
        node = nodes[key]
        facts = [dict(edge_uuid=edge['uuid'], fact=edge['fact'], episode_ids=edge['episodes'],
                      evidence_ids=edge['evidence_ids']) for edge in graph['edges']
                 if key in (edge['source_node_uuid'], edge['target_node_uuid'])]
        require(grounding[key] == dict(source_entity_uuid=key, labels=node['labels'], summary=node['summary'],
                                       attributes=node['attributes'], episode_ids=node['episodes'],
                                       evidence_ids=node['evidence_ids'], facts=facts))
    for platform in opts['platforms']:
        if platform == 'twitter':
            reader = csv.DictReader(io.StringIO(files['twitter_profiles.csv'].decode(), newline=''), strict=True)
            require(reader.fieldnames == ['user_id', 'name', 'username', 'user_char', 'description'])
            profiles = list(reader)
        else:
            profiles = decode(files['reddit_profiles.json'])
        require([p['name'] for p in profiles] == names
                and [str(p['user_id']) for p in profiles] == [str(i) for i in range(len(ids))]
                and all(p['username'].strip() for p in profiles)
                and len({p['username'] for p in profiles}) == len(ids))


def preparations(history, archives, documents):
    for row in prepared_rows(history):
        frozen = row['frozen']
        public = frozen['public']
        validate_payload('plan', frozen['request'])
        require((row['state'] == 'ready') == (row['receipt'] is not None)
                and type(public['schema_version']) is int and public['schema_version'] in (1, 2)
                and public['operation_id'] == row['operation_id']
                and public['project_revision'] == row['project_revision']
                and public['display_graph_id'] == row['display_graph_id']
                and public['scope']['project_id'] == row['project_id']
                and frozen['plan_identity'] == {k: v for k, v in public.items() if k != 'plan_sha256'}
                and row['plan_sha256'] == public['plan_sha256'] == digest(frozen['plan_identity'])
                and row['request_sha256'] == digest(frozen['request'])
                and public['projection_sha256'] == digest(frozen['graph']))
        if public['schema_version'] == 2:
            from nexaweave_execution.preparation_contracts import validate_preparation_sources
            validate_preparation_sources(frozen)
            sources = frozen['sources']
        else:
            require(set(frozen) == {'request', 'graph', 'source_text', 'public', 'plan_identity'}
                    and frozen['request']['source_revision'] == public['source']['source_revision']
                    and frozen['request']['operation_id'] == row['operation_id']
                    and frozen['request']['options'] == public['options']
                    and checksum(frozen['source_text'].encode()) == public['source']['source_sha256'])
            sources = [dict(public['source'], text=frozen['source_text'])]
        if documents is not None:
            for source in sources:
                doc = documents[source['source_revision']]
                require(doc['text_sha256'] == source['source_sha256'] and doc['name'] == source['source_name'])
                if 'text' in source:
                    require(doc['text'] == source['text'])
                else:
                    require(all(doc[k] == source[k] for k in ('byte_length', 'codepoint_length')))
                passages = {p['evidence_id']: p for p in doc['passages']}
                for passage in source.get('passages', []):
                    require(passages[passage['evidence_id']] == passage)
        if row['state'] == 'ready':
            _prepared_files(row, archives['preparation', row['operation_id']])


def _launch(row, index, archives):
    from nexaweave_execution.native_launch_contracts import validate_identity, validate_declaration
    from nexaweave_execution.native_run_contracts import NativeRunRequest, NativeRunReceipt
    frozen = row['frozen']
    identity = validate_identity(frozen['identity'])
    declaration = validate_declaration(frozen['declaration'])
    request = identity['request']
    key = row['run_id']
    prep = index[db.PREP][row['preparation_id']]
    public = prep['frozen']['public']
    require(digest(identity) == row['launch_sha256'] and digest(declaration) == row['request_sha256']
            and declaration['launch_id'] == key == request['run_id']
            and declaration['schema_version'] == identity['schema_version']
            and declaration['preparation'] == {k: identity['preparation'][k] for k in ('operation_id', 'plan_sha256')}
            and request['principal'] == row['principal'] and request['project_id'] == row['project_id']
            and request['project_revision'] == row['project_revision'] == prep['project_revision']
            and request['simulation_id'] == row['simulation_id'] == prep['receipt']['simulation_id']
            and request['artifact_sha256'] == prep['receipt']['artifact_sha256']
            and request.get('source_run_id') == row['source_run_id']
            and request.get('intervention') == row['intervention']
            and identity['preparation']['operation_id'] == prep['operation_id']
            and identity['preparation']['plan_sha256'] == prep['plan_sha256']
            and identity['scope'] == public['scope'] and identity['display_graph_id'] == prep['display_graph_id']
            and identity.get('checkpoint') == declaration.get('checkpoint'))
    if row['source_run_id']:
        parent = index[db.LAUNCH][row['source_run_id']]
        require(parent['preparation_id'] == prep['operation_id'] and parent['state'] == 'completed'
                and parent['frozen']['identity']['checkpoint'] == {'mode': 'capture'}
                and parent['receipt']['evidence_sha256'] == request['checkpoint_sha256'])
    fingerprint = NativeRunRequest.from_wire(request).fingerprint
    run = index[db.RUN].get(key)
    if run:
        require(run['request_fingerprint'] == fingerprint and all(run[k] == request.get(k) for k in (
            'principal', 'project_id', 'project_revision', 'simulation_id', 'artifact_sha256', 'runtime_sha256',
            'platforms', 'seed', 'max_rounds', 'source_run_id', 'checkpoint_sha256', 'intervention')))
    if row['receipt']:
        receipt = NativeRunReceipt.from_wire(row['receipt'])
        require(run and run['receipt'] == row['receipt'] and receipt.request_fingerprint == fingerprint
                and str(receipt.run_id) == key and str(receipt.instance_id) == run['child_instance_id']
                and str(receipt.attempt_id) == run['attempt_id'] and receipt.outcome == row['state'] == run['state'])
    if row['state'] == 'completed':
        require(row['receipt'] and not row['cancel_requested'] and not run['cancel_requested'])
        verify_native(row, archives['native', key])
        if identity['schema_version'] == 5 and identity['checkpoint']['mode'] == 'capture':
            cut = decode(archives['native', key]['manifest.json'])
            require(cut['anchors']['graph_id'] == identity['display_graph_id']
                    and cut['anchors'].get('dynamic_bridge') == public['options'].get('dynamic_bridge')
                    and cut['completed_round'] <= public['options'].get('paired_checkpoint_round', 1))


def _journals(history, index, projections=None):
    from nexaweave_knowledge.activity_graph import Origin, digest as event_digest, projection
    from nexaweave_knowledge.contracts import KnowledgeScope, Layer
    journals, offsets = defaultdict(list), Counter()
    origins = {}
    for row in sorted(history[db.EVENT], key=lambda r: (r['run_id'], r['seq'])):
        run = index[db.RUN][row['run_id']]
        if row['run_id'] not in origins:
            launch = index[db.LAUNCH][row['run_id']]
            identity = launch['frozen']['identity']
            source = KnowledgeScope.model_validate_json(json.dumps(identity['scope']))
            producer = run['source_run_id'] or run['run_id']
            branch = (uuid5(NAMESPACE_URL, 'mirofish:native-checkpoint:v1:' + producer)
                      if 'checkpoint' in identity else None)
            scope = source.model_copy(update=dict(layer=Layer.simulation, run_id=UUID(run['run_id']), branch_id=branch))
            origins[row['run_id']] = Origin(scope, run['project_revision'], run['request_fingerprint'],
                    launch['launch_sha256'], identity['preparation']['plan_sha256'], run['artifact_sha256'],
                    run['runtime_sha256'], run['source_run_id'], run['checkpoint_sha256'])
        origin = origins[row['run_id']]
        payload = row['payload']
        journal = journals[row['run_id']]
        lane = row['run_id'], row['platform']
        require(row['seq'] == len(journal) + 1 and row['platform_index'] == offsets[lane]
                and payload['platform'] == row['platform'] and row['platform'] in run['platforms']
                and payload['native_id'] == row['native_id'] and event_digest(payload) == row['sha256']
                and row['attempt_id'] == run['attempt_id'] and row['instance_id'] == run['child_instance_id']
                and row['graph_state'] in ('pending', 'blocked', 'verified')
                and (row['graph_state'] == 'verified') == (row['graph_sha256'] is not None))
        offsets[lane] += 1
        stamp = datetime.fromisoformat(row['recorded_at']).astimezone(timezone.utc).isoformat(timespec='microseconds')
        journal.append(dict(payload, event_id=row['event_id'], seq=row['seq'], recorded_at=stamp,
                            platform_index=row['platform_index'], sha256=row['sha256'],
                            graph_state=row['graph_state']))
        require(row['group_id'] == origin.scope.group_id
                and str(origin.operation(row['platform'], row['seq'])) == row['event_id']
                and origin.fingerprint(journal[-1], row['attempt_id'], row['instance_id']) == row['fingerprint'])
        if row['graph_state'] == 'verified':
            require(row['graph_attempt'])
            projected = projection(origin, journal[-1], row['fingerprint'], UUID(row['graph_attempt']))
            require(row['graph_sha256'] == projected.checksum)
            if projections is not None:
                projections.setdefault(row['group_id'], []).append(projected)
    return journals


def _lanes(row, files, seal):
    from .experiment_recording import _counts, _log, _ordered, _reddit
    from nexaweave_execution.native_run_contracts import NativeRunRequest

    identity = row['frozen']['identity']
    version = identity['schema_version']
    capture = seal['mode'] == 'capture'
    lanes = {}
    for platform in identity['request']['platforms']:
        db_name = 'native.sqlite3' if version in (2, 3, 4) else (
            platform + '.sqlite3' if capture else platform + '_simulation.db')
        inventory = seal['inventory'][platform]
        require(checksum(files[db_name]) == inventory['database_sha256'])
        if version == 4:
            context = SimpleNamespace(request=NativeRunRequest.from_wire(identity['request']))
            lane = _reddit(files[db_name], context, capture)
        else:
            log_name = 'actions.jsonl' if version in (2, 3) else (
                platform + '.jsonl' if capture else platform + '/actions.jsonl')
            require(checksum(files[log_name]) == inventory['log_sha256'])
            boundary = 'round_end' if capture or version in (2, 3) else 'simulation_end'
            lane = _log(platform, files[log_name], set(), boundary=boundary)
        require(_counts(lane) == seal['counts'][platform])
        lanes[platform] = lane
    ordered = _ordered(lanes, version == 5)
    require(digest(ordered) == seal['event_sha256'])
    return lanes, ordered


def native(history, index, archives, replay_id=None):
    for row in history[db.LAUNCH]:
        _launch(row, index, archives)
    journals = _journals(history, index) if history[db.EVENT] else {}
    replay, snapshots = None, {}
    needed = {slot['launch_id'] for saved in history[db.SNAPSHOT] for slot in saved['snapshot']['plan']['members']
              if slot['state'] == 'completed'}
    # Retain only hashes of producer records for the prefix checks.
    parents = {}
    for row in sorted(history[db.SEAL], key=lambda r: bool(r['manifest']['parent_revision'])):
        key = row['run_id']
        run, launch = index[db.RUN][key], index[db.LAUNCH][key]
        manifest = row['manifest']
        journal = journals.get(key, [])
        require(row['revision'] == digest(manifest) and manifest['version'] == 1
                and manifest['launch_id'] == key and manifest['launch_sha256'] == launch['launch_sha256']
                and manifest['mode'] == launch['frozen']['identity'].get('checkpoint', {}).get('mode', 'ordinary')
                and manifest['request_sha256'] == run['request_fingerprint']
                and manifest['native_sha256'] == run['receipt']['evidence_sha256']
                and manifest['attempt_id'] == run['attempt_id'] and manifest['instance_id'] == run['child_instance_id']
                and all(manifest[k] == run[k] for k in ('artifact_sha256', 'runtime_sha256', 'project_revision'))
                and manifest['journal_count'] == len(journal) and manifest['journal_sha256'] == digest([
                    {k: v for k, v in event.items() if k != 'graph_state'} for event in journal]))
        lanes, ordered = _lanes(launch, archives['native', key], manifest)
        if run['source_run_id']:
            parent = index[db.SEAL][run['source_run_id']]
            require(parent['revision'] == manifest['parent_revision'] and parent['manifest']['cut'] == manifest['cut'])
            for platform, lane in lanes.items():
                prefix = parents[run['source_run_id']][platform]
                require(len(prefix) == manifest['prefix_records'][platform]
                        and prefix == [v['sha256'] for v in lane[:len(prefix)]])
        else:
            require(manifest['parent_revision'] is None)
            if manifest['mode'] == 'capture':
                parents[key] = {p: [v['sha256'] for v in lane] for p, lane in lanes.items()}
        if replay_id == key:
            replay = dict(run_id=key, revision=row['revision'], events=ordered, journal=journal)
        if key in needed:
            identity = launch['frozen']['identity']
            snapshots[key] = dict(launch_id=key, revision=row['revision'], manifest=manifest,
                                  parent_id=run['source_run_id'], ceiling_microusd=identity['ceiling_microusd'],
                                  _scope=identity['scope'], _lanes=lanes, _events=ordered, _journal=journal)
    for pair in history[db.PAIR]:
        result = pair['result']
        require(result['digest'] == pair['digest'] == digest({k: v for k, v in result.items() if k != 'digest'})
                and pair['control_revision'] == index[db.SEAL][result['control_id']]['revision']
                and pair['fork_revision'] == index[db.SEAL][result['fork_id']]['revision'])
        for source in result['sources']:
            seal = index[db.SEAL][source['launch_id']]
            require(seal['revision'] == source['revision'] and seal['manifest'] == source['manifest'])
    return replay, snapshots
