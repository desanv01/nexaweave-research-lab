"""Fixed archive inventory and source-only file reads. No path travels with a blob."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from time import monotonic
from uuid import UUID

from . import portable_history_rows as db
from .native_recordings import _read, _root
from .preparation_client import canonical, digest, validate_receipt


def require(condition):
    if not condition:
        raise ValueError('invalid history')


def checksum(raw):
    return sha256(raw).hexdigest()


def _unique(pairs):
    result = dict(pairs)
    require(len(pairs) == len(result))
    return result


def decode(data):
    return json.loads(data.decode('utf-8'), object_pairs_hook=_unique)


def _native_files(row):
    from .native_observations_client import output_names

    identity = row['frozen']['identity']
    version, mode = identity['schema_version'], identity.get('checkpoint', {}).get('mode')
    suffix = UUID(row['run_id']).hex
    if mode == 'capture':
        if version == 5:
            folder = 'native_paired_checkpoint_' + suffix
            names = ('manifest.json', 'twitter.sqlite3', 'reddit.sqlite3', 'twitter.jsonl', 'reddit.jsonl')
        elif version == 4:
            folder = 'native_reddit_checkpoint_' + suffix
            names = ('reddit-checkpoint.json', 'native.sqlite3')
        else:
            require(version == 2)
            yield 'lineage.json', 'native_lineage_' + suffix
            folder = 'native_checkpoint_' + suffix
            names = ('manifest.json', 'native.sqlite3', 'actions.jsonl', 'native-memory.bin', 'native-runner.bin')
    elif version == 4:
        folder = 'native_reddit_run_' + suffix
        names = ('native.sqlite3',)
    else:
        folder = ('native_child_' + suffix if version in (2, 3)
                  else 'native_paired_run_' + suffix if version == 5
                  else 'sim_' + UUID(row['preparation_id']).hex)
        names = output_names(identity['request']['platforms'], restored=version in (2, 3))
    for name in names:
        yield name, folder


def prepared_rows(history):
    yield from history[db.PREP]
    # Early seed pairs use a separate journal, without a second plan row.
    for pair in history['mf_preparation.seed_pairs']:
        frozen = pair['alternate_frozen']
        public = frozen['public']
        alternate = pair['receipt']['alternate']
        require(alternate['operation_id'] == pair['alternate_operation_id'])
        yield dict(operation_id=pair['alternate_operation_id'], frozen=frozen, receipt=alternate['receipt'],
                   project_id=public['scope']['project_id'], project_revision=public['project_revision'],
                   display_graph_id=public['display_graph_id'], state='ready', plan_sha256=alternate['plan_sha256'],
                   request_sha256=digest(frozen['request']))


def inventory(history):
    """Generate every eligible member from an authenticated object ID and fixed writer profile."""
    for row in prepared_rows(history):
        if row['state'] != 'ready':
            continue
        key = row['operation_id']
        receipt = row['receipt']
        validate_receipt(receipt, key, row['frozen']['public']['options']['platforms'])
        for item in receipt['files']:
            yield 'preparation', key, item['name'], 'preparation', receipt['simulation_id'], item
    runs = {r['run_id']: r for r in history[db.RUN]}
    for row in history[db.LAUNCH]:
        if row['state'] == 'completed':
            run = runs[row['run_id']]
            require(run['state'] == 'completed' and not run['cancel_requested']
                    and run['receipt'] == row['receipt'] and row['receipt'] is not None
                    and run['simulation_id'] == row['simulation_id'] == 'sim_' + UUID(row['preparation_id']).hex)
            for name, folder in _native_files(row):
                yield 'native', row['run_id'], name, 'preparation', folder, None
    for row in history[db.ACTOR]:
        if row['artifact_sha256']:
            name = str(UUID(row['operation_id'])) + '.json'
            yield 'actor', row['operation_id'], name, 'preparation', 'actor_results', None
    for table, kind, column in ((db.REPORT, 'report', 'report_id'), (db.TURN, 'followup', 'turn_id')):
        for row in history[table]:
            if not row['manifest']:
                continue
            if kind == 'report':
                from nexaweave_execution.report_contracts import validate_manifest
            else:
                from nexaweave_execution.followup_contracts import validate_manifest
            key = str(UUID(row[column]))
            folder = Path(UUID(key).hex, 'output')
            if table == db.REPORT:
                folder /= key
            for item in validate_manifest(row['manifest'])['files']:
                yield kind, key, item['name'], kind, folder, item
    for row in history[db.SNAPSHOT]:
        yield 'experiment', row['digest'], 'report.json', None, None, None
    for row in history[db.PAIR]:
        yield 'comparison', row['digest'], 'comparison.json', None, None, None
        yield 'comparison', row['digest'], 'comparison.md', None, None, None


def member(kind, owner_id, name, data):
    key = checksum(data)
    return dict(kind=kind, owner_id=owner_id, name=name, blob='history/' + key, sha256=key, size=len(data))


def _read_member(root, folder, name):
    base = _root(root)
    directory = _root(base / folder)
    path = directory / name
    parent = _root(path.parent)
    require(base != base.parent and path.is_relative_to(base))
    database = name.endswith(('.sqlite3', '.db'))

    def stable():
        require(path.lstat().st_nlink == 1)
        if database:
            require(not any(os.path.lexists(str(path) + suffix) for suffix in ('-wal', '-shm', '-journal')))

    stable()
    raw = _read(parent, path.name, 64 * 1024 * 1024 if database else 16 * 1024 * 1024)
    stable()
    return raw


def capture(history, reports, root):
    roots = {'preparation': os.environ.get('KNOWLEDGE_PREPARATION_ARTIFACT_ROOT'),
             'report': os.environ.get('NEXAWEAVE_MANAGED_REPORT_ARTIFACT_ROOT'),
             'followup': os.environ.get('NEXAWEAVE_MANAGED_FOLLOWUP_ARTIFACT_ROOT')}
    if isinstance(root, dict):
        require(root.keys() <= roots.keys())
        roots.update(root)
    elif root is not None:
        roots['preparation'] = root
    comparisons = {r['digest']: r['result'] for r in history[db.PAIR]}
    blobs, total = {}, 0
    history['archives'] = []
    for kind, owner, name, area, folder, _ in inventory(history):
        if area:
            raw = _read_member(roots[area], folder, name)
        elif kind == 'comparison':
            row = comparisons[owner]
            raw = canonical(row) if name.endswith('.json') else row['markdown'].encode()
        else:
            raw = reports[owner]
        entry = member(kind, owner, name, raw)
        if entry['blob'] not in blobs:
            total += len(raw)
            require(total <= 1024 ** 3 and len(blobs) < 10000)
            blobs[entry['blob']] = raw
        history['archives'].append(entry)
    return blobs


def verify_members(history, blobs, inspect):
    found = {}
    reachable = set()
    for entry in history['archives']:
        kind, key, name = (entry[k] for k in ('kind', 'owner_id', 'name'))
        raw = blobs[entry['blob']]
        require(type(raw) is bytes and 0 < len(raw) <= 64 * 1024 * 1024
                and type(entry['size']) is int and entry == member(kind, key, name, raw))
        require((kind, key, name) not in found)
        found[kind, key, name] = raw
        reachable.add(entry['blob'])
    require(reachable == {key for key in blobs if key.startswith('history/')})
    result = {}
    for kind, key, name, _, _, pin in inventory(history):
        data = found.pop((kind, key, name))
        if pin is not None:
            require(len(data) == pin['size'] and checksum(data) == pin['sha256'])
        if name.endswith('.json'):
            inspect(decode(data))
        elif name.endswith('.jsonl'):
            for line in data.splitlines():
                inspect(decode(line))
        elif name.endswith(('.csv', '.md')):
            inspect(data.decode('utf-8'))
        elif name.endswith(('.db', '.sqlite3')):
            require(data.startswith(b'SQLite format 3\0'))
        if name.endswith(('.db', '.sqlite3', '.bin')):
            # Never execute a state image. Reject credential markers even in
            # binary storage, where JSON validation cannot see nested text.
            require(not re.search(rb'(?i)\bbearer\s+[a-z0-9._~+/=-]{6,}|\bsk-[a-z0-9_-]{16,}|'
                                  rb'-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:postgres(?:ql)?|bolt|neo4j)://|'
                                  rb'\b(?:api[_-]?key|password|secret|access_token)["\x27]?\s*[:=]\s*\S+', data))
        result.setdefault((kind, key), {})[name] = data
    require(not found)
    for row in history[db.PAIR]:
        pair = result['comparison', row['digest']]
        require(pair['comparison.json'] == canonical(row['result'])
                and pair['comparison.md'] == row['result']['markdown'].encode())
    return result


def verify_native(row, files):
    identity = row['frozen']['identity']
    version = identity['schema_version']
    request = identity['request']
    evidence = row['receipt']['evidence_sha256']
    if identity.get('checkpoint', {}).get('mode') == 'capture':
        if version == 5:
            from .native_paired_checkpoint_bundle import _decode_manifest, _validate_state
            require(checksum(files['manifest.json']) == evidence)
            manifest = _decode_manifest(files['manifest.json'], monotonic() + 12)
            anchors = manifest['anchors']
            _validate_state(anchors, manifest['completed_round'], manifest['runtime_state'])
            scope = anchors['scope']
            require(scope['producer_run_id'] == row['run_id'] and scope['knowledge_scope'] == identity['scope']
                    and scope['project_revision'] == row['project_revision'] and scope['principal'] == row['principal']
                    and anchors['simulation_id'] == row['simulation_id']
                    and anchors['prepared_sha256'] == request['artifact_sha256']
                    and anchors['runtime_sha256'] == request['runtime_sha256']
                    and anchors['seed'] == request['seed'] and anchors['round_limit'] == request['max_rounds']
                    and 1 <= manifest['completed_round'] < request['max_rounds']
                    and manifest['members'] == {n: dict(bytes=len(b), sha256=checksum(b))
                                                for n, b in files.items() if n != 'manifest.json'})
        elif version == 4:
            require(checksum(files['reddit-checkpoint.json']) == evidence)
            manifest = decode(files['reddit-checkpoint.json'])
            require(manifest['owner']['request'] == request
                    and checksum(files['native.sqlite3']) == manifest['database']['sha256'])
        else:
            require(checksum(files['lineage.json']) == evidence)
            lineage = decode(files['lineage.json'])
            require(lineage['anchors']['run_id'] == row['run_id']
                    and lineage['anchors']['project_id'] == row['project_id']
                    and lineage['anchors']['simulation_id'] == row['simulation_id']
                    and lineage['prepared']['artifact_sha256'] == request['artifact_sha256']
                    and checksum(files['manifest.json']) == lineage['manifest_sha256'])
            manifest = decode(files['manifest.json'])
            require(manifest['anchors'] == lineage['anchors']
                    and checksum(files['native.sqlite3']) == manifest['database_sha256']
                    and checksum(files['actions.jsonl']) == manifest['log_sha256']
                    and checksum(files['native-memory.bin']) == manifest['memory']['sha256']
                    and checksum(files['native-runner.bin']) == manifest['runner_state']['sha256'])
    elif version == 4:
        require(checksum(files['native.sqlite3']) == evidence)
    else:
        entries = [dict(name=n, size=len(b), sha256=checksum(b)) for n, b in files.items()]
        require(digest(dict(schema_version=1, files=entries)) == evidence)
