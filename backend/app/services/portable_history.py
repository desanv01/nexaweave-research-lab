"""Inert, project-bound research history for the version-one portable package.

The caller owns authorization, the repeatable-read transaction, the final
freshness check and package custody. This module never registers an operation,
spends, schedules work, or opens a source path during inspection or replay.
"""
from collections import defaultdict
from datetime import datetime
import math
import re
from uuid import UUID

from . import portable_history_rows as db
from . import portable_history_native as native
from . import portable_history_research as research
from .portable_history_files import capture, require, verify_members
from .preparation_client import digest, sha, uuid_string

_FORBIDDEN = re.compile(
    r'(?:^|_)(?:password|passwd|secret|secrets|credentials|api_?key|private_key|bearer|access_token|'
    r'refresh_token|session_token|authorization|cookie|cookies|token|dsn|connection_string|lease|lease_until|'
    r'worker_id|workflow_id|temporal_run_id|file_path|directory|artifact_root|base_url|api_url)$')
_SENSITIVE = re.compile(
    r'(?i)(?:\bbearer\s+[a-z0-9._~+/=-]{6,}|\bsk-[a-z0-9_-]{16,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|'
    r'\b(?:postgres(?:ql)?|neo4j|bolt|file)://|\bhttps?://[^/\s]+:[^/\s]+@|'
    r'(?:^|[\s"=])(?:[a-z]:[\\/]|\\\\[^\\]|/(?:users|home|root|tmp|var|mnt|app|data|opt)/)|'
    r'\b(?:api[_-]?key|password|secret|auth[_-]?token)\s*[:=]\s*\S+)')
_NUMBERS = set(('cap_microusd ceiling_microusd old_cap new_cap ceiling closure_count number input_tokens '
                'output_tokens items maximum calculated confirmed amount project_revision completed ordinal seed '
                'max_rounds seq platform_index native_id agent_id total_completed answer_characters').split())
_OBJECTS = set(('frozen receipt alternate_frozen provenance intervention payload manifest result plan outcome '
                'progress body snapshot observed binding request policy response').split())
_UUID_EXCEPTIONS = {'simulation_id', 'display_id', 'display_graph_id', 'group_id', 'scope_group_id',
                    'native_id', 'agent_id', 'edge_id', 'claim_id'}
_NULLABLE = set(('receipt error_code closure_sha256 closure_count closed_at possible_at failed_at response_at '
                 'response calculated confirmed provider_id_sha256 amount attempt_id budget_attempt_id seed_ensemble_id '
                 'restored_ready_id controlled_id source_run_id intervention child_instance_id checkpoint_sha256 native_id '
                 'graph_attempt completed_at graph_sha256 artifact_sha256 command_id outcome outcome_sha256 active_operation '
                 'head_sha256 manifest active_turn_id answer_sha256 answer_prefix answer_characters published_head_sha256 '
                 'result_sha256 expected parent_id').split())
_STATES = {
    db.RESERVE: 'reserved started settled uncertain released',
    db.CALL: 'reserved possible sent uncertain released charged settled',
    db.PREP: 'planned queued preparing ready failed cancelled uncertain',
    db.LAUNCH: 'planned queued starting running completed failed cancelled uncertain',
    db.RUN: 'declared starting running completed failed cancelled uncertain',
    db.ACTOR: 'planned queued running completed partial cancelled uncertain failed',
    db.REPORT: 'planned queued generating completed failed cancelled uncertain',
    db.TURN: 'planned queued generating completed failed cancelled uncertain',
}


def _inspect(value, origin, depth=0):
    require(depth <= 64)
    if type(value) is dict:
        for key, child in value.items():
            # The sealed configuration contains a public model label. Only
            # fixed, credential-free origins are portable. Never connect to it.
            if key == 'llm_base_url' and child in (
                    None, '', 'injected://fixture', 'https://api.deepseek.com',
                    'https://api.deepseek.com/v1', 'https://api.deepseek.com/'):
                continue
            require(type(key) is str and not _FORBIDDEN.search(key.lower().replace('-', '_')))
            require(re.sub('[^a-z]', '', key.lower()) not in {
                'apikey', 'accesskey', 'bearertoken', 'clientsecret', 'privatekey', 'accesstoken',
                'refreshtoken', 'authorizationheader', 'connectionstring', 'secretkey', 'leaseuntil'})
            if origin is not None and key in ('project_id', 'workspace_id', 'principal'):
                require(child == origin[key])
            _inspect(child, origin, depth + 1)
    elif type(value) is list:
        for child in value:
            _inspect(child, origin, depth + 1)
    elif type(value) is str:
        require('\0' not in value and not _SENSITIVE.search(value))
    elif type(value) is float:
        require(math.isfinite(value))
    else:
        require(value is None or type(value) in (bool, int))


def _field(table, key, value):
    if value is None:
        require(key in _NULLABLE or (table, key) == (db.QUESTION, 'result'))
    elif key in _NUMBERS or (table, key) == (db.CHARGE, 'event_id'):
        require(type(value) is int and (value >= 0 or key == 'seed'))
    elif key in _OBJECTS:
        require(type(value) is dict)
    elif key in ('platforms', 'evidence_ids'):
        require(type(value) is list and all(type(v) is str for v in value))
    elif key in ('cancel_requested', 'model_calls_started', 'first_possible_request'):
        require(type(value) is bool)
    elif key.endswith('_at'):
        require(datetime.fromisoformat(value).utcoffset() is not None)
    elif (key.endswith('_id') and key not in _UUID_EXCEPTIONS) or key in (
            'idempotency_key', 'expected', 'active_operation', 'graph_attempt'):
        uuid_string(value)
    elif key.endswith('sha256') or key in ('digest', 'fingerprint', 'request_fingerprint', 'dependencies',
                                           'target_key', 'claim_id', 'conversation_key', 'revision',
                                           'control_revision', 'fork_revision'):
        sha(value)
    elif key == 'state':
        require(value in _STATES[table].split())
    else:
        require(type(value) is str)


def _index(history, project_id):
    require(type(history) is dict and set(history) == set(db.TABLES) | {'origin', 'archives', 'omissions', 'inventory'})
    require(all(type(rows) is list and len(rows) <= 100000 for rows in history.values()))
    origin, = history['origin']
    require(set(origin) == {'project_id', 'principal', 'workspace_id', 'project_revision', 'version'}
            and origin['project_id'] == str(project_id) and type(origin['version']) is int and origin['version'] == 1
            and type(origin['principal']) is str and 1 <= len(origin['principal']) <= 128
            and type(origin['project_revision']) is int and origin['project_revision'] >= 1)
    uuid_string(origin['project_id'])
    uuid_string(origin['workspace_id'])
    _inspect(origin, origin)
    indexes = {}
    for table, (keys, columns, parent) in db.TABLES.items():
        entries = indexes[table] = {}
        if parent:
            target, column, local = parent
            allowed = {row[column] for row in history[target]}
        for row in history[table]:
            require(type(row) is dict and row.keys() == set(columns))
            for name, value in row.items():
                _field(table, name, value)
            identity = tuple(row[k] for k in keys)
            key = identity[0] if len(keys) == 1 else identity
            require(key not in entries and None not in identity)
            entries[key] = row
            if 'project_revision' in row:
                require(1 <= row['project_revision'] <= origin['project_revision'])
            if parent:
                link = row['plan']['source']['launch_id'] if table == db.ACTOR else row[local]
                require(link in allowed)
            # A restored READY receipt may describe a historical foreign *origin*.
            # It is inert provenance, never a resolver for documents or files.
            if table == 'mf_preparation.restored_ready':
                _inspect({k: v for k, v in row.items() if k != 'provenance'}, origin)
                from nexaweave_storage.research_bundle import canonical
                from .portable_history_files import checksum
                require(checksum(canonical(row['provenance'])) == row['provenance_sha256']
                        and row['provenance']['target_principal'] == origin['principal']
                        and row['operation_id'] in indexes[db.PREP])
                _inspect(row['provenance'], None)
            else:
                _inspect(row, origin)
    return indexes


def _variants(history, index):
    for table, group, foreign in (
        ('mf_preparation.controlled_members', 'experiment_id', 'controlled_id'),
        ('mf_preparation.seed_ensemble_members', 'ensemble_id', 'seed_ensemble_id'),
    ):
        for member in history[table]:
            plan = index[db.PREP][member['operation_id']]
            require(plan[foreign] == member[group] and plan['frozen']['public']['options']['seed'] == member['seed'])
            launch = index[db.LAUNCH].get(member['launch_id'])
            if launch:
                require(launch['preparation_id'] == member['operation_id'])
    for row in history['mf_preparation.controlled_variants']:
        donor = index[db.PREP][row['donor_operation_id']]
        require(row['donor_plan_sha256'] == donor['plan_sha256']
                and row['donor_artifact_sha256'] == donor['receipt']['artifact_sha256'])
    for row in history['mf_spending.preparation_terms']:
        require(row['plan_sha256'] == index[db.PREP][row['operation_id']]['plan_sha256'])


def _finances(history, index):
    require(len(history[db.ACCOUNT]) <= 1)
    for row in history[db.ACCOUNT]:
        require(row['currency'] == 'USD' and row['cap_microusd'] > 0)
    for reserve in history[db.RESERVE]:
        require((reserve['state'] == 'settled') == bool(reserve['receipt']))
    final, calls = {}, defaultdict(list)
    for event in history[db.CHARGE]:
        require(event['call_id'] in index[db.CALL] and event['kind'] in ('final', 'conflict', 'overrun', 'substitution'))
        if event['kind'] == 'final':
            require(event['call_id'] not in final and event['amount'] is not None)
            final[event['call_id']] = event
    for call in history[db.CALL]:
        require(call['operation_id'] in index[db.SPEND])
        calls[call['operation_id']].append(call)
        receipt = final.get(call['call_id'])
        require((call['confirmed'] is not None) == (call['state'] in ('charged', 'settled')) == bool(receipt))
        if receipt:
            require(receipt['amount'] == call['confirmed'] <= call['maximum']
                    and receipt['provider_id_sha256'] == call['provider_id_sha256'])
    for spent in history[db.SPEND]:
        reservation = index[db.RESERVE][spent['operation_id']]
        rows = calls[spent['operation_id']]
        require(spent['attempt_id'] == reservation['attempt_id'] and spent['fingerprint'] == reservation['fingerprint']
                and spent['ceiling'] == reservation['ceiling_microusd']
                and sum(r['maximum'] for r in rows if r['state'] != 'released') <= spent['ceiling'])
        if spent['closed_at']:
            require(spent['closure_count'] == len(rows) and spent['closure_sha256'])


def _omissions(history):
    rows = []
    seals = {r['run_id'] for r in history[db.SEAL]}
    for table in (db.PREP, db.LAUNCH, db.RUN, db.ACTOR, db.REPORT, db.TURN):
        for row in history[table]:
            owner = row[db.TABLES[table][0][0]]
            if row['state'] not in ('completed', 'partial', 'ready'):
                rows.append(dict(table=table, owner_id=owner, reason='no_completed_output', state=row['state']))
            elif table == db.RUN and owner not in seals:
                rows.append(dict(table=table, owner_id=owner, reason='no_recording_seal', state=row['state']))
    finished = {r['operation_id'] for r in history[db.RESULT]}
    for row in history[db.INTENT]:
        if row['operation_id'] not in finished:
            rows.append(dict(table=db.INTENT, owner_id=row['operation_id'], reason='no_completed_output', state='reserved'))
    for row in history[db.QUESTION]:
        if row['result'] is None:
            rows.append(dict(table=db.QUESTION, owner_id=row['operation_id'], reason='no_completed_output', state='unresolved'))
    return rows


def _inventory(history):
    return [dict(category=key, count=len(rows), sha256=digest(rows))
            for key, rows in sorted(history.items()) if key != 'inventory']


def _validate(history, blobs, project_id, docs, replay_id=None):
    if type(history) is dict and not history:
        require(not any(key.startswith('history/') for key in blobs))
        return None
    index = _index(history, project_id)
    require(history['inventory'] == _inventory(history) and history['omissions'] == _omissions(history))
    origin = history['origin'][0]
    documents = None if docs is None else {doc['source_revision']: doc for doc in docs}
    if documents is not None:
        require(len(documents) == len(docs) and all(d['project_id'] == str(project_id) for d in docs))
    archives = verify_members(history, blobs, lambda value: _inspect(value, origin))
    native.preparations(history, archives, documents)
    _variants(history, index)
    replay, snapshots = native.native(history, index, archives, replay_id)
    _finances(history, index)
    research.actors(history, index, archives)
    research.reports(history, index, archives)
    research.experiments(history, index, archives, snapshots)
    research.investigations(history, index, documents)
    research.reviews(history, index)
    return replay


def export_history(conn, project_id, principal, *, root=None):
    """Collect owned project history from the caller's consistent database snapshot."""
    try:
        require(type(project_id) is UUID)
        history, reports = db.collect(conn, project_id, principal)
        blobs = capture(history, reports, root)
        history['omissions'] = _omissions(history)
        history['inventory'] = _inventory(history)
        _validate(history, blobs, project_id, None)
        return history, blobs
    except Exception:
        raise ValueError('project history unavailable or inconsistent') from None


def validate_history(history, blobs, project_id, docs):
    """Reject incomplete, tampered, foreign or misbound archives before publication."""
    try:
        require(type(docs) is list)
        _validate(history, blobs, project_id, docs)
    except Exception:
        raise ValueError('invalid project history') from None


def read_history_blob(history, blobs, project_id, docs, sha256):
    """Return only a referenced object after the caller has authorized the operation."""
    validate_history(history, blobs, project_id, docs)
    sha(sha256)
    key = 'history/' + sha256
    if key not in blobs:
        raise ValueError('history object unavailable')
    return blobs[key]


def replay_history(history, blobs, project_id, docs, run_id):
    """Return ordered sealed observations. No native continuation or model invocation."""
    try:
        require(type(docs) is list)
        result = _validate(history, blobs, project_id, docs, uuid_string(str(run_id)))
        require(result is not None)
        return result
    except Exception:
        raise ValueError('sealed history unavailable') from None
