"""Offline worker-to-parent relay tests. No external transport or database."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
from http.client import HTTPConnection
from io import BytesIO
import pickle
import sys
from threading import Event
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.services.connected_report_client import DEFAULT_LIMITS, ReportError, encoded
from app.services.managed_research_startup import _LocalReportTransportFactory
from app.services.report_gateway import GatewayTransportFactory, HostedReportTransportFactory, managed_calls
from app.services.report_models import BoundedReportModelFactory
from app.services.report_windows_child import BOOTSTRAP_BYTES, _bootstrap, receive, send


CHAT = dict(model='reviewed', messages=[dict(role='user', content='synthetic question')],
            max_tokens=16, stream=False)
ANSWER = encoded(dict(id='offline', object='chat.completion', created=1, model='reviewed',
                      choices=[dict(index=0, message=dict(role='assistant', content='ok'), finish_reason='stop')]))


def fingerprint(factory):
    return hashlib.sha256(pickle.dumps(factory)).hexdigest()


def operation(route, **limits):
    factory = BoundedReportModelFactory(route, 'reviewed', dict(DEFAULT_LIMITS, **limits))
    identity = dict(limits=dict(factory.limits))
    key = 'turn_id' if type(route) is HostedReportTransportFactory else 'report_id'
    owner = uuid4()
    identity[key] = str(owner)
    frozen = dict(identity=identity, context={}, configuration=dict(
        account_id=str(uuid4()), factory_sha256=fingerprint(factory)))
    return SimpleNamespace(model_factory=factory), SimpleNamespace(
        frozen=frozen, attempt_id=uuid4(), **{key: owner})


@pytest.fixture
def parent(monkeypatch):
    state = SimpleNamespace(events=[], cancelled=False, failure=False, in_flight=None)

    def checkpoint():
        if state.cancelled:
            raise ReportError('report_cancelled')

    class Sender:
        def __init__(self, host, row, check, reauthorize):
            state.events.append(('open', host, row))
            self.check, self.reauthorize = check, reauthorize

        def send(self, raw):
            self.reauthorize()
            self.check()
            state.events.append(raw)
            if state.failure:
                raise RuntimeError('sensitive transport error')
            if state.in_flight is not None:
                state.in_flight.set()
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    try:
                        self.check()
                    except ReportError:
                        state.events.append('late reply')
                        break
                    time.sleep(0.01)
            return ANSWER

        def close(self):
            state.events.append('closed')

    monkeypatch.setitem(sys.modules, 'app.services.research_transport', SimpleNamespace(ResearchTransport=Sender))
    state.check = checkpoint
    state.authorize = lambda: state.events.append('authorized')
    return state


def post(route, raw=encoded(CHAT), *, token=None, path='/v1/chat/completions', **headers):
    connection = HTTPConnection('127.0.0.1', route.port, timeout=5)
    try:
        connection.request('POST', path, raw, headers={
            'Authorization': 'Bearer ' + (route.token if token is None else token),
            'Content-Type': 'application/json', **headers})
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


@pytest.mark.parametrize('route', [_LocalReportTransportFactory(12345), HostedReportTransportFactory('a' * 64)])
def test_only_authenticated_bounded_chat_reaches_exact_parent(parent, route):
    host, row = operation(route, max_calls=1, max_output_tokens=16, max_input_bytes=512)
    saved = deepcopy(row.frozen)
    with managed_calls(host, row, parent.check, parent.authorize) as (worker, temporary):
        relay = worker.transport_factory
        assert type(relay) is GatewayTransportFactory and relay.token not in repr(worker)
        assert temporary == dict(saved, configuration=dict(saved['configuration'], factory_sha256=fingerprint(worker)))
        assert row.frozen == saved and relay.token not in repr(temporary)
        assert post(relay, token='wrong')[0] == 400
        assert post(relay, path='/v1/embeddings')[0] == 400
        assert post(relay, **{'Transfer-Encoding': 'chunked'})[0] == 400
        for change in (dict(model='other'), dict(stream=True), dict(n=2), dict(max_tokens=True),
                       dict(max_tokens=17), dict(max_completion_tokens=8), dict(messages=[])):
            assert post(relay, encoded(dict(CHAT, **change)))[0] == 400
        assert post(relay, b'{"model":"other",' + encoded(CHAT)[1:])[0] == 400
        assert post(relay, b' ' * 513)[0] == 400
        assert parent.events == [('open', host, row)]
        assert post(relay) == (200, ANSWER)
        assert post(relay)[0] == 400
    assert parent.events == [('open', host, row), 'authorized', encoded(CHAT), 'closed']
    assert row.frozen == saved and host.model_factory.transport_factory is route
    with pytest.raises(OSError):
        post(relay)


@pytest.mark.parametrize('cancelled', [True, False])
def test_cancellation_and_failed_send_fence_further_dispatch(parent, cancelled):
    host, row = operation(HostedReportTransportFactory('b' * 64))
    with managed_calls(host, row, parent.check, parent.authorize) as (worker, _):
        parent.cancelled, parent.failure = cancelled, not cancelled
        assert post(worker.transport_factory) == (502, b'{}')
        parent.cancelled = parent.failure = False
        assert post(worker.transport_factory)[0] == 400
    assert parent.events[1:-1] == ([] if cancelled else ['authorized', encoded(CHAT)])
    assert parent.events[-1] == 'closed'


def test_exit_fences_inflight_reply_before_drain(parent):
    host, row = operation(_LocalReportTransportFactory(12345))
    parent.in_flight = Event()
    with ThreadPoolExecutor(max_workers=1) as clients:
        with managed_calls(host, row, parent.check, parent.authorize) as (worker, _):
            reply = clients.submit(post, worker.transport_factory)
            assert parent.in_flight.wait(5)
        assert parent.events[-2:] == ['late reply', 'closed']
        assert reply.result(timeout=5) == (502, b'{}')


def test_no_direct_hosted_fallback_or_changed_factory_and_scripted_is_unchanged(parent):
    route = HostedReportTransportFactory('c' * 64)
    with pytest.raises(ReportError, match='model_calls_disabled'):
        route(max_retries=0, timeout=1)
    host, row = operation(route)
    row.frozen['configuration']['factory_sha256'] = '0' * 64
    with pytest.raises(ReportError, match='conflict'):
        with managed_calls(host, row, parent.check, parent.authorize):
            pytest.fail('drifted factory admitted')
    host, row = operation(str)
    with managed_calls(host, row, parent.check, parent.authorize) as (worker, frozen):
        assert worker is host.model_factory and frozen is row.frozen
    assert not parent.events


def test_windows_private_frame_roundtrip_and_exact_shape(tmp_path, parent):
    host, row = operation(_LocalReportTransportFactory(12345))
    directory = tmp_path.resolve() / row.report_id.hex
    directory.mkdir()
    with managed_calls(host, row, parent.check, parent.authorize) as (worker, frozen):
        relay = worker.transport_factory
        frame = dict(version=2, operation=str(directory), deadline=time.monotonic() + 60,
                     port=relay.port, model=worker.model_name, token=relay.token,
                     frozen=dict(frozen, configuration=dict(factory_sha256=fingerprint(worker))))
        stream = BytesIO()
        send(stream, frame, BOOTSTRAP_BYTES)
        received = receive(BytesIO(stream.getvalue()), BOOTSTRAP_BYTES)
        _, reconstructed, _, _ = _bootstrap(received)
        assert fingerprint(reconstructed) == frozen['configuration']['factory_sha256']
        with pytest.raises(ValueError):
            receive(BytesIO(stream.getvalue()[:-1]), BOOTSTRAP_BYTES)
        for mutation in (dict(token=None), dict(version=1), dict(version=True), dict(extra='field')):
            with pytest.raises(ValueError):
                _bootstrap(dict(frame, **mutation))
        del frame['token']
        with pytest.raises(ValueError):
            _bootstrap(frame)
        frame.update(version=1, port=12345)
        frame['frozen']['configuration']['factory_sha256'] = fingerprint(host.model_factory)
        assert _bootstrap(frame)[1] == host.model_factory


def test_reader_reuses_only_interpreter_and_closes_before_reusing_after_error(monkeypatch):
    from contextlib import contextmanager
    from app.services import report_gateway
    clock = [1]
    monkeypatch.setattr(report_gateway, 'time', SimpleNamespace(monotonic=lambda:clock[0]))
    events = []
    @contextmanager
    def session(**kwargs):
        assert kwargs['page_seconds'] == 40
        events.append('opened')
        try:
            yield
        finally:
            events.append('closed')
    def verify():
        events.append('read')
        if clock[0] == 53:
            raise ValueError('revoked')
    reader = report_gateway._EvidenceReader(SimpleNamespace(parent_verification_session=session),
                                            lambda:None, verify)
    reader()
    clock[0] = 12
    reader()
    clock[0] = 52
    reader()
    clock[0] = 53
    with pytest.raises(ValueError):
        reader()
    reader.close()
    assert events == ['opened','read','read','closed','opened','read','read','closed']


@pytest.mark.parametrize('budget, expected', [(120, 95), (32, 21)])
def test_loopback_wait_includes_parent_checks_but_respects_remaining_time(monkeypatch, budget, expected):
    from app.services import report_models
    clock = [0]
    seen = []
    def create(**kwargs):
        seen.append(kwargs['timeout'])
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content='ok'), finish_reason='stop')])
    def make(self, *, max_retries, timeout):
        assert max_retries == 0 and timeout == 15
        return SimpleNamespace(max_retries=0, close=lambda: None,
                               chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(GatewayTransportFactory, '__call__', make)
    monkeypatch.setattr(report_models, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    host, _ = operation(GatewayTransportFactory(12345, 'a' * 64))
    def first():
        clock[0] += 11
    model = host.model_factory.create(deadline=budget, checkpoint=lambda: None, first_call=first)
    try:
        model.client.create(**CHAT)
        assert seen == [expected]
    finally:
        model.close()


def test_real_sdk_serialization_against_offline_relay(parent):
    pytest.importorskip('openai')
    host, row = operation(HostedReportTransportFactory('d' * 64))
    with managed_calls(host, row, parent.check, parent.authorize) as (worker, _):
        model = worker.create(deadline=time.monotonic() + 15, checkpoint=parent.check, first_call=lambda: None)
        try:
            response = model.client.create(**CHAT)
            assert response.choices[0].message.content == 'ok'
            assert model.transport.max_retries == 0
        finally:
            model.close()
    assert parent.events[1] == 'authorized' and len(parent.events) == 4 and parent.events[-1] == 'closed'
