"""SDK-free, finite completed-observations wire contract."""
from datetime import datetime
import hashlib
import json
from uuid import UUID, uuid5
from .preparation_client import encoded, digest, integer, sha, uuid_string
from .native_launch_client import validate_result as validate_launch, NativeLaunchError
from .native_observation_timing import EVENT_TIMING_VERSION, validate_event_timing

REQUEST_BYTES, RESULT_BYTES, ENVELOPE_OVERHEAD = 4096, 262144, 128
LOG_BYTES, LINE_BYTES, RECORDS, DEPTH = 8388608, 8192, 10000, 8
OUTPUT_BYTES, AGGREGATE_BYTES = 67108864, 268435456
REDDIT_OBSERVATION_VERSION = 4
PAIRED_OBSERVATION_VERSION = 5
REDDIT_TRACE_FILE = 'native.sqlite3'
REDDIT_TRACE_BYTES, REDDIT_TRACE_RECORDS = 4 * 1024 * 1024, 10
CODES = frozenset(('invalid_request not_found unauthorized origin_denied conflict tombstoned busy '
                  'result_too_large observations_unavailable evidence_invalid invalid_reply internal_error').split())
COUNT_KEYS = {'event_records', 'action_records', 'successful_action_records', 'failed_action_records'}
_STAGE_KEYS = {'schema_version', 'launch_id', 'launch_sha256', 'platform', 'record_index', 'record_sha256'}


class NativeObservationsError(RuntimeError):
    def __init__(self, code='invalid_request'):
        self.code = code if code in CODES else 'internal_error'
        super().__init__(self.code)


def validate_payload(value):
    try:
        if type(value) is not dict or set(value) != {'schema_version', 'launch_id', 'launch_sha256', 'platform', 'offset', 'limit'}:
            raise ValueError
        version = integer(value['schema_version'], 1, PAIRED_OBSERVATION_VERSION)
        uuid_string(value['launch_id']); sha(value['launch_sha256'])
        reddit = version == REDDIT_OBSERVATION_VERSION
        if (version not in (1, 2, 3, REDDIT_OBSERVATION_VERSION, PAIRED_OBSERVATION_VERSION)
                or type(value['platform']) is not str or value['platform'] not in {'twitter', 'reddit'}
                or (version in (2, 3) and value['platform'] != 'twitter') or (reddit and value['platform'] != 'reddit')):
            raise ValueError
        integer(value['offset'], 0, REDDIT_TRACE_RECORDS if reddit else RECORDS)
        integer(value['limit'], 1, 20)
        if len(encoded(value)) > REQUEST_BYTES:
            raise ValueError
        return json.loads(encoded(value))
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        raise NativeObservationsError('invalid_request') from None


def validate_stage_payload(value):
    try:
        if type(value) is not dict or set(value) != _STAGE_KEYS or value['platform'] != 'twitter':
            raise ValueError
        integer(value['schema_version'], 2, 2)
        integer(value['record_index'], 1, RECORDS - 2)
        uuid_string(value['launch_id'])
        sha(value['launch_sha256'])
        sha(value['record_sha256'])
        if len(encoded(value)) > REQUEST_BYTES:
            raise ValueError
        return json.loads(encoded(value))
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise NativeObservationsError('invalid_request') from None


def stage_scope(source_scope, launch_id):
    return dict(source_scope, layer='simulation', run_id=launch_id)


def stage_operation_id(launch_id, index):
    return uuid5(UUID(launch_id), f'mirofish:restored-twitter-action:v1:{index}')


def validate_stage_result(value, source_scope, payload):
    try:
        if type(value) is not dict or set(value) != _STAGE_KEYS | {
                'scope', 'operation_id', 'fingerprint', 'state', 'completion_barrier_open',
                'graph_ingestion_executed'}:
            raise ValueError
        if validate_stage_payload({key: value[key] for key in _STAGE_KEYS}) != payload:
            raise ValueError
        if (digest(value['scope']) != digest(stage_scope(source_scope, payload['launch_id']))
                or value['operation_id'] != str(stage_operation_id(payload['launch_id'], payload['record_index']))
                or value['state'] != 'pending' or value['completion_barrier_open'] is not False
                or value['graph_ingestion_executed'] is not False):
            raise ValueError
        sha(value['fingerprint'])
        body = encoded(value)
        if len(body) > RESULT_BYTES:
            raise ValueError
        return json.loads(body)
    except (NativeObservationsError, ValueError, TypeError, UnicodeError, RecursionError):
        raise NativeObservationsError('invalid_reply') from None


def launch_reference(payload):
    return {k: payload[k] for k in ('schema_version', 'launch_id', 'launch_sha256')}


def validate_dispatch_payload(value):
    try:
        if type(value) is not dict or set(value) != _STAGE_KEYS | {'expected_fingerprint'}:
            raise ValueError
        locator = validate_stage_payload({key: value[key] for key in _STAGE_KEYS})
        return dict(locator, expected_fingerprint=sha(value['expected_fingerprint']))
    except (ValueError, TypeError, KeyError):
        raise NativeObservationsError('invalid_request') from None


def validate_event_status_payload(value):
    if type(value) is dict and type(value.get('schema_version')) is int:
        version = value['schema_version']
        if version in (3, EVENT_TIMING_VERSION):
            if set(value) != _STAGE_KEYS:
                raise NativeObservationsError('invalid_request')
            locator = validate_stage_payload(dict(value, schema_version=2))
            return dict(locator, schema_version=version)
    return validate_dispatch_payload(value)


def _event_result_identity(value, source_scope, payload, extra, *, by_record=False):
    if type(value) is not dict or set(value) != set(payload) | {'scope', 'operation_id', 'state', 'receipt'} | extra:
        raise ValueError
    validate_selector = validate_event_status_payload if by_record else validate_dispatch_payload
    if validate_selector({key: value[key] for key in payload}) != payload:
        raise ValueError
    from nexaweave_knowledge.contracts import KnowledgeScope
    scope = KnowledgeScope.model_validate_json(encoded(stage_scope(source_scope, payload['launch_id'])))
    operation = stage_operation_id(payload['launch_id'], payload['record_index'])
    if (encoded(value['scope']) != encoded(scope.model_dump(mode='json'))
            or value['operation_id'] != str(operation)):
        raise ValueError
    evidence = uuid5(operation, 'mirofish:restored-twitter-action-evidence:v1')
    fingerprint = sha(value['fingerprint']) if by_record else payload['expected_fingerprint']
    return {'group_id': scope.group_id, 'episode_id': str(scope.episode_uuid(operation)),
            'fingerprint': fingerprint, 'evidence_ids': [str(evidence)]}


def validate_dispatch_result(value, source_scope, payload):
    try:
        expected = _event_result_identity(value, source_scope, payload, set())
        if value['state'] != 'completed' or value['receipt'] != expected:
            raise ValueError
        return json.loads(encoded(value))
    except (NativeObservationsError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        raise NativeObservationsError('invalid_reply') from None


def validate_event_status_result(value, source_scope, payload):
    try:
        timing_requested = payload['schema_version'] == EVENT_TIMING_VERSION
        by_record = payload['schema_version'] == 3 or timing_requested
        extra = {'attempt_id', 'completion_barrier_open'}
        if by_record:
            extra.add('fingerprint')
        if timing_requested:
            extra.add('timing')
        expected = _event_result_identity(value, source_scope, payload, extra, by_record=by_record)
        state = value['state']
        if type(state) is not str or state not in {'pending', 'running', 'uncertain', 'completed'}:
            raise ValueError
        if state == 'pending':
            if value['attempt_id'] is not None:
                raise ValueError
        else:
            uuid_string(value['attempt_id'])
        completed = state == 'completed'
        if value['completion_barrier_open'] is not completed or value['receipt'] != (expected if completed else None):
            raise ValueError
        if timing_requested:
            validate_event_timing(value['timing'], completed=completed)
        return json.loads(encoded(value))
    except (NativeObservationsError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        raise NativeObservationsError('invalid_reply') from None


def action_log_name(platform, *, restored=False):
    return 'actions.jsonl' if restored else platform + '/actions.jsonl'


def output_names(platforms, *, restored=False):
    if type(platforms) is not list or platforms not in [['twitter'], ['reddit'], ['twitter', 'reddit']]:
        raise ValueError
    if restored:
        if platforms != ['twitter']:
            raise ValueError
        # Keep the exact native restored receipt manifest order.
        return ['native.sqlite3', action_log_name('twitter', restored=True)]
    return [name for platform in platforms for name in (platform + '_simulation.db', action_log_name(platform))]


def validate_reddit_trace_record(record, index, total, seed):
    if type(record) is not dict or set(record) != {'index', 'trace_id', 'actor_id', 'action', 'simulated_at', 'data'}:
        raise ValueError
    actors = total - 2
    integer(record['index'], index, index)
    integer(record['trace_id'], index + 1, index + 1)
    actor = integer(record['actor_id'], 0, actors - 1)
    at = record['simulated_at']
    if type(at) is not str or len(at) != 19 or datetime.fromisoformat(at).isoformat(sep=' ') != at:
        raise ValueError
    data = record['data']
    action = 'sign_up' if index < actors else 'create_post' if index == actors else 'create_comment'
    if record['action'] != action or type(data) is not dict:
        raise ValueError
    if action == 'sign_up':
        if actor != index or data:
            raise ValueError
        return
    key = 'post_id' if action == 'create_post' else 'comment_id'
    if set(data) != {key, 'content'} or (action == 'create_comment' and actor != seed % actors):
        raise ValueError
    integer(data[key], 1, 1)
    content = data['content']
    if (type(content) is not str or not content.strip() or not 1 <= len(content.encode('utf-8')) <= 512
            or any(ord(char) < 32 or ord(char) == 127 for char in content)):
        raise ValueError


def _validate_reddit_page(value, graph_id, scope, payload, principal):
    if type(value) is not dict or set(value) != {'schema_version', 'launch', 'evidence', 'platform',
            'offset', 'limit', 'total_records', 'next_offset', 'records'}:
        raise ValueError
    if len(encoded(value)) > RESULT_BYTES:
        raise NativeObservationsError('result_too_large')
    integer(value['schema_version'], REDDIT_OBSERVATION_VERSION, REDDIT_OBSERVATION_VERSION)
    launch = validate_launch(value['launch'], graph_id, scope, launch_reference(payload), 'status')
    if (launch['state'] != 'completed' or launch['receipt'] is None or launch['cancel_requested']
            or launch['request']['principal'] != principal or launch['request']['platforms'] != ['reddit']
            or launch['checkpoint']['mode'] not in ('continue', 'fork')):
        raise ValueError
    evidence = value['evidence']
    if type(evidence) is not dict or set(evidence) != {'kind', 'file'} or evidence['kind'] != 'reddit_sqlite_trace_v1':
        raise ValueError
    file = evidence['file']
    if (type(file) is not dict or set(file) != {'name', 'sha256', 'size'} or file['name'] != REDDIT_TRACE_FILE
            or sha(file['sha256']) != launch['receipt']['evidence_sha256']):
        raise ValueError
    integer(file['size'], 512, REDDIT_TRACE_BYTES)
    for key in ('platform', 'offset', 'limit'):
        if type(value[key]) is not type(payload[key]) or value[key] != payload[key]:
            raise ValueError
    total = integer(value['total_records'], 4, REDDIT_TRACE_RECORDS)
    offset, limit = payload['offset'], payload['limit']
    end = min(total, offset + limit)
    records = value['records']
    if offset > total or type(records) is not list or len(records) != end - offset:
        raise ValueError
    if end < total:
        integer(value['next_offset'], end, end)
    elif value['next_offset'] is not None:
        raise ValueError
    for index, record in enumerate(records, offset):
        validate_reddit_trace_record(record, index, total, launch['checkpoint'].get('intervention', {}).get('actor_id', launch['request']['seed']))
    return json.loads(encoded(value))


def _bridge_view(view, request):
    """Constrain the derived projection as strictly as a raw observation page."""
    def check(obj, keys):
        if type(obj) is not dict or set(obj) != set(keys.split()):
            raise ValueError

    def positive(value):
        return integer(value, 1, 2**53 - 1)

    check(view, 'schema_version information_bridge destination_platform agent_id initial_availability '
                'provenance delivery eligible_from_round observed_exposure subsequent_actions initial_plan_sha256')
    sha(view['initial_plan_sha256'])
    integer(view['schema_version'], 1, 1)
    integer(view['agent_id'], 0, 499)
    policy = view['information_bridge']
    check(policy, 'source distribution seed_index enabled delay_rounds transform')
    source, dest = policy['source'], view['destination_platform']
    if (request['platforms'] != ['twitter', 'reddit'] or {source, dest} != {'twitter', 'reddit'}
            or policy['distribution'] not in ('shared', 'source_only')
            or policy['transform'] not in ('verbatim', 'quote') or type(policy['enabled']) is not bool
            or (view['observed_exposure'] is not None and view['delivery']['delivered'] is not True)):
        raise ValueError
    integer(policy['seed_index'], 0, 2**53 - 2)
    delay = policy['delay_rounds']
    integer(delay, 0, request['max_rounds'] - 1 if policy['enabled'] else 0)
    check(view['initial_availability'], 'twitter reddit')
    for platform in (source, dest):
        item = view['initial_availability'][platform]
        check(item, 'available post_id record_index')
        if item['available'] is not (platform == source or policy['distribution'] == 'shared'):
            raise ValueError
        if item['available']:
            positive(item['post_id'])
            integer(item['record_index'], 0, RECORDS - 1)
        elif item['post_id'] is not None or item['record_index'] is not None:
            raise ValueError
    delivery, link, later = view['delivery'], view['provenance'], view['subsequent_actions']
    check(delivery, 'scheduled_round delivered round record_index')
    scheduled = (delay + 1 if delay else 0) if policy['enabled'] else None
    if delivery['scheduled_round'] != scheduled or type(delivery['scheduled_round']) is not type(scheduled):
        raise ValueError
    if delivery['delivered'] is not True:
        if (delivery['delivered'] is not (None if policy['enabled'] else False)
                or any(x is not None for x in (delivery['round'], delivery['record_index'],
                                                link, later, view['eligible_from_round']))):
            raise ValueError
        return
    if not policy['enabled']:
        raise ValueError
    integer(delivery['round'], scheduled, scheduled)
    integer(delivery['record_index'], 0, RECORDS - 1)
    integer(view['eligible_from_round'], max(scheduled, 1), max(scheduled, 1))
    exposure = view['observed_exposure']
    if exposure is not None:
        check(exposure, 'refreshes appearances first')
        integer(exposure['refreshes'], 1, RECORDS)
        integer(exposure['appearances'], 0, exposure['refreshes'])
        first = exposure['first']
        if (first is None) != (exposure['appearances'] == 0):
            raise ValueError
        if first is not None:
            check(first, 'agent_id round trace_id record_index')
            integer(first['agent_id'], 0, 499)
            integer(first['round'], view['eligible_from_round'], request['max_rounds'])
            integer(first['trace_id'], link[dest + '_trace_id'] + 1, 2**53 - 1)
            integer(first['record_index'], delivery['record_index'] + 1, RECORDS - 1)
    check(link, 'source_ordinal source_platform destination_platform transformation '
                'twitter_post_id reddit_post_id twitter_trace_id reddit_trace_id')
    integer(link['source_ordinal'], policy['seed_index'], policy['seed_index'])
    for platform in (source, dest):
        positive(link[platform + '_post_id'])
        positive(link[platform + '_trace_id'])
    initial = view['initial_availability'][dest]
    if (link['source_platform'] != source or link['destination_platform'] != dest
            or link['transformation'] != policy['transform']
            or link[source + '_post_id'] != view['initial_availability'][source]['post_id']
            or (initial['available'] and (initial['post_id'] >= link[dest + '_post_id']
                                          or initial['record_index'] >= delivery['record_index']))):
        raise ValueError
    check(later, 'count by_type first')
    counts, first = later['by_type'], later['first']
    if type(counts) is not dict or set(counts) - {'LIKE_POST', 'DISLIKE_POST', 'CREATE_COMMENT', 'REPOST', 'QUOTE_POST'}:
        raise ValueError
    for count in counts.values():
        integer(count, 1, RECORDS)
    integer(later['count'], 0, RECORDS)
    if later['count'] != sum(counts.values()) or (first is None) != (not counts):
        raise ValueError
    if first is not None:
        check(first, 'record_index round agent_id action_type')
        if first['action_type'] not in counts:
            raise ValueError
        integer(first['agent_id'], 0, 499)
        integer(first['record_index'], delivery['record_index'] + 1, RECORDS - 1)
        integer(first['round'], view['eligible_from_round'], request['max_rounds'])


def validate_result(value, graph_id, scope, payload, principal):
    """Validate injected replies too; never allow facade injection to bypass wire limits."""
    try:
        if payload['schema_version'] == REDDIT_OBSERVATION_VERSION:
            return _validate_reddit_page(value, graph_id, scope, payload, principal)
        if type(value) is not dict or set(value) - {'bridge_evidence', 'propagation'} != {'schema_version', 'launch', 'manifest', 'platform', 'offset', 'limit',
                'total_records', 'next_offset', 'counts', 'records'}:
            raise ValueError
        if len(encoded(value)) > RESULT_BYTES:
            raise NativeObservationsError('result_too_large')
        version = integer(value['schema_version'], 1, PAIRED_OBSERVATION_VERSION)
        if (version not in (1, 2, 3, PAIRED_OBSERVATION_VERSION)
                or version != integer(payload['schema_version'], 1, PAIRED_OBSERVATION_VERSION)):
            raise ValueError
        launch = validate_launch(value['launch'], graph_id, scope, launch_reference(payload), 'status')
        if launch['state'] != 'completed' or launch['receipt'] is None or launch['request']['principal'] != principal:
            raise ValueError
        platforms = launch['request']['platforms']
        restored = version in (2, 3)
        if 'propagation' in value:
            if version not in (1, PAIRED_OBSERVATION_VERSION) or 'bridge_evidence' in value:
                raise ValueError
            from .native_propagation_evidence import validate_propagation_view
            projection = value['propagation']
            if type(projection) is not dict:
                raise ValueError
            sha(projection['initial_plan_sha256'])
            validate_propagation_view({key: item for key, item in projection.items()
                                       if key != 'initial_plan_sha256'}, launch['request']['max_rounds'])
        if 'bridge_evidence' in value:
            if version != 1:
                raise ValueError
            _bridge_view(value['bridge_evidence'], launch['request'])
        if (payload['platform'] not in platforms
                or (version in (2, 3, PAIRED_OBSERVATION_VERSION)
                    and (launch['checkpoint']['mode'] not in ('continue', 'fork') or launch['cancel_requested']))):
            raise ValueError
        manifest = value['manifest']
        if type(manifest) is not dict or set(manifest) != {'schema_version', 'files'}:
            raise ValueError
        integer(manifest['schema_version'], 1, 1)
        names = output_names(platforms, restored=restored)
        logs = {action_log_name(platform, restored=restored) for platform in platforms}
        if type(manifest['files']) is not list or len(manifest['files']) != len(names):
            raise ValueError
        for file, name in zip(manifest['files'], names):
            if type(file) is not dict or set(file) != {'name', 'sha256', 'size'} or file['name'] != name:
                raise ValueError
            sha(file['sha256'])
            integer(file['size'], 1 if restored else 0, LOG_BYTES if name in logs else OUTPUT_BYTES)
        if sum(file['size'] for file in manifest['files']) > AGGREGATE_BYTES or digest(manifest) != launch['receipt']['evidence_sha256']:
            raise ValueError
        for key in ('platform', 'offset', 'limit'):
            if type(value[key]) is not type(payload[key]) or value[key] != payload[key]:
                raise ValueError
        total = integer(value['total_records'], 0, RECORDS)
        offset, limit = payload['offset'], payload['limit']
        if offset > total or type(value['records']) is not list or len(value['records']) != min(limit, total - offset):
            raise ValueError
        next_offset = offset + len(value['records'])
        if next_offset < total:
            integer(value['next_offset'], 0, RECORDS)
            if value['next_offset'] != next_offset:
                raise ValueError
        elif value['next_offset'] is not None:
            raise ValueError
        counts = value['counts']
        if type(counts) is not dict or set(counts) != COUNT_KEYS:
            raise ValueError
        for count in counts.values():
            integer(count, 0, total)
        if counts['successful_action_records'] + counts['failed_action_records'] > counts['action_records']:
            raise ValueError
        from .native_observation_reader import parse_record
        page_counts = dict.fromkeys(COUNT_KEYS, 0)
        for index, record in enumerate(value['records'], offset):
            if type(record) is not dict or set(record) != {'index', 'record_sha256', 'raw_json'}:
                raise ValueError
            integer(record['index'], offset, RECORDS)
            if (record['index'] != index or type(record['raw_json']) is not str
                    or '\n' in record['raw_json'] or '\r' in record['raw_json']):
                raise ValueError
            raw = record['raw_json'].encode('utf-8')
            if len(raw) > LINE_BYTES or sha(record['record_sha256']) != hashlib.sha256(raw).hexdigest():
                raise ValueError
            _, observed = parse_record(raw)
            for key in COUNT_KEYS:
                page_counts[key] += observed[key]
        selected_log = action_log_name(payload['platform'], restored=restored)
        selected_file = next(file for file in manifest['files'] if file['name'] == selected_log)
        minimum = (3 * total - 1 if total else 0) + sum(len(record['raw_json'].encode('utf-8')) - 2 for record in value['records'])
        if selected_file['size'] < minimum or total == 0 and selected_file['size'] != 0:
            raise ValueError
        if any(page_counts[k] > counts[k] for k in COUNT_KEYS):
            raise ValueError
        unseen_records = total - len(value['records'])
        if any(counts[k] - page_counts[k] > unseen_records for k in COUNT_KEYS):
            raise ValueError
        if offset == 0 and len(value['records']) == total and page_counts != counts:
            raise ValueError
        return json.loads(encoded(value))
    except NativeObservationsError as error:
        if error.code == 'result_too_large':
            raise
        raise NativeObservationsError('invalid_reply') from None
    except (NativeLaunchError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        raise NativeObservationsError('invalid_reply') from None
