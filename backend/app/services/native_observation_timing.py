"""Bounded timing for the protected, record-selected event status wire."""
from datetime import datetime, timezone
import re

EVENT_TIMING_VERSION = 4
_MAX_SAFE_MICROSECONDS = 2**53 - 1
_RECORDED_TIME = re.compile(
    r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}'
    r'(?:\.[0-9]{1,6})?(?:Z|\+00:00)'
)
_COMPLETED_UNAVAILABLE = frozenset({
    'offset_missing', 'invalid_event_time', 'completion_time_unavailable', 'lag_out_of_range',
})


def _utc(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError('timing requires an offset')
    return value.astimezone(timezone.utc)


def _wire_time(value):
    return value.isoformat(timespec='microseconds')


def _lag_microseconds(event, completion):
    delta = completion - event
    return (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds


def _unavailable(reason):
    return dict(status='unavailable', reason=reason)


def event_timing(timestamp, completed_at, *, completed):
    if not completed:
        return _unavailable('completion_pending')
    if timestamp is None:
        return _unavailable('offset_missing')
    if type(timestamp) is not str or _RECORDED_TIME.fullmatch(timestamp) is None:
        return _unavailable('invalid_event_time')
    try:
        event = datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
    except ValueError:
        return _unavailable('invalid_event_time')
    try:
        completion = _utc(completed_at)
    except (ValueError, OverflowError):
        return _unavailable('completion_time_unavailable')
    lag = _lag_microseconds(event, completion)
    if not 0 <= lag <= _MAX_SAFE_MICROSECONDS:
        return _unavailable('lag_out_of_range')
    return dict(status='measured', event_at=_wire_time(event),
                completed_at=_wire_time(completion), lag_microseconds=lag)


def validate_event_timing(value, *, completed):
    if type(value) is not dict:
        raise ValueError
    if value.get('status') == 'unavailable':
        reasons = _COMPLETED_UNAVAILABLE if completed else {'completion_pending'}
        if set(value) != {'status', 'reason'} or type(value['reason']) is not str or value['reason'] not in reasons:
            raise ValueError
        return
    if not completed or set(value) != {'status', 'event_at', 'completed_at', 'lag_microseconds'}:
        raise ValueError
    try:
        completion = datetime.fromisoformat(value['completed_at'])
        expected = event_timing(value['event_at'], completion, completed=True)
    except OverflowError:
        raise ValueError from None
    if (expected.get('status') != 'measured' or type(value['lag_microseconds']) is not int
            or value != expected):
        raise ValueError
