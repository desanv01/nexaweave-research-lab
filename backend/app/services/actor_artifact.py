"""Immutable canonical export bound to PostgreSQL's independent slot proofs."""
import hashlib
import os
from pathlib import Path
import stat
from uuid import UUID, uuid5

from .actor_protocol import MAX_RESULT, question
from .native_launch_client import NativeLaunchError
from .preparation_client import canonical, digest


def result(record):
    plan = record['plan']
    slots = []
    for command, outcome in zip(record['command_ids'], record['slots'], strict=True):
        item = dict(outcome)
        if command:
            item['command_id'] = command
            if not outcome.get('predispatch'):
                item['request_reference'] = str(uuid5(UUID(record['attempt_id']), f'request-v1:actor:{command}:1'))
        slots.append(item)
    roster = plan['recipients']
    counts = {state: sum(slot['state'] == state for slot in slots)
              for state in ('answered', 'declined', 'missing', 'uncertain', 'cancelled', 'unavailable')}
    cells = len(plan['questions']) if plan['kind'] == 'survey' else 1
    return dict(schema_version=1, **{k: plan[k] for k in (
        'operation_id', 'source', 'kind', 'mode', 'round', 'checkpoint_sha256', 'context_sha256',
        'recipients', 'questions', 'predecessor_sha256', 'language', 'model', 'ceiling_microusd',
        'tariff_sha256', 'history_sha256', 'omitted_history', 'source_run_id', 'project_revision')},
        attempt_id=record['attempt_id'], plan_sha256=record['plan_sha256'], slots=slots,
        audience=dict(requested=len(slots), unique_actors=len({item['entity_id'] for item in roster}),
                      possible_items=cells * len(slots), **counts),
        prompt_sha256=[hashlib.sha256(question(plan, i).encode()).hexdigest() for i in range(len(slots))],
        billing_reference=plan['operation_id'])


def _safe(path, *, directory=False):
    info = path.lstat()
    if ((getattr(info, 'st_file_attributes', 0) & 1024)
            or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
            or not directory and info.st_nlink != 1):
        raise NativeLaunchError('conflict')
    return info


def verify(root, record, *, publish=False):
    data = result(record)
    raw = canonical(data)
    if len(raw) > MAX_RESULT:
        raise NativeLaunchError('result_too_large')
    checksum = digest(data)
    if not publish and checksum != record['artifact_sha256']:
        raise NativeLaunchError('conflict')
    root = Path(root)
    directory = root / 'actor_results'
    _safe(root, directory=True)
    if publish:
        directory.mkdir(mode=0o700, exist_ok=True)
    parent = _safe(directory, directory=True)
    path = directory / (record['operation_id'] + '.json')
    temp = directory / (record['operation_id'] + '.' + checksum + '.pending')
    if publish and os.path.lexists(temp):
        # Recover only this operation's exact staging file or its second
        # link after an interrupted no-replace publication.
        info = temp.lstat()
        linked = os.path.lexists(path)
        if (not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 1024
                or info.st_nlink != (2 if linked else 1) or info.st_size > len(raw)
                or linked and not os.path.samestat(info, path.lstat())):
            raise NativeLaunchError('conflict')
        with temp.open('rb') as stream:
            staged = stream.read(len(raw) + 1)
            if not os.path.samestat(info, os.fstat(stream.fileno())) or not raw.startswith(staged):
                raise NativeLaunchError('conflict')
        temp.unlink()
    if publish and not os.path.lexists(path):
        with temp.open('xb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if not os.path.samestat(parent, _safe(directory, directory=True)):
            raise NativeLaunchError('conflict')
        _safe(temp)
        os.link(temp, path)
        temp.unlink()
    before = _safe(path)
    with path.open('rb') as stream:
        if (before.st_size != len(raw) or not os.path.samestat(before, os.fstat(stream.fileno()))
                or stream.read(len(raw) + 1) != raw or not os.path.samestat(before, _safe(path))
                or not os.path.samestat(parent, _safe(directory, directory=True))):
            raise NativeLaunchError('conflict')
    return data, checksum
