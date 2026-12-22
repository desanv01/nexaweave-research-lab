"""Offline proof of saved evidence, conversations, assessments and comparisons."""
from collections import defaultdict
from datetime import datetime
import json

from . import portable_history_rows as db
from .portable_history_files import checksum, decode, require
from .preparation_client import canonical, digest


def _utf8_digest(value):
    return checksum(json.dumps(value, sort_keys=True, allow_nan=False, ensure_ascii=False,
                               separators=(',', ':')).encode())


def actors(history, index, archives):
    if not history[db.ACTOR]:
        return
    from nexaweave_execution.actor_contracts import validate_outcome, validate_plan
    from .actor_artifact import result

    children = defaultdict(list)
    for slot in history[db.SLOT]:
        children[slot['operation_id']].append(slot)
    artifacts = {r['artifact_sha256']: r for r in history[db.ACTOR] if r['artifact_sha256']}
    for row in history[db.ACTOR]:
        key, plan = row['operation_id'], row['plan']
        validate_plan(plan)
        launch = index[db.LAUNCH][plan['source']['launch_id']]
        require(row['plan_sha256'] == digest(plan) and plan['operation_id'] == key
                and plan['source']['launch_sha256'] == launch['launch_sha256']
                and row['scope_sha256'] == digest(launch['frozen']['identity']['scope'])
                and plan['source_run_id'] == (launch['source_run_id'] or launch['run_id'])
                and plan['project_revision'] == launch['project_revision'])
        if plan['predecessor_sha256']:
            prior = artifacts[plan['predecessor_sha256']]
            require(prior['operation_id'] != key and prior['plan']['conversation_key'] == plan['conversation_key'])
        slots = sorted(children[key], key=lambda slot: slot['ordinal'])
        require(len(slots) == len(plan['recipients']))
        for ordinal, slot in enumerate(slots):
            recipient = plan['recipients'][ordinal]
            require(slot['ordinal'] == ordinal and all(slot[k] == recipient[k]
                    for k in ('platform', 'entity_id', 'agent_id')))
            proof = None
            if slot['outcome'] is not None:
                validate_outcome(plan, ordinal, slot['command_id'], slot['outcome'])
                proof = digest([row['plan_sha256'], row['attempt_id'], ordinal, slot['command_id'], slot['outcome']])
            require(slot['outcome_sha256'] == proof)
        if row['artifact_sha256']:
            record = dict(row, slots=[slot['outcome'] for slot in slots],
                          command_ids=[slot['command_id'] for slot in slots])
            raw = archives['actor', key][key + '.json']
            require(checksum(raw) == row['artifact_sha256'] and raw == canonical(result(record)))
        else:
            require(row['state'] not in ('completed', 'partial'))
    for row in history[db.CONVERSATION]:
        for record in (artifacts[row['head_sha256']] if row['head_sha256'] else None,
                       index[db.ACTOR][row['active_operation']] if row['active_operation'] else None):
            if record:
                require(record['scope_sha256'] == row['scope_sha256']
                        and record['plan']['conversation_key'] == row['conversation_key'])


def reports(history, index, archives):
    if not history[db.REPORT]:
        return
    from nexaweave_execution import followup_contracts as follow
    from nexaweave_execution import report_contracts as report

    for row in history[db.REPORT] + history[db.TURN]:
        frozen = row['frozen']
        identity, context = frozen['identity'], frozen['context']
        is_turn = 'turn_id' in row
        (follow if is_turn else report).validate_identity(identity)
        binding = identity['binding']
        origin = binding['native_binding'] if is_turn else binding
        launch = index[db.LAUNCH][origin['native']['run_id']]
        require(binding['principal'] == row['principal'] and row['plan_sha256'] == digest(identity)
                and identity['context_sha256'] == digest(context)
                and identity['source_projection_sha256'] == digest(context['graph'])
                and context['binding'] == origin and origin['scope'] == launch['frozen']['identity']['scope']
                and origin['preparation'] == launch['frozen']['identity']['preparation']
                and origin['native']['launch_sha256'] == launch['launch_sha256']
                and origin['native']['evidence_sha256'] == launch['receipt']['evidence_sha256']
                and origin['native']['request_fingerprint'] == launch['receipt']['request_fingerprint']
                and origin['project_revision'] == launch['project_revision']
                and origin['source'] == index[db.PREP][launch['preparation_id']]['frozen']['public']['source'])
        key = row['report_id']
        if is_turn:
            parent = index[db.REPORT][key]
            link = binding['report']
            require(identity['turn_id'] == row['turn_id'] and link['report_id'] == key
                    and link['plan_sha256'] == parent['plan_sha256']
                    and link['receipt_sha256'] == digest(parent['receipt'])
                    and link['manifest_sha256'] == digest(parent['manifest'])
                    and link['full_report_sha256'] == checksum(archives['report', key]['full_report.md']))
        else:
            require(key == identity['report_id'] and digest(frozen['declaration']) == row['declaration_sha256'])
        if row['state'] != 'completed':
            require(row['receipt'] is None)
            continue
        receipt = row['receipt']
        if is_turn:
            follow.validate_receipt(receipt, identity, row['manifest'])
            files = archives['followup', row['turn_id']]
            answer = files['answer.md'].decode()
            follow.validate_conversation(decode(files['conversation.json']), identity, answer)
            require(checksum(files['answer.md']) == row['answer_sha256']
                    and len(answer) == row['answer_characters'] and answer.startswith(row['answer_prefix']))
        else:
            require(receipt == dict(schema_version=1, report_id=key, plan_sha256=row['plan_sha256'],
                    context_sha256=identity['context_sha256'], manifest_sha256=digest(row['manifest']),
                    output_language=identity['options']['output_language'], reference_integrity='validated',
                    semantic_support_status='not_reviewed'))
    completed = defaultdict(list)
    for turn in history[db.TURN]:
        if turn['state'] == 'completed':
            completed[turn['report_id']].append(turn)
    for head in history[db.HEAD]:
        key, plan = head['report_id'], head['report_plan_sha256']
        require(index[db.REPORT][key]['plan_sha256'] == plan and head['total_completed'] == len(completed[key]))
        if head['active_turn_id']:
            require(index[db.TURN][head['active_turn_id']]['report_id'] == key)
        previous = follow.empty_head(key, plan)
        for i, turn in enumerate(sorted(completed[key], key=lambda t: t['receipt']['ordinal']), 1):
            require(turn['receipt']['ordinal'] == i and turn['receipt']['history_head_sha256'] == previous)
            previous = follow.next_head(key, plan, previous, i, turn['turn_id'], turn['plan_sha256'],
                                        turn['frozen']['identity']['options']['question'],
                                        turn['answer_sha256'], digest(turn['receipt']))
            require(previous == turn['published_head_sha256'])
        require(previous == head['head_sha256'])


def experiments(history, index, archives, snapshots):
    for row in history[db.EXPERIMENT]:
        plan = row['body']
        prep = index[db.PREP][plan['preparation']['operation_id']]
        require(plan['version'] == 1 and row['revision'] == digest(plan)
                and all(plan[k] == row[k] for k in ('experiment_id', 'project_id', 'project_revision', 'scope_sha256'))
                and plan['source_sha256'] == digest(prep['frozen']['public'])
                and plan['preparation']['plan_sha256'] == prep['plan_sha256']
                and plan['scope_sha256'] == digest([prep['frozen']['public']['scope'], prep['display_graph_id']])
                and len({m['launch_id'] for m in plan['members']}) == len(plan['members']))
        for ordinal, slot in enumerate(plan['members'], 1):
            launch = index[db.LAUNCH][slot['launch_id']]
            request = launch['frozen']['identity']['request']
            require(slot['ordinal'] == ordinal and slot['launch_sha256'] == launch['launch_sha256']
                    and slot['seed'] == request['seed'] and slot['rounds'] == request['max_rounds']
                    and slot['artifact_sha256'] == request['artifact_sha256']
                    and plan['runtime_sha256'] == request['runtime_sha256'])
    saved = {(r['experiment_id'], r['digest']): r['snapshot'] for r in history[db.SNAPSHOT]}
    for (key, pin), snapshot in saved.items():
        plan, query = snapshot['plan'], snapshot['query']
        raw = archives['experiment', pin]['report.json']
        result = decode(raw)
        body = index[db.EXPERIMENT][key]
        require(raw == canonical(result) and result['version'] == 3
                and result['digest'] == pin == digest({k: v for k, v in result.items() if k != 'digest'})
                and result['experiment_id'] == plan['experiment_id'] == key
                and result['plan_revision'] == plan['revision'] == body['revision']
                and all(result[k] == v for k, v in query.items()))
        sides = {}
        for slot, pinned in zip(body['body']['members'], plan['members'], strict=True):
            require(all(pinned[k] == v for k, v in slot.items()))
            if pinned['state'] == 'completed':
                require(index[db.SEAL][slot['launch_id']]['revision'] == pinned['recording_revision'])
                original = snapshots[slot['launch_id']]
                projection = snapshot['projections'][str(slot['ordinal'])]
                journal = []
                for event, state in zip(original['_journal'], projection['states'], strict=True):
                    require(state in ('verified', 'pending', 'blocked')
                            and (state != 'verified' or event['graph_state'] == 'verified'))
                    journal.append(dict(event, graph_state=state))
                sides[slot['ordinal']] = dict(original, _journal=journal, coverage=projection['coverage'],
                                               graph=projection['graph'])
        if query['parent_revision']:
            parent = saved[key, query['parent_revision']]
            require(parent['plan'] == plan and parent['query'] == dict(query, question='summary', parent_revision=None))
        from .controlled_report import build_report
        require(canonical(build_report(plan, sides, **query)) == raw)


def investigations(history, index, documents):
    from .investigation_validation import validate_reply
    claims = {}
    for row in history[db.INVESTIGATION]:
        record = row['result']
        validate_reply(record, dict(operation='reopen', display_graph_id=row['display_id'],
                                    operation_id=row['operation_id']), row)
        require(record['project_revision'] == row['project_revision'] and digest(record['request']) == row['request_sha256'])
        for edge in record['edges']:
            claims[row['operation_id'], edge['display_graph_id'], edge['provider_id']] = edge
        if documents is not None:
            for citation in record['citations']:
                source = documents[citation['source_revision']]
                passage, = (p for p in source['passages'] if p['evidence_id'] == citation['evidence_id'])
                require(all(passage[k] == citation[k] for k in ('excerpt', 'excerpt_sha256', 'start', 'end'))
                        and passage['page'] == citation['declared_page']
                        and source['name'] == citation['source_name'] and source['text_sha256'] == citation['source_sha256']
                        and source['byte_length'] == citation['source_byte_length']
                        and source['codepoint_length'] == citation['source_codepoint_length']
                        and datetime.fromisoformat(source['recorded_at']) == datetime.fromisoformat(citation['source_recorded_at']))
    for row in history[db.CLAIM]:
        require(row['observed'] == claims.pop((row['operation_id'], row['display_id'], row['edge_id']))
                and digest(row['observed']) == row['version_sha256'])
    require(not claims)
    for row in history[db.QUESTION]:
        result = row['result']
        require(row['display_graph_id'] == index[db.INVESTIGATION][row['investigation_id']]['display_id'])
        if result is None:
            require(row['result_sha256'] is None)
        else:
            require(row['result_sha256'] == _utf8_digest([row['request_sha256'], result])
                    and result['operation_id'] == row['operation_id'])
            if result.get('parent_id'):
                require(index[db.QUESTION][result['parent_id']]['investigation_id'] == row['investigation_id'])


def reviews(history, index):
    for row in history[db.INTENT] + history[db.ASSESSMENT]:
        scope = {k: row[k] for k in ('principal', 'workspace_id', 'project_id', 'project_revision',
                                     'graph_id', 'display_graph_id')}

        def pin(record):
            return _utf8_digest(dict(version=1, scope=scope, record=record))

        if 'intent_id' in row:
            judgment = {k: row[k] for k in ('principal', 'intent_id', 'target_key', 'claim_id',
                                             'binding', 'verdict', 'reason', 'expected')}
            judgment['assessor'] = row['principal']
            require(row['request_sha256'] == pin(judgment)
                    and row['receipt_sha256'] == pin(dict(judgment, recorded_at=row['recorded_at'])))
            if row['expected']:
                parent = index[db.ASSESSMENT][row['expected']]
                require(parent['ordinal'] < row['ordinal'] and parent['target_key'] == row['target_key']
                        and parent['claim_id'] == row['claim_id'])
        else:
            key = row['operation_id']
            intent = dict(operation_id=key, parent_id=row['parent_id'], request=row['request'])
            require(row['request_sha256'] == pin(intent) and row['kind'] == row['request']['kind'])
            if row['parent_id']:
                require(row['parent_id'] != key and row['parent_id'] in index[db.INTENT])
            for investigation in row['request'].get('args', {}).get('investigation_ids', []):
                require(investigation in index[db.INVESTIGATION])
            intent.update(recorded_at=row['recorded_at'], status='reserved', result=None)
            require(row['receipt_sha256'] == pin(intent))
            saved = index[db.RESULT].get(key)
            if saved:
                require(saved['receipt_sha256'] == pin(dict(intent, status=saved['status'], result=saved['result'])))
