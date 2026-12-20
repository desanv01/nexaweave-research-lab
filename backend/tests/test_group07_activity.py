"""Disconnected, revoked and conflicting activity must never become evidence."""
from types import SimpleNamespace as NS
from uuid import uuid4

import pytest

from app.services.activity_channel import ActivityDeliveryError, _Sender
from app.services.activity_report import ReportError, full_barrier, require_activity_lookup
from app.services.connected_report_tools import RecordedNativeEvents
from app.services.native_observations_client import NativeObservationsError
from app.services.native_observations_facade import NativeObservationsFacade
from app.services.run_activity import validate_activity
from app.services.feed_policy import prepared_policy


def request():
    return dict(schema_version=1, launch_id=str(uuid4()), launch_sha256='a'*64, after=0, limit=5)


@pytest.mark.parametrize('bad', [dict(after=True), dict(after=-1), dict(limit=51), dict(limit=0),
                                 dict(launch_sha256='junk'), dict(principal='another owner')])
def test_invalid_cursors_and_forged_authority(bad):
    with pytest.raises(NativeObservationsError, match='invalid_request'):
        validate_activity({**request(), **bad})


def test_denied_scope_never_becomes_an_opaque_retry():
    class Revoked(Exception):
        code = 'activity_denied'

    def revoked(payload):
        raise Revoked()

    settings = NS(principal='owner', scope={}, display_graph_id='case')
    facade = NativeObservationsFacade(settings, host=NS(**vars(settings), scope_dto={}, activity=revoked))
    with pytest.raises(NativeObservationsError, match='unauthorized'):
        facade.activity('case', request())


def test_first_native_commit_is_immediate_and_missing_ack_is_final():
    sent = []
    sender = _Sender(NS(send_bytes=sent.append, poll=lambda timeout: False))
    sender.publish(dict(kind='selection', outcome='observed'))
    assert not sent
    with pytest.raises(ActivityDeliveryError):
        sender.publish(dict(kind='action', outcome='committed', native_id=99))
    with pytest.raises(ActivityDeliveryError):
        sender.flush()
    assert len(sent) == 1 and sent[0][:8] == (1).to_bytes(8, 'big')


def test_live_graph_drift_refuses_ordinary_report_even_with_receipts():
    page = dict(latest=1, counts={'reddit':dict(uncertain=0)},
                coverage=dict(pending=0, blocked=0, verified=1, eligible=1))
    journal = NS(page=lambda *a: page, verify_complete=lambda *a: 0)
    launch = NS(scope_dto={}, activity=NS(driver=object(), journal=journal, authorize=lambda row: None))
    row = NS(request=object())
    with pytest.raises(ReportError):
        full_barrier(launch, row)
    journal.verify_complete = lambda *a: 1
    full_barrier(launch, row)
    page['counts']['reddit']['uncertain'] = 1
    with pytest.raises(ReportError):
        full_barrier(launch, row)


def test_selected_event_is_visible_before_long_parent_and_bound_to_real_lookup():
    import json
    event = dict(event_id=str(uuid4()), platform='reddit', actor_id=0, round=2,
                 kind='action', action='CREATE_COMMENT', outcome='committed', data=dict(post_id=4))
    raw = json.dumps(dict(dependencies=[dict(content='x'*4000)], event=event))
    record = dict(index=8, raw_json=raw, record_sha256='b'*64)
    context = dict(binding=dict(activity=dict(selection=dict(platform='reddit', platform_index=8)),
                                coverage=[dict(platform='reddit')]), native_records=dict(reddit=[record]))
    params = dict(platform='reddit', offset=8, limit=1)
    result = RecordedNativeEvents(context)(params)[:1500]
    assert event['event_id'] in result and '[[native:reddit:8:' in result and 'truncated' in result
    entry = dict(tool='recorded_native_events', parameters=params, observation=result)
    require_activity_lookup(context, [entry])
    for trace in ([], [dict(entry, observation='invented')], [dict(entry, parameters=dict(params, offset=9))]):
        with pytest.raises(ReportError):
            require_activity_lookup(context, trace)


def test_versioned_feed_profile_preserves_signed_time_and_percentage():
    item = dict(agent_id=0, probability_percent=12, timezone_offset_minutes=-30, active_hours=[23])
    policy = dict(schema_version=1, ranked=True, recommendation_presets={'twitter':'following_only'},
                  initial_follows={}, agent_activity=[item])
    options = dict(platforms=['twitter'], execution_controls=policy)
    converted = prepared_policy(options, 2)['agent_activity'][0]
    assert converted['activity_probability'] == 0.12 and converted['timezone_offset_minutes'] == -30
    assert 'probability_percent' in item
    item['probability_percent'] = True
    with pytest.raises(ValueError):
        prepared_policy(options, 2)

@pytest.mark.parametrize('factor', [
    'recency_weight', 'popularity_weight', 'relevance_weight', 'echo_chamber_strength'
])
def test_ranked_candidates_respond_to_each_control(factor):
    import sqlite3
    from contextlib import closing
    from app.services.feed_policy import ranker
    fields = ('recency_weight', 'popularity_weight', 'relevance_weight', 'echo_chamber_strength')
    weights = {k: int(k == factor) for k in fields}
    config = dict(twitter_config=dict(weights, viral_threshold=10), event_config=dict(hot_topics=['library']))
    rows = [(1, 0, '', 'unrelated', '', None, 0, 0, 0),
            (2, 1, '', 'library', '', None, 2, 1, 2)]
    with closing(sqlite3.connect(':memory:')) as db:
        db.execute('CREATE TABLE follow (follower_id INTEGER, followee_id INTEGER)')
        db.execute('INSERT INTO follow VALUES (0, 1)')
        evidence = {}
        rank = ranker(NS(db=db), config, 'twitter', {0: {}})
        assert [v[0] for v in rank(rows, evidence, 0)] == [2, 1]
        high, low = evidence['ranking_scores']
        assert high > low
        if factor == 'popularity_weight':
            assert high == 500000
            config['twitter_config']['viral_threshold'] = 5
            ranker(NS(db=db), config, 'twitter', {0: {}})(rows, evidence, 0)
            assert evidence['ranking_scores'][0] == 1000000
        config['twitter_config'][factor] = 0
        rank = ranker(NS(db=db), config, 'twitter', {0: {}})
        assert [v[0] for v in rank(rows, {}, 0)] == [1, 2]
