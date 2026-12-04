"""Fixture custody and independent receipt checks for real browser source intake."""
import base64
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import UUID, uuid4


def _format_files(pdf_override=None):
    from nexaweave_storage.pdf import extract_pdf
    from test_pdf_source import pdf_bytes
    from test_document_source_integration import _package, _paragraph

    pdf = pdf_override if pdf_override is not None else pdf_bytes(['PDF assertions 猫', 'Second PDF page 雪'])
    markdown = '# Markdown assertions\n\nRetained **Markdown** evidence 猫.\n'
    plain = 'Plain text assertions 雪 😀\n'
    docx = _package(_paragraph('Office assertions 猫') +
                    '<w:tbl><w:tr><w:tc>' + _paragraph('Table evidence 雪') + '</w:tc></w:tr></w:tbl>')
    return [('original.pdf', 'pdf', pdf, extract_pdf(pdf, ordered=pdf_override is not None).text),
            ('notes.md', 'text', markdown, markdown),
            ('notes.txt', 'text', plain, plain),
            ('office.docx', 'docx', docx, 'Office assertions 猫\n\nTable evidence 雪')]


def _verify_retained(selected, store, project_id, document, revision, receipt):
    name, kind, content, expected = document
    binary = content.encode('utf-8') if isinstance(content, str) else content
    input_digest = sha256(binary).hexdigest()
    assert receipt['extraction']['format'] == kind
    assert receipt['extraction']['input_hash_verified'] is True
    assert receipt['extraction']['input_sha256'] == input_digest
    assert receipt['graph_ingestion_executed'] is False
    record = store.get_source('owner', project_id, revision)
    assert record.name == name and record.text == expected and record.passages
    assert record.text_sha256 == sha256(expected.encode('utf-8')).hexdigest()
    source = receipt['source']
    assert source['project_id'] == str(project_id) and source['source_revision'] == str(revision)
    assert source['source_name'] == name and source['text_sha256'] == record.text_sha256
    if kind == 'pdf':
        assert receipt['schema_version'] == 2 and receipt['binary_retained'] is True
        assert receipt['binary']['sha256'] == input_digest and receipt['binary']['byte_length'] == len(binary)
        original = store.get_original('owner', project_id, revision)
        assert original.content == binary and original.source == record
        assert [p.page for p in record.passages] == ([1, 2, 3] if selected.layout_pdf else [1, 2])
        if selected.layout_pdf:
            _verify_layout_oracle(selected.layout_pdf, receipt, record, binary)
    else:
        assert receipt['binary_retained'] is False
    if kind == 'docx':
        assert [p.excerpt for p in record.passages] == ['Office assertions 猫', 'Table evidence 雪']
    passages = []
    for passage in record.passages:
        assert expected[passage.start:passage.end] == passage.excerpt
        assert sha256(passage.excerpt.encode('utf-8')).hexdigest() == passage.excerpt_sha256
        passages.append(dict(evidence_id=str(passage.evidence_id), start=passage.start, end=passage.end,
                             page=passage.page, excerpt=passage.excerpt, excerpt_sha256=passage.excerpt_sha256))
    passage_fields = ('evidence_id', 'start', 'end', 'page', 'excerpt_sha256')
    assert [{key: item[key] for key in passage_fields} for item in receipt['passages']] == [
        {key: item[key] for key in passage_fields} for item in passages]
    selected.records.append(record)
    selected.snapshots.append(dict(source_revision=str(revision), source_name=name,
                                   source_sha256=record.text_sha256, text=expected, passages=passages))
    selected.receipts.append(receipt)
    selected.revisions.append(str(revision))


def retain_four_formats(factory, directory, prep, scope, *, browser_intake):
    from nexaweave_storage import SourceStore
    from test_source_library_http_integration import _host, _exchange, _payload

    # Keep the pre-existing split between the locked knowledge and backend executables.
    assert os.environ.get('KNOWLEDGE_INTEGRATION') == '1'
    python = Path(os.environ['KNOWLEDGE_PYTHON'])
    backend = Path(os.environ['NEXAWEAVE_WORKBENCH_BACKEND_PYTHON'])
    bootstrap = Path(os.environ['KNOWLEDGE_BOOTSTRAP_SCRIPT'])
    assert python.is_absolute() and python.is_file()
    assert backend.is_absolute() and backend.is_file() and backend == Path(sys.executable).absolute()
    assert python != backend, 'separate locked KG/backend executable paths required'
    assert not bootstrap.resolve().is_relative_to(Path(sys.prefix).resolve())
    assert bootstrap.is_absolute() and bootstrap.is_file() and 'site-packages' in bootstrap.parts
    assert bootstrap.name == 'read_bootstrap.py' and bootstrap.parent.name == 'nexaweave_knowledge'
    assert all(bootstrap.with_name(name).is_file() for name in
               ('source_bootstrap.py', 'source_ingestion_bootstrap.py', 'read_session_bootstrap.py'))

    layout = _layout_inputs()
    assert layout is None or browser_intake
    documents = _format_files(layout[0] if layout else None)
    upload_root = directory / 'uploaded-documents'
    upload_root.mkdir()
    selected = SimpleNamespace(records=[], snapshots=[], receipts=[], pdf=documents[0][2], revisions=[],
                               upload_root=upload_root, intake=None, layout_pdf=layout[1] if layout else None)
    files = []
    for name, _, content, _ in documents:
        binary = content.encode('utf-8') if isinstance(content, str) else content
        (upload_root / name).write_bytes(binary)
        files.append(dict(name=name, size=len(binary), sha256=sha256(binary).hexdigest()))
    if browser_intake:
        assert all(0 < item['size'] <= 4500 for item in files)
        selected.intake = SimpleNamespace(documents=documents, files=files, requests=[])
        return selected

    http_root = directory / 'source-http'
    http_root.mkdir()
    store = SourceStore(factory)
    with _host(http_root, scope, prep.display_graph_id) as (port, token, _):
        for document in documents:
            name, kind, content, _ = document
            revision = uuid4()
            payload = _payload(revision, name, content, kind)
            if kind == 'pdf':
                payload['schema_version'] = 2
            status, headers, reply = _exchange(port, 'POST', _route(prep.display_graph_id, kind), payload, token=token)
            assert status == 200 and reply['success'] is True
            assert headers['Cache-Control'] == 'no-store' and headers['X-Content-Type-Options'] == 'nosniff'
            _verify_retained(selected, store, scope.project_id, document, revision, reply['data'])
    return selected


def connect_sources(selected):
    if selected.intake is not None:
        return dict(intake=selected.intake.files,
                    **({'layout_pdf': True} if getattr(selected, 'layout_pdf', None) else {}))
    return dict(sources=[dict(source_revision=source['source_revision'], source_name=source['source_name'])
                         for source in selected.snapshots],
                pdf=dict(source_revision=selected.revisions[0], size=len(selected.pdf),
                         sha256=sha256(selected.pdf).hexdigest()))


def _route(graph, kind):
    action = 'retain-original' if kind == 'pdf' else 'retain'
    return f'/api/source/{action}/{graph}'


def guard_intake(session, request, pairs, wire):
    intake = session.selected.intake
    if intake is None or request.method != 'POST' or not request.path.startswith('/api/source/retain'):
        return
    graph = session.prep.display_graph_id
    assert session.active == 'connect' and session.single_platform is None
    assert request.host == f'127.0.0.1:{session.port}' and not request.query_string
    assert request.headers.getlist('Origin') == ['http://127.0.0.1:4317']
    assert request.headers.getlist('Authorization') == ['Bearer ' + session.token]
    assert (request.mimetype == 'application/json' and request.content_length is not None
            and 0 < request.content_length <= wire and not request.headers.get('Content-Encoding')
            and not request.headers.get('Transfer-Encoding'))
    raw = request.stream.read(request.content_length + 1)
    assert len(raw) == request.content_length
    request.stream = BytesIO(raw)
    body = json.loads(raw, object_pairs_hook=pairs)
    with session.lock:
        assert session.active == 'connect' and len(intake.requests) < len(intake.files)
        index = len(intake.requests)
        kind = intake.documents[index][1]
        spec = intake.files[index]
        assert request.path == _route(graph, kind)
        assert body['schema_version'] == (2 if kind == 'pdf' else 1)
        assert (body['source_name'], body['format'], body['input_sha256']) == (spec['name'], kind, spec['sha256'])
        revision = UUID(body['source_revision'])
        assert str(revision) == body['source_revision'] and revision not in intake.requests
        intake.requests.append(revision)


def intake_mutation_allowed(session, path, response):
    intake = session.selected.intake
    if intake is None or session.active != 'connect':
        return False
    graph = session.prep.display_graph_id
    limit = {_route(graph, 'pdf'): 1, _route(graph, 'text'): 3}.get(path, 0)
    return (0 < session.mutations[path] <= limit and response.status_code == 200
            and response.headers.get('Cache-Control') == 'no-store'
            and response.headers.get('X-Content-Type-Options') == 'nosniff')


def bind_intake(session, events, proof):
    from nexaweave_storage import NotFound

    selected = session.selected
    intake = selected.intake
    if intake is None:
        return
    graph = session.prep.display_graph_id
    project_id = UUID(session.prep.scope_dto['project_id'])
    routes = [_route(graph, document[1]) for document in intake.documents]
    protected = [(path, data) for _, path, data in events if path in routes]
    assert [path for path, _ in protected] == routes
    assert len(intake.requests) == 4
    store = session.prep.sources
    for document, revision, (_, receipt) in zip(intake.documents, intake.requests, protected, strict=True):
        _verify_retained(selected, store, project_id, document, revision, receipt)
        try:
            store.get_source('other', project_id, revision)
        except NotFound:
            pass
        else:
            raise RuntimeError('research_browser_foreign_intake_accepted')
    assert proof['intake_receipts'] == [{key: src[key] for key in
        ('source_revision', 'source_name', 'source_sha256')} for src in selected.snapshots]


def verify_restart(self, require):
    from nexaweave_storage import NotFound
    graph = self.prep.display_graph_id
    for record, snapshot in zip(self.selected.records, self.selected.snapshots, strict=True):
        status, _, reply = self._http(f'/api/source/item/{graph}/{record.source_revision}', token=self.token)
        require(status == 200 and reply['data']['text'] == snapshot['text'])
        expected = [{key: p[key] for key in ('evidence_id', 'start', 'end', 'page', 'excerpt_sha256')}
                    for p in snapshot['passages']]
        require(reply['data']['passages'] == expected)
        require(self.prep.sources.get_source('owner', record.project_id, record.source_revision) == record)
    route = '/api/source/original/' + graph + '/' + self.selected.revisions[0]
    status, headers, reply = self._http(route, token=self.token)
    require(status == 200 and headers['Cache-Control'] == 'no-store'
            and headers['X-Content-Type-Options'] == 'nosniff')
    require(base64.b64decode(reply['data']['content_base64'], validate=True) == self.selected.pdf)
    require(self._http(route)[0] == 401 and self._http(route, token='foreign-token')[0] == 401)
    require(self._http(route, token=self.token, origin='http://denied.example')[0] == 403)
    require(self._http('/api/source/original/foreign_graph/' + self.selected.revisions[0],
                       token=self.token)[0] == 404)
    from uuid import uuid4
    require(self._http('/api/source/original/' + graph + '/' + str(uuid4()), token=self.token)[0] == 404)
    try:
        self.prep.sources.get_original('other', self.selected.records[0].project_id,
                                       self.selected.records[0].source_revision)
    except NotFound:
        pass
    else:
        raise RuntimeError('research_browser_foreign_original_accepted')
    for record, receipt in zip(self.selected.records, self.selected.receipts, strict=True):
        require(sha256((self.selected.upload_root / record.name).read_bytes()).hexdigest()
                == receipt['extraction']['input_sha256'])

_LAYOUT_PDF_SHA = '0f3b63b7326f8b759215a624bbbd45ed59517c41bc8dd554ab7a000e4dcca9c2'
_LAYOUT_ORACLE_SHA = '4ca9e3f885adf7db78922c18544e611b24f78544ad3796ff7068e8c0e1b7f25d'


def _layout_inputs():
    pdf = os.environ.get('NEXAWEAVE_BROWSER_LAYOUT_PDF')
    oracle = os.environ.get('NEXAWEAVE_BROWSER_LAYOUT_ORACLE')
    if pdf is None and oracle is None:
        return None
    assert pdf and oracle

    def read(path, cap, digest):
        file = Path(path)
        assert file.is_absolute() and file.resolve(strict=True) == file and file.is_file()
        with file.open('rb') as stream:
            raw = stream.read(cap + 1)
        assert 0 < len(raw) <= cap and sha256(raw).hexdigest() == digest
        return raw

    binary = read(pdf, 3663, _LAYOUT_PDF_SHA)
    reference = json.loads(read(oracle, 8192, _LAYOUT_ORACLE_SHA))
    assert reference['document']['bytes'] == len(binary) == 3663
    assert reference['document']['sha256'] == _LAYOUT_PDF_SHA
    return binary, reference


def _verify_layout_oracle(oracle, receipt, record, binary):
    x = receipt['extraction']
    assert x['ocr_performed'] is oracle['document']['expected_ocr_performed'] is False
    assert (x['page_count'], x['empty_page_count'], x['declared_passage_count']) == (3, 0, 3)
    assert x['page_text'] == [p.excerpt for p in record.passages]

    from nexaweave_storage.pdf import extract_pdf

    def lines(text):
        return [line.strip() for line in text.splitlines() if line.strip()]

    inspected = dict(enumerate(x['page_text'], 1))
    ordinary = extract_pdf(binary)
    title = "Elmbridge Library Pilot"
    columns = oracle["reading_order"]
    expected = [
        title, *columns["before_columns"], *columns["left_column"],
        *columns["right_column"], *columns["after_columns"], f"{title} | 1",
    ]
    assert lines(inspected[columns["page"]]) == expected
    table_page = [title, "Weekly counts"]
    table_spans = {}
    for table in oracle["tables"]:
        page_lines = lines(inspected[table["page"]])
        first = page_lines.index(table["caption"]) + 1
        rows = [line.split("\t") for line in page_lines[first:first + len(table["rows"])]]
        assert rows == table["rows"], table["caption"]
        table_spans[table["caption"]] = {row[0]: row[1:] for row in rows[1:]}
        table_page.extend((table["caption"], *("\t".join(row) for row in table["rows"])))
    table_page.extend(("The branch and station figures count different activities.", f"{title} | 2"))
    assert lines(inspected[2]) == table_page
    prose = oracle["plain_prose_control"]
    plain_page = ordinary.pages[prose["page"] - 1]
    assert lines(inspected[prose["page"]]) == [title, "Member information", f"{title} | 3", *prose["lines"]]
    assert inspected[prose["page"]] == ordinary.text[plain_page["start"]:plain_page["end"]]
    for probe in oracle["probes"]:
        page = inspected[probe["page"]]
        if "table" in probe:
            assert table_spans[probe["table"]][probe["row_label"]] == probe["answer"]
        elif "heading" in probe:
            assert page.index(probe["heading"]) < page.index(probe["anchor"])
            assert probe["answer"] in probe["heading"]
        else:
            assert probe["anchor"] in page and probe["answer"] in probe["anchor"]


def verify_layout_browser(session, events, proof, require):
    selected = session.selected
    if not getattr(selected, 'layout_pdf', None):
        return
    found = selected.snapshots[0]
    route = f"/api/source/item/{session.prep.display_graph_id}/{found['source_revision']}"
    items = [data for _, path, data in events if path == route]
    require(items, 'research_browser_layout_item_missing')
    fields = ('evidence_id', 'start', 'end', 'page', 'excerpt_sha256')
    pages = [{key: p[key] for key in fields} for p in found['passages']]
    require(all(item['source'] == selected.receipts[0]['source'] and item['text'] == found['text']
                and item['passages'] == pages for item in items)
            and proof.get('layout_pdf') == dict(source_revision=found['source_revision'],
                                               text_sha256=found['source_sha256'], pages=pages),
            'research_browser_layout_proof_mismatch')
