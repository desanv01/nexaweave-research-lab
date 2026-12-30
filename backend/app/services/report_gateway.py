"""Operation-scoped bridge from spawned research workers to the trusted sender."""
from contextlib import contextmanager, ExitStack
from contextvars import copy_context
from dataclasses import dataclass, field, replace
import hashlib
import pickle
import secrets
import socket
import threading
import time

from .connected_report_client import ReportError, integer, sha, strict_json, validate_limits
from .report_models import BoundedReportModelFactory


@dataclass(frozen=True)
class HostedReportTransportFactory:
    """Persist only the reviewed policy identity. Only the parent may use it."""
    terms_sha256: str

    def __post_init__(self):
        sha(self.terms_sha256)

    def __call__(self, *args, **kwargs):
        raise ReportError('model_calls_disabled')


@dataclass(frozen=True)
class GatewayTransportFactory:
    """Ephemeral child capability. Never store this in a plan or receipt."""
    port: int
    token: str = field(repr=False)

    def __post_init__(self):
        integer(self.port, 1, 65535)
        sha(self.token)

    def __call__(self, *, max_retries, timeout):
        if (type(max_retries) is not int or max_retries != 0
                or type(timeout) not in (float, int) or not 0 < timeout <= 15):
            raise ReportError('invalid_request')
        import httpx
        from openai import OpenAI

        client = httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False,
                              limits=httpx.Limits(max_connections=1, max_keepalive_connections=0))
        try:
            return OpenAI(base_url=f'http://127.0.0.1:{self.port}/v1', api_key=self.token,
                          timeout=timeout, max_retries=0, http_client=client)
        except BaseException:
            client.close()
            raise


def _validate_chat(raw, model, limits):
    body = strict_json(raw)
    if (type(body) is not dict or body.get('model') != model
            or body.get('stream', False) is not False
            or set(body) - {'model', 'messages', 'stream', 'temperature', 'response_format',
                            'max_tokens', 'max_completion_tokens'}
            or ('max_tokens' in body) == ('max_completion_tokens' in body)):
        raise ValueError
    integer(body.get('max_tokens', body.get('max_completion_tokens')), 1, limits['max_output_tokens'])
    if 'temperature' in body and type(body['temperature']) not in (int, float):
        raise ValueError
    if 'response_format' in body and body['response_format'] not in (
            {'type': 'text'}, {'type': 'json_object'}):
        raise ValueError
    messages = body.get('messages')
    if type(messages) is not list or not messages:
        raise ValueError
    for message in messages:
        if (type(message) is not dict or set(message) != {'role', 'content'}
                or message['role'] not in ('user', 'assistant', 'system')
                or type(message['content']) is not str):
            raise ValueError


def _read_post(connection, gateway, maximum):
    """Accept one fixed-length SDK request. Never proxy headers or a supplied URL."""
    deadline = time.monotonic() + 3

    def read(size):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        connection.settimeout(remaining)
        part = connection.recv(size)
        if not part:
            raise ValueError
        return part

    request = bytearray()
    while b'\r\n\r\n' not in request:
        if len(request) >= 16384:
            raise ValueError
        request.extend(read(16384 - len(request)))
    head, _, body = request.partition(b'\r\n\r\n')
    method, *lines = bytes(head).split(b'\r\n')
    if method != b'POST /v1/chat/completions HTTP/1.1':
        raise ValueError
    headers = {}
    for line in lines:
        key, sep, value = line.partition(b':')
        key = key.lower()
        if not sep or not key.replace(b'-', b'').isalnum() or key in headers:
            raise ValueError
        headers[key] = value.strip(b' \t')
    length = headers.get(b'content-length', b'')
    if (not secrets.compare_digest(headers.get(b'authorization', b''), b'Bearer ' + gateway.token.encode())
            or headers.get(b'host') != f'127.0.0.1:{gateway.port}'.encode()
            or headers.get(b'content-type', b'').lower() != b'application/json'
            or {b'transfer-encoding', b'content-encoding', b'expect'} & headers.keys()
            or not length.isdigit() or len(length) > 7):
        raise ValueError
    size = integer(int(length), 1, maximum)
    if len(body) > size:
        raise ValueError
    while len(body) < size:
        body.extend(read(size - len(body)))
    return bytes(body)


def _reply(connection, status, body=b'{}'):
    connection.settimeout(2)
    connection.sendall(b'HTTP/1.1 ' + status + b'\r\nConnection: close\r\nContent-Type: application/json'
                       b'\r\nContent-Length: ' + str(len(body)).encode() + b'\r\n\r\n' + body)
    connection.shutdown(socket.SHUT_WR)


def _reject(connection):
    """Send one refusal even when headers and body arrive separately.

    Closing a socket with unread input can reset a Windows loopback connection
    before the peer receives the response. Discard a small bounded tail after
    signalling EOF. The rejected bytes are never interpreted or forwarded.
    """
    _reply(connection, b'400 Bad Request')
    deadline = time.monotonic() + 0.1
    remaining = 64 * 1024
    while remaining:
        wait = deadline - time.monotonic()
        if wait <= 0:
            break
        connection.settimeout(wait)
        ignored = connection.recv(min(remaining, 8192))
        if not ignored:
            break
        remaining -= len(ignored)


def _serve(listener, worker, sender, checkpoint, stopped):
    # One reader and sender per operation. A failed dispatch permanently fences
    # the capability, including when the peer vanished before reading the reply.
    limits = dict(worker.limits)
    remaining = limits['max_calls']
    while not stopped.is_set():
        try:
            connection, _ = listener.accept()
        except (socket.timeout, ConnectionAbortedError):
            continue
        with connection:
            try:
                raw = _read_post(connection, worker.transport_factory, limits['max_input_bytes'])
                _validate_chat(raw, worker.model_name, limits)
                if not remaining:
                    raise ValueError
            except (ValueError, OSError, TypeError, RecursionError, OverflowError):
                try:
                    _reject(connection)
                except OSError:
                    pass
                continue
            try:
                checkpoint()
                remaining -= 1
                result = sender.send(raw)
                checkpoint()
                if type(result) is not bytes or not 0 < len(result) <= limits['max_input_bytes']:
                    raise ValueError
                if type(strict_json(result)) is not dict:
                    raise ValueError
                _reply(connection, b'200 OK', result)
            except Exception:
                remaining = 0
                try:
                    _reply(connection, b'502 Bad Gateway')
                except OSError:
                    pass


def _fingerprint(factory):
    return hashlib.sha256(pickle.dumps(factory)).hexdigest()


class _EvidenceReader:
    """One relay thread, one operation. Reuse imports only, never observations."""
    def __init__(self, reader, check, verify):
        self.reader, self.check, self.verify = reader, check, verify
        self.stack = ExitStack()
        self.opened = None

    def close(self):
        self.opened = None
        self.stack.close()

    def __call__(self):
        # The installed reader has a 120 s watchdog. Leave sufficient room
        # for a 45 s recheck, then close before a slow external request.
        if self.opened is not None and time.monotonic() - self.opened >= 50:
            self.close()
        if self.opened is None:
            now = time.monotonic()
            self.stack.enter_context(self.reader.parent_verification_session(
                deadline=now + 120, tick=self.check, page_seconds=40))
            self.opened = now
        try:
            self.verify()
        except BaseException:
            self.close()
            raise
        if time.monotonic() - self.opened >= 50:
            self.close()


@contextmanager
def managed_calls(host, row, checkpoint, reauthorize):
    """Keep authority and metering in the parent, including for managed loopback."""
    from .managed_research_startup import _LocalReportTransportFactory

    original, frozen = host.model_factory, row.frozen
    route = type(getattr(original, 'transport_factory', None))
    if route is GatewayTransportFactory:
        raise ReportError('conflict')
    if route is not _LocalReportTransportFactory and route is not HostedReportTransportFactory:
        yield original, frozen
        return
    configuration = frozen['configuration']
    if (type(original) is not BoundedReportModelFactory or not original.configured()
            or configuration.get('factory_sha256') != _fingerprint(original)
            or original.limits != validate_limits(frozen['identity']['limits'])):
        raise ReportError('conflict')

    from .research_transport import ResearchTransport

    stopped = threading.Event()

    def guarded_checkpoint():
        if stopped.is_set():
            raise ReportError('report_uncertain')
        checkpoint()
        if stopped.is_set():
            raise ReportError('report_uncertain')

    guarded_checkpoint()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(('127.0.0.1', 0))
        listener.listen(4)
        listener.settimeout(0.1)
        gateway = GatewayTransportFactory(listener.getsockname()[1], secrets.token_hex(32))
        worker = replace(original, transport_factory=gateway, limits=dict(original.limits))
        ephemeral = dict(frozen, configuration=dict(configuration, factory_sha256=_fingerprint(worker)))
        drained = threading.Event()

        from .knowledge_read_facade import KnowledgeReadFacade
        reader = getattr(host, 'reader', None)
        # A follow-up already owns a scoped parent session. Only the
        # multi-document report worker needs cross-turn interpreter reuse.
        reuse = None
        if (route is HostedReportTransportFactory and type(reader) is KnowledgeReadFacade
                and reader._client_factory is None and not reader.has_parent_verification_session()
                and frozen.get('declaration', {}).get('schema_version') == 2):
            reuse = _EvidenceReader(reader, checkpoint, reauthorize)

        def serve():
            try:
                try:
                    try:
                        _serve(listener, worker, sender, guarded_checkpoint, stopped)
                    finally:
                        if reuse is not None:
                            reuse.close()
                finally:
                    sender.close()
                drained.set()
            except BaseException:
                # No exception traceback may contain a prompt, token or response.
                stopped.set()

        # Propagate the activity context for authorization and heartbeats.
        thread = threading.Thread(target=copy_context().run, args=(serve,), name='mf-report-gateway')
        sender = ResearchTransport(host, row, guarded_checkpoint, reuse or reauthorize)
        try:
            thread.start()
        except BaseException:
            sender.close()
            raise
        try:
            yield worker, ephemeral
        finally:
            stopped.set()
            thread.join(timeout=20)
            if thread.is_alive():
                raise ReportError('timeout')
            if not drained.is_set():
                raise ReportError('report_uncertain')
        if getattr(sender, 'hosted', False) is True:
            ephemeral['_drained_meter'] = sender.meter
            # Only a drained parent sender knows why a generic relay 502
            # occurred. Never pass exception text, response bodies or headers.
            failure = getattr(sender, 'failure_code', None)
            if failure in ('report_provider_timeout', 'report_provider_transport', 'report_provider_response'):
                ephemeral['_provider_failure'] = failure
            if sender.price_refused is True:
                ephemeral['_price_refused'] = True


def settle_drained(frozen, completed):
    """A saved result and exclusive drain allow releasing only unused headroom."""
    meter = frozen.get('_drained_meter')
    if meter is None or completed.state != 'completed':
        return
    try:
        from .connected_report_client import digest
        meter.close_after_drain(digest(completed.receipt))
    except Exception:
        # The full reservation remains protected. Never relaunch a published answer.
        import logging
        logging.getLogger(__name__).warning('Allowance retained pending reconciliation')
