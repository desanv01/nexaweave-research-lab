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
SLOT_MS = 15000
FINALIZE_MS = 5000
MAX_FRAME = 2**20


def session_clock(endpoint, session_id, count):
    """Observe only. Never poll the pipe or wait for the sender lock from status."""
    available = endpoint is not None and not endpoint.closed and endpoint.info is not None
    remaining = max(0, int((endpoint.deadline - time.monotonic()) * 1000)) if available else 0
    required = SLOT_MS * count + FINALIZE_MS
    return dict(server_time=datetime.now(timezone.utc).isoformat(), session_id=session_id,
                expires_at=endpoint.expires if available else None, remaining_ms=remaining,
                slot_ms=SLOT_MS, finalize_ms=FINALIZE_MS, required_ms=required,
                available=remaining > 0, admissible=remaining >= required,
                reason='session_closed' if not remaining else 'short_window' if remaining < required else None)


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


def _review(pipe, boundary, owner, recipients):
    """Return only the selected actors, without opening a command loop."""
    try:
        description = boundary.describe()
        roster = {(item['platform'], item['agent_id'], item['entity_id']) for item in description['roster']}
        if not all(slot in roster for slot in recipients):
            _write(pipe, dict(owner=owner, refused=True))
            return
        contexts = [boundary.snapshot(platform, actor) for platform, actor, _ in recipients]
    finally:
        boundary.close()
    _write(pipe, dict(owner=owner, description=description, contexts=contexts))


def _restore(pipe, factory, request, owner, recipients):
    from nexaweave_execution.native_isolation import restrict_engine
    from nexaweave_execution.native_process_worker import _RecommenderFinder, scrub_child_environment
    try:
        scrub_child_environment()
        restrict_engine()
        # Every review and start owns a new interpreter. Use the same pinned
        # lazy recommender as a launch while rebuilding its OASIS graph.
        finder = _RecommenderFinder()
        try:
            finder.install()
            from .native_actor_boundary import restored_boundary
            boundary = restored_boundary(factory, request, owner=owner)
        finally:
            finder.remove()
        if recipients is None:
            _serve(pipe, boundary, owner, lambda: False)
        else:
            _review(pipe, boundary, owner, recipients)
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

    def read_review(self, recipients):
        try:
            # Restoring both native engines includes cold imports and closing
            # their scratch databases. Leave room for teardown and the final
            # authorization check within the 125 s Workbench review deadline.
            if not self.pipe.poll(90):
                raise TimeoutError
            reply = _read(self.pipe)
            if reply['owner'] != self.owner:
                raise ValueError
            if reply.get('refused'):
                raise NativeLaunchError('conflict')
            contexts = reply['contexts']
            if type(contexts) is not list or len(contexts) != len(recipients):
                raise ValueError
            self.info, self.contexts = reply['description'], contexts
        except (OSError, EOFError, ValueError, TypeError, KeyError):
            raise NativeLaunchError('native_launch_unavailable') from None
        finally:
            self.close()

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


def _finish_restored(endpoint, process, *, review):
    """Reap only the disposable reader. It cannot send model requests."""
    try:
        if not review and endpoint.ready():
            endpoint.call('finish')
    finally:
        endpoint.close()
        if process.pid:
            # Windows can spend several seconds unloading the native engine
            # after the trace and all scratch files have already closed.
            process.join(15)
            if process.is_alive():
                process.terminate()
                process.join(5)
                if process.is_alive():
                    raise NativeLaunchError('native_launch_uncertain')
                process.close()
                raise NativeLaunchError('native_launch_unavailable' if review else 'native_launch_uncertain')
            failed = process.exitcode != 0
            process.close()
            if failed and endpoint.info is not None:
                raise NativeLaunchError('native_launch_unavailable' if review else 'native_launch_uncertain')


@contextmanager
def restored_owner(host, row, *, recipients=None):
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
        process = ctx.Process(target=_restore, args=(pipe, factory, req, endpoint.owner, recipients))
        try:
            process.start()
            endpoint.spawned()
            if recipients is not None:
                endpoint.read_review(recipients)
            # Restored Start pays the same cold OASIS load as review. Keep both
            # inside the 125 s client deadline. A timeout never retries a send.
            elif not endpoint.ready(90):
                error = NativeLaunchError('native_launch_unavailable')
                error.add_note('restored owner refused' if endpoint.failure else 'restored owner not ready')
                raise error
            yield endpoint
        finally:
            _finish_restored(endpoint, process, review=recipients is not None)
