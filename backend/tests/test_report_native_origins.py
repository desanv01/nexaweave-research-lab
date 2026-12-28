"""Offline attribution checks. Native ledgers and historical downloads stay immutable."""
from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace

import pytest

from app.services import evidence_challenge
from app.services.activity_report import require_activity_lookup
from app.services.connected_report_client import ReportError, digest
from app.services.connected_report_context import validate_context, validate_references
from app.services.connected_report_tools import (
    RecordedNativeEvents, connected_instruction, native_origin, validate_native_attribution,
    exact_native_lookups, stable_native_observation, validate_inspection_claims, verify_native_lookups,
)
from test_connected_report_sources import selected_context, reset_references


@pytest.mark.parametrize('claim', [
    'A seed was visible. Offsets 3 and 9 were not inspected; the sample was limited.',
    'Twitter offset 9 was not checked.',
    'Twitter 偏移量 3 和 9 未检查。',
    'Ofset 3 dan 9 tidak disemak.',
])
def test_report_reconciles_inspection_denials_across_sections(claim):
    with pytest.raises(ReportError):
        validate_inspection_claims([claim, 'Later section'], {'twitter': {2, 3, 9}})


def test_inspection_guard_distinguishes_platform_and_scope():
    validate_inspection_claims([
        'Reddit offset 9 was not inspected.', 'Offset 9 was not inspected.',
        'Twitter offset 1 was not inspected.', 'Twitter offset 9 was not inspected in the first section.',
        'Twitter offset 9 was not checked by the original author.',
    ], {'twitter': {9}, 'reddit': {3}})
    validate_inspection_claims(['Offset 9 was not inspected.'], {})


def record(row, index=0):
    raw = json.dumps(row)
    return dict(index=index, raw_json=raw, record_sha256=hashlib.sha256(raw.encode()).hexdigest())


def post(number=0, **changes):
    row = dict(round=number, agent_id=0, action_type='CREATE_POST', success=True,
               action_args=dict(content='People reacted voluntarily!'),
               result=json.dumps(dict(success=True, post_id=1)))
    row.update(changes)
    return row


def frozen(second=None):
    context = selected_context()
    for platform, row in [('twitter', post()), ('reddit', second or post())]:
        item = record(row)
        context['native_records'][platform] = [item]
        blob = (item['raw_json'] + '\n').encode()
        for file in context['native_manifest']['files']:
            if file['name'] == platform + '/actions.jsonl':
                file.update(size=len(blob), sha256=hashlib.sha256(blob).hexdigest())
    context['binding']['native']['evidence_sha256'] = digest(context['native_manifest'])
    reset_references(context)
    admitted = validate_context(context)
    return admitted, ['[[' + key + ']]' for key in admitted['binding']['reference_keys'][-2:]]


LOOKUP = 'Look up Twitter offsets 2, 3 and 9 separately with recorded_native_events (limit 1 each).'


def test_explicit_followup_inspects_all_offsets_before_answer_and_binds_trace():
    from app.services.knowledge_report_tools import NeutralCapabilityError
    from app.services.report_agent import ReportStatus
    from app.services.report_dependencies import create_connected_report_agent
    context, _ = frozen()
    records = [record(post(), i) for i in range(10)]
    context['native_records']['twitter'] = records
    context['binding']['coverage'][0].update(total_records=10, selected_records=10,
                                           windows=[dict(offset=0, count=10)])
    blob = ''.join(r['raw_json'] + '\n' for r in records).encode()
    manifest = context['native_manifest']
    next(f for f in manifest['files'] if f['name'] == 'twitter/actions.jsonl').update(
        size=len(blob), sha256=hashlib.sha256(blob).hexdigest())
    context['binding']['native']['evidence_sha256'] = digest(manifest)
    reset_references(context)
    question = 'Compare both editions. ' + LOOKUP + ' Cite each.'
    params = [dict(platform='twitter', offset=i, limit=1) for i in (2, 3, 9)]
    pins = ['[[native:twitter:%d:%s]]' % (i, records[i]['record_sha256']) for i in (2, 3, 9)]
    calls = []

    def chat(*, messages, temperature):
        calls.append('model')
        assert all(stable_native_observation(RecordedNativeEvents(context)(p)) in messages[-1]['content']
                   for p in params)
        return ' '.join(pins)

    agent = create_connected_report_agent(context, requirement='Compare', output_language='en',
                                          model_client=SimpleNamespace(chat=chat))
    agent.authorize_tool = lambda: calls.append('access')
    report = SimpleNamespace(status=ReportStatus.COMPLETED, graph_id=agent.graph_id, markdown_content='Report')
    with pytest.raises(ReportError):
        agent._chat_impl(question.replace('and 9', 'and 10'), [], _pinned_report=report)
    assert calls == []
    result = agent._chat_impl(question, [], _pinned_report=report)
    assert calls == ['access'] * 3 + ['model']
    trace, answer = result['executed_trace'], result['response']
    assert exact_native_lookups(context, question) == params == [t['parameters'] for t in trace]
    verify_native_lookups(context, params, trace, answer)
    verify_native_lookups(json.loads(json.dumps(context, sort_keys=True)), params, trace, answer)
    forged = deepcopy(trace)
    forged[0]['parameters']['limit'] = True
    for altered in ([], trace[:-1], trace[::-1], forged, [dict(trace[0], observation='fake'), *trace[1:]]):
        with pytest.raises(ReportError):
            verify_native_lookups(context, params, altered, answer)
    with pytest.raises(ReportError):
        verify_native_lookups(context, params, trace, ' '.join(pins[:-1]))
    agent.recorded_native_events = lambda p: 'x' * 1500 + pins[0]
    with pytest.raises(NeutralCapabilityError, match='result_too_large'):
        agent._chat_impl(question, [], _pinned_report=report)
    assert calls.count('model') == 1


@pytest.mark.parametrize('length, allowed', [(1500, True), (4600, False)])
def test_exact_lookup_preserves_a_long_record_or_refuses_before_generation(length, allowed):
    from app.services.report_agent import ReportStatus
    from app.services.report_dependencies import create_connected_report_agent
    from app.services.report_agent import NeutralCapabilityError
    ctx, pins = frozen(post(2, action_args=dict(content='a' * length)))
    params = [dict(platform='reddit', offset=0, limit=1)]
    question = 'Look up Reddit offset 0 with recorded_native_events (limit 1).'
    assert exact_native_lookups(ctx, question) == params
    raw = stable_native_observation(RecordedNativeEvents(ctx)(params[0]))
    assert len(raw) > 1500
    calls = []

    def chat(*, messages, temperature):
        calls.append('model')
        assert raw in messages[-1]['content']
        return pins[1]

    agent = create_connected_report_agent(ctx, requirement='Observe', output_language='en',
                                           model_client=SimpleNamespace(chat=chat))
    agent.authorize_tool = lambda: calls.append('access')
    parent = SimpleNamespace(status=ReportStatus.COMPLETED, graph_id=agent.graph_id, markdown_content='Report')
    if not allowed:
        with pytest.raises(NeutralCapabilityError, match='result_too_large'):
            agent._chat_impl(question, [], _pinned_report=parent)
        assert calls == ['access']
        return
    result = agent._chat_impl(question, [], _pinned_report=parent)
    assert calls == ['access', 'model']
    trace = result['executed_trace']
    assert trace[0]['observation'] == raw
    verify_native_lookups(ctx, params, trace, result['response'])
    with pytest.raises(ReportError):
        verify_native_lookups(ctx, params, [dict(trace[0], observation=raw[:1500])], result['response'])


def test_plain_followup_must_observe_the_cited_occurrence_in_this_turn():
    context, pins = frozen()
    params = dict(platform='twitter', offset=0, limit=1)
    event = stable_native_observation(RecordedNativeEvents(context)(params))
    entry = dict(tool='recorded_native_events', parameters=params, observation=event[:1500])
    verify_native_lookups(context, [], [entry], pins[0])
    verify_native_lookups(json.loads(json.dumps(context, sort_keys=True)), [], [entry], pins[0])
    for trace, answer in (([], pins[0]), ([entry], pins[1]), ([dict(entry, observation='fake')], pins[0])):
        with pytest.raises(ReportError):
            verify_native_lookups(context, [], trace, answer)


def test_exact_followup_command_is_bounded_and_separate_from_other_paths():
    context, _ = frozen()
    single = 'Look up Reddit offset 0 with recorded_native_events (limit 1).'
    assert exact_native_lookups(context, single) == [dict(platform='reddit', offset=0, limit=1)]
    for label in ('检索这条记录。', 'Semak rekod ini.', 'Check this record.'):
        assert exact_native_lookups(context, label + '\nrecorded_native_events(reddit:0)') == [
            dict(platform='reddit', offset=0, limit=1)]
    for invalid in ('reddit:0,0', 'unknown:0', 'twitter:1,2,3,4', 'reddit:-1'):
        with pytest.raises(ReportError):
            exact_native_lookups(context, f'recorded_native_events({invalid})')
    for prose in ('Do not ' + single, '[Evidence] ' + single, 'What are Twitter offsets 2, 3 and 9?'):
        assert not exact_native_lookups(context, prose)
    for bad in (single + ' ' + single, single.replace('limit 1', 'limit 2'),
                single.replace('offset 0', 'offsets 0, 0'), single.replace('0', '-1')):
        with pytest.raises(ReportError):
            exact_native_lookups(context, bad)
    context['binding']['activity'] = {}
    assert not exact_native_lookups(context, single)


@pytest.mark.parametrize('row,expected', [
    (post(), 'initialization_seed'),
    (post(action_type='FOLLOW'), 'initial_follow'),
    (post(success=False), 'unsuccessful'),
    (post(False), 'unknown'),
    (post(agent_id=True), 'unknown'),
    (post(1), 'unknown'),  # A later round alone is insufficient.
    (post(2, result=None, action_args=dict(post_id=1)), 'later_action'),
    (post(2, action_type='DO_NOTHING', result=None), 'abstention'),
    (post(2, action_type='REFRESH', result=None), 'read'),
    (post(2, action_args=dict(seed_transfer=dict(reddit_post_id=1))), 'seed_delivery'),
    (post(action_args=dict(seed_transfer=dict(reddit_post_id=1))), 'seed_delivery'),
    (post(2, action_args=dict(propagation=dict(status='delivered', delivery_round=2,
                                               destination='reddit'))), 'live_delivery'),
    (post(2, action_args=dict(propagation=dict(status='queued'))), 'unknown'),
    (dict(event_type='propagation', round=2, transfer=dict(status='queued')), 'transfer_decision'),
    (dict(event_type='propagation_feed', round=2, post_ids=[1]), 'exposure'),
    (dict(event_type='propagation_feed', round=2, post_ids=[]), 'not_returned'),
    (dict(event_type='bridge_feed', round=2, returned=False), 'not_returned'),
    (dict(event_type='round_end', round=1, actions_count=5), 'lifecycle'),
    (dict(event_type='post', text='Voluntarily posted.'), 'unknown'),
])
def test_stream_origin_uses_fields_not_text_or_round_alone(row, expected):
    assert native_origin(dict(binding={}), 'reddit', record(row)) == expected


@pytest.mark.parametrize('language', ['en', 'zh', 'ms'])
def test_outline_and_tool_preserve_platform_occurrences_and_hide_unread_post_text(language):
    context, pins = frozen()
    saved = deepcopy(context)
    prompt = connected_instruction(context, language)
    assert 'People reacted voluntarily!' not in prompt
    assert 'No successful later actor effect' in prompt
    assert 'Round-zero posts are setup seeds' in prompt
    assert '"twitter":{"initialization_seed":[0]}' in prompt
    assert '"reddit":{"initialization_seed":[0]}' in prompt
    assert pins[0] != pins[1]
    tool = RecordedNativeEvents(context)
    raw = tool(dict(platform='twitter', offset=0, limit=1))
    result = json.loads(raw.split('\n', 1)[1])
    assert result['records'] == [dict(context['native_records']['twitter'][0],
                                     origin='initialization_seed', reference=pins[0])]
    assert pins[1] not in raw and context == saved


@pytest.mark.parametrize('claim', ['The public reacted.', 'These were voluntary reactions.',
                                   '公众自发回应。', 'Orang ramai memberi reaksi.'])
def test_resolvable_seed_citation_cannot_carry_a_reaction_claim(claim):
    context, (seed, action) = frozen(post(2, action_type='LIKE_POST', result=None,
                                         action_args=dict(post_id=1)))
    prose = claim + ' ' + seed
    assert validate_references(prose, context)
    with pytest.raises(ReportError):
        validate_native_attribution(prose, context)
    validate_native_attribution('The seed does not prove voluntary reactions. ' + seed, context)
    validate_native_attribution('One simulated actor reacted with a like. ' + action, context)
    with pytest.raises(ReportError):
        validate_native_attribution('The public reacted.', frozen()[0])


def test_neither_record_denies_response_without_excusing_a_second_positive_claim():
    context, (first, second) = frozen()
    pins = f'{first} {second}'
    denial = 'Neither record is a voluntary response'
    validate_native_attribution(f'{denial}: one is a delivery, the other feed placement {pins}.', context)
    validate_native_attribution(f'Neither event represents a spontaneous reaction {pins}.', context)
    for claim in [f'{denial}, but the public reacted', 'Neither source is dated, yet people responded',
                  'Each record is a voluntary response', 'Neither record is missing a voluntary response',
                  'Neither record lacks a voluntary response']:
        with pytest.raises(ReportError):
            validate_native_attribution(f'{claim} {pins}.', context)


def test_repost_targets_post_identity_not_record_index():
    context, _ = frozen()
    ctx = deepcopy(context)
    ctx['native_records']['twitter'] = [
        record(post(), 2), record(post(result=json.dumps(dict(success=True, post_id=2))), 3),
        record(post(1, action_type='REPOST', result=None,
                    action_args=dict(reposted_id=2, new_post_id=5, original_content='private sample')), 9)]
    prompt = connected_instruction(ctx, 'en')
    line = next(line for line in prompt.splitlines() if 'Selected action metadata' in line)
    facts = json.loads(line.split('per platform): ')[1])
    assert 'post 1 (decoded result.post_id)' in facts['twitter'][0]
    assert 'post 2 (decoded result.post_id)' in facts['twitter'][1]
    assert 'target post 2 (action_args.reposted_id) from record 3' in facts['twitter'][2]
    assert 'new post 5 (action_args.new_post_id), result is null' in facts['twitter'][2]
    assert 'created_post_id' not in prompt and 'target_record_index' not in prompt
    for extra in ([], [record(post(result=json.dumps(dict(success=True, post_id=2))), 4),
                       ctx['native_records']['twitter'][1]]):
        other = deepcopy(ctx)
        other['native_records']['twitter'][1:2] = extra
        assert 'from record 3' not in connected_instruction(other, 'en')
    for wrong in ("Each record's own JSON carries a separate post_id in its result field.",
                  "The created_post_id reported in offset 3's result is 2."):
        with pytest.raises(ReportError):
            validate_native_attribution(wrong, ctx)
    validate_native_attribution('Not every record has result.post_id. The repost used action_args.new_post_id.', ctx)
    validate_native_attribution('The repost of post 2 created post 5. Its result is null.', ctx)
    # A duplicate in the selected stream beyond the summary limit is still ambiguous.
    other = deepcopy(ctx)
    other['native_records']['twitter'].extend(record(post(), i) for i in range(10, 42))
    other['native_records']['twitter'].append(record(post(result=json.dumps(dict(success=True, post_id=2))), 42))
    assert 'from record 3' not in connected_instruction(other, 'en')
    assert 'private sample' not in prompt and 'People reacted voluntarily!' not in prompt
    assert len(facts['reddit']) == 1
    with pytest.raises(ReportError):
        validate_native_attribution('The only simulation record mentioning the policy is the seed.', ctx)
    validate_native_attribution('Of the two records examined, only one mentions the policy.', ctx)


@pytest.mark.parametrize('denial', [
    'No reaction record exists in this scope.',
    '本范围内没有任何模拟回应。',
    'Tiada reaksi simulasi dalam skop ini.',
])
def test_do_not_deny_recorded_activity_or_infer_public_opinion(denial):
    context, pins = frozen(post(2, action_type='CREATE_COMMENT', result=None, action_args=dict(post_id=7)))
    with pytest.raises(ReportError):
        validate_native_attribution(denial, context)
    validate_native_attribution('The simulated comment does not prove real public opinion. ' + pins[1], context)
    validate_native_attribution(denial, frozen()[0])


def test_journal_uses_selected_event_not_dependency_and_accepts_both_saved_previews():
    event = dict(event_id='abc', platform='reddit', round=1, kind='action', action='LIKE_POST',
                 outcome='committed', actor_id=0, native_id=7, data=dict(origin='explicit', post_id=1))
    item = record(dict(dependencies=[dict(kind='seed', content='x'*3000)], event=event), 8)
    params = dict(platform='reddit', offset=8, limit=1)
    context = dict(binding=dict(activity=dict(selection=dict(platform='reddit', platform_index=8)),
                                coverage=[dict(platform='reddit')]), native_records=dict(reddit=[item]))
    tool = RecordedNativeEvents(context)
    current, old = tool(params)[:1500], tool(params, legacy_preview=True)[:1500]
    assert 'explicit_action' in current and 'explicit_action' not in old
    for observation in (current, old):
        require_activity_lookup(context, [dict(tool='recorded_native_events', parameters=params,
                                               observation=observation)])
    for change, expected in [(dict(outcome='rejected'), 'unsuccessful'),
                             (dict(data={}), 'unknown'), (dict(platform='twitter'), 'unknown'),
                             (dict(kind='exposure', outcome='observed', action='REFRESH',
                                   data=dict(origin='automatic', post_ids=[1])), 'exposure')]:
        assert native_origin(context, 'reddit', record(dict(event=dict(event, **change)))) == expected


def test_pinned_challenge_discloses_only_selected_origin_and_preserves_old_replay():
    context, (seed, excluded) = frozen()
    identity = dict(options=dict(question='[Evidence] ' + seed + ' What does this show?',
                                 output_language='en'), history=dict(total_completed=0, pairs=[]))
    prose = seed + ' ' + excluded

    def chat(*, messages, temperature):
        sent = json.loads(messages[1]['content'])
        assert sent['native_origins'] == {seed: 'initialization_seed'}
        assert excluded not in messages[1]['content']
        return json.dumps(dict(quotes=[dict(reference=seed, quote='People reacted voluntarily!')]))

    result = evidence_challenge.run_challenge(identity, context, prose, SimpleNamespace(chat=chat))
    assert 'seeded during setup' in result['response']
    evidence_challenge.verify_challenge(identity, context, prose, result['response'], result['executed_trace'])
    evidence, trace = evidence_challenge._lookup(context, [seed])
    old = evidence_challenge._render(identity, evidence, True)
    evidence_challenge._bind_answer(trace, old)
    evidence_challenge.verify_challenge(identity, context, prose, old, trace)
