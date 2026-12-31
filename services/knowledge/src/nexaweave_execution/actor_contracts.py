"""Validation of the private actor journal. Authorization stays with the host."""
from datetime import datetime
from hashlib import sha256

from .preparation_contracts import canonical, digest, identifier, sha


class ActorError(RuntimeError):
    def __init__(self, code='conflict'):
        self.code = code
        super().__init__(code)


ACTIVE = ('queued', 'running')
TERMINAL = ('completed', 'partial', 'cancelled', 'uncertain', 'failed')
SPEAKER = ('platform', 'agent_id', 'entity_id', 'name')
STAGES = ('claimed', 'context_verified', 'request_admitted', 'reply_received', 'trace_verified')


def require(condition, code='conflict'):
    if not condition:
        raise ActorError(code)


def uuid_string(value):
    try:
        require(type(value) is str)
        return identifier(value)
    except ValueError:
        raise ActorError() from None


def checksum(value):
    try:
        return sha(value)
    except ValueError:
        raise ActorError() from None


def text(value, maximum):
    require(type(value) is str and 0 < len(value) <= maximum and value.strip() and '\0' not in value)
    try:
        value.encode('utf-8')
    except UnicodeError:
        raise ActorError() from None


def bounded_object(value, maximum):
    require(type(value) is dict and value)
    try:
        require(len(canonical(value)) <= maximum)
    except (TypeError, ValueError, RecursionError):
        raise ActorError() from None


def owner(principal, scope):
    text(principal, 128)
    bounded_object(scope, 16384)
    return principal, digest(scope)


def validate_plan(plan):
    bounded_object(plan, 512 * 1024)
    uuid_string(plan.get('operation_id'))
    if 'grant_revision' in plan:
        checksum(plan['grant_revision'])
    if 'repeat_of' in plan:
        previous = plan['repeat_of']
        require(type(previous) is dict and set(previous) == {'operation_id', 'plan_sha256'})
        require(str(uuid_string(previous['operation_id'])) != plan['operation_id'])
        checksum(previous['plan_sha256'])
    require(plan.get('mode') in ('live', 'restored'))
    source = plan.get('source')
    require(type(source) is dict and type(source.get('schema_version')) is int
            and 1 <= source['schema_version'] <= 5)
    uuid_string(source.get('launch_id'))
    checksum(source.get('launch_sha256'))
    for checkpoint in (source.get('checkpoint_sha256'), plan.get('checkpoint_sha256')):
        if checkpoint is not None:
            checksum(checkpoint)
    checksum(plan.get('context_sha256'))
    require(plan.get('language') in ('en', 'zh', 'ms'))
    text(plan.get('model'), 256)
    for key in ('round', 'ceiling_microusd'):
        require(type(plan.get(key)) is int and 0 <= plan[key] <= 2**63 - 1)

    kind = plan.get('kind')
    require(kind in ('survey', 'interview', 'batch'))
    recipients, questions = plan.get('recipients'), plan.get('questions')
    require(type(recipients) is list and 1 <= len(recipients) <= 1000)
    require(type(questions) is list and questions)
    if kind == 'interview':
        require(len(recipients) == len(questions) == 1)
    elif kind == 'batch':
        require(len(questions) in (1, len(recipients)))
    else:
        require(len(questions) <= 10)
    for question in questions:
        text(question, 400)

    accounts, entities = set(), set()
    for recipient in recipients:
        require(type(recipient) is dict)
        platform = recipient.get('platform')
        require(platform in ('twitter', 'reddit'))
        agent = recipient.get('agent_id')
        require(type(agent) is int and 0 <= agent < 500)
        entity = uuid_string(recipient.get('entity_id'))
        text(recipient.get('name'), 256)
        require((platform, agent) not in accounts and (platform, entity) not in entities)
        accounts.add((platform, agent))
        entities.add((platform, entity))

    key = plan.get('conversation_key')
    if key is not None:
        require(kind == 'interview')
        checksum(key)
    if plan.get('predecessor_sha256') is not None:
        require(key is not None)
        checksum(plan['predecessor_sha256'])


def validate_outcome(plan, index, command, outcome):
    bounded_object(outcome, 65536)
    recipient = plan['recipients'][index]
    require(type(outcome.get('agent_id')) is int
            and all(outcome.get(k) == recipient[k] for k in SPEAKER))
    require({'answer', 'at', 'coverage', 'trace_sha256', 'reason'} <= outcome.keys())
    if 'command_id' in outcome:
        require(outcome['command_id'] == command)
    if outcome.get('call_id') is not None:
        uuid_string(outcome['call_id'])
    state = outcome.get('state')
    if 'progress' in outcome:
        progress = outcome['progress']
        require(command is not None and type(progress) is list and 0 < len(progress) <= len(STAGES))
        for expected, entry in zip(STAGES, progress):
            require(type(entry) is dict and set(entry) == {'stage', 'at'} and entry['stage'] == expected)
            text(entry['at'], 64)
            require(datetime.fromisoformat(entry['at']).utcoffset() is not None)
    if 'provisional' in outcome:
        require(outcome['provisional'] is True and state == 'uncertain' and 'progress' in outcome)
    if 'predispatch' in outcome:
        require(outcome['predispatch'] is True and command is not None and 'progress' in outcome
                and outcome['progress'][-1]['stage'] in ('claimed', 'context_verified')
                and outcome.get('call_id') is None and (state, outcome.get('reason')) in {
                    ('unavailable', 'not_dispatched'), ('cancelled', 'cancelled_before_send')})
    require(state in ('answered', 'declined', 'missing', 'uncertain', 'cancelled', 'unavailable'))
    if command is None:
        require(state in ('cancelled', 'unavailable') and outcome.get('call_id') is None)
    if state in ('answered', 'declined'):
        checksum(outcome['trace_sha256'])
        text(outcome['at'], 64)
        try:
            require(datetime.fromisoformat(outcome['at']).utcoffset() is not None)
        except ValueError:
            raise ActorError() from None
        if state == 'answered' or outcome['answer'] is not None:
            text(outcome['answer'], 4096)
            require(len(outcome['answer'].encode('utf-8')) <= 4096)
        trace = outcome.get('trace')
        if trace is not None:
            require(type(trace) is dict and trace.get('command_id') == command)
            require(trace.get('at') == outcome['at'] and trace.get('platform') == outcome['platform'])
            require(type(trace.get('agent_id')) is int and trace['agent_id'] == outcome['agent_id'])
            if 'entity_id' in trace:
                require(trace['entity_id'] == outcome['entity_id'])
            checksum(trace.get('prompt_sha256'))
            if outcome['answer'] is not None:
                require(trace.get('answer_sha256') == sha256(outcome['answer'].encode()).hexdigest())
            require(trace.get('trace_sha256') == outcome['trace_sha256']
                    == digest({k: v for k, v in trace.items() if k != 'trace_sha256'}))
        if outcome['coverage'] is not None:
            count = len(plan['questions']) if plan['kind'] == 'survey' else 1
            require(type(outcome['coverage']) is list and len(outcome['coverage']) == count
                    and all(type(v) is bool for v in outcome['coverage']))
    else:
        require(all(outcome.get(k) is None for k in ('answer', 'at', 'coverage', 'trace_sha256', 'trace')))
    if state != 'answered' or outcome['reason'] is not None:
        text(outcome['reason'], 512)


def gap(recipient, command, cancelled, reason):
    if command is not None:
        state, reason = 'uncertain', 'delivery_uncertain'
    elif cancelled:
        state, reason = 'cancelled', 'cancelled_before_send'
    else:
        state = 'unavailable'
    return dict({k: recipient[k] for k in SPEAKER}, state=state, reason=reason,
                answer=None, at=None, coverage=None, trace_sha256=None, trace=None, call_id=None)
