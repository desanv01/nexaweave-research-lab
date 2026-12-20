"""Offline checks for managed, per-launch admissions and shutdown custody."""
import asyncio
from functools import wraps
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AsyncExitStack, asynccontextmanager
import importlib.util
import json
import pickle
import signal
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.services.managed_recovery import ManagedRecovery
from app.services.managed_research_startup import (
    _managed_followup_settings, _managed_preparation_settings, _native_bridge, _serve,
)
from app.services.native_launch_models import BoundedNativeModelFactory, NativeModelBoundExceeded


LIMITS = dict(max_calls=20, max_input_bytes=262144, max_output_tokens=4096, max_run_seconds=120)


def test_managed_local_native_requires_exact_operator_settings(monkeypatch):
    from app.services.managed_research_startup import _managed_native_settings

    account, runtime = uuid4(), 'a' * 64
    prefix = 'NEXAWEAVE_MANAGED_'
    monkeypatch.delenv(prefix + 'NATIVE_ENABLED', raising=False)
    monkeypatch.delenv(prefix + 'NATIVE_PLATFORMS', raising=False)
    assert _managed_native_settings(account, runtime) is None
    monkeypatch.setenv(prefix + 'NATIVE_ENABLED', '1')
    monkeypatch.delenv(prefix + 'NATIVE_PORT', raising=False)
    with pytest.raises(ValueError):
        _managed_native_settings(account, runtime)
    settings = dict(BUDGET_ACCOUNT_ID=str(account), RUNTIME_SHA256=runtime, NATIVE_PORT='18080',
                    NATIVE_MODEL='native-test', NATIVE_CEILING_MICROUSD='2', NATIVE_TIMEOUT_SECONDS='2')
    settings.update({'NATIVE_' + key.upper(): str(value) for key, value in LIMITS.items()})
    for key, value in settings.items():
        monkeypatch.setenv(prefix + key, value)
    options = _managed_native_settings(account, runtime)
    assert options['authorize']() is True and options['ceiling_microusd'] == 2
    factory = pickle.loads(pickle.dumps(options['model_factory']))
    assert factory.configured() and factory.platforms == ('twitter',) and factory.limits == LIMITS
    monkeypatch.setenv(prefix + 'NATIVE_PLATFORMS', 'twitter,reddit')
    assert not options['authorize']()
    assert _managed_native_settings(account, runtime)['model_factory'].platforms == ('twitter', 'reddit')
    monkeypatch.setenv(prefix + 'NATIVE_PLATFORMS', 'reddit,twitter')
    with pytest.raises(ValueError):
        _managed_native_settings(account, runtime)
    monkeypatch.delenv(prefix + 'NATIVE_PLATFORMS')
    monkeypatch.setenv(prefix + 'NATIVE_PORT', '18081')
    assert options['authorize']() is False
    monkeypatch.setenv(prefix + 'NATIVE_MODEL', 'https://example.test/model')
    with pytest.raises(ValueError):
        _managed_native_settings(account, runtime)


def _run_async(test):
    """These offline cases also run without third-party pytest plugins."""
    @wraps(test)
    def case(*args, **kwargs):
        return asyncio.run(test(*args, **kwargs))
    return case


@pytest.mark.parametrize("adapter", ["http"] + (["camel"] if importlib.util.find_spec("camel") else []))
@_run_async
async def test_managed_local_native_transport_keeps_one_exact_loopback_request(monkeypatch, adapter):
    import httpx
    from app.services.native_launch_models import ManagedLocalNativeBackend, _completion, _local_json

    requests = []
    active, closed = asyncio.Event(), asyncio.Event()
    reply = dict(id='one', object='chat.completion', created=1, model='native-test',
                 choices=[dict(index=0, finish_reason='stop', message=dict(role='assistant', content='ready'))])

    class Reply(httpx.AsyncByteStream):
        async def __aiter__(self):
            if len(requests) == 3:
                active.set()
                await asyncio.Event().wait()
            yield json.dumps(reply).encode('utf-8')

        async def aclose(self):
            if len(requests) == 3:
                closed.set()

    async def respond(request):
        requests.append(request)
        assert str(request.url) == 'http://127.0.0.1:18080/v1/chat/completions' and request.method == 'POST'
        assert json.loads(request.content) == dict(
            model='native-test', messages=[dict(role='user', content='bounded')],
            stream=False, max_tokens=LIMITS['max_output_tokens'],
        )
        if len(requests) == 2:
            return httpx.Response(307, headers={'location': 'http://192.0.2.1/'})
        return httpx.Response(200, headers={'content-type': 'application/json'}, stream=Reply())

    def mock_transport(*, retries, trust_env):
        assert retries == 0 and trust_env is False
        return httpx.MockTransport(respond)

    monkeypatch.setattr(httpx, 'AsyncHTTPTransport', mock_transport)
    messages = [dict(role='user', content='bounded')]
    # The lean unit profile exercises the real transport without loading a
    # simulation engine. Installed profiles also run through the CAMEL adapter.
    if adapter == 'camel':
        factory = BoundedNativeModelFactory(('twitter',), dict(LIMITS), ManagedLocalNativeBackend(18080, 'native-test'),
                                           mode='local', transport_timeout_seconds=2, cooperative_transport=True)
        request = factory()['twitter'].arun
    else:
        async def request(messages):
            body = _local_json(dict(model='native-test', messages=messages, stream=False,
                                    max_tokens=LIMITS['max_output_tokens']))
            return await _completion('http://127.0.0.1:18080/v1', 'native-test', body, 2)

    result = await request(messages)
    assert result.choices[0].message.content == 'ready'
    with pytest.raises(NativeModelBoundExceeded):
        await request(messages)
    assert len(requests) == 2
    task = asyncio.create_task(request(messages))
    try:
        await asyncio.wait_for(active.wait(), 2)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert closed.is_set() and len(requests) == 3


def test_preparation_admission_is_separate_and_rechecked_per_request(monkeypatch):
    account, runtime = uuid4(), 'a' * 64
    recovery = ManagedRecovery()
    prefix = 'NEXAWEAVE_MANAGED_'
    monkeypatch.delenv(prefix + 'PREPARATION_ENABLED', raising=False)
    monkeypatch.setenv(prefix + 'NATIVE_ENABLED', '1')
    assert _managed_preparation_settings(account, runtime, recovery) is None
    values = dict(BUDGET_ACCOUNT_ID=str(account), RUNTIME_SHA256=runtime, PREPARATION_ENABLED='1',
                  PREPARATION_PORT='19000', PREPARATION_MODEL='local-model', PREPARATION_CEILING_MICROUSD='4')
    for key, value in values.items():
        monkeypatch.setenv(prefix + key, value)
    options = _managed_preparation_settings(account, runtime, recovery)
    assert options['authorize']() and options['ceiling_microusd'] == 4
    calls = []

    async def complete(endpoint, model, body, timeout):
        calls.append((endpoint, model, json.loads(body), timeout))
        return SimpleNamespace(usage=None)

    monkeypatch.setattr('app.services.native_launch_models._completion', complete)
    client = options['chat_client_factory']()
    request = dict(model='local-model', messages=[], max_tokens=16, timeout=1)
    client.chat.completions.create(**request)
    assert calls == [('http://127.0.0.1:19000/v1', 'local-model',
                      dict(model='local-model', messages=[], max_tokens=16, stream=False), 1)]
    monkeypatch.setenv(prefix + 'PREPARATION_PORT', '19001')
    with pytest.raises(NativeModelBoundExceeded):
        client.chat.completions.create(**request)
    monkeypatch.setenv(prefix + 'PREPARATION_PORT', '19000')
    recovery.begin()
    with pytest.raises(NativeModelBoundExceeded):
        client.chat.completions.create(**request)
    with pytest.raises(ValueError):
        options['chat_client_factory']()
    client.close()
    assert len(calls) == 1


def test_followup_needs_separate_authority_and_disjoint_artifact_root(monkeypatch, tmp_path):
    account, runtime = uuid4(), 'b' * 64
    prefix = 'NEXAWEAVE_MANAGED_'
    prep, report, turns = (tmp_path / name for name in ('prep', 'reports', 'turns'))
    for root in (prep, report, turns):
        root.mkdir()
    monkeypatch.delenv(prefix + 'FOLLOWUP_ENABLED', raising=False)
    assert _managed_followup_settings(account, runtime, prep, (report,)) is None
    for key, value in dict(BUDGET_ACCOUNT_ID=str(account), RUNTIME_SHA256=runtime, FOLLOWUP_ENABLED='1',
                           FOLLOWUP_PORT='18080', FOLLOWUP_MODEL='follow', FOLLOWUP_CEILING_MICROUSD='5',
                           FOLLOWUP_ARTIFACT_ROOT=str(report)).items():
        monkeypatch.setenv(prefix + key, value)
    for parent in (None, (report,)):
        with pytest.raises(ValueError):
            _managed_followup_settings(account, runtime, prep, parent)
    monkeypatch.setenv(prefix + 'FOLLOWUP_ARTIFACT_ROOT', str(turns))
    root, ceiling, factory, allow = _managed_followup_settings(account, runtime, prep, (report,))
    assert root == turns and ceiling == 5 and allow() and factory.configured()
    monkeypatch.setenv(prefix + 'FOLLOWUP_ENABLED', '0')
    assert not allow()


def test_active_cancelled_and_delayed_factories_are_fenced_once_per_launcher():
    now = [10.0]
    recovery = ManagedRecovery(clock=lambda: now[0])
    other = ManagedRecovery()
    entered, resume = Event(), Event()

    class Owner:
        def __init__(self):
            self.fences = 0

        def fence_start(self):
            self.fences += 1

    active, cancelled, delayed, unrelated = (Owner() for _ in range(4))
    cancelled.fence_start()
    make = recovery.supervisor_factory(lambda owner: owner)
    assert make(active) is active and make(cancelled) is cancelled
    assert other.supervisor_factory(lambda _: unrelated)(None) is unrelated

    def slow(_):
        entered.set()
        assert resume.wait(5)
        return delayed

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(recovery.supervisor_factory(slow), None)
        try:
            assert entered.wait(5)
            recovery.begin()
            remaining = recovery.remaining()
            now[0] += 3
            recovery.begin()
            assert recovery.remaining() == remaining - 3
        finally:
            resume.set()
        assert future.result(timeout=5) is delayed
    assert (active.fences, cancelled.fences, delayed.fences, unrelated.fences) == (1, 2, 1, 0)
    with pytest.raises(RuntimeError, match='admission closed'):
        make(active)
    assert other.admitting()


@_run_async
async def test_late_scheduler_reply_drained_without_cancelling_or_starting_again():
    recovery = ManagedRecovery()
    late = Future()
    recovery.track(late)
    recovery.begin()
    asyncio.get_running_loop().call_soon(late.set_result, 'committed')
    await recovery.late_replies()
    assert late.result() == 'committed'
    observed = []

    async def recover(request):
        observed.append(request)
        return 'exact-reference'

    def forbidden(*args):
        pytest.fail('unexpected scheduler mutation')

    host = SimpleNamespace(start=forbidden, cancel=forbidden, local_status=forbidden, recover=recover)
    call = _native_bridge(asyncio.get_running_loop(), host, recovery)
    with pytest.raises(RuntimeError, match='admission closed'):
        await asyncio.to_thread(call, 'start', 'original', None)
    assert await asyncio.to_thread(call, 'recover', 'original', None) == 'exact-reference'
    assert observed == ['original']


@_run_async
async def test_ordered_worker_exit_and_incomplete_drain_preserves_primary_error():
    marks = []

    @asynccontextmanager
    async def worker(name):
        try:
            yield
        finally:
            marks.append(name)

    async def drain(*, wait_seconds):
        assert 0 < wait_seconds <= 30
        marks.append('drain')
        return SimpleNamespace(admission_closed=True, complete=True, retained_count=1,
                               closed_count=0, pending_run_ids=(uuid4(),))

    recovery = ManagedRecovery()
    with pytest.raises(ValueError, match='primary') as error:
        async with recovery.workers(AsyncExitStack()) as stack:
            await stack.enter_async_context(worker('preparation'))
            await stack.enter_async_context(worker('native'))
            stack.push_async_callback(recovery.drain_native, SimpleNamespace(drain_retained=drain))
            await stack.enter_async_context(worker('report'))
            await stack.enter_async_context(worker('followup'))
            raise ValueError('primary')
    assert marks == ['followup', 'report', 'drain', 'native', 'preparation']
    assert 'managed worker cleanup pending' in error.value.__notes__
    with pytest.raises(RuntimeError, match='native owner drain incomplete'):
        await recovery.drain_native(SimpleNamespace(drain_retained=drain))


@_run_async
async def test_shutdown_joins_late_http_handler_before_closing_the_launcher(monkeypatch):
    from werkzeug import serving

    bound = asyncio.get_running_loop().create_future()
    original = serving.make_server
    entered, resume, completed = Event(), Event(), Event()
    recovery = ManagedRecovery()

    def listener(*args, **kwargs):
        server = original(*args, **kwargs)
        bound.set_result((server, signal.getsignal(signal.SIGTERM)))
        return server

    def app(environ, start_response):
        entered.set()
        assert resume.wait(6)
        completed.set()
        start_response('200 OK', [('Content-Type', 'text/plain')])
        return [b'late']

    monkeypatch.setattr(serving, 'make_server', listener)
    previous = signal.getsignal(signal.SIGTERM)
    task = asyncio.create_task(_serve(app, '127.0.0.1', 0, recovery=recovery))
    server, stop = await asyncio.wait_for(bound, 5)
    writer = None
    try:
        reader, writer = await asyncio.open_connection('127.0.0.1', server.server_port)
        writer.write(b'GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n')
        await writer.drain()
        assert await asyncio.to_thread(entered.wait, 5)
        stop(signal.SIGTERM, None)
        assert await asyncio.wait_for(reader.read(), 3) == b''
        assert not recovery.admitting() and not task.done()
        assert b'busy' in recovery.listener(app)({}, lambda *args: None)[0]
    finally:
        resume.set()
        if recovery.admitting():
            stop(signal.SIGTERM, None)
        await asyncio.wait_for(task, 8)
        if writer is not None:
            writer.close()
            await writer.wait_closed()
    assert completed.is_set() and server.socket.fileno() == -1
    assert signal.getsignal(signal.SIGTERM) == previous
