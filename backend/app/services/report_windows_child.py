"""Fixed private stdin/stdout adapter for the managed Windows report worker."""
import math
import os
from pathlib import Path
import queue
import sys
import threading
import time

# Isolated Python does not put the script directory on sys.path. The only
# application import root comes from this fixed installed/backend entry point.
if __name__ == '__main__':
    if os.name != 'nt' or not sys.flags.isolated or len(sys.argv) != 1:
        raise SystemExit(2)
    import msvcrt
    msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
    protocol = os.dup(sys.stdout.fileno())
    msvcrt.setmode(protocol, os.O_BINARY)
    # Isolate native and Python stdout before any application import.
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno(), inheritable=False)
    from runpy import run_path
    run_path(str(Path(__file__).with_name('managed_imports.py')))['install']()
    sys.path.insert(0, str(Path(__file__).resolve(strict=True).parents[2]))
    __package__ = 'app.services'

from .connected_report_client import CONTEXT_BYTES, DEFAULT_LIMITS, RESULT_BYTES, encoded, strict_json


BOOTSTRAP_BYTES = 2 * CONTEXT_BYTES + 65536
CONTROL_BYTES = 256


def _read_exact(stream, length):
    raw = bytearray()
    while len(raw) < length:
        part = stream.read(length - len(raw))
        if not part:
            if raw:
                raise ValueError
            return None
        raw.extend(part)
    return bytes(raw)


def receive(stream, limit):
    header = _read_exact(stream, 4)
    if header is None:
        return None
    size = int.from_bytes(header, 'big')
    if not 0 < size <= limit:
        raise ValueError
    raw = _read_exact(stream, size)
    if raw is None:
        raise ValueError
    value = strict_json(raw)
    if encoded(value) != raw:
        raise ValueError
    return value


def send(stream, value, limit):
    raw = encoded(value)
    if not 0 < len(raw) <= limit:
        raise ValueError
    pending = memoryview(len(raw).to_bytes(4, 'big') + raw)
    while pending:
        count = stream.write(pending)
        if not count:
            raise OSError
        pending = pending[count:]
    stream.flush()


class _ChildConnection:
    def __init__(self, inbound, outbound, cancelled):
        self.inbound, self.outbound, self.cancelled = inbound, outbound, cancelled
        self.controls = queue.Queue(8)
        self.pending = None
        self.bad = False

    def read_controls(self):
        try:
            while True:
                frame = receive(self.inbound, CONTROL_BYTES)
                if frame is None or frame == ['cancel']:
                    self.cancelled.set()
                    return
                if frame not in (['checking', 'go'], ['go'], ['checking', 'admitted'], ['admitted'],
                                 ['checking', 'access'], ['access']):
                    raise ValueError
                self.controls.put_nowait(tuple(frame))
        except (ValueError, OSError, TypeError, queue.Full):
            self.bad = True
            self.cancelled.set()

    def poll(self, timeout):
        try:
            self.pending = self.controls.get(timeout=timeout)
            return True
        except queue.Empty:
            return False

    def recv(self):
        frame, self.pending = self.pending, None
        return frame

    def send(self, frame):
        send(self.outbound, frame, RESULT_BYTES)

    def close(self):
        # The main routine closes the streams after the input reader exits.
        pass


def _bootstrap(value):
    from uuid import UUID

    from .report_models import BoundedReportModelFactory

    if type(value) is not dict or type(value.get('version')) is not int or value['version'] not in (1, 2):
        raise ValueError
    keys = {'version', 'frozen', 'operation', 'deadline', 'port', 'model'}
    if value['version'] == 2:
        keys.add('token')
    if set(value) != keys:
        raise ValueError
    frozen, port, deadline = value['frozen'], value['port'], value['deadline']
    if type(frozen) is not dict or set(frozen) != {'identity', 'context', 'configuration'}:
        raise ValueError
    if (type(port) is not int or not 1 <= port <= 65535
            or type(deadline) is not float or not math.isfinite(deadline)
            or not 0 < deadline - time.monotonic() <= DEFAULT_LIMITS['max_run_seconds']):
        raise ValueError
    identity, configuration = frozen['identity'], frozen['configuration']
    if (type(configuration) is not dict or set(configuration) != {'factory_sha256'}
            or identity['limits'] != DEFAULT_LIMITS or type(value['operation']) is not str):
        raise ValueError
    operation = Path(value['operation'])
    if (not operation.is_absolute() or operation.resolve(strict=True) != operation
            or operation.name != UUID(identity['report_id']).hex):
        raise ValueError
    if value['version'] == 2:
        from .report_gateway import GatewayTransportFactory
        transport = GatewayTransportFactory(port, value['token'])
    else:
        from .managed_research_startup import _LocalReportTransportFactory
        transport = _LocalReportTransportFactory(port)
    # Keep the original default-limits insertion order for the factory hash.
    factory = BoundedReportModelFactory(transport, value['model'], dict(DEFAULT_LIMITS))
    if not factory.configured():
        raise ValueError
    return frozen, factory, operation, deadline


def main(protocol):
    with os.fdopen(sys.stdin.fileno(), 'rb', buffering=0, closefd=False) as inbound, \
            os.fdopen(protocol, 'wb', buffering=0) as outbound:
        try:
            frozen, factory, operation, deadline = _bootstrap(receive(inbound, BOOTSTRAP_BYTES))
            from .report_process import _child
        except Exception:
            return 2
        cancelled = threading.Event()
        connection = _ChildConnection(inbound, outbound, cancelled)
        reader = threading.Thread(target=connection.read_controls, daemon=True)
        reader.start()
        _child(connection, cancelled, frozen, factory, operation, deadline)
        # The parent closes stdin after receiving a terminal report frame.
        reader.join(timeout=max(0, deadline - time.monotonic()))
        return 2 if reader.is_alive() or connection.bad else 0


if __name__ == '__main__':
    raise SystemExit(main(protocol))
