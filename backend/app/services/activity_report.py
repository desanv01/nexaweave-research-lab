"""Scoped, receipt-backed monitor selections for reports and their follow-ups."""
import hashlib
import json

from .connected_report_client import ReportError, digest, exact
from .run_activity import activity_proof, verify_complete


def full_barrier(launch, row):
    service = getattr(launch, 'activity', None)
    if service is None:
        return
    try:
        service.authorize(row)
        progress = service.journal.page(row.request, 0, 1)
        coverage = progress['coverage']
        if (coverage['pending'] or coverage['blocked'] or coverage['verified'] != coverage['eligible']
                or any(c['uncertain'] for c in progress['counts'].values())):
            raise ValueError
        if progress['latest']:
            if verify_complete(service, row, launch.scope_dto) != coverage['eligible']:
                raise ValueError
            service.authorize(row)
    except Exception:
        raise ReportError('conflict') from None


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))


def _matches(selection, event):
    return (event['graph_state'] == 'verified' and
            all(event[key] == selection[key] for key in
                ('platform', 'round', 'event_id', 'seq', 'platform_index', 'sha256')))


def selected_record(observations, reference, row, selection):
    """Verify native custody and graph identity independently at every freeze."""
    service = getattr(observations.launch, 'activity', None)
    if service is None or (service.driver is None and getattr(service, 'observe', None) is None):
        raise ReportError('report_unavailable')
    try:
        service.authorize(row)
        # Uses the original native receipt and file/SQLite integrity checks, also on reopen.
        _, observed_row, _, _ = observations._read_page(dict(reference, platform=selection['platform']))
        if row != observed_row:
            raise ValueError
        j = service.journal
        proof = activity_proof(service, row, observations.scope_dto, selection['seq'])
        event = proof['event']
        index, counts = j.position(row.request, selection['seq'])
        if index != selection['platform_index'] or not _matches(selection, event):
            raise ValueError
        if event['action'] == 'CREATE_COMMENT' and event['outcome'] == 'committed' and not any(
                parent['platform'] == event['platform'] and parent['action'] in ('CREATE_POST','REPOST','QUOTE_POST')
                and parent['data'].get('new_post_id', parent['data'].get('post_id')) == event['data'].get('post_id')
                for parent in proof['dependencies']):
            raise ValueError
        raw = _canonical(dict(event=event, dependencies=proof['dependencies']))
        if len(raw.encode()) > 48000 or any(counts[p] > 10000 for p in row.request.platforms):
            raise ReportError('result_too_large')
        checksum = hashlib.sha256(raw.encode()).hexdigest()
        activity = dict(selection=selection, episode_id=proof['episode_id'],
                        fingerprint=proof['fingerprint'], graph_sha256=proof['graph_sha256'],
                        record_sha256=checksum, dependency_sha256=digest(proof['dependencies']))
        records, coverage = {}, []
        for platform in row.request.platforms:
            selected = platform == selection['platform']
            records[platform] = [dict(index=index, record_sha256=checksum, raw_json=raw)] if selected else []
            coverage.append(dict(platform=platform, total_records=counts[platform],
                selected_records=int(selected), complete=counts[platform] == int(selected),
                windows=[dict(offset=index, count=1)] if selected else []))
        manifest = dict(schema_version=2, native_sha256=row.receipt['evidence_sha256'],
                        selection_sha256=digest(activity))
        service.authorize(row)
        return dict(records=records, coverage=coverage, manifest=manifest, activity=activity)
    except ReportError:
        raise
    except Exception:
        raise ReportError('conflict') from None


def require_activity_lookup(context, trace):
    """A selected event must be retrieved from the same frozen record."""
    if 'activity' not in context['binding']:
        return
    from .connected_report_tools import RecordedNativeEvents
    s = context['binding']['activity']['selection']
    params = dict(platform=s['platform'], offset=s['platform_index'], limit=1)
    for entry in trace:
        if entry['tool'] == 'recorded_native_events' and _canonical(entry['parameters']) == _canonical(params):
            tool = RecordedNativeEvents(context)
            # Archived follow-ups bind the original preview byte for byte.
            for legacy in (True, False):
                if entry['observation'] == tool(params, legacy_preview=legacy)[:1500]:
                    return
    raise ReportError('conflict')


def validate_archive(binding, manifest, records):
    proof = binding['activity']
    if manifest != dict(schema_version=2, native_sha256=binding['native']['evidence_sha256'],
                        selection_sha256=digest(proof)):
        raise ValueError
    selection = proof['selection']
    record, = records[selection['platform']]
    raw = record['raw_json']
    if len(raw.encode()) > 48000 or record['record_sha256'] != proof['record_sha256']:
        raise ValueError
    saved = exact(json.loads(raw), ('event', 'dependencies'))
    if (_canonical(saved) != raw or not _matches(selection, saved['event'])
            or digest(saved['dependencies']) != proof['dependency_sha256']):
        raise ValueError
