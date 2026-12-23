"""Private bounded owner protocol. A question never advances a simulation."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import threading
import time
from uuid import uuid4

from .native_launch_client import NativeLaunchError

WINDOW = 120
MAX_FRAME = 2**20


def _write(pipe, value):
    data = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()
    if len(data) > MAX_FRAME:
        raise ValueError
    pipe.send_bytes(data)


def _read(pipe):
    return json.loads(pipe.recv_bytes(MAX_FRAME))


def report_failure(pipe, session, stage, error):
    """Never transmit exception text, paths or model data."""
    try:
        diagnostic = getattr(session, 'startup_failure', None)
        detail = diagnostic._asdict() if diagnostic else {}
        if isinstance(error, TimeoutError):
            detail['failure_class'] = 'timeout'
        _write(pipe, dict(failure=stage, milestone=getattr(session, 'startup_stage', stage), **detail))
    except Exception:
        pass


def _serve(pipe, boundary, owner, cancelled):
    try:
        end = time.monotonic() + WINDOW
        _write(pipe, dict(owner=owner, description=boundary.describe(), deadline=end))
        while time.monotonic() < end and not cancelled():
            if not pipe.poll(.1):
                continue
            req = _read(pipe)
            if req['op'] == 'finish':
                _write(pipe, {'closed': True})
                return
            if req['op'] not in ('context', 'record') or cancelled() or time.monotonic() >= end:
                raise ValueError
            value = getattr(boundary, req['op'])(**req['args'])
            _write(pipe, dict(id=req['id'], value=value))
    finally:
        boundary.close()


def serve_live(pipe, control, session, owner):
    from .native_actor_boundary import live_boundary
    _serve(pipe, live_boundary(session, owner=owner), owner, lambda: control.poll(0))


def _restore(pipe, factory, request, owner):
    from nexaweave_execution.native_isolation import restrict_engine
    from nexaweave_execution.native_process_worker import scrub_child_environment
    try:
        scrub_child_environment()
        restrict_engine()
        from .native_actor_boundary import restored_boundary
        _serve(pipe, restored_boundary(factory, request, owner=owner), owner, lambda: False)
    except Exception as error:
        report_failure(pipe, None, 'restore', error)
    finally:
        pipe.close()


class Endpoint:
    def __init__(self, request):
        self.request = request
        self.lock = threading.RLock()
        self.pipe = self.child = self.failure = self.info = None
        self.deadline = 0
        self.closed = False

    def open(self, context, attempt, instance):
        self.owner = dict(run_id=str(self.request.run_id), attempt_id=str(attempt), instance_id=str(instance))
        self.pipe, self.child = context.Pipe()
        return self.child

    def spawned(self):
        self.child.close()

    def ready(self, wait=0):
        with self.lock:
            if self.closed or self.pipe is None:
                return False
            try:
                if self.info is None and self.pipe.poll(wait):
                    message = _read(self.pipe)
                    if 'failure' in message:
                        self.failure = message
                        self.close()
                        return False
                    if message['owner'] != self.owner:
                        raise ValueError
                    self.deadline = message['deadline']
                    self.info = message['description']
                    self.expires = (datetime.now(timezone.utc) +
                                    timedelta(seconds=self.deadline - time.monotonic())).isoformat()
                return self.info is not None and time.monotonic() < self.deadline and not self.pipe.poll(0)
            except (OSError, EOFError, KeyError, ValueError):
                self.close()
                return False

    def call(self, op, **args):
        with self.lock:
            if not self.ready():
                raise NativeLaunchError('native_launch_unavailable')
            uid = str(uuid4())
            try:
                _write(self.pipe, dict(id=uid, op=op, args=args))
                if not self.pipe.poll(min(5, max(0, self.deadline - time.monotonic()))):
                    raise TimeoutError
                reply = _read(self.pipe)
                if op == 'finish' and reply == {'closed': True}:
                    self.close()
                    return reply
                if reply.get('id') != uid or time.monotonic() >= self.deadline:
                    raise ValueError
                return reply['value']
            except (OSError, EOFError, ValueError, KeyError):
                self.close()
                raise NativeLaunchError('native_launch_uncertain') from None

    def close(self):
        with self.lock:
            self.closed = True
            for pipe in (self.pipe, self.child):
                if pipe is not None and not pipe.closed:
                    if pipe is self.pipe and self.info is None:
                        try:
                            if pipe.poll(0):
                                message = _read(pipe)
                                if 'failure' in message:
                                    self.failure = message
                        except (OSError, EOFError, ValueError):
                            pass
                    pipe.close()


class OwnerRegistry:
    def __init__(self):
        self._lock = threading.Lock()
        self._owners = {}

    def allocate(self, request):
        with self._lock:
            if request.run_id in self._owners:
                raise NativeLaunchError('conflict')
            self._owners = {k: v for k, v in self._owners.items() if not v.closed}
            self._owners[request.run_id] = endpoint = Endpoint(request)
            return endpoint

    def get(self, run_id):
        with self._lock:
            return self._owners.get(run_id)

    def active(self):
        with self._lock:
            return [endpoint for endpoint in self._owners.values() if not endpoint.closed]


@contextmanager
def _scratch_child():
    """Expand Windows short TEMP names before binding the private output.

    Native validators require a canonical directory. Never normalize or
    redirect a supplied producer or checkpoint path to satisfy this check.
    """
    parent = Path(tempfile.gettempdir()).resolve(strict=True)
    with tempfile.TemporaryDirectory(dir=parent, prefix='nw-ask-') as tmp:
        root = Path(tmp)
        if root.resolve(strict=True) != root or not os.path.samestat(root.stat(), root.lstat()):
            raise NativeLaunchError('conflict')
        yield root / 'child'


@contextmanager
def restored_owner(host, row):
    # Bind a fresh read-only child. Never call queue_checkpoint or materialize
    # the intended continuation's output path.
    prep, ref = host._current(row)
    checkpoint = row.frozen['identity'].get('checkpoint')
    if checkpoint == {'mode': 'capture'} and row.state == 'completed' and row.receipt:
        version = row.frozen['identity']['schema_version']
        checkpoint = dict(mode='continue', source_run_id=str(row.run_id),
                          checkpoint_sha256=row.receipt['evidence_sha256'])
        req = host._checkpoint_request(prep, str(uuid4()), checkpoint,
                                       reddit=version == 4, paired=version == 5)
    else:
        req = replace(row.request, run_id=uuid4())
    if req.schema_version not in (2, 4, 5) or req.source_run_id is None:
        raise NativeLaunchError('conflict')
    factory = host._checkpoint_factory(prep, ref, req, checkpoint)
    ctx = multiprocessing.get_context('spawn')
    endpoint = Endpoint(req)
    with _scratch_child() as child:
        key = 'child_dir' if req.schema_version == 2 else 'output_dir'
        factory = replace(factory, **{key: str(child)})
        pipe = endpoint.open(ctx, uuid4(), uuid4())
        process = ctx.Process(target=_restore, args=(pipe, factory, req, endpoint.owner))
        try:
            process.start()
            endpoint.spawned()
            if not endpoint.ready(45):
                error = NativeLaunchError('native_launch_unavailable')
                error.add_note('restored owner refused' if endpoint.failure else 'restored owner not ready')
                raise error
            yield endpoint
        finally:
            try:
                if endpoint.ready():
                    endpoint.call('finish')
            finally:
                endpoint.close()
                if process.pid:
                    process.join(5)
                    if process.is_alive():
                        process.terminate()
                        process.join(5)
                        raise NativeLaunchError('native_launch_uncertain')
                    process.close()
