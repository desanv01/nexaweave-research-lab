"""Report freezes through the actual restricted router with synthetic stores."""
from contextlib import nullcontext
import json
import sys
from types import SimpleNamespace as NS
from uuid import uuid4

import pytest

from nexaweave_execution import activity_journal, native_launch_store
from nexaweave_knowledge import graph_channel, graph_service
from nexaweave_knowledge.activity_graph import digest


@pytest.fixture
def installed(monkeypatch, tmp_path):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / 'backend'))
    from app.services.activity_report import full_barrier, selected_record

    scope = dict(project_id=str(uuid4()))
    runtime = 'a' * 64
    request = NS(platforms=('reddit',), runtime_sha256=runtime, source_run_id=None)
    row = NS(request=request, run_id=uuid4(), launch_sha256='b' * 64, dispatch_claimed=True,
             workflow=object(), budget_attempt_id=uuid4(),
             state='completed', cancel_requested=False, receipt=dict(evidence_sha256='c' * 64),
             frozen=dict(identity=dict(scope=dict(scope), display_graph_id='case')))
    command = dict(run_id=str(row.run_id), launch_sha256=row.launch_sha256, runtime_sha256=runtime)
    grant = dict(revision='d' * 64)
    settings = NS(scope=NS(model_dump=lambda **kwargs: scope), principal='owner',
                  display_graph_id='case', connection=object(), neo4j_user='local',
                  neo4j_password='private', neo4j_uri='bolt://127.0.0.1:7687')
    monkeypatch.setattr(graph_service, 'resolve', lambda *_: grant)
    monkeypatch.setenv('NEXAWEAVE_OBSERVATION_RUNTIME_SHA256', runtime)
    monkeypatch.setenv('NEXAWEAVE_OBSERVATION_ARTIFACT_ROOT', str(tmp_path.resolve()))
    broker = graph_service.GraphService(settings, 'research_local', grant['revision'])
    driver = object()

    def get(principal, run, launch):
        assert (principal, run, launch) == ('owner', row.run_id, row.launch_sha256)
        return row

    monkeypatch.setattr(native_launch_store, 'NativeLaunchStore', lambda _: NS(get=get))
    monkeypatch.setitem(sys.modules, 'neo4j', NS(GraphDatabase=NS(
        driver=lambda *args, **kwargs: nullcontext(driver))))

    def event(seq, action, **data):
        payload = dict(platform='reddit', round=1, actor_id=0, kind='action', action=action,
                       outcome='committed', native_id=seq, simulated_minutes=2, data=data)
        return dict(payload, seq=seq, platform_index=seq - 1, event_id=str(uuid4()),
                    sha256=digest(payload), graph_state='verified',
                    recorded_at='2026-01-01T00:00:00.000000+00:00')

    parent = event(1, 'CREATE_POST', post_id=3, content='parent')
    selected = event(2, 'CREATE_COMMENT', post_id=3, comment_id=4, content='response')
    proof = dict(event=selected, dependencies=[parent], episode_id=str(uuid4()),
                 fingerprint='e' * 64, graph_sha256='f' * 64)
    selection = {k: selected[k] for k in ('platform', 'round', 'event_id', 'seq', 'platform_index', 'sha256')}
    selection['launch_version'] = 1

    def complete(*args):
        assert args == (request, scope, driver)
        return 2

    def prove(*args):
        assert args == (request, scope, driver, 2)
        return proof

    # No pending_runs/project methods. Completed reports can only perform reads.
    remote = NS(verify_complete=complete, proof=prove)
    monkeypatch.setattr(activity_journal, 'ActivityJournal', lambda *args, **kwargs: remote)
    page = dict(latest=2, counts=dict(reddit=dict(uncertain=0)),
                coverage=dict(pending=0, blocked=0, eligible=2, verified=2))
    local = NS(page=lambda *_: page, position=lambda *_: (1, dict(reddit=2)))
    checked, calls = [], []
    observe = ('bolt://127.0.0.1:17687', '1' * 64)
    service = NS(driver=None, observe=observe, journal=local, authorize=checked.append)
    launch = NS(scope_dto=scope, activity=service)
    observations = NS(launch=launch, scope_dto=scope, _read_page=lambda _: (None, row, None, None))

    def call(endpoint, role, key, op, raw, **kwargs):
        assert (endpoint, role, key) == (observe[0], 'observe', observe[1])
        assert json.loads(raw) == (dict(command, seq=2) if op == 'activity_proof' else command)
        calls.append(op)
        return broker(role, op, raw)

    monkeypatch.setattr(graph_channel, 'call', call)
    return NS(full=lambda: full_barrier(launch, row),
              selected=lambda: selected_record(observations, {}, row, selection),
              service=service, remote=remote, driver=driver, grant=grant, command=command,
              calls=calls, checked=checked, row=row, broker=broker, proof=proof, page=page)


def test_restricted_and_direct_freeze_identically(installed):
    i = installed
    i.full()
    selected = i.selected()
    assert i.calls == ['activity_verify_complete', 'activity_proof']
    assert i.checked == [i.row] * 4
    assert selected['activity']['episode_id'] == i.proof['episode_id']
    assert json.loads(selected['records']['reddit'][0]['raw_json'])['dependencies'] == i.proof['dependencies']
    i.service.observe, i.service.driver = None, i.driver
    i.service.journal.verify_complete = i.remote.verify_complete
    i.service.journal.proof = i.remote.proof
    i.full()
    assert i.selected() == selected
    assert len(i.calls) == 2


@pytest.mark.parametrize('selector', [dict(seq=True), dict(seq=0), dict(seq=2**31), {},
                                      dict(seq=2, scope={}), dict(seq=2, runtime_sha256='0' * 64)])
def test_proof_refuses_bad_selectors(installed, selector):
    with pytest.raises(ValueError):
        installed.broker('observe', 'activity_proof', json.dumps(dict(installed.command, **selector)).encode())


@pytest.mark.parametrize('op', ['activity_verify_complete', 'activity_proof'])
def test_observe_only_and_completed_only(installed, op):
    i = installed
    raw = json.dumps(dict(i.command, seq=2) if op == 'activity_proof' else i.command).encode()
    with pytest.raises(ValueError):
        i.broker('read', op, raw)
    readonly = graph_service.GraphService(i.broker.settings, 'graphiti_readonly', i.grant['revision'])
    with pytest.raises(ValueError):
        readonly('observe', op, raw)
    i.row.state = 'running'
    with pytest.raises(ValueError):
        i.broker('observe', op, raw)
    i.row.state = 'completed'
    i.row.frozen['identity']['display_graph_id'] = 'different'
    with pytest.raises(ValueError):
        i.broker('observe', op, raw)


def test_revoke_before_delivery_and_graph_drift(installed):
    from app.services.activity_report import ReportError
    i = installed
    i.page['coverage']['pending'] = 1
    with pytest.raises(ReportError, match='conflict'):
        i.full()
    assert not i.calls
    i.page['coverage']['pending'] = 0
    i.remote.verify_complete = lambda *_: 1
    with pytest.raises(ReportError, match='conflict'):
        i.full()
    i.proof['dependencies'][0]['data']['content'] = 'changed'
    with pytest.raises(ReportError, match='conflict'):
        i.selected()

    def revoke(*_):
        i.grant['revision'] = '0' * 64
        return 2

    i.remote.verify_complete = revoke
    with pytest.raises(ReportError, match='conflict'):
        i.full()


def test_malformed_or_misbound_reply_never_falls_back(installed, monkeypatch):
    from app.services.activity_report import ReportError
    i = installed
    i.service.driver = i.driver
    i.service.journal.verify_complete = i.remote.verify_complete
    i.service.journal.proof = i.remote.proof
    for reply in (b'2', b'{}', b'{' + b' ' * 262144,
                  json.dumps(dict(i.command, result=True), separators=(',', ':')).encode(),
                  json.dumps(dict(i.command, run_id=str(uuid4()), result=2), separators=(',', ':')).encode(),
                  json.dumps(dict(i.command, seq=1, result=i.proof), separators=(',', ':')).encode()):
        monkeypatch.setattr(graph_channel, 'call', lambda *args, **kwargs: reply)
        for freeze in (i.full, i.selected):
            with pytest.raises(ReportError, match='conflict'):
                freeze()
