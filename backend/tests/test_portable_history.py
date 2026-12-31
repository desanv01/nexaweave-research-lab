"""History exports retain bytes and relationships without restoring runtime authority."""
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from uuid import UUID

import pytest

from app.services import portable_history as history
from app.services import portable_history_rows as rows
from app.services.portable_history_files import _read_member, verify_native
from app.services.preparation_client import canonical, digest


PROJECT, WORKSPACE, OP, SOURCE, ACTOR = (UUID(int=i) for i in range(1, 6))
STAMP = datetime(2026, 6, 12, tzinfo=timezone.utc)


class Cursor(list):
    def fetchone(self):
        return self[0] if self else None


class Store:
    """A transaction with only explicitly selected schemas installed."""
    def __init__(self, data):
        self.data = data

    def execute(self, query, params=()):
        assert query.startswith('SELECT ')
        assert all(k not in query for k in ('SELECT *', 'lease_until', 'workflow', 'owner_deadline'))
        if 'FROM mf_app.projects' in query:
            return Cursor([(WORKSPACE, 2)] if params == (PROJECT, 'owner') else [])
        if 'to_regclass' in query:
            return Cursor([(params[0] if params[0] in self.data else None,)])
        if 'FROM pg_attribute' in query:
            return Cursor([(name,) for name in rows.TABLES[rows.PREP][1]])
        projection, tail = query.removeprefix('SELECT ').split(' FROM ')
        table = tail.split()[0]
        assert ' WHERE ' in tail and ' ORDER BY ' in tail
        return Cursor(tuple(record[key] for key in projection.split(',')) for record in self.data[table])


def source():
    text = '32 seats · 东'
    return dict(project_id=str(PROJECT), source_revision=str(SOURCE), name='announcement',
                text=text, text_sha256=sha256(text.encode()).hexdigest(), passages=[])


def prepared(root):
    doc = source()
    simulation = 'sim_' + OP.hex
    folder = root / simulation
    folder.mkdir()
    common = dict(project_id=str(PROJECT), graph_id='library', simulation_id=simulation)
    entity = str(ACTOR)
    node = dict(uuid=entity, summary='Researcher', labels=['Person'], attributes={}, episodes=[], evidence_ids=[])
    graph = dict(graph_id='library', nodes=[node], edges=[])
    grounding = {entity: dict(source_entity_uuid=entity, labels=['Person'], summary='Researcher',
                              attributes={}, episode_ids=[], evidence_ids=[], facts=[])}
    files = {
        'state.json': canonical(dict(common, status='ready', profiles_count=1, entities_count=1,
                                    profiles_generated=True, config_generated=True, enable_twitter=True)),
        'simulation_config.json': canonical(dict(common, agent_configs=[dict(agent_id=0, entity_uuid=entity)])),
        'source_grounding.json': canonical(grounding),
        'twitter_profiles.csv': 'user_id,name,username,user_char,description\r\n0,东,east,reader,library\r\n'.encode(),
    }
    pins = []
    for name, content in files.items():
        (folder / name).write_bytes(content)
        pins.append(dict(name=name, sha256=sha256(content).hexdigest(), size=len(content)))
    (folder / '.env').write_text('excluded', encoding='utf-8')
    receipt = dict(simulation_id=simulation, files=pins, artifact_sha256=digest(dict(schema_version=1, files=pins)))
    opts = dict(types=None, max_agents=1, max_rounds=1, seed=1, platforms=['twitter'],
                simulation_requirement='Discuss the library')
    request = dict(schema_version=1, operation_id=str(OP), source_revision=str(SOURCE), options=opts)
    identity = dict(schema_version=1, operation_id=str(OP), display_graph_id='library',
                    scope=dict(project_id=str(PROJECT), workspace_id=str(WORKSPACE)),
                    project_revision=2, options=opts, actors=[dict(source_entity_uuid=entity, name='东')],
                    projection_sha256=digest(graph), source=dict(source_revision=str(SOURCE),
                    source_name=doc['name'], source_sha256=doc['text_sha256']))
    frozen = dict(request=request, public=dict(identity, plan_sha256=digest(identity)), graph=graph,
                  plan_identity=identity, source_text=doc['text'])
    row = dict(operation_id=OP, principal='owner', project_id=PROJECT, project_revision=2, display_graph_id='library',
               request_sha256=digest(request), plan_sha256=digest(identity), frozen=frozen, state='ready', stage='ready',
               completed=100, attempt_id=None, budget_attempt_id=None, model_calls_started=True, receipt=receipt,
               error_code=None, seed_ensemble_id=None, restored_ready_id=None, controlled_id=None,
               created_at=STAMP, updated_at=STAMP)
    return Store({rows.PREP: [row]}), files


def test_owner_and_offline_prepared_download(tmp_path):
    store, files = prepared(tmp_path)
    with pytest.raises(ValueError):
        history.export_history(store, PROJECT, 'other', root=tmp_path)
    data, blobs = history.export_history(store, PROJECT, 'owner', root=tmp_path)
    assert not data['omissions']
    assert {a['name'] for a in data['archives']} == set(files)
    for entry in data['archives']:
        assert history.read_history_blob(data, blobs, PROJECT, [source()], entry['sha256']) == files[entry['name']]
    with pytest.raises(ValueError):
        history.validate_history(data, blobs, PROJECT, [])
    changed = dict(blobs)
    changed[next(iter(changed))] += b' '
    with pytest.raises(ValueError):
        history.validate_history(data, changed, PROJECT, [source()])
    with pytest.raises(ValueError):
        history.replay_history(data, blobs, PROJECT, [source()], OP)


@pytest.mark.parametrize('change', ['credential', 'foreign', 'lease', 'path', 'duplicate', 'changed_file'])
def test_reindexed_history_cannot_change_membership_or_custody(tmp_path, change):
    store, _ = prepared(tmp_path)
    data, blobs = history.export_history(store, PROJECT, 'owner', root=tmp_path)
    row = data[rows.PREP][0]
    if change == 'credential':
        row['frozen']['graph']['api_key'] = 'excluded'
    elif change == 'foreign':
        row['project_id'] = str(WORKSPACE)
    elif change == 'lease':
        row['lease_until'] = STAMP.isoformat()
    elif change == 'path':
        row['frozen']['graph']['file_path'] = '/home/private'
    elif change == 'duplicate':
        data[rows.PREP].append(deepcopy(row))
    else:
        data['archives'][0]['name'] = '../state.json'
    data['inventory'] = history._inventory(data)
    with pytest.raises(ValueError, match='invalid project history'):
        history.validate_history(data, blobs, PROJECT, [source()])


def test_cancelled_and_held_operations_remain_inert(tmp_path):
    store, _ = prepared(tmp_path)
    row = store.data[rows.PREP][0]
    row.update(state='cancelled', stage='cancelled', completed=0, receipt=None, model_calls_started=False)
    store.data[rows.ACCOUNT] = [dict(account_id=ACTOR, principal='owner', project_id=PROJECT,
                                     cap_microusd=100, currency='USD', created_at=STAMP)]
    store.data[rows.RESERVE] = [dict(account_id=ACTOR, operation_id=OP, attempt_id=SOURCE,
                                    scope_group_id='mf1_' + 'b' * 64, episode_id=WORKSPACE,
                                    fingerprint='a' * 64, ceiling_microusd=90, state='uncertain', evidence_ids=[],
                                    receipt=None, error_code='uncertain', created_at=STAMP, updated_at=STAMP)]
    data, blobs = history.export_history(store, PROJECT, 'owner')
    assert not blobs and data['omissions'][0]['state'] == 'cancelled'
    from app.services.research_package import _omission_groups
    assert _omission_groups(data) == [dict(table=rows.PREP, state='cancelled',
                                           reason='no_completed_output', short_ids=['000000000003'])]
    for key, value in [('owner_id', str(ACTOR)), ('state', 'failed'), ('reason', 'no_recording_seal')]:
        forged = deepcopy(data)
        forged['omissions'][0][key] = value
        forged['inventory'] = history._inventory(forged)
        with pytest.raises(ValueError):
            history.validate_history(forged, {}, PROJECT, [source()])
    assert data[rows.RESERVE][0]['state'] == 'uncertain'
    assert data[rows.RESERVE][0]['receipt'] is None
    with pytest.raises(ValueError):
        history.validate_history(data, {}, ACTOR, [source()])
    data[rows.RESERVE][0]['account_id'] = str(WORKSPACE)
    data['inventory'] = history._inventory(data)
    with pytest.raises(ValueError):
        history.validate_history(data, {}, PROJECT, [source()])


def test_legacy_only_cannot_smuggle_history():
    history.validate_history({}, {}, PROJECT, [])
    with pytest.raises(ValueError):
        history.validate_history({}, {'history/' + '0' * 64: b'bad'}, PROJECT, [])


def test_sqlite_with_sidecar_is_not_a_closed_image(tmp_path):
    folder = tmp_path / 'closed'
    folder.mkdir()
    (folder / 'native.sqlite3').write_bytes(b'SQLite format 3\0')
    (folder / 'native.sqlite3-wal').write_bytes(b'pending')
    with pytest.raises(ValueError):
        _read_member(tmp_path, 'closed', 'native.sqlite3')


def test_paired_checkpoint_does_not_admit_changed_lane():
    request = dict(artifact_sha256='a' * 64, runtime_sha256='b' * 64, seed=3, max_rounds=3)
    scope = dict(project_id=str(PROJECT), workspace_id=str(WORKSPACE))
    identity = dict(schema_version=5, checkpoint=dict(mode='capture'), request=request, scope=scope)
    row = dict(run_id=str(OP), principal='owner', project_revision=2, simulation_id='sim_' + SOURCE.hex,
               frozen=dict(identity=identity))
    anchors = dict(scope=dict(producer_run_id=str(OP), knowledge_scope=scope, project_revision=2, principal='owner'),
                   simulation_id=row['simulation_id'], prepared_sha256=request['artifact_sha256'],
                   runtime_sha256=request['runtime_sha256'], seed=3, round_limit=3)
    files = {p + ext: p.encode() for p in ('twitter', 'reddit') for ext in ('.sqlite3', '.jsonl')}
    members = {name: dict(bytes=len(data), sha256=sha256(data).hexdigest()) for name, data in files.items()}
    files['manifest.json'] = canonical(dict(schema_version=1, runtime_state={}, anchors=anchors,
                                            completed_round=1, members=members))
    row['receipt'] = dict(evidence_sha256=sha256(files['manifest.json']).hexdigest())
    verify_native(row, files)
    files['reddit.jsonl'] += b'changed'
    with pytest.raises(ValueError):
        verify_native(row, files)
