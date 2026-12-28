"""Synthetic reconstruction of the four-section failure shape, without network or saved user data."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.services import review_artifacts
from app.services.report_agent import ReportManager, ReportStatus
from app.services.report_dependencies import create_connected_report_agent
from app.services.report_reviews import Reviews
from test_connected_report_sources import selected_context, source_record, reset_references, uid


def _tool(name, **parameters):
    return '<tool_call>' + json.dumps(dict(name=name, parameters=parameters)) + '</tool_call>'


def _script(monkeypatch, tmp_path, fault=None):
    monkeypatch.setattr(ReportManager, 'REPORTS_DIR', str(tmp_path))
    context = selected_context()
    context['sources'] = [
        source_record(uid(9), 'Original', 'East has 40 seats. West has 25 seats.', uid(8)),
        source_record(uid(31), 'Correction', 'The corrected East capacity is 32 seats.', uid(32)),
    ]
    context['binding']['source'] = {k: context['sources'][0][k] for k in context['binding']['source']}
    reset_references(context)
    old, new, native, other = ['[[' + key + ']]' for key in context['binding']['reference_keys']]
    sections = [
        f'The original listed 40 East seats. {old} The correction lists 32. {new}',
        f'West has 25 seats separately. {old}',
        f'East changed by 32 − 40 = −8 seats, or −8 ÷ 40 = −20%. {old} {new}',
        f'A simulated post was recorded. {native}\nThe sources do not establish a fire inspection. {new}',
    ]
    quick = _tool('quick_search', query='East capacity', limit=3)
    insight = _tool('insight_forge', query='Compare versions', report_context='Capacity')
    event = _tool('recorded_native_events', platform='twitter', offset=0, limit=1)
    panorama = _tool('panorama_search', query='West', include_expired=True)
    calls = ['outline']

    def chat(**kwargs):
        number = len(calls) + 1
        calls.append(number)
        i, turn = divmod(number - 2, 4)
        if number == 8:
            if fault == 'timeout':
                raise TimeoutError('private transport detail')
            if fault == 'tool':
                return _tool('recorded_native_events', platform='twitter', offset=99, limit=1)
            if fault == 'mixed':
                return event + ' Final Answer: not accepted'
            if fault == 'early':
                return 'Final Answer: too early ' + old
        if number == 9 and fault == 'unread':
            return 'Final Answer: Other platform ' + other
        return [quick, panorama if i else event, event if i else insight, 'Final Answer: ' + sections[i]][turn]

    outline = dict(title='Capacity', summary='Scope and limitations',
                   sections=[dict(title=name) for name in ('Editions', 'West', 'Change', 'Simulation')])
    model = SimpleNamespace(chat=chat, chat_json=lambda **kw: deepcopy(outline))
    agent = create_connected_report_agent(context, requirement='Compare two editions',
                                          output_language='en', model_client=model)
    # Replay the first section's third observation locally. No nested model
    # requests or private provider output are needed for this fixture.
    agent.zep_tools.insight_forge = lambda **kw: SimpleNamespace(to_text=lambda: 'Two editions')
    if fault == 'persistence':
        save = ReportManager.save_section
        def write(key, index, section):
            if index == 2:
                raise OSError('private path')
            return save(key, index, section)
        monkeypatch.setattr(ReportManager, 'save_section', staticmethod(write))
    key = str(uuid4())
    progress = []
    report = agent.generate_report(report_id=key, progress_callback=lambda stage, percent, msg: progress.append(percent))
    return report, calls, progress, context


@pytest.mark.parametrize('fault,code,requests', [
    ('timeout', 'report_provider_timeout', 8),
    ('tool', 'report_tool_execution', 8),
    ('mixed', 'report_provider_response', 8),
    ('early', 'report_section_validation', 8),
    ('unread', 'report_unsupported_citation', 9),
    ('persistence', 'report_persistence', 9),
])
def test_section_two_stops_without_retry_or_publication(monkeypatch, tmp_path, fault, code, requests):
    report, calls, progress, _ = _script(monkeypatch, tmp_path, fault)
    root = tmp_path / report.report_id
    assert report.status == ReportStatus.FAILED and report.error == code
    assert len(calls) == requests
    if requests == 8:
        assert progress[-1] == 44
    assert (root / 'section_01.md').is_file()
    assert not (root / 'section_02.md').exists() and not (root / 'full_report.md').exists()
    saved = (root / 'meta.json').read_text(encoding='utf-8')
    assert json.loads(saved)['error'] == code and 'private' not in saved
    assert ReportManager.get_report(report.report_id).status == ReportStatus.FAILED


def test_reopen_both_editions_occurrence_and_three_claim_assessments(monkeypatch, tmp_path):
    report, calls, progress, context = _script(monkeypatch, tmp_path)
    assert report.status == ReportStatus.COMPLETED and len(calls) == 17 and progress[-1] == 100
    target = dict(kind='report', report_id=report.report_id, plan_sha256='a' * 64)
    def read(method, graph, payload):
        assert method == 'read' and payload['report_id'] == report.report_id
        saved = ReportManager.get_report(report.report_id)
        return dict(content=saved.markdown_content)
    facade = SimpleNamespace(execute=read, host=SimpleNamespace(_row=lambda _: SimpleNamespace(frozen=dict(context=context))))
    settings = SimpleNamespace(display_graph_id='display-1')
    def reopen():
        doc, snapshot = review_artifacts.external(settings, target, None, (facade,), None)
        return review_artifacts.anchor(doc, target, context['binding']['scope'], snapshot)
    doc = reopen()
    assert reopen() == doc and len(calls) == 17
    assert '−20%' in doc['markdown'] and '25 seats separately' in doc['markdown']
    assert [e['source_revision'] for e in doc['evidence'] if e['kind'] == 'source'] == [uid(9), uid(31)]
    assert [e['platform'] for e in doc['evidence'] if e['kind'] == 'simulation'] == ['twitter']
    reviews = object.__new__(Reviews)
    reviews.scope = context['binding']['scope']
    reviews.store = Mock()
    # Independent reviewer verdicts. Reference validation cannot infer support.
    for phrase, verdict, refs, reason in (
            ('correction lists 32', 'supported', [1], 'Corrected capacity'),
            ('original listed 40', 'contradicted', [0, 1], 'Challenge 40 as current, superseded by 32'),
            ('fire inspection', 'insufficient', [], 'No inspection evidence')):
        claim, = [row for row in doc['claims'] if phrase in row['text']]
        assert doc['markdown'][claim['start']:claim['end']] == claim['text']
        reviews.assess(doc, dict(target=target, claim_id=claim['id'], intent_id=str(uuid4()), expected=None,
                                verdict=verdict, refs=[doc['evidence'][i]['id'] for i in refs], reason=reason))
        assert reviews.store.save.call_args.args[5] == verdict
    assert reviews.store.save.call_count == 3
