"""Research-local experiment routes under the inherited bearer/origin boundary."""
import threading

from flask import Response, jsonify, request

from .services.native_experiment_http_client import (MAX_REQUEST, MAX_RESULT, OVERHEAD,
    encoded, digest, payload, catalog, comparison, _json_object)
from .services.native_experiment_http_facade import ExperimentSettings, NativeExperimentFacade
from .services.knowledge_reader import KnowledgeReadError


_REPORT_MEDIA_TYPE = 'application/vnd.nexaweave.comparison-report+json'
_CITED_REPORT_MEDIA_TYPE = _REPORT_MEDIA_TYPE + '; version=2'
_REPORT_FILENAME = 'nexaweave-comparison-report.json'
_PLATFORMS = ('twitter', 'reddit')
_REPORT_MEMBER_FIELDS = ('member_id', 'member_label', 'case_label', 'run_id',
    'disposition', 'project_revision', 'request_fingerprint', 'record_digest')


def _cited_conclusion(left, right, differences):
    deltas = [row['right_minus_left'] for row in differences]
    if not deltas or None in deltas:
        return {'direction': 'unavailable', 'citations': []}

    if min(deltas) < 0 < max(deltas):
        direction = 'mixed_direction'
    elif max(deltas) > 0:
        direction = 'increase'
    elif min(deltas) < 0:
        direction = 'decrease'
    else:
        direction = 'unchanged'

    citations = [
        {
            'run_id': member['run_id'],
            'recording_revision': member['recording']['recording_revision'],
            'platform': row['platform'],
            'metric': 'logged_action_total',
            'value': row[side + '_logged_action_total'],
        }
        for row in differences
        for side, member in (('left', left), ('right', right))
    ]
    return {'direction': direction, 'citations': citations}


def _comparison_report(comp, cat, *, version=1):
    """Project the validated comparison and its catalog platform admissions."""
    members = {member['member_id']: member for member in comp['members']}
    admitted = {member['member_id']: member['platforms'] for member in cat['members']}
    identities = []
    for member in members.values():
        identity = {key: member[key] for key in _REPORT_MEMBER_FIELDS}
        recording = member['recording']
        identity['recording_revision'] = None if recording is None else recording['recording_revision']
        identities.append(identity)
    pairs = []
    for pair in comp['comparability_matrix']:
        left_id, right_id = pair['left_member_id'], pair['right_member_id']
        left = members[left_id]['metrics'] or {}
        right = members[right_id]['metrics'] or {}
        differences = []
        for platform in _PLATFORMS:
            if platform not in admitted[left_id] or platform not in admitted[right_id]:
                continue
            left_total = left[platform]['logged_action_total'] if platform in left else None
            right_total = right[platform]['logged_action_total'] if platform in right else None
            differences.append({
                'platform': platform,
                'left_logged_action_total': left_total,
                'right_logged_action_total': right_total,
                'right_minus_left': None if left_total is None or right_total is None else right_total - left_total,
            })
        projected = {**pair, 'platform_differences': differences}
        if version == 2:
            projected['conclusion'] = _cited_conclusion(members[left_id], members[right_id], differences)
        pairs.append(projected)
    report = {key: comp[key] for key in ('title', 'project_id', 'project_revision',
        'cohort_manifest_digest', 'native_result_digest', 'public_projection_digest', 'coverage')}
    report.update(version=version, members=identities, pairs=pairs)
    report['report_digest'] = digest(report)
    return report


def register_experiment_routes(app, settings, *, experiment_facade=None):
    binding = ExperimentSettings.capture(settings)
    specified = ExperimentSettings.specified()
    facade = experiment_facade
    lock = threading.Lock()

    def failure(code, status):
        return jsonify({'success': False, 'error': {'code': code}}), status

    @app.after_request
    def experiment_headers(response):
        if request.path.startswith('/api/experiments/'):
            response.headers['Cache-Control'] = 'no-store'
            response.headers['X-Content-Type-Options'] = 'nosniff'
        return response

    def call(method):
        nonlocal facade
        try:
            if (request.method != ('POST' if method == 'compare' else 'GET') or request.query_string
                    or request.headers.get('Transfer-Encoding') is not None
                    or request.headers.get('Content-Encoding') is not None):
                raise ValueError
            lengths = request.headers.getlist('Content-Length')
            if len(lengths) > 1 or (lengths and (
                    not lengths[0].isascii() or not lengths[0].isdecimal()
                    or str(int(lengths[0])) != lengths[0])):
                raise ValueError
            if method != 'compare':
                if request.content_length not in (None, 0) or request.stream.read(1):
                    raise ValueError
                value = {}
            else:
                if (len(lengths) != 1 or request.mimetype != 'application/json' or request.content_length is None
                        or not 0 < request.content_length <= MAX_REQUEST):
                    raise ValueError
                raw = request.stream.read(MAX_REQUEST+1)
                if len(raw) != request.content_length:
                    raise ValueError
                value = _json_object(raw)
            if method != 'status':
                payload(method, value)
        except Exception:
            return failure('invalid_request', 400)
        # This protected hint checks only the settings frozen at registration.
        # Never read a manifest or enumerate a run to answer a setup question.
        if binding is None and specified:
            return failure('experiment_binding_rejected', 409)
        if method == 'status':
            return jsonify({'success': True, 'data': {'configured': binding is not None}})
        if binding is None:
            return failure('experiment_not_configured', 409)
        try:
            with lock:
                if facade is None:
                    facade = NativeExperimentFacade(settings, binding=binding)
            result = facade.execute(method, value)
            # Validate even explicitly injected test facades, never shape-only.
            expected = {'manifest_sha256', 'catalog'} | ({'comparison'} if method == 'compare' else set())
            if type(result) is not dict or set(result) != expected or binding is None or result['manifest_sha256'] != binding.manifest_sha256:
                raise ValueError
            cat = catalog(result['catalog'], settings.scope['project_id'])
            public = cat if method == 'catalog' else comparison(result['comparison'], cat, value)
            accept = request.headers.getlist('Accept')
            if method == 'compare' and accept in ([_REPORT_MEDIA_TYPE], [_CITED_REPORT_MEDIA_TYPE]):
                media_type = accept[0]
                version = 2 if media_type == _CITED_REPORT_MEDIA_TYPE else 1
                raw = encoded(_comparison_report(public, cat, version=version))
                if len(raw) > MAX_RESULT:
                    raise ValueError
                return Response(raw, content_type=media_type, headers={
                    'Content-Disposition': f'attachment; filename="{_REPORT_FILENAME}"',
                })
            raw = b'{"success":true,"data":'+encoded(public)+b'}'
            if len(raw) > MAX_RESULT+OVERHEAD:
                raise ValueError
            return Response(raw, content_type='application/json')
        except KnowledgeReadError as error:
            if error.code == 'experiment_access_denied':
                return failure('experiment_access_denied', 404)
            if error.code == 'experiment_binding_rejected':
                return failure('experiment_binding_rejected', 409)
            return failure('experiment_unavailable', 503)
        except Exception:
            return failure('experiment_unavailable', 503)

    app.add_url_rule('/api/experiments/status', 'experiment_status', lambda: call('status'), methods=['GET'])
    app.add_url_rule('/api/experiments/catalog', 'experiment_catalog', lambda: call('catalog'), methods=['GET'])
    app.add_url_rule('/api/experiments/compare', 'experiment_compare', lambda: call('compare'), methods=['POST'])
