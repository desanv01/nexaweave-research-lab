"""Main: real Flask HTTP -> fixed installed PG-only child -> owned retained text.

Uses the real facade, transport, and store. The ontology loss check discards one
validated save reply after the real transport returns. Owned process observations
cover the fixture processes. Main runs only on the guarded fixture.
"""
import base64
from contextlib import contextmanager
import hashlib
import http.client
import json
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import pytest
from psycopg.conninfo import conninfo_to_dict
from nexaweave_knowledge.bindings import ScopeBindingStore
from nexaweave_knowledge.contracts import KnowledgeScope, Layer
from nexaweave_storage import ProjectStore, SourceStore
from test_source_bridge_postgres import factory
from test_project_store import snapshot
from test_document_source_integration import _package, _paragraph

pytestmark = pytest.mark.postgres

_HTTP_CHILD = r'''
import builtins,json,os,sys,threading,subprocess
from pathlib import Path
root=os.environ['SOURCE_HTTP_TEST_ROOT']
sys.path.insert(0,root)
sys.path.insert(0,str(Path(root)/'backend'))
from tools.run_unit_tests import LoopbackOnlySockets
guard=LoopbackOnlySockets();guard.install()
original=builtins.__import__
blocked=('nexaweave_knowledge','graphiti_core','openai','neo4j','camel','oasis','torch','transformers','temporalio','pymupdf','fitz')
def imports(name,*args,**kwargs):
    if any(name==p or name.startswith(p+'.') for p in blocked):
        raise AssertionError('backend provider/runtime import')
    return original(name,*args,**kwargs)
builtins.__import__=imports
lock=threading.Lock()
def emit(value):
    with lock:
        print(json.dumps(value,separators=(',',':')),flush=True)
from tools.observe_project_access import GrantProcesses
grants = GrantProcesses()
def observe(frame,event,arg):
    if grants.observe(frame, event):
        return
    module=frame.f_globals.get('__name__','');name=frame.f_code.co_name
    if event=='return' and module=='subprocess' and name=='__init__':
        child=frame.f_locals.get('self')
        if isinstance(child,subprocess.Popen):
            args=frame.f_locals.get('args',[]);env=frame.f_locals.get('env',{})
            allowed={'HOME','TMPDIR','TMP','TEMP','GRAPHITI_TELEMETRY_ENABLED','PYTHONNOUSERSITE',
                'PATH','LANG','SystemRoot','WINDIR','USERPROFILE','KNOWLEDGE_PRINCIPAL',
                'KNOWLEDGE_DISPLAY_GRAPH_ID','KNOWLEDGE_BOUND_SCOPE_JSON','KNOWLEDGE_PG_HOST',
                'KNOWLEDGE_PG_PORT','KNOWLEDGE_PG_DATABASE','KNOWLEDGE_PG_USER','KNOWLEDGE_PG_PASSWORD'}
            ontology=len(args)==6 and args[5]=='--ontology'
            safe=((len(args)==5 or ontology) and args[1:4]==['-I','-u','-B']
                and Path(args[4]).name=='source_bootstrap.py' and 'site-packages' in Path(args[4]).parts
                and not set(env)-allowed)
            parser=len(args)==5 and Path(args[4]).name=='parser_worker.py'
            if parser:
                safe=(args[1:4]==['-I','-u','-B'] and Path(args[4]).resolve()==
                      Path(root)/'backend/app/utils/parser_worker.py'
                      and not set(env)-{'HOME','TMPDIR','TMP','TEMP','PATH','LANG','SystemRoot','WINDIR','USERPROFILE'})
            emit({'event':'spawn','pid':child.pid,'safe':safe,'ontology':ontology,'parser':parser})
    if event=='return' and module=='app.services.knowledge_transport' and name=='_stop_owned':
        owner=frame.f_locals.get('owner');child=getattr(owner,'process',None)
        threads=frame.f_locals.get('threads',[])
        emit({'event':'cleanup','closed':owner is not None and owner.closed
            and (os.name!='nt' or (owner.tree_empty and owner.job is None))
            and child is not None and child.poll() is not None
            and child.stdin.closed and child.stdout.closed and all(not t.is_alive() for t in threads)})
    if event=='return' and module=='app.utils.parser_process' and name=='_stop_and_reap':
        owner=frame.f_locals['owner'];child=owner.process
        threads=frame.f_locals['threads']
        memory=owner.terminal_job_memory
        emit({'event':'cleanup','parser':True,'closed':owner.closed and owner.tree_empty and owner.job is None
            and child is not None and child.poll()==0 and child.stdin.closed and child.stdout.closed
            and all(not t.is_alive() for t in threads)
            and memory is not None and memory[0]==268435456 and 0<memory[1]<=memory[2]<=memory[0]})
sys.setprofile(observe);threading.setprofile(observe)
from app import create_app
from werkzeug.serving import make_server

discard_revision = os.environ.pop('SOURCE_HTTP_TEST_DISCARD_SAVE_REVISION', None)
if discard_revision is not None:
    from app.services.knowledge_source_client import KnowledgeOntologyProcessClient, validate_ontology_result
    from app.services.knowledge_transport import KnowledgeTransportFailure, _json_object

    pending = {int(discard_revision)}
    transport_call = KnowledgeOntologyProcessClient.call

    def call_with_reply_loss(client, raw):
        response = transport_call(client, raw)
        request = _json_object(raw)
        if request['method'] != 'ontology_save':
            return response
        payload = request['payload']
        revision = payload['expected_revision']
        with lock:
            if revision not in pending:
                return response
            reply = _json_object(response)
            if reply['ok'] is not True:
                return response
            result = validate_ontology_result('ontology_save', reply['result'], request['scope'], payload)
            pending.remove(revision)
        # The real child sent its committed revision and closed normally before
        # the completed transport returned. Withhold that body from the facade.
        emit({'event': 'ontology_save_reply_discarded', 'revision': result['project_revision']})
        raise KnowledgeTransportFailure(outcome_unknown=True)

    KnowledgeOntologyProcessClient.call = call_with_reply_loss

if os.environ.pop('SOURCE_HTTP_TEST_DISCARD_BLANK_PROBE', None) == '1':
    from app.services.knowledge_source_client import KnowledgeSourceProcessClient
    from app.services.knowledge_transport import KnowledgeTransportFailure, _json_object

    transport_call = KnowledgeSourceProcessClient.call
    pending_blank = True

    def call_with_blank_reply_loss(client, raw):
        global pending_blank
        response = transport_call(client, raw)
        if _json_object(raw)['method'] != 'retain_pdf_binary_probe':
            return response
        reply = _json_object(response)
        if reply['ok'] is True and reply['result'].get('kind') == 'single_page_blank':
            with lock:
                if not pending_blank:
                    return response
                pending_blank = False
            emit({'event': 'blank_probe_reply_discarded'})
            raise KnowledgeTransportFailure(outcome_unknown=True)
        return response

    KnowledgeSourceProcessClient.call = call_with_blank_reply_loss

server=make_server('127.0.0.1',0,create_app(),threaded=True)
emit({'event':'ready','port':server.server_port})
def stop():
    sys.stdin.buffer.read(1);server.shutdown()
threading.Thread(target=stop,daemon=True).start()
try:
    server.serve_forever(poll_interval=0.1)
finally:
    server.server_close();sys.setprofile(None);threading.setprofile(None)
    grants.verify()
    emit({'event':'shutdown','loopback_blocked':guard.blocked_attempts});guard.restore()
'''


def _events(path):
    try:
        return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line]
    except (OSError, ValueError):
        return []


def _exchange(port, method, route, payload=None, *, token=None, origin=None):
    headers={}
    if token is not None: headers['Authorization']='Bearer '+token
    if origin is not None: headers['Origin']=origin
    body=None if payload is None else json.dumps(payload,ensure_ascii=False,allow_nan=False).encode()
    if body is not None:
        headers.update({'Content-Type':'application/json','Content-Length':str(len(body))})
    connection=http.client.HTTPConnection('127.0.0.1',port,timeout=65)
    try:
        connection.request(method,route,body=body,headers=headers)
        response=connection.getresponse()
        raw=response.read(4*1024*1024+1025)
        assert len(raw)<=4*1024*1024+1024
        return response.status,dict(response.getheaders()),json.loads(raw)
    finally:
        connection.close()


@contextmanager
def _host(tmp_path, scope, display, *, mode='research_local', allow_ontology=False,
          discard_save_revision=None, principal='owner', allow_ocr=False, discard_blank_probe=False):
    from tools.run_unit_tests import _unit_environment
    backend=os.environ.get('NEXAWEAVE_WORKBENCH_BACKEND_PYTHON')
    python=os.environ.get('KNOWLEDGE_PYTHON');bootstrap=os.environ.get('KNOWLEDGE_BOOTSTRAP_SCRIPT')
    assert backend and python and bootstrap, 'Main-supplied locked interpreters/installed bootstrap required'
    assert Path(backend).is_absolute() and Path(backend).is_file()
    assert 'site-packages' in Path(bootstrap).parts and Path(bootstrap).name=='read_bootstrap.py'
    assert Path(bootstrap).with_name('source_bootstrap.py').is_file()
    env=_unit_environment(tmp_path)
    for key in list(env):
        if key.startswith(('KNOWLEDGE_','LLM_','OPENAI_','DEEPSEEK_','ZEP_')) or key.upper() in {
            'PYTHONPATH','PYTHONHOME','HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','NO_PROXY',
            'PGHOSTADDR','PGSERVICE','PGSERVICEFILE','PGPASSFILE','PGOPTIONS'}:
            env.pop(key,None)
    pg=conninfo_to_dict(os.environ['PROJECT_STORE_POSTGRES_TEST_DSN'])
    token='0123456789abcdef'*4
    env.update(SOURCE_HTTP_TEST_ROOT=str(Path(__file__).resolve().parents[3]),
        NEXAWEAVE_APP_MODE=mode,PYTHON_DOTENV_DISABLED='1',FLASK_HOST='127.0.0.1',FLASK_DEBUG='0',
        NEXAWEAVE_ALLOWED_ORIGINS='http://localhost:3000',KNOWLEDGE_READ_TOKEN=token,
        KNOWLEDGE_PYTHON=python,KNOWLEDGE_BOOTSTRAP_SCRIPT=bootstrap,KNOWLEDGE_PRINCIPAL=principal,
        KNOWLEDGE_DISPLAY_GRAPH_ID=display,KNOWLEDGE_BOUND_SCOPE_JSON=scope.model_dump_json(),
        KNOWLEDGE_PG_HOST=pg['host'],KNOWLEDGE_PG_PORT=pg['port'],KNOWLEDGE_PG_DATABASE=pg['dbname'],
        KNOWLEDGE_PG_USER=pg['user'],KNOWLEDGE_PG_PASSWORD=pg['password'],
        KNOWLEDGE_NEO4J_URI='bolt://127.0.0.1:17687',KNOWLEDGE_NEO4J_USER='neo4j',
        KNOWLEDGE_NEO4J_PASSWORD='unused-owned-source-fixture')
    env.pop('SOURCE_HTTP_TEST_DISCARD_SAVE_REVISION', None)
    if allow_ocr:
        env['NEXAWEAVE_SCANNED_PDF_OCR_ENABLED'] = '1'
    if discard_blank_probe:
        assert allow_ocr
        env['SOURCE_HTTP_TEST_DISCARD_BLANK_PROBE'] = '1'
    if discard_save_revision is not None:
        assert allow_ontology
        env['SOURCE_HTTP_TEST_DISCARD_SAVE_REVISION'] = str(discard_save_revision)
    output=tmp_path/'source-http-events.jsonl';errors=tmp_path/'source-http-errors.log'
    process=None
    try:
        with output.open('wb') as out,errors.open('wb') as err:
            process=subprocess.Popen([backend,'-I','-u','-c',_HTTP_CHILD],stdin=subprocess.PIPE,
                stdout=out,stderr=err,cwd=tmp_path,env=env,shell=False,close_fds=True,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            deadline=time.monotonic()+20
            ready=[]
            while time.monotonic()<deadline and process.poll() is None:
                ready=[event for event in _events(output) if event.get('event')=='ready']
                if ready: break
                time.sleep(0.05)
            if not ready: pytest.fail('source HTTP readiness failed; private diagnostics retained',pytrace=False)
            yield ready[0]['port'],token,output
            process.stdin.write(b'x');process.stdin.flush();process.stdin.close()
            process.wait(timeout=10)
            assert process.returncode==0
    finally:
        if process is not None:
            if process.poll() is None:
                process.terminate()
                try: process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill();process.wait(timeout=5)
            if process.stdin is not None and not process.stdin.closed: process.stdin.close()
    events=_events(output)
    spawned=[event for event in events if event.get('event')=='spawn']
    cleaned=[event for event in events if event.get('event')=='cleanup']
    assert spawned and len(spawned)==len(cleaned) and all(event['safe'] for event in spawned)
    assert allow_ontology or not any(event['ontology'] for event in spawned)
    assert allow_ocr or not any(event['parser'] for event in spawned)
    assert sum(event['parser'] for event in spawned) == sum(event.get('parser', False) for event in cleaned)
    assert all(event['closed'] for event in cleaned)
    assert {'event':'shutdown','loopback_blocked':0} in events


def _seed(factory, *, ontology=None, evidence=(), principal='owner'):
    workspace,project,graph=uuid4(),uuid4(),uuid4()
    initial = snapshot()
    if ontology is not None:
        initial['ontology'] = ontology
    before=ProjectStore(factory).create(principal,workspace,project,'proj_1',initial,evidence)
    scope=KnowledgeScope(workspace_id=workspace,project_id=project,graph_id=graph,layer=Layer.source)
    display='source_'+graph.hex
    ScopeBindingStore(factory).bind(principal,display,scope)
    return scope,display,before


def _payload(revision, name, content, kind='text'):
    binary=content.encode() if kind=='text' else content
    return {'schema_version':1,'source_revision':str(revision),'source_name':name,'format':kind,
        'content':content if kind=='text' else base64.b64encode(content).decode('ascii'),
        'input_sha256':hashlib.sha256(binary).hexdigest()}


def test_actual_http_text_docx_retention_restart_collision_and_owned_children(factory,tmp_path):
    scope,display,before=_seed(factory)
    sources=SourceStore(factory)
    text='A😀猫\r\n'+('long 猫😀 passage '*2500)
    revision=uuid4()
    payload=_payload(revision,'owned Unicode text',text)
    route='/api/source/retain/'+display
    with _host(tmp_path,scope,display) as (port,token,events):
        assert _exchange(port,'POST',route,payload)[0]==401
        assert _exchange(port,'POST',route,payload,token=token,origin='http://denied.example')[0]==403
        assert _exchange(port,'POST',route,dict(payload,principal='other'),token=token)[0]==400
        assert _exchange(port,'POST','/api/source/retain/wrong_graph',payload,token=token)[0]==404
        assert not [e for e in _events(events) if e.get('event')=='spawn']
        status,headers,response=_exchange(port,'POST',route,payload,token=token,origin='http://localhost:3000')
        assert status==200 and response['success'] is True
        assert headers['Cache-Control']=='no-store' and headers['X-Content-Type-Options']=='nosniff'
        assert headers['Access-Control-Allow-Origin']=='http://localhost:3000'
        first=response['data'];record=sources.get_source('owner',scope.project_id,revision)
        assert record.text==text and len(record.passages)>1
        assert first['binary_retained'] is first['graph_ingestion_executed'] is False
        assert first['source']['text_sha256']==hashlib.sha256(text.encode()).hexdigest()
        assert first['source']['source_revision']==str(revision) and 'text' not in first
        assert ''.join(p.excerpt for p in record.passages)==text
        status,_,repeated=_exchange(port,'POST',route,payload,token=token)
        assert status==200 and repeated['data']==first
        changed=_payload(revision,'changed',text+' changed')
        assert _exchange(port,'POST',route,changed,token=token)[0]==409
        assert sources.get_source('owner',scope.project_id,revision)==record
        status,_,read=_exchange(port,'GET',f'/api/source/item/{display}/{revision}',token=token)
        assert status==200 and read['data']['text']==text and read['data']['source']==first['source']
        for actual,passage in zip(read['data']['passages'],record.passages,strict=True):
            assert actual['evidence_id']==str(passage.evidence_id)
            assert text[actual['start']:actual['end']]==passage.excerpt
            assert actual['excerpt_sha256']==hashlib.sha256(passage.excerpt.encode()).hexdigest()
        docx=_package(_paragraph('A😀猫')+'<w:tbl><w:tr><w:tc>'+_paragraph('cell β')+'</w:tc></w:tr></w:tbl>')
        docx_revision=uuid4()
        status,_,retained=_exchange(port,'POST',route,_payload(docx_revision,'owned document 猫',docx,'docx'),token=token)
        assert status==200
        docx_record=sources.get_source('owner',scope.project_id,docx_revision)
        assert docx_record.text=='A😀猫\n\ncell β'
        assert [p.excerpt for p in docx_record.passages]==['A😀猫','cell β']
        assert all(p.page is None for p in docx_record.passages)
        assert retained['data']['extraction']['format']=='docx'
        assert retained['data']['binary_retained'] is retained['data']['graph_ingestion_executed'] is False
        status,_,library=_exchange(port,'GET','/api/source/library/'+display,token=token)
        assert status==200 and library['data']['has_more'] is False
        assert {s['source_revision'] for s in library['data']['sources']}=={str(revision),str(docx_revision)}
        assert ProjectStore(factory).get('owner',scope.project_id)==before
        assert ProjectStore(factory).history('owner',scope.project_id)==[before]
    # New HTTP host / fresh installed children read the same persisted source.
    restarted=tmp_path/'restart';restarted.mkdir()
    with _host(restarted,scope,display) as (port,token,_):
        status,_,response=_exchange(port,'GET',f'/api/source/item/{display}/{revision}',token=token)
        assert status==200 and response['data']['text']==text


_PG_ONLY_PROBE = r'''
import importlib.abc,json,os,runpy,sys,threading
from pathlib import Path
root=os.environ.pop('SOURCE_HTTP_TEST_ROOT')
sys.path.insert(0,root)
from tools.run_unit_tests import LoopbackOnlySockets
sys.path.remove(root)
guard=LoopbackOnlySockets();guard.install()
blocked=('graphiti_core','openai','neo4j','nexaweave_knowledge.provider','nexaweave_knowledge.read_runtime','pymupdf','fitz')
class NoProviders(importlib.abc.MetaPathFinder):
    def find_spec(self,fullname,path=None,target=None):
        if any(fullname==item or fullname.startswith(item+'.') for item in blocked):
            raise AssertionError('source-only child imported a provider')
sys.meta_path.insert(0,NoProviders())
connections=set();closed=set()
def observe(frame,event,arg):
    module=frame.f_globals.get('__name__','');name=frame.f_code.co_name
    if event=='return' and module=='psycopg.connection' and name=='connect' and arg is not None:
        connections.add(id(arg))
    if event=='return' and module=='psycopg.connection' and name=='close':
        connection=frame.f_locals.get('self')
        if connection is not None and connection.closed: closed.add(id(connection))
sys.setprofile(observe);threading.setprofile(observe)
status=98
try:
    import nexaweave_knowledge.source_bootstrap as module
    assert 'site-packages' in Path(module.__file__).resolve().parts
    assert all(not os.environ.get(key) for key in ('LLM_API_KEY','OPENAI_API_KEY','DEEPSEEK_API_KEY',
        'ZEP_API_KEY','KNOWLEDGE_NEO4J_URI','KNOWLEDGE_NEO4J_PASSWORD','KNOWLEDGE_READ_TOKEN'))
    status=module.main()
finally:
    sys.setprofile(None);threading.setprofile(None);guard.restore()
if guard.blocked_attempts or not connections or not connections<=closed: status=95
if any(name==item or name.startswith(item+'.') for item in blocked for name in sys.modules): status=96
raise SystemExit(status)
'''


def test_actual_installed_source_child_reads_owned_pg_without_provider_imports(factory,tmp_path):
    from tools.run_unit_tests import _unit_environment
    scope,display,_=_seed(factory)
    python=os.environ.get('KNOWLEDGE_PYTHON')
    assert python and Path(python).is_absolute() and Path(python).is_file()
    pg=conninfo_to_dict(os.environ['PROJECT_STORE_POSTGRES_TEST_DSN'])
    env=_unit_environment(tmp_path)
    for key in list(env):
        if key.startswith(('KNOWLEDGE_','LLM_','OPENAI_','DEEPSEEK_','ZEP_')) or key.upper() in {
            'PYTHONPATH','PYTHONHOME','HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','NO_PROXY',
            'PGHOSTADDR','PGSERVICE','PGSERVICEFILE','PGPASSFILE','PGOPTIONS'}:
            env.pop(key,None)
    env.update(SOURCE_HTTP_TEST_ROOT=str(Path(__file__).resolve().parents[3]),
        KNOWLEDGE_PRINCIPAL='owner',KNOWLEDGE_DISPLAY_GRAPH_ID=display,
        KNOWLEDGE_BOUND_SCOPE_JSON=scope.model_dump_json(),KNOWLEDGE_PG_HOST=pg['host'],
        KNOWLEDGE_PG_PORT=pg['port'],KNOWLEDGE_PG_DATABASE=pg['dbname'],
        KNOWLEDGE_PG_USER=pg['user'],KNOWLEDGE_PG_PASSWORD=pg['password'])
    request_id=str(uuid4())
    request=json.dumps({'version':1,'request_id':request_id,'method':'context',
        'scope':scope.model_dump(mode='json'),'payload':{}},separators=(',',':')).encode()
    completed=subprocess.run([python,'-I','-u','-c',_PG_ONLY_PROBE],
        input=len(request).to_bytes(4,'big')+request,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
        cwd=tmp_path,env=env,timeout=65,check=False,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if completed.returncode or completed.stderr:
        (tmp_path/'source-probe-private-errors.log').write_bytes(completed.stderr)
        pytest.fail('installed PG-only source probe failed; private diagnostics retained',pytrace=False)
    assert 4<len(completed.stdout)<=4*1024*1024+1028
    assert int.from_bytes(completed.stdout[:4],'big')==len(completed.stdout)-4
    response=json.loads(completed.stdout[4:])
    assert response['request_id']==request_id and response['ok'] is True
    assert response['result']['scope']==scope.model_dump(mode='json')
    assert response['result']['binary_retained'] is response['result']['graph_ingestion_executed'] is False


def test_actual_http_pdf_fixed_child_pg_pages_restart_and_private_denials(factory,tmp_path):
    from test_pdf_source import pdf_bytes
    from nexaweave_storage.pdf import extract_pdf
    scope,display,before=_seed(factory)
    binary=pdf_bytes(['Beginning 猫','','Middle 雪','End 中文'])
    extracted=extract_pdf(binary)
    revision=uuid4()
    payload=_payload(revision,'owned PDF 猫',binary,'pdf')
    route='/api/source/retain/'+display
    sources=SourceStore(factory)
    with _host(tmp_path,scope,display) as (port,token,events):
        assert _exchange(port,'POST',route,payload)[0]==401
        assert _exchange(port,'POST',route,payload,token=token,origin='http://denied.example')[0]==403
        assert _exchange(port,'POST',route,dict(payload,input_sha256='0'*64),token=token)[0]==400
        assert _exchange(port,'POST',route,dict(payload,content=payload['content']+'='),token=token)[0]==400
        assert _exchange(port,'POST',route,dict(payload,path='private'),token=token)[0]==400
        assert not [e for e in _events(events) if e.get('event')=='spawn']
        status,headers,response=_exchange(port,'POST',route,payload,token=token)
        assert status==200 and response['success'] is True
        assert headers['Cache-Control']=='no-store' and headers['X-Content-Type-Options']=='nosniff'
        first=response['data'];receipt=first['extraction']
        record=sources.get_source('owner',scope.project_id,revision)
        assert record.text==extracted.text
        assert [p.page for p in record.passages]==[1,3,4]
        assert receipt['page_count']==4 and receipt['empty_page_count']==1
        assert receipt['declared_passage_count']==3 and receipt['coverage']==['page_text']
        assert '\n\n'.join(receipt['page_text'])==record.text
        assert first['binary_retained'] is first['graph_ingestion_executed'] is False
        for key in ('input_digest_persisted','blocks_persisted','original_document_verified',
                'binary_persistently_bound','ocr_performed'):
            assert receipt[key] is False
        assert receipt['input_sha256']==payload['input_sha256'] and receipt['input_hash_verified'] is True
        assert receipt['page_layout']==receipt['semantic_quality']=='unknown'
        status,_,repeat=_exchange(port,'POST',route,payload,token=token)
        assert status==200 and repeat['data']==first
        assert _exchange(port,'POST',route,dict(payload,source_name='changed'),token=token)[0]==409
        malformed=_payload(uuid4(),'malformed',b'%PDF-1.7\nprivate malformed\n%%EOF','pdf')
        status,_,error=_exchange(port,'POST',route,malformed,token=token)
        assert status==400 and error=={'success':False,'error':{'code':'invalid_request'}}
        assert sources.get_source('owner',scope.project_id,revision)==record
        assert len(sources.list_sources('owner',scope.project_id))==1
        assert ProjectStore(factory).get('owner',scope.project_id)==before
        assert ProjectStore(factory).history('owner',scope.project_id)==[before]
    restart=tmp_path/'pdf-restart';restart.mkdir()
    with _host(restart,scope,display) as (port,token,_):
        status,_,response=_exchange(port,'GET',f'/api/source/item/{display}/{revision}',token=token)
        assert status==200 and response['data']['text']==record.text
        assert response['data']['passages']==first['passages'] and 'extraction' not in response['data']
        assert 'input_sha256' not in response['data']['source']
        for actual,passage in zip(response['data']['passages'],record.passages,strict=True):
            assert record.text[actual['start']:actual['end']]==passage.excerpt
            assert actual['excerpt_sha256']==hashlib.sha256(passage.excerpt.encode()).hexdigest()
            evidence=sources.resolve_evidence('owner',scope.project_id,passage.evidence_id)
            assert evidence.excerpt_sha256==actual['excerpt_sha256'] and evidence.declared_page==actual['page']
        status,_,library=_exchange(port,'GET','/api/source/library/'+display,token=token)
        assert status==200 and library['data']['sources']==[first['source']]


def _owned_scan_pdf():
    import pymupdf

    with pymupdf.open() as document:
        page = document.new_page(width=432, height=216)
        page.insert_text((36, 80), "PUBLIC LIBRARY NOTICE", fontsize=24)
        page.insert_text((36, 135), "MEETING AT 10 AM", fontsize=24)
        pixmap = page.get_pixmap(dpi=200, colorspace=pymupdf.csGRAY, alpha=False)
        assert (pixmap.width, pixmap.height, pixmap.n) == (1200, 600, 1)
        samples = pixmap.samples
    # Match the admitted one-page, raw grayscale fixture framing.
    content = b"q 432 0 0 216 0 0 cm /Im0 Do Q\n"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 432 216]"
        b" /Resources << /XObject << /Im0 4 0 R >> >> /Contents 5 0 R >>",
        (b"<< /Type /XObject /Subtype /Image /Width 1200 /Height 600"
         b" /ColorSpace /DeviceGray /BitsPerComponent 8 /Length %d >>\nstream\n"
         % len(samples)) + samples + b"\nendstream",
        (b"<< /Length %d >>\nstream\n" % len(content)) + content + b"\nendstream",
    ]
    pdf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for index, value in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf.extend(f"{index} 0 obj\n".encode("ascii") + value + b"\nendobj\n")
    xref = len(pdf)
    pdf.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in offsets:
        pdf.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    pdf.extend(f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii"))
    return bytes(pdf)


def test_actual_http_v2_original_bytes_after_restart(factory, tmp_path):
    from test_pdf_source import pdf_bytes
    from nexaweave_storage.pdf import extract_pdf, PdfAllBlank
    scope, display, _ = _seed(factory)
    from tools.run_unit_tests import _unit_environment

    report_id = 'report_legacy_fixture'
    original_root = tmp_path / report_id
    original_root.mkdir()
    markdown = '# Historical report 猫\n\nOriginal body 雪.\n'.encode('utf-8')
    meta = json.dumps(dict(
        report_id=report_id, simulation_id='sim_legacy_fixture', graph_id='historical_graph',
        simulation_requirement='Preserved requirement', status='completed', outline=None,
        markdown_content=markdown.decode('utf-8'), created_at='2026-01-01T00:00:00',
        completed_at='2026-01-01T00:01:00', error=None,
    ), ensure_ascii=False, indent=2).encode('utf-8')
    (original_root / 'meta.json').write_bytes(meta)
    (original_root / 'full_report.md').write_bytes(markdown)
    dsn = os.environ['PROJECT_STORE_POSTGRES_TEST_DSN']
    pg = conninfo_to_dict(dsn)
    env = {key: value for key, value in _unit_environment(tmp_path).items()
           if not key.upper().startswith('PG')}
    env.update(NEXAWEAVE_APPSTORE_DSN=dsn, PYTHON_DOTENV_DISABLED='1')
    command = [os.environ['KNOWLEDGE_PYTHON'], '-I', '-m', 'nexaweave_execution.operator_bootstrap',
               'register-legacy-report', '--database', pg['dbname'], '--owner-role', pg['user'],
               '--principal', 'owner', '--workspace-id', str(scope.workspace_id),
               '--project-id', str(scope.project_id), '--legacy-report-id', report_id,
               '--input-dir', str(original_root)]
    try:
        registration = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True,
                                      timeout=30, check=False)
    except subprocess.TimeoutExpired:
        raise pytest.fail.Exception('legacy_report_registration:timeout', pytrace=False) from None
    except OSError:
        raise pytest.fail.Exception('legacy_report_registration:launch_failed', pytrace=False) from None
    if registration.returncode:
        category = 'unexpected_exit'
        if registration.returncode == 2:
            category = 'exit_2_unrecognized'
            if len(registration.stderr) <= 128:
                diagnostic = registration.stderr.removesuffix(b'\n').removesuffix(b'\r')
                category = {
                    b'': 'exit_2_no_diagnostic',
                    b'operator_bootstrap_refused': 'operator_refused',
                    b'operator_bootstrap_refused:ambient_postgres_settings': 'ambient_postgres_settings',
                    b'operator_bootstrap_refused:explicit_dsn_required': 'explicit_dsn_required',
                    b'operator_bootstrap_refused:explicit_owned_local_database_required': 'owned_database_required',
                    b'operator_bootstrap_refused:database_owner_mismatch': 'database_owner_mismatch',
                }.get(diagnostic, category)
        pytest.fail(f'legacy_report_registration:{category}', pytrace=False)
    if registration.stderr:
        pytest.fail('legacy_report_registration:unexpected_stderr', pytrace=False)
    try:
        registered = json.loads(registration.stdout)
    except (ValueError, RecursionError):
        raise pytest.fail.Exception('legacy_report_registration:invalid_receipt', pytrace=False) from None
    markdown_sha256 = hashlib.sha256(markdown).hexdigest()
    if registered != dict(
        schema_version=1, status='registered', legacy_report_id=report_id,
        meta_sha256=hashlib.sha256(meta).hexdigest(), markdown_sha256=markdown_sha256,
    ):
        pytest.fail('legacy_report_registration:receipt_mismatch', pytrace=False)
    report_route = f'/api/source/legacy-report/{display}/{report_id}'

    def assert_original_report(port, token):
        status, headers, reply = _exchange(port, 'GET', report_route, token=token)
        assert status == 200 and reply['success'] is True
        assert headers['Cache-Control'] == 'no-store' and headers['X-Content-Type-Options'] == 'nosniff'
        data = reply['data']
        assert data == dict(schema_version=1, project_id=str(scope.project_id), legacy_report_id=report_id,
                            byte_length=len(markdown), sha256=markdown_sha256,
                            content_base64=base64.b64encode(markdown).decode('ascii'))
        assert base64.b64decode(data['content_base64'], validate=True) == markdown

    binary = pdf_bytes(['Original 猫', '', 'End 雪'])
    revision = uuid4()
    payload = dict(_payload(revision, 'owned original.pdf', binary, 'pdf'), schema_version=2)
    retained = '/api/source/retain-original/' + display
    metadata_route = f'/api/source/original-metadata/{display}/{revision}'
    read_route = f'/api/source/original/{display}/{revision}'
    allow_ocr = os.environ.get("NEXAWEAVE_TEST_SCANNED_OCR") == "1"
    if allow_ocr:
        assert os.name == "nt", "qualified retained OCR requires the Windows Job profile"
        scan = _owned_scan_pdf()
        with pytest.raises(PdfAllBlank) as blank:
            extract_pdf(scan)
        assert blank.value.page_count == 1
        scan_revision = uuid4()
        scan_request = dict(_payload(scan_revision, 'owned scan.pdf', scan, 'pdf'), schema_version=2)
    with _host(tmp_path, scope, display, allow_ocr=allow_ocr,
               discard_blank_probe=allow_ocr) as (port, token, events):
        assert _exchange(port, 'POST', retained, payload)[0] == 401
        assert _exchange(port, 'POST', retained, payload, token=token,
                         origin='http://denied.example')[0] == 403
        status, headers, first = _exchange(port, 'POST', retained, payload, token=token)
        assert status == 200 and first['success'] is True
        assert headers['Cache-Control'] == 'no-store' and headers['X-Content-Type-Options'] == 'nosniff'
        receipt = first['data']
        assert receipt['schema_version'] == 2 and receipt['binary_retained'] is True
        assert receipt['binary']['sha256'] == hashlib.sha256(binary).hexdigest()
        assert receipt['extraction']['ocr_performed'] is False
        assert receipt['extraction']['page_count'] == 3
        assert receipt['extraction']['page_text'][1] == ''
        assert [passage['page'] for passage in receipt['passages']] == [1, 3]
        assert _exchange(port, 'POST', retained, payload, token=token)[2]['data'] == receipt
        assert _exchange(port, 'POST', retained, dict(payload, source_name='changed'), token=token)[0] == 409
        assert_original_report(port, token)
        assert _exchange(port, 'GET', report_route)[0] == 401
        if allow_ocr:
            assert _exchange(port, 'POST', retained, scan_request)[0] == 401
            status, _, uncertain = _exchange(port, 'POST', retained, scan_request, token=token)
            assert status == 503 and uncertain == {'success': False, 'error': {'code': 'outcome_unknown'}}
            assert {'event': 'blank_probe_reply_discarded'} in _events(events)
            assert not any(event.get('parser') for event in _events(events))
            assert _exchange(port, 'GET', f'/api/source/item/{display}/{scan_revision}', token=token)[0] == 404
            assert _exchange(port, 'GET', f'/api/source/original/{display}/{scan_revision}', token=token)[0] == 404
            bad_revision = uuid4()
            bad_scan = dict(_payload(bad_revision, 'blank multipage.pdf', pdf_bytes(['', '']), 'pdf'),
                            schema_version=2)
            status, _, refusal = _exchange(port, 'POST', retained, bad_scan, token=token)
            assert status == 400 and refusal == {'success': False, 'error': {'code': 'invalid_request'}}
            assert _exchange(port, 'GET', f'/api/source/original/{display}/{bad_revision}', token=token)[0] == 404
            status, _, recognized = _exchange(port, 'POST', retained, scan_request, token=token)
            assert status == 200 and recognized['success'] is True
            scan_receipt = recognized['data']
            extraction = scan_receipt['extraction']
            assert extraction['ocr_performed'] is True and extraction['page_count'] == 1
            text, = extraction['page_text']
            assert [' '.join(line.split()) for line in text.splitlines() if line.strip()] == [
                'PUBLIC LIBRARY NOTICE', 'MEETING AT 10 AM',
            ]
            passage, = scan_receipt['passages']
            assert (passage['page'], passage['start'], passage['end']) == (1, 0, len(text))
            assert passage['excerpt_sha256'] == hashlib.sha256(text.encode('utf-8')).hexdigest()
            assert scan_receipt['binary']['sha256'] == scan_request['input_sha256']
            assert sum(event.get('parser', False) for event in _events(events) if event['event'] == 'spawn') == 1
    restart = tmp_path / 'original-restart'; restart.mkdir()
    with _host(restart, scope, display) as (port, token, _):
        status, _, pdf_meta = _exchange(port, 'GET', metadata_route, token=token)
        assert status == 200 and pdf_meta['data']['binary'] == receipt['binary']
        status, headers, read = _exchange(port, 'GET', read_route, token=token)
        assert status == 200 and headers['Cache-Control'] == 'no-store'
        assert headers['X-Content-Type-Options'] == 'nosniff'
        assert base64.b64decode(read['data']['content_base64'], validate=True) == binary
        assert read['data']['binary'] == pdf_meta['data']['binary']
        assert _exchange(port, 'GET', read_route)[0] == 401
        assert _exchange(port, 'GET', read_route, token=token,
                         origin='http://denied.example')[0] == 403
        assert _exchange(port, 'GET', f'/api/source/item/{display}/{revision}', token=token)[2]['data']['text'] == extract_pdf(binary).text
        if allow_ocr:
            status, _, restored = _exchange(port, 'GET', f'/api/source/original/{display}/{scan_revision}', token=token)
            assert status == 200 and restored['data']['binary'] == scan_receipt['binary']
            assert base64.b64decode(restored['data']['content_base64'], validate=True) == scan
            status, _, retained_scan = _exchange(port, 'GET', f'/api/source/item/{display}/{scan_revision}', token=token)
            assert status == 200 and retained_scan['data']['text'] == text
            assert retained_scan['data']['passages'] == [passage]
        assert_original_report(port, token)
        with factory() as conn:
            assert conn.execute(
                "SELECT meta_bytes, markdown_bytes FROM mf_app.legacy_reports "
                "WHERE project_id=%s AND legacy_report_id=%s", (scope.project_id, report_id),
            ).fetchone() == (meta, markdown)
            conn.execute(
                "UPDATE mf_app.legacy_reports SET markdown_bytes=%s "
                "WHERE project_id=%s AND legacy_report_id=%s",
                (b'!' + markdown[1:], scope.project_id, report_id),
            )
        status, _, denied = _exchange(port, 'GET', report_route, token=token)
        assert status == 503 and denied == {'success': False, 'error': {'code': 'source_unavailable'}}

    foreign_root = tmp_path / 'foreign'
    foreign_root.mkdir()
    foreign_scope, foreign_display, _ = _seed(factory, principal='foreign')
    status = None
    category = 'no_reply'
    host_closed = False
    try:
        with _host(foreign_root, foreign_scope, foreign_display, principal='foreign') as (port, token, _):
            status, _, denied = _exchange(
                port, 'GET', f'/api/source/legacy-report/{foreign_display}/{report_id}', token=token,
            )
            error = denied.get('error') if type(denied) is dict else None
            code = error.get('code') if type(error) is dict else None
            allowed = ('not_found', 'source_unavailable', 'outcome_unknown', 'busy', 'timeout')
            category = code if type(code) is str and code in allowed else 'unexpected_reply'
        host_closed = True
    finally:
        events = [event for event in _events(foreign_root / 'source-http-events.jsonl')
                  if type(event) is dict]
        spawned = [event for event in events if event.get('event') == 'spawn'
                   and event.get('parser') is False and event.get('ontology') is False]
        cleaned = [event for event in events if event.get('event') == 'cleanup' and not event.get('parser')]
        print(json.dumps({
            'event': 'foreign_legacy_report_denial',
            'http_status': status,
            'error_category': category,
            'source_spawned': bool(spawned),
            'source_closed': bool(spawned) and len(spawned) == len(cleaned)
                and all(event.get('closed') is True for event in cleaned),
            'host_closed': host_closed,
        }), flush=True)
    if status != 404 or denied != {'success': False, 'error': {'code': 'not_found'}}:
        pytest.fail('foreign_legacy_report_denial:expected_not_found', pytrace=False)
    assert (original_root / 'meta.json').read_bytes() == meta
    assert (original_root / 'full_report.md').read_bytes() == markdown


def test_actual_http_reviewed_ontology_owned_revision_and_restart(factory, tmp_path):
    evidence = ({
        'evidence_id': str(uuid4()), 'source_revision': str(uuid4()),
        'sha256': 'a' * 64, 'object_key': 'objects/fixture', 'byte_length': 3,
    },)
    scope, display, before = _seed(factory, evidence=evidence)
    legacy = {'entity_types': [], 'edge_types': [], 'private_legacy': 'private fixture'}
    foreign_scope, foreign_display, foreign_before = _seed(factory, ontology=legacy)
    store = ProjectStore(factory)

    route = '/api/source/ontology/' + display
    foreign_route = '/api/source/ontology/' + foreign_display
    empty = {
        'schema_version': 1, 'scope': scope.model_dump(mode='json'),
        'project_revision': before.revision, 'ontology': None,
    }
    ontology = {
        'entity_types': [{
            'name': 'Speaker', 'description': 'Public speaker', 'examples': ['\u8bb0\u8005'],
            'attributes': [{'name': 'role', 'type': 'text', 'description': 'Public role'}],
        }],
        'edge_types': [{
            'name': 'SPEAKS_FOR', 'description': 'Speaks for an entity',
            'attributes': [{'name': 'capacity', 'type': 'text', 'description': 'Public capacity'}],
            'source_targets': [{'source': 'Speaker', 'target': 'Entity'}],
        }],
    }
    proposal = {'schema_version': 1, 'expected_revision': before.revision, 'ontology': ontology}
    expected = dict(empty, project_revision=before.revision + 1, ontology=ontology)
    conflict = {'success': False, 'error': {'code': 'conflict'}}

    with _host(tmp_path, scope, display, allow_ontology=True) as (port, token, events):
        assert _exchange(port, 'GET', route)[0] == 401
        assert _exchange(port, 'GET', route, token=token, origin='http://denied.example')[0] == 403
        assert _exchange(port, 'POST', foreign_route, proposal, token=token)[0] == 404
        assert _exchange(port, 'POST', route, dict(proposal, scope=empty['scope']), token=token)[0] == 400
        assert not [event for event in _events(events) if event['event'] == 'spawn']

        status, headers, body = _exchange(port, 'GET', route, token=token, origin='http://localhost:3000')
        assert status == 200 and body == {'success': True, 'data': empty}
        assert headers['Cache-Control'] == 'no-store' and headers['X-Content-Type-Options'] == 'nosniff'
        assert headers['Access-Control-Allow-Origin'] == 'http://localhost:3000'
        status, headers, body = _exchange(port, 'POST', route, proposal, token=token)
        assert status == 200 and body == {'success': True, 'data': expected}
        assert headers['Cache-Control'] == 'no-store'
        assert _exchange(port, 'GET', '/api/source/library/' + display, token=token)[0] == 200
    assert [event['ontology'] for event in _events(events) if event['event'] == 'spawn'] == [True, True, False]
    saved = store.get('owner', scope.project_id)

    restarted = tmp_path / 'ontology-restart'
    restarted.mkdir()
    with _host(restarted, scope, display, allow_ontology=True,
               discard_save_revision=saved.revision) as (port, token, events):
        status, _, body = _exchange(port, 'GET', route, token=token)
        assert status == 200 and body == {'success': True, 'data': expected}
        stale = dict(proposal, ontology={'entity_types': [], 'edge_types': []})
        status, headers, body = _exchange(port, 'POST', route, stale, token=token)
        assert status == 409 and body == conflict
        assert headers['Cache-Control'] == 'no-store'

        updated = dict(ontology, entity_types=[dict(ontology['entity_types'][0], description='Reviewed speaker')])
        second = dict(proposal, expected_revision=saved.revision, ontology=updated)
        first_save_event = len(_events(events))
        status, headers, body = _exchange(port, 'POST', route, second, token=token)
        assert status == 503 and body == {'success': False, 'error': {'code': 'outcome_unknown'}}
        assert headers['Cache-Control'] == 'no-store'
        save_events = _events(events)[first_save_event:]
        assert [event['event'] for event in save_events] == ['spawn', 'cleanup', 'ontology_save_reply_discarded']
        assert save_events[0]['ontology'] and save_events[0]['safe'] and save_events[1]['closed']
        assert save_events[2]['revision'] == saved.revision + 1

        recovered = store.get('owner', scope.project_id)
        assert recovered.revision == saved.revision + 1
        assert recovered.snapshot == dict(saved.snapshot, ontology=updated)
        assert recovered.evidence == saved.evidence == evidence
        current = dict(expected, project_revision=recovered.revision, ontology=updated)
        status, _, body = _exchange(port, 'GET', route, token=token)
        assert status == 200 and body == {'success': True, 'data': current}
    assert [event['ontology'] for event in _events(events) if event['event'] == 'spawn'] == [True, True, True, True]

    legacy_root = tmp_path / 'ontology-legacy'
    legacy_root.mkdir()
    with _host(legacy_root, foreign_scope, foreign_display, allow_ontology=True) as (port, token, events):
        status, headers, body = _exchange(port, 'GET', foreign_route, token=token)
        assert status == 409 and body == conflict
        assert headers['Cache-Control'] == 'no-store'
    assert [event['ontology'] for event in _events(events) if event['event'] == 'spawn'] == [True]

    assert before.snapshot['ontology'] is None
    assert saved.revision == before.revision + 1
    assert saved.snapshot == dict(before.snapshot, ontology=ontology)
    assert saved.evidence == before.evidence == evidence
    assert store.history('owner', scope.project_id) == [before, saved, recovered]
    assert store.history('owner', foreign_scope.project_id) == [foreign_before]


def test_actual_http_v2_pdf_layout_replays_immutable_legacy_text(factory, tmp_path):
    import pymupdf
    from nexaweave_storage.pdf import extract_pdf

    scope, display, _ = _seed(factory)
    left = ["Eastmere intake", "Monday requests", "Friday review"]
    right = ["Westford pickup", "North entrance", "Thursday collection"]
    with pymupdf.open() as document:
        page = document.new_page(width=612, height=792)
        for y, a, b in zip((118, 144, 170), left, right, strict=True):
            page.insert_text((54, y), a)
            page.insert_text((330, y), b)
        binary = document.tobytes()

    legacy = extract_pdf(binary)
    legacy_revision = uuid4()
    name = "owned original.pdf"
    store = SourceStore(factory)
    original = store.ingest_pdf("owner", scope.project_id, legacy_revision, name,
                                legacy.text, legacy.declarations(str(legacy_revision)), binary)
    upload = dict(_payload(legacy_revision, name, binary, 'pdf'), schema_version=2)
    route = '/api/source/retain-original/' + display
    with _host(tmp_path, scope, display) as (port, token, _):
        status, _, replay = _exchange(port, 'POST', route, upload, token=token)
        assert status == 200 and replay['success'] is True
        assert replay['data']['extraction']['page_text'] == [original.source.text]
        assert [
            {key: passage[key] for key in ('evidence_id', 'start', 'end', 'page')}
            for passage in replay['data']['passages']
        ] == legacy.declarations(str(legacy_revision))
        status, _, fresh = _exchange(port, 'POST', route,
            dict(upload, source_revision=str(uuid4())), token=token)
        assert status == 200 and fresh['success'] is True
        assert fresh['data']['extraction']['page_text'][0].splitlines() == [*left, *right]
        assert fresh['data']['extraction']['page_text'] != replay['data']['extraction']['page_text']
        assert fresh['data']['binary']['sha256'] == replay['data']['binary']['sha256']
        assert _exchange(port, 'POST', route, dict(upload, source_name='different.pdf'), token=token)[0] == 409
