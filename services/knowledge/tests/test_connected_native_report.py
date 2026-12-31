"""Main actual inherited preparation/native/report journey; offline envelopes."""
import asyncio
import base64
from contextlib import contextmanager, ExitStack, AsyncExitStack
from dataclasses import dataclass, replace
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

pytestmark = [pytest.mark.postgres, pytest.mark.connected_report_temporal]


_fixture_phase_sink = None
_actual_graph_journey = False
_research_browser_journey = False
_paired_seed_bridge_browser = False


class FixturePhases:
    """Bounded diagnostics only; no lifecycle or qualification authority."""
    def __init__(self, suite):
        self.suite = suite
        self.count = 0
        self.started = {}

    def emit(self, phase, event, started, *, cleanup=False):
        active_error = sys.exception() if cleanup else None
        try:
            if self.count >= 128:
                return
            now = time.monotonic()
            elapsed = max(0.0, now - started)
            if not math.isfinite(now) or not math.isfinite(elapsed) or now < 0:
                return
            self.count += 1
            record = dict(
                schema_version=1, suite=self.suite, phase=phase, event=event,
                monotonic_seconds=now, elapsed_seconds=elapsed)
            if _fixture_phase_sink is not None:
                _fixture_phase_sink(record)
            else:
                print('NEXAWEAVE_FIXTURE_PHASE ' + json.dumps(record, allow_nan=False), flush=True)
        except (KeyboardInterrupt, SystemExit):
            # Called only after all original cleanup assertions have succeeded.
            # An existing work/cleanup exception must retain its exact identity.
            if not cleanup or active_error is None:
                raise
        except Exception:
            pass

    def start(self, phase):
        try:
            started = time.monotonic()
            self.started[phase] = started
            self.emit(phase, 'start', started)
        except Exception:
            pass

    def end(self, phase):
        try:
            started = self.started.pop(phase, None)
            if started is not None:
                self.emit(phase, 'end', started)
        except Exception:
            pass

    def observed_closed(self):
        active_error = sys.exception()
        try:
            self.emit('cleanup', 'observed_closed', time.monotonic(), cleanup=True)
        except (KeyboardInterrupt, SystemExit):
            if active_error is None:
                raise
        except Exception:
            pass


@dataclass(frozen=True)
class ScriptedReportTransportFactory:
    log_path: str
    record_entry: bool = False
    claim_fixture: tuple | None = None

    def __call__(self, *, max_retries, timeout):
        assert type(max_retries) is int and max_retries == 0 and 0 < timeout <= 15
        return ScriptedReportTransport(self.log_path, record_entry=self.record_entry,
                                       claim_fixture=self.claim_fixture)


_VISIBLE_MARKDOWN = '\n\n``<!--` ``\n\n<https://x.test>\n\n<a@x.test>'


class ScriptedReportTransport:
    """Actual inherited ReportAgent consumes these raw cooperative SDK replies."""
    max_retries = 0

    def __init__(self, log_path, *, record_entry=False, claim_fixture=None):
        self.path, self.count, self.prose_count = Path(log_path), 0, 0
        self.record_entry = record_entry
        self.claim_fixture = claim_fixture
        self.previous_messages = set()
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kwargs):
        if self.record_entry:
            with self.path.open('a', encoding='utf-8', newline='\n') as output:
                output.write('{"entry":true}\n')
        assert kwargs['stream'] is False and 0 < kwargs['timeout'] <= 15
        tokens = kwargs.get('max_tokens', kwargs.get('max_completion_tokens'))
        assert type(tokens) is int and 1 <= tokens <= 4096
        self.count += 1
        assert self.count <= 64
        all_text = '\n'.join(message['content'] for message in kwargs['messages'])
        if self.claim_fixture:
            evidence_id, supported, wrong_actor, facts = self.claim_fixture
            received = {m['content'] for m in kwargs['messages'] if m['role'] != 'assistant'}
            new_messages = received - self.previous_messages
            self.previous_messages = received
        refs = re.findall(r'source:[0-9a-f-]{36}|native:(?:twitter|reddit):[0-9]+:[0-9a-f]{64}', all_text)
        sources = [value for value in refs if value.startswith('source:')]
        natives = [value for value in refs if value.startswith('native:')]
        if kwargs.get('response_format') is not None:
            assert not refs, 'Planning must not receive evidence keys before retrieval'
            content = json.dumps(dict(title='Recorded evidence report', summary='Source and native evidence are distinct.',
                sections=[dict(title='Source evidence'), dict(title='Observed native records')]))
        else:
            assert sources and natives, 'Connected prose must include both admitted reference types'
            slot = self.prose_count % 4
            self.prose_count += 1
            if slot == 0:
                content = '<tool_call>{"name":"quick_search","parameters":{"query":"source"}}</tool_call>'
            elif slot == 1:
                if self.claim_fixture:
                    assert any(fact in reply for reply in new_messages for fact in facts)
                content = '<tool_call>{"name":"panorama_search","parameters":{"query":"source"}}</tool_call>'
            elif slot == 2:
                match = re.fullmatch(r'native:([^:]+):([0-9]+):([0-9a-f]{64})', natives[0])
                content = '<tool_call>' + json.dumps(dict(name='recorded_native_events',
                    parameters=dict(platform=match[1], offset=int(match[2]), limit=1))) + '</tool_call>'
            else:
                content = ('Final Answer: Retained source assertions remain source evidence [[' + sources[0]
                    + ']]. The selected native log record is observed execution evidence [[' + natives[0]
                    + ']]. This narrative is interpretation, not a real-world prediction or billed-cost statement. '
                    'Literal hostile text <img src=x onerror=alert(1)> <script>inert</script> 猫 😀 stays quoted.')
                if self.claim_fixture:
                    assert any('[Recorded native observations;' in reply and natives[0] in reply
                               for reply in new_messages)
                    content += _VISIBLE_MARKDOWN + ''.join(f'\n\n- Claim: {claim} [[source:{evidence_id}]]'
                                       for claim in (supported, wrong_actor))
                    cite = f'[[source:{evidence_id}]]'
                    content += (f'\n\n<!--\n- Claim: Hidden comment. {cite}\n-->\n\n'
                                f'~~~~\n~~~\n~~~~\u00a0\n- Claim: Hidden fence. {cite}\n~~~~')
        with self.path.open('a', encoding='utf-8', newline='\n') as output:
            output.write(json.dumps(dict(call=self.count, response_format=kwargs.get('response_format'),
                timeout=kwargs['timeout'], max_tokens=tokens, stream=False, reference_keys=refs), ensure_ascii=True)+'\n')
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason='stop')],
                               usage=SimpleNamespace(completion_tokens=128, total_tokens=256))

    def close(self):
        with self.path.open('a', encoding='utf-8', newline='\n') as output:
            output.write(json.dumps(dict(closed=True, calls=self.count))+'\n')


def _claim_inputs(record, graph):
    passage = record.passages[0]
    word = re.search(r'[^\W\d_]+', passage.excerpt).group()
    actor = 'Fixture Stranger Orion'
    assert actor not in passage.excerpt
    facts = tuple(edge['fact'] for edge in graph['edges'] if edge['fact'])
    assert facts
    return passage, (str(passage.evidence_id), f'The passage contains “{word}”.',
                     f'{actor} is the actor described in the passage.', facts)


def _assert_claim_review(markdown, fixture, record, passage, scope, graph):
    evidence_id, supported, wrong_actor, _ = fixture
    original, heading, review = markdown.partition('\n\n## Source claim review\n\n')
    assert heading and 'Semantic support: not_reviewed.' in review
    assert _VISIBLE_MARKDOWN in original.replace('\r\n', '\n')
    for claim in ('Hidden comment.', 'Hidden fence.'):
        assert f'- Claim: {claim} [[source:{evidence_id}]]' in original
    _, fence, rows = review.partition('```jsonl\n')
    assert fence
    rows, fence, _ = rows.partition('```\n')
    assert fence
    provider_sources = sorted(
        ({'kind': kind, 'provider_id': item['uuid']} for kind in ('node', 'edge')
         for item in graph[kind + 's'] if evidence_id in item['evidence_ids']),
        key=lambda entry: (entry['kind'], entry['provider_id']))
    assert provider_sources
    actual = {}
    for line in rows.split('\n'):
        if not line:
            continue
        row = json.loads(line)
        claim = row['claim']
        assert original.split('\n')[row['report_line'] - 1].rstrip('\r') == f'- Claim: {claim} [[source:{evidence_id}]]'
        assert (row['project_id'], row['evidence_id'], row['source_revision'], row['source_name'],
                row['source_sha256']) == (str(scope.project_id), evidence_id, str(record.source_revision),
                                          record.name, record.text_sha256)
        assert (row['page'], row['start'], row['end'], row['excerpt'], row['excerpt_sha256']) == (
            passage.page, passage.start, passage.end, record.text[passage.start:passage.end],
            hashlib.sha256(passage.excerpt.encode('utf-8')).hexdigest())
        assert row['provider_sources'] == provider_sources
        assert row['reference_integrity'] == 'resolved'
        actual[claim] = row['semantic_support_status']
    assert actual == {supported: 'not_reviewed', wrong_actor: 'not_reviewed'}


def _assert_four_format_restart(factory, directory, prep, scope, selected):
    from nexaweave_storage import SourceStore, NotFound
    from test_source_library_http_integration import _host, _exchange
    restart = directory / 'source-http-restarted'
    restart.mkdir()
    with _host(restart, scope, prep.display_graph_id) as (port, token, _):
        for record, snapshot in zip(selected.records, selected.snapshots, strict=True):
            status, _, reply = _exchange(port, 'GET',
                f'/api/source/item/{prep.display_graph_id}/{record.source_revision}', token=token)
            assert status == 200 and reply['data']['text'] == snapshot['text']
            assert reply['data']['passages'] == [
                {key: p[key] for key in ('evidence_id', 'start', 'end', 'page', 'excerpt_sha256')}
                for p in snapshot['passages']]
            assert SourceStore(factory).get_source('owner', scope.project_id, record.source_revision) == record
        revision = selected.revisions[0]
        route = f'/api/source/original/{prep.display_graph_id}/{revision}'
        status, headers, reply = _exchange(port, 'GET', route, token=token)
        assert status == 200 and headers['Cache-Control'] == 'no-store'
        assert headers['X-Content-Type-Options'] == 'nosniff'
        assert base64.b64decode(reply['data']['content_base64'], validate=True) == selected.pdf
        assert reply['data']['binary'] == selected.receipts[0]['binary']
        assert reply['data']['binary']['sha256'] == hashlib.sha256(selected.pdf).hexdigest()
        assert _exchange(port, 'GET', route)[0] == 401
        assert _exchange(port, 'GET', route, token='foreign-token')[0] == 401
        assert _exchange(port, 'GET', route, token=token, origin='http://denied.example')[0] == 403
        assert _exchange(port, 'GET', f'/api/source/original/foreign_graph/{revision}', token=token)[0] == 404
        assert _exchange(port, 'GET', f'/api/source/original/{prep.display_graph_id}/{uuid4()}', token=token)[0] == 404
    with pytest.raises(NotFound):
        SourceStore(factory).get_original('other', scope.project_id, selected.records[0].source_revision)
    for record, receipt in zip(selected.records, selected.receipts, strict=True):
        binary = (selected.upload_root / record.name).read_bytes()
        assert hashlib.sha256(binary).hexdigest() == receipt['extraction']['input_sha256']


def _assert_accounted(prep, expected, *, cap=12):
    status = prep.budget.status('owner', prep.account_id)
    assert status.cap_microusd == cap and status.accounted_ceiling_microusd == expected
    assert status.reserved_microusd == status.uncertain_microusd == 0
    assert status.remaining_microusd == cap - expected and status.actual_usage_microusd is None


@contextmanager
def _actual_graph_sources(factory, directory, monkeypatch, prep, scope, *, browser_intake=False, cap=12):
    """Actual installed Graphiti ingestion/read; only SDK model replies are canned."""
    from psycopg.conninfo import conninfo_to_dict
    from nexaweave_knowledge.contracts import OntologySpec
    from nexaweave_knowledge.operations import Ledger, CompletionReceipt
    from nexaweave_execution.budget import ReservationState
    from test_source_ingestion_http_integration import host, model_server, neo_scope
    from test_source_library_http_integration import _exchange
    from app.services.knowledge_read_facade import KnowledgeReadFacade
    from research_browser_intake import retain_four_formats
    assert _actual_graph_journey
    selected = retain_four_formats(factory, directory, prep, scope, browser_intake=browser_intake)
    ontology = OntologySpec(revision=uuid4(), entity_types=(
        {'name': 'Person', 'description': 'Named human'},
        {'name': 'Organization', 'description': 'Named organization'}), edge_types=(
        {'name': 'WORKS_FOR', 'description': 'Employment relationship',
         'source_targets': ({'source': 'Person', 'target': 'Organization'},)},))
    def verify_ingestion(record, data, operation):
        assert data['state'] == 'completed' and data['budget_state'] == 'settled'
        assert data['scope'] == scope.model_dump(mode='json')
        assert data['operation_id'] == str(operation) and data['ceiling_microusd'] == 1
        assert data['episode_id'] == str(scope.episode_uuid(operation))
        assert data['evidence_ids'] == [str(p.evidence_id) for p in record.passages]
        assert data['graph_ingestion_executed'] is True and data['actual_usage_microusd'] is None
        saved = Ledger(factory).get(scope, operation)
        with factory() as conn:
            capacity = prep.budget._row(conn, prep.account_id, operation)
        assert capacity.state == ReservationState.settled and capacity.ceiling_microusd == 1
        assert type(capacity.receipt) is CompletionReceipt and capacity.receipt == saved.receipt
        assert saved.receipt.json_value() == data['receipt']
        assert capacity.fingerprint == saved.fingerprint == data['fingerprint']
        assert capacity.scope_group_id == scope.group_id
        assert capacity.episode_id == saved.receipt.episode_id == scope.episode_uuid(operation)
        assert capacity.evidence_ids == tuple(p.evidence_id for p in record.passages)
        rows, _, _ = driver.execute_query(
            'MATCH (e:Episodic {uuid:$episode}), (m:MiroFishIngest {uuid:$episode}) '
            'RETURN e.group_id AS group_id,e.content AS content,m.status AS state,'
            'm.group_id AS marker_group,m.sha256 AS marker_sha256,'
            'm.fingerprint AS fingerprint,m.evidence_ids AS evidence_ids',
            episode=data['episode_id'], routing_='r')
        assert len(rows) == 1 and rows[0]['group_id'] == scope.group_id
        assert rows[0]['content'] == record.text and rows[0]['state'] == 'complete'
        assert rows[0]['marker_group'] == scope.group_id and rows[0]['marker_sha256'] == record.text_sha256
        assert hashlib.sha256(rows[0]['content'].encode()).hexdigest() == record.text_sha256
        assert rows[0]['fingerprint'] == data['fingerprint']
        assert rows[0]['evidence_ids'] == data['evidence_ids']
        return capacity.attempt_id

    _assert_accounted(prep, 0, cap=cap)
    with neo_scope(scope) as driver, model_server() as (model_port, records, errors, _):
        selected.ingestion = []

        def ingest_sources():
            with host(directory / 'actual-source-ingestion', scope, prep.display_graph_id,
                      prep.account_id, model_port, ceiling=1) as (port, token, _):
                initial = selected.records[1:] if _research_browser_journey else selected.records
                for index, record in enumerate(initial):
                    operation = uuid4()
                    payload = dict(schema_version=1, source_revision=str(record.source_revision),
                                   operation_id=str(operation), ontology=ontology.model_dump(mode='json'))
                    route = '/api/source/ingestion/execute/' + prep.display_graph_id
                    status, _, result = _exchange(port, 'POST', route, payload, token=token)
                    assert status == 200, result
                    data = result['data']
                    verify_ingestion(record, data, operation)
                    before = len(records)
                    assert _exchange(port, 'POST', route, payload, token=token)[2]['data'] == data
                    assert len(records) == before and errors == []
                    _assert_accounted(prep, index + 1, cap=cap)
                    selected.ingestion.append(data)
            assert records and errors == []
            assert {row['model'] for row in records} == {'fixture-generation', 'fixture-embedding'}

        if browser_intake:
            selected.ingest_companions = ingest_sources
        else:
            ingest_sources()
        pg = conninfo_to_dict(os.environ['PROJECT_STORE_POSTGRES_TEST_DSN'])
        child = dict(KNOWLEDGE_PRINCIPAL='owner', KNOWLEDGE_DISPLAY_GRAPH_ID=prep.display_graph_id,
            KNOWLEDGE_BOUND_SCOPE_JSON=scope.model_dump_json(), KNOWLEDGE_PG_HOST=pg['host'],
            KNOWLEDGE_PG_PORT=pg['port'], KNOWLEDGE_PG_DATABASE=pg['dbname'],
            KNOWLEDGE_PG_USER=pg['user'], KNOWLEDGE_PG_PASSWORD=pg['password'],
            KNOWLEDGE_NEO4J_URI='bolt://127.0.0.1:17687', KNOWLEDGE_NEO4J_USER='neo4j',
            KNOWLEDGE_NEO4J_PASSWORD=os.environ['KNOWLEDGE_TEST_PASSWORD'])
        settings = replace(prep.settings, python=os.environ['KNOWLEDGE_PYTHON'],
            bootstrap=os.environ['KNOWLEDGE_BOOTSTRAP_SCRIPT'], child_environment=child)
        reader = KnowledgeReadFacade(settings)
        prep.settings, prep.reader = settings, reader
        selected.model_records, selected.model_errors = records, errors

        def verify_complete():
            before_reads = len(records)
            assert len({data['operation_id'] for data in selected.ingestion}) == 4
            assert len({data['episode_id'] for data in selected.ingestion}) == 4
            graph = reader.graph_data(prep.display_graph_id)
            assert graph['graph_id'] == prep.display_graph_id and graph['nodes'] and graph['edges']
            expected = {p['evidence_id'] for source in selected.snapshots for p in source['passages']}
            linked = {uid for fact in graph['nodes'] + graph['edges'] for uid in fact['evidence_ids']}
            assert linked == expected
            assert all({p['evidence_id'] for p in source['passages']} & linked for source in selected.snapshots)
            _assert_accounted(prep, 4, cap=cap)
            assert len(records) == before_reads and errors == []
            selected.graph = graph
            selected.ingestion_calls = before_reads

        if _research_browser_journey:
            selected.model_port = model_port
            selected.verify_ingestion = verify_ingestion
            selected.verify_complete = verify_complete
        else:
            verify_complete()
        yield selected
        assert len(records) == selected.ingestion_calls and errors == []


def _browse_saved_pdf(browser, factory, prep, scope, selected, *, cap=12):
    from nexaweave_knowledge.operations import Ledger, NotFound

    record = selected.records[0]
    source = {'source_revision': str(record.source_revision)}
    before = len(selected.model_records)
    _assert_accounted(prep, 3, cap=cap)
    saved = browser.perform('ontology-review', source)
    ontology = saved['ontology']
    assert any(entity.get('examples') for entity in ontology['entity_types'])
    assert all(item['attributes'] for item in ontology['entity_types'] + ontology['edge_types'])
    assert any('Entity' in (pair['source'], pair['target'])
               for edge in ontology['edge_types'] for pair in edge['source_targets'])
    planned = browser.perform('ontology-plan', dict(source, project_revision=saved['project_revision']))
    operation = UUID(planned['operation_id'])
    assert planned['source_sha256'] == record.text_sha256
    assert planned['scope'] == scope.model_dump(mode='json')
    assert planned['episode_id'] == str(scope.episode_uuid(operation))
    assert planned['evidence_ids'] == [str(p.evidence_id) for p in record.passages]
    with pytest.raises(NotFound):
        Ledger(factory).get(scope, operation)
    with factory() as conn:
        assert prep.budget._row(conn, prep.account_id, operation) is None
    assert len(selected.model_records) == before and not selected.model_errors
    _assert_accounted(prep, 3, cap=cap)
    ref = dict(source, operation_id=str(operation))
    executed = browser.perform('ontology-execute', ref)
    attempt = selected.verify_ingestion(record, executed, operation)
    assert executed['fingerprint'] == planned['execution_fingerprint']
    selected.ingestion.append(executed)
    selected.verify_complete()
    assert len(selected.model_records) > before
    browser.restart()
    assert browser.perform('ontology-recover', ref) == executed
    assert selected.verify_ingestion(record, executed, operation) == attempt
    assert len(selected.model_records) == selected.ingestion_calls and not selected.model_errors
    _assert_accounted(prep, 4, cap=cap)


def _assert_delayed_seed_bridge(root, ready, raw_config, bridge):
    from contextlib import closing
    import sqlite3

    entry, = [file for file in ready['receipt']['files'] if file['name'] == 'simulation_config.json']
    assert (len(raw_config), hashlib.sha256(raw_config).hexdigest()) == (entry['size'], entry['sha256'])
    config = json.loads(raw_config)
    assert {key: config[key] for key in bridge} == bridge
    policy = config['information_bridge']
    assert policy == ready['options']['information_bridge'] and policy['distribution'] == 'shared'
    schedule = config['time_config']
    assert schedule['total_simulation_hours'] * 60 // schedule['minutes_per_round'] >= 2
    seeds = [(post['poster_agent_id'], post['content']) for post in config['event_config']['initial_posts']]
    assert len(seeds) == 5 and seeds[0] == seeds[2]
    assert seeds[2][1] == 'Repeated seed 猫 😀'

    origin = None
    for platform in ('twitter', 'reddit'):
        db_path = root / (platform + '_simulation.db')
        assert 0 < db_path.stat().st_size <= 32 * 1024 * 1024
        with closing(sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True)) as db:
            posts = db.execute('SELECT post_id,user_id,content FROM post ORDER BY post_id LIMIT 257').fetchall()
            traces = db.execute(
                "SELECT rowid,user_id,info FROM trace WHERE action='create_post' ORDER BY rowid LIMIT 257"
            ).fetchall()
        assert 5 < len(posts) == len(traces) <= 256
        assert [(json.loads(info)['post_id'], actor, json.loads(info)['content'])
                for _, actor, info in traces] == posts
        assert [(actor, content) for _, actor, content in posts[:5]] == seeds
        with (root / platform / 'actions.jsonl').open('rb') as stream:
            raw_actions = stream.read(1048577)
        assert 0 < len(raw_actions) <= 1048576
        records = [json.loads(line) for line in raw_actions.splitlines()]
        actions = [row for row in records if row.get('action_type') == 'CREATE_POST']
        assert all(row['success'] is True for row in actions)
        # Seeds carry serialized native acknowledgements. Autonomous actions
        # are read from the trace and carry the ID in action_args instead.
        assert [(json.loads(row['result'])['post_id'] if row['round'] == 0 or 'seed_transfer' in row['action_args']
                 else row['action_args']['post_id'], row['agent_id'], row['action_args']['content'])
                for row in actions] == posts
        assert [row['round'] for row in actions[:5]] == [0] * 5
        assert sum(row['round'] == 0 for row in actions) == 5
        for event in ('round_start', 'round_end'):
            assert [row['round'] for row in records if row.get('event_type') == event] == [0, 1, 2]
        for marker in (row for row in records if row.get('event_type') == 'round_end'):
            assert marker['actions_count'] == sum(
                row.get('round') == marker['round'] and 'action_type' in row for row in records)

        transfers = [row for row in records if 'seed_transfer' in row.get('action_args', {})]
        normal = [row for row in actions[5:] if row not in transfers]
        assert {row['round'] for row in normal} == {1, 2}
        assert all(row['action_args']['content'] not in {content for _, content in seeds} for row in normal)
        if platform == 'twitter':
            assert not transfers and posts[0][0] != posts[2][0] and traces[0][0] != traces[2][0]
            origin = dict(source_ordinal=2, twitter_post_id=posts[2][0], twitter_trace_id=traces[2][0])
        else:
            transfer, = transfers
            at = actions.index(transfer)
            assert transfer['round'] == 2
            assert posts[at][1:] == seeds[2]
            assert transfer['action_args']['seed_transfer'] == dict(
                origin, reddit_post_id=posts[at][0], reddit_trace_id=traces[at][0],
                source_platform='twitter', destination_platform='reddit', transformation='verbatim')
            # The Reddit database uses wall time. Use the native journal ordering.
            end_of_one, = [i for i, row in enumerate(records)
                           if row.get('event_type') == 'round_end' and row['round'] == 1]
            round_two_decisions = [i for i, row in enumerate(records)
                                   if row.get('round') == 2 and 'action_type' in row and row is not transfer]
            assert round_two_decisions and end_of_one < records.index(transfer) < round_two_decisions[0]
            assert at == 5 + sum(row['round'] == 1 for row in actions)


@pytest.fixture(scope='module')
def factory():
    from test_native_launch_store import factory as actual_factory
    return actual_factory.__wrapped__()


@pytest.mark.asyncio
@pytest.mark.parametrize('profile', [
    'ordinary', 'cooperative-heartbeat',
    pytest.param('caller-cancel', marks=pytest.mark.connected_report_caller_cancel),
])
async def test_actual_native_receipt_to_inherited_report_preserves_inputs_and_disabled_reads(factory, tmp_path, monkeypatch, profile, capsys):
    from test_connected_preparation_native_launch import RichConnectedChat
    from test_preparation_store import real_host, request, reference as prep_reference
    from test_native_launch_store import migrate_all, launch_host, declaration
    from test_native_launch_api import reference as native_reference
    from test_temporal_connected_launch import loopback_client, temporal_bridge
    from nexaweave_execution.temporal_preparation_host import TemporalPreparationHost
    from nexaweave_execution.temporal_native_host import TemporalNativeHost, NativeWorkflowRef
    from nexaweave_execution.temporal_report import TemporalReportHost
    from nexaweave_execution.report_store import migrate as migrate_reports
    from app.services.durable_report_host import DurableReportHost
    from app.services.report_models import BoundedReportModelFactory
    from app.services.connected_report_client import digest, validate_read, validate_download, ReportError

    slow_authorization = profile == 'cooperative-heartbeat'
    caller_cancel = profile == 'caller-cancel'
    assert not caller_cancel or not (_actual_graph_journey or _research_browser_journey)
    assert not (_actual_graph_journey and slow_authorization)
    assert not _research_browser_journey or (_actual_graph_journey and not slow_authorization)
    assert not _paired_seed_bridge_browser or (_research_browser_journey and profile == 'ordinary')
    bridge = dict(information_bridge=dict(source='twitter', distribution='shared', seed_index=2,
                                          enabled=True, delay_rounds=1, transform='verbatim'))
    seed_types = ['Person', 'Organization']
    class SeedChat(RichConnectedChat):
        def create(self, **kwargs):
            response = super().create(**kwargs)
            if 'hot_topics' in kwargs['messages'][-1]['content']:
                response.choices[0].message.content = json.dumps(dict(hot_topics=['recorded evidence'],
                    narrative_direction='Offline native-to-report binding', initial_posts=[
                        dict(poster_type=seed_types[0], content='Repeated seed 猫 😀'),
                        dict(poster_type=seed_types[1], content='Organisation B'),
                        dict(poster_type=seed_types[0], content='Repeated seed 猫 😀'),
                        dict(poster_type=seed_types[1], content='Organisation D'),
                        dict(poster_type=seed_types[0], content='Final same actor E')]), ensure_ascii=False)
            elif _paired_seed_bridge_browser and 'total_simulation_hours' in kwargs['messages'][-1]['content']:
                message = response.choices[0].message
                schedule = json.loads(message.content)
                schedule.update(total_simulation_hours=2, peak_hours=[0, 1])
                message.content = json.dumps(schedule)
            return response

    phases = FixturePhases('report-' + profile)
    phases.start('setup')
    monkeypatch.chdir(tmp_path)
    migrate_all(factory)
    with factory() as conn:
        migrate_reports(conn)
    temporal = await loopback_client()
    input_artifacts = tmp_path/'native-inputs'
    input_artifacts.mkdir()
    prep, source_scope, retained, chat, _, projection_transport = real_host(
        factory, input_artifacts, cap=12, chat=SeedChat(), ceiling=2 if _actual_graph_journey else 4)
    with ExitStack() as actual_graph_lifecycle:
        selected = None
        if _actual_graph_journey:
            selected = await asyncio.to_thread(actual_graph_lifecycle.enter_context,
                _actual_graph_sources(factory, tmp_path, monkeypatch, prep, source_scope,
                                      browser_intake=_research_browser_journey))
        loop = asyncio.get_running_loop()
        preparation = TemporalPreparationHost(client=temporal, task_queue='mf-report-prep-'+uuid4().hex,
            trusted_host=prep, allow_dispatch=lambda: True)
        prep.scheduler = preparation.scheduler_for(loop)
        native_host = launch_host(prep, factory, ceiling=2 if _actual_graph_journey else 4)
        native_owners = []
        def construct(native_request):
            owner = native_host.supervisor_factory(native_request)
            native_owners.append(owner)
            return owner
        native = TemporalNativeHost(client=temporal, task_queue='mf-report-native-'+uuid4().hex,
            trusted_principal='owner', supervisor_factory=construct, allow_dispatch=lambda: True)
        native_host.attach_temporal(native, temporal_bridge(native, loop))
        native_row = None
        report_enabled = [True]
        report_log = tmp_path/'actual-report-sdk-requests.jsonl'
        limits = dict(max_calls=64, max_input_bytes=262144, max_output_tokens=4096, max_run_seconds=120)
        report_reader = prep.reader
        reader_wait_log = tmp_path/'owned-reader-waits.jsonl'
        slow_counter = tmp_path/'first-authorization-reader-count'
        if slow_authorization:
            # Main fixture replaces only the existing synthetic projection byte
            # transport with actual owned children. It does not claim graph quality.
            from dataclasses import replace
            from app.services.knowledge_read_facade import KnowledgeReadFacade
            facts = {}
            for kind in ('node', 'edge'):
                wire = json.dumps(dict(payload=dict(kind=kind), request_id=str(uuid4()))).encode()
                facts[kind] = json.loads(projection_transport.call(wire))['result']['facts']
            bootstrap = tmp_path/'slow-projection-child.py'
            # The same synthetic projection backs one-shot lookups and the
            # owned, multi-page graph reader. Delay each page, not each process.
            transport = (
                'import json,sys,time\nfrom pathlib import Path\n'
                f'facts={facts!r}\ncounter=Path({str(slow_counter)!r})\nlog=Path({str(reader_wait_log)!r})\n'
                'def project(raw):\n'
                ' request=json.loads(raw)\n'
                ' remaining=int(counter.read_text()) if counter.exists() else 0\n'
                ' if remaining:\n  counter.write_text(str(remaining-1))\n  start=time.perf_counter()\n  elapsed=time.perf_counter()-start\n'
                '  while elapsed < 4.25:\n   time.sleep(4.25-elapsed)\n   elapsed=time.perf_counter()-start\n'
                '  with log.open("a",encoding="utf-8") as stream: stream.write(json.dumps(dict(elapsed=elapsed))+"\\n")\n'
                ' return json.dumps(dict(version=1,request_id=request["request_id"],ok=True,result=dict(schema_version=1,facts=facts[request["payload"]["kind"]],next_cursor=None)),ensure_ascii=False).encode()\n')
            bootstrap.write_text(transport +
                'header=sys.stdin.buffer.read(4)\nreply=project(sys.stdin.buffer.read(int.from_bytes(header,"big")))\n'
                'sys.stdout.buffer.write(len(reply).to_bytes(4,"big")+reply)\nsys.stdout.buffer.flush()\n', encoding='utf-8')
            bootstrap.with_name('read_session_bootstrap.py').write_text(transport +
                'import asyncio\nfrom nexaweave_knowledge.read_session import serve_read_session\n'
                'class Projection:\n'
                ' async def dispatch(self, raw, *, principal):\n  return project(raw)\n'
                f'asyncio.run(serve_read_session(Projection(), principal="owner", scope={dict(prep.settings.scope)!r}, '
                'input_stream=sys.stdin.buffer, output_stream=sys.stdout.buffer))\n', encoding='utf-8')
            settings = replace(prep.settings, python=str(Path(sys.executable).resolve()),
                               bootstrap=str(bootstrap), child_environment={})
            report_reader = KnowledgeReadFacade(settings)
        def scripted(claims=None):
            return BoundedReportModelFactory(
                ScriptedReportTransportFactory(str(report_log), caller_cancel, claims), 'scripted-report', limits)

        reports = DurableReportHost(settings=prep.settings, connection_factory=factory, read_facade=report_reader,
            native_launch_host=native_host, artifact_root=tmp_path/'reports', account_id=prep.account_id,
            ceiling_microusd=4, authorize=lambda: report_enabled[0], model_label='scripted offline inherited report',
            limits=limits, model_factory=scripted(), scheduler=lambda _: None)
        report_temporal = TemporalReportHost(client=temporal, task_queue='mf-report-body-'+uuid4().hex,
            trusted_host=reports, allow_dispatch=lambda: report_enabled[0])
        if slow_authorization:
            original_generate = reports.generate
            def generate_with_slow_first_authorization(wire, *, heartbeat=None, cancelled=None):
                slow_counter.write_text('4', encoding='ascii')
                return original_generate(wire, heartbeat=heartbeat, cancelled=cancelled)
            reports.generate = generate_with_slow_first_authorization
        reports.scheduler = report_temporal.scheduler_for(loop)
        try:
            phases.end('setup')
            async with preparation.worker(), native.worker(), report_temporal.worker(), AsyncExitStack() as browser_lifecycle:
                browser = None
                if _research_browser_journey:
                    from research_browser_fixture import ResearchBrowserSession
                    browser = await browser_lifecycle.enter_async_context(
                        ResearchBrowserSession(tmp_path, prep, native_host, reports, selected, report_log))
                    browser.ordered_sources()
                    assert not selected.model_records and not selected.model_errors
                    _assert_accounted(prep, 0)
                    await asyncio.to_thread(selected.ingest_companions)
                    await asyncio.to_thread(_browse_saved_pdf, browser, factory, prep, source_scope, selected)
                phases.start('preparation-plan-start')
                payload = request(retained)
                if selected is not None:
                    payload = dict(request(selected.records[0]), schema_version=2, source_revisions=selected.revisions[:])
                payload['options'].update(types=['Person','Organization'], max_agents=2, max_rounds=1)
                if _paired_seed_bridge_browser:
                    payload['options'].update(platforms=['twitter', 'reddit'], max_rounds=2, **bridge)
                if browser:
                    payload['options']['simulation_requirement'] += '。使用 Twitter 和 Reddit。'
                    planned = await asyncio.to_thread(browser.perform, 'preparation-plan', payload)
                else:
                    planned = await asyncio.to_thread(prep.plan, payload)
                if selected is not None:
                    assert len(planned['actors']) == 2
                    seed_types[:] = [actor['labels'][0] for actor in planned['actors']]
                if browser:
                    await asyncio.to_thread(browser.perform, 'preparation-start')
                else:
                    await asyncio.to_thread(prep.start, prep_reference(planned))
                preparation_row = prep.store.get('owner', planned['operation_id'])
                if selected is not None:
                    assert planned['schema_version'] == 2
                    assert planned['source'] == planned['sources'][0]
                    assert planned['sources'] == [{key: source[key] for key in
                        ('source_revision', 'source_name', 'source_sha256')} for source in selected.snapshots]
                    assert preparation_row.frozen['sources'] == selected.snapshots
                    assert preparation_row.frozen['request']['source_revisions'] == selected.revisions
                phases.end('preparation-plan-start')
                phases.start('preparation-result')
                await asyncio.wait_for(temporal.get_workflow_handle(preparation_row.dispatch.workflow_id).result(), 60)
                if browser:
                    ready = await asyncio.to_thread(browser.perform, 'preparation-ready')
                else:
                    ready = await asyncio.to_thread(prep.status, prep_reference(planned))
                assert ready['state']=='ready' and not ready['simulation_executed']
                phases.end('preparation-result')
                if _paired_seed_bridge_browser:
                    assert ready['plan_sha256'] == planned['plan_sha256']
                    assert ready['operation_id'] == planned['operation_id']
                    assert (ready['options'] == planned['options'] == payload['options']
                            == preparation_row.frozen['request']['options'])
                input_root = prep.root/ready['receipt']['simulation_id']
                original_inputs = {f['name']:(input_root/f['name']).read_bytes() for f in ready['receipt']['files']}
                if selected is not None:
                    assert prep.store.get('owner', planned['operation_id']).frozen['sources'] == selected.snapshots
                    grounding = json.loads(original_inputs['source_grounding.json'])
                    expected_evidence = {p['evidence_id'] for source in selected.snapshots for p in source['passages']}
                    projected = {node['uuid']: node for node in preparation_row.frozen['graph']['nodes']}
                    assert set(grounding) == {actor['source_entity_uuid'] for actor in planned['actors']}
                    for uid, actor in grounding.items():
                        assert actor['source_entity_uuid'] == uid
                        assert actor['evidence_ids'] == projected[uid]['evidence_ids']
                        assert set(actor['evidence_ids']) <= expected_evidence
                    linked = {uid for fact in preparation_row.frozen['graph']['nodes'] +
                              preparation_row.frozen['graph']['edges'] for uid in fact['evidence_ids']}
                    assert linked == expected_evidence
                    from nexaweave_execution.preparation_contracts import PreparedBudgetReceipt
                    from uuid import UUID
                    with factory() as conn:
                        capacity = prep.budget._row(conn, prep.account_id, UUID(planned['operation_id']))
                    assert capacity.ceiling_microusd == 2 and type(capacity.receipt) is PreparedBudgetReceipt
                    assert capacity.state.value == 'settled'
                    assert capacity.receipt.operation_id == UUID(planned['operation_id'])
                    assert capacity.receipt.attempt_id == capacity.attempt_id
                    assert capacity.receipt.fingerprint == capacity.fingerprint
                    assert capacity.receipt.artifact_sha256 == ready['receipt']['artifact_sha256']
                    _assert_accounted(prep, 6)
                    if profile == 'ordinary' and sys.platform == 'linux':
                        from test_preparation_store import assert_installed_prepared_profile

                        await asyncio.to_thread(assert_installed_prepared_profile, prep, ready,
                            original_inputs, selected.revisions[0], monkeypatch, tmp_path)
                        with capsys.disabled():
                            print('NEXAWEAVE_W13_DISTINCT_PROFILE_READER_CLOSED', flush=True)
                phases.start('native-plan-start')
                if browser:
                    launch = await asyncio.to_thread(browser.perform, 'native-start', declaration(planned))
                else:
                    launch = await asyncio.to_thread(native_host.plan, declaration(planned))
                    await asyncio.to_thread(native_host.start, native_reference(launch))
                native_row = native_host.store.get('owner', launch['request']['run_id'])
                if selected is not None:
                    assert native_row.frozen['identity']['preparation'] == launch['preparation']
                    assert launch['preparation']['operation_id'] == planned['operation_id']
                    assert launch['preparation']['plan_sha256'] == planned['plan_sha256']
                    assert native_row.request.artifact_sha256 == ready['receipt']['artifact_sha256']
                    assert native_row.request.simulation_id == ready['receipt']['simulation_id']
                phases.end('native-plan-start')
                phases.start('native-result')
                native_receipt = await asyncio.wait_for(native.result(native_row.request, NativeWorkflowRef(**native_row.workflow)), 180)
                assert native_receipt.outcome=='completed' and len(native_owners)==1
                if browser:
                    launch = await asyncio.to_thread(browser.perform, 'native-ready')
                else:
                    launch = await asyncio.to_thread(native_host.status, native_reference(launch))
                assert launch['state']=='completed' and launch['receipt']==native_receipt.to_wire()
                if selected is not None:
                    from nexaweave_execution.native_launch_contracts import NativeBudgetReceipt
                    with factory() as conn:
                        capacity = prep.budget._row(conn, prep.account_id, native_row.run_id)
                    assert capacity.ceiling_microusd == 2 and type(capacity.receipt) is NativeBudgetReceipt
                    assert capacity.state.value == 'settled' and capacity.receipt.native_receipt == native_receipt
                    assert capacity.receipt.operation_id == native_row.run_id
                    assert capacity.receipt.attempt_id == capacity.attempt_id
                    assert capacity.receipt.launch_sha256 == launch['launch_sha256']
                    assert capacity.receipt.fingerprint == capacity.fingerprint
                    _assert_accounted(prep, 8)
                if _paired_seed_bridge_browser:
                    assert native_row.request.platforms == ('twitter', 'reddit')
                    assert native_row.request.max_rounds == 2
                    assert launch.get('checkpoint') in (None, {'mode': 'fresh'})
                    await asyncio.to_thread(_assert_delayed_seed_bridge, input_root, ready,
                                            original_inputs['simulation_config.json'], bridge)
                phases.end('native-result')
                original_outputs = {name:(input_root/name).read_bytes() for platform in ('twitter','reddit')
                    for name in (platform+'_simulation.db', platform+'/actions.jsonl')}
                claims = None
                if selected is not None:
                    record = selected.records[0]
                    passage, claims = _claim_inputs(record, selected.graph)
                    reports.model_factory = scripted(claims)
                phases.start('report-plan-start')
                declared = dict(schema_version=1, report_id=str(uuid4()), launch_id=str(native_row.run_id),
                    launch_sha256=launch['launch_sha256'], requirement='Distinguish retained source and actual observed records.',
                    output_language='en', native_windows=None)
                if selected is not None:
                    declared.update(schema_version=2, source_revisions=selected.revisions[:])
                if browser:
                    reviewed = await asyncio.to_thread(browser.perform, 'report-start', declared)
                    assert reviewed['state'] == 'planned' and browser.report_plan_no_calls
                else:
                    reviewed = await asyncio.to_thread(reports.plan, declared)
                    assert reviewed['state']=='planned' and not report_log.exists()
                reference = dict(schema_version=1, report_id=reviewed['report_id'], plan_sha256=reviewed['plan_sha256'])
                if caller_cancel:
                    from test_report_store import _assert_report_caller_cancel

                    phases.end('report-plan-start')
                    await _assert_report_caller_cancel(reports, reference, temporal, factory,
                                                       prep.budget, report_log, monkeypatch)
                    assert all((input_root/name).read_bytes()==raw for name,raw in {**original_inputs,**original_outputs}.items())
                    return
                if not browser:
                    await asyncio.to_thread(reports.start, reference)
                row = reports.store.get('owner', reference['report_id'], reference['plan_sha256'])
                if selected is not None:
                    assert row.frozen['context']['schema_version'] == 2
                    assert row.frozen['context']['sources'] == selected.snapshots
                    assert row.frozen['identity']['binding']['source_set'] == dict(
                        schema_version=1, source_revisions=selected.revisions)
                    assert row.frozen['identity']['binding']['preparation'] == launch['preparation']
                    assert row.frozen['identity']['binding']['native']['run_id'] == str(native_row.run_id)
                    assert row.frozen['identity']['context_sha256'] == digest(row.frozen['context'])
                phases.end('report-plan-start')
                phases.start('report-result-proof')
                await asyncio.wait_for(temporal.get_workflow_handle(row.workflow['workflow_id']).result(), 180)
                completed = await asyncio.to_thread(reports.status, reference)
                assert completed['state']=='completed' and completed['cleanup']==dict(known=True,pending=False,owner_thread_alive=False)
                assert completed['receipt']['manifest_sha256']==digest(completed['manifest'])
                assert completed['receipt_sha256']==digest(completed['receipt'])
                assert completed['receipt']['semantic_support_status']=='not_reviewed'
                if slow_authorization:
                    waits = [json.loads(line)['elapsed'] for line in reader_wait_log.read_text().splitlines()]
                    assert len(waits) == 4 and sum(waits) > 15
                    assert all(4.25 <= seconds < 15 for seconds in waits), waits
                    assert slow_counter.read_text() == '0'
                    # Real Temporal server accepted the unchanged 15-second
                    # heartbeat workflow while initial full authorization exceeded it.
                    from temporalio.api.enums.v1 import EventType
                    history = await temporal.get_workflow_handle(row.workflow['workflow_id']).fetch_history()
                    assert not any(event.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_TIMED_OUT
                                   for event in history.events)
                from nexaweave_execution.report_contracts import ReportBudgetReceipt, budget_episode, budget_fingerprint
                from nexaweave_execution.budget import ReservationState
                with factory() as conn:
                    report_capacity = native_host.budget._row(conn, prep.account_id, row.report_id)
                assert report_capacity.state == ReservationState.settled and type(report_capacity.receipt) is ReportBudgetReceipt
                assert report_capacity.attempt_id == row.attempt_id and report_capacity.receipt.operation_id == row.report_id
                assert report_capacity.receipt.attempt_id == row.attempt_id and report_capacity.receipt.plan_sha256 == completed['plan_sha256']
                assert report_capacity.fingerprint == report_capacity.receipt.fingerprint == budget_fingerprint(completed['plan_sha256'])
                assert report_capacity.episode_id == budget_episode(report_capacity.scope_group_id, row.report_id)
                assert report_capacity.evidence_ids == () and report_capacity.ceiling_microusd == 4
                assert report_capacity.receipt.report_receipt == completed['receipt']
                assert report_capacity.receipt.report_receipt_sha256 == completed['receipt_sha256']
                assert ReportBudgetReceipt.from_wire(report_capacity.receipt.json_value()) == report_capacity.receipt
                if selected is not None:
                    _assert_accounted(prep, 12)
                calls = [json.loads(line) for line in report_log.read_text(encoding='utf-8').splitlines()]
                assert calls[-1]['closed'] and 1<=calls[-1]['calls']<=64 and any(c.get('response_format') for c in calls)
                phases.end('report-result-proof')
                phases.start('report-protected-reads-exports-recovery')
                report_enabled[0]=False
                before_calls=report_log.read_bytes()
                before_budget=native_host.budget.status('owner',prep.account_id)
                assert before_budget.accounted_ceiling_microusd==12
                assert before_budget.remaining_microusd == 0 and before_budget.actual_usage_microusd is None
                before_journal=reports.store.get('owner',reference['report_id'],reference['plan_sha256'])
                if browser:
                    read = await asyncio.to_thread(browser.perform, 'report-read')
                else:
                    read=await asyncio.to_thread(reports.read,reference)
                validate_read(read,prep.display_graph_id,reports.scope_dto,reference,'owner')
                assert read['report']['receipt']==completed['receipt'] and '[[source:' in read['content'] and '[[native:' in read['content']
                assert not read['report']['authorization']['model_calls_enabled']
                for kind in ('report','outline','evidence','native_evidence','metadata','section'):
                    body=dict(reference,kind=kind,section_index=1 if kind=='section' else None)
                    downloaded=await asyncio.to_thread(reports.download,body)
                    validate_download(downloaded,body,completed)
                    artifact=downloaded['artifact'];raw=base64.b64decode(artifact['content_base64'],validate=True)
                    assert len(raw)==artifact['size'] and hashlib.sha256(raw).hexdigest()==artifact['sha256']
                    if claims and kind == 'report':
                        assert raw == read['content'].encode('utf-8')
                        _assert_claim_review(read['content'], claims, record, passage, source_scope, selected.graph)
                        from app.services.report_claim_passages import claim_review_block
                        assert not claim_review_block(read['content'] + '\n<!--', row.frozen['context'], 65536)
                    if claims and kind == 'metadata':
                        assert json.loads(raw)['markdown_content'] == read['content']
                    if selected is not None and kind == 'native_evidence':
                        evidence = json.loads(raw)
                        assert evidence['schema_version'] == 2
                        assert evidence['source_set'] == dict(schema_version=1, source_revisions=selected.revisions)
                        assert evidence['sources'] == [{key: source[key] for key in
                            ('source_revision', 'source_name', 'source_sha256', 'passages')} for source in selected.snapshots]
                        assert evidence['context_sha256'] == digest(row.frozen['context'])
                        assert evidence['native'] == row.frozen['identity']['binding']['native']
                        assert {key[7:] for key in evidence['reference_keys'] if key.startswith('source:')} == expected_evidence
                assert reports.store.get('owner',reference['report_id'],reference['plan_sha256'])==before_journal
                assert native_host.budget.status('owner',prep.account_id)==before_budget and report_log.read_bytes()==before_calls
                assert all((input_root/name).read_bytes()==raw for name,raw in {**original_inputs,**original_outputs}.items())
                recovered=await asyncio.to_thread(reports.start,reference)
                assert recovered['receipt']==completed['receipt'] and report_log.read_bytes()==before_calls
                if selected is not None:
                    assert reports.store.get('owner', reference['report_id']).frozen['context']['sources'] == selected.snapshots
                    assert prep.store.get('owner', planned['operation_id']).frozen['sources'] == selected.snapshots
                    if browser:
                        await asyncio.to_thread(browser.restart)
                        await asyncio.to_thread(browser.perform, 'pdf-read-after-restart')
                    else:
                        await asyncio.to_thread(_assert_four_format_restart, factory, tmp_path, prep, source_scope, selected)
                    assert native_host.budget.status('owner', prep.account_id) == before_budget
                    assert report_log.read_bytes() == before_calls
                phases.end('report-protected-reads-exports-recovery')
                phases.start('foreign-report-read-refusal')
                foreign=dict(reference,report_id=str(uuid4()))
                with pytest.raises(ReportError):
                    await asyncio.to_thread(reports.read,foreign)
                assert report_log.read_bytes()==before_calls
                phases.end('foreign-report-read-refusal')
        finally:
            for owner in native_owners:
                assert await asyncio.to_thread(owner.close,20)
            if native_row is not None:
                local=await native.retry_cleanup(native_row.request)
                assert not local.cleanup_pending and not local.owner_thread_alive
            phases.observed_closed()
