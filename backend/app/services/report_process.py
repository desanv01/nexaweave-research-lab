"""Spawned inherited ReportAgent with private CWD, explicit model and finite ownership."""
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import pickle
import signal
import time
from types import SimpleNamespace
from .connected_report_client import (ReportError, FAILURE_CODES, BASE_NAMES, DEFAULT_LIMITS, FILE_BYTES, RESULT_BYTES, TOTAL_BYTES, digest,
    artifact_name, encoded, strict_json, validate_identity, validate_manifest)
from .connected_report_context import native_evidence, validate_context, validate_full_report, validate_references
from .report_models import BoundedReportModelFactory


def _pin_terminal(frozen, manifest):
    """One private slot per spawned process. The managed Windows owner uses its own drain."""
    slot = frozen.get('_terminal_slot')
    if slot is not None:
        slot.value = encoded(dict(plan_sha256=digest(frozen['identity']), manifest=manifest))


def _terminal_manifest(slot, identity, validate):
    """Read only after a clean exit. Never infer success from a directory listing."""
    try:
        raw = slot.value
        proof = strict_json(raw)
        if (type(proof) is dict and set(proof) == {'plan_sha256', 'manifest'}
                and proof['plan_sha256'] == digest(identity) and encoded(proof) == raw):
            return validate(proof['manifest'])
    except Exception:
        pass
    return None


def _track_descendants(root_process, owned):
    import psutil
    try:
        for descendant in root_process.children(recursive=True) if root_process.is_running() else []:
            try:
                owned.setdefault(descendant.pid, descendant.create_time())
            except psutil.NoSuchProcess:
                continue
    except psutil.NoSuchProcess:
        # Exit can race this observation. Still drain the terminal pipe.
        return


def _remaining_cleanup_targets(process, owned, *, job_closed):
    """Use a completed Windows process handle instead of reopening its numeric PID.

    Only the direct spawn has this handle. Keep every descendant and every
    ambiguous root in the normal ownership and cleanup checks.
    """
    if job_closed and process.pid in owned and process.exitcode is not None:
        from multiprocessing.connection import wait
        try:
            if process.sentinel in wait([process.sentinel], timeout=0):
                return {pid: stamp for pid, stamp in owned.items() if pid != process.pid}
        except (OSError, ValueError):
            pass
    return owned


def _signal_owned_group(pid, created, sig):
    """Only after setsid verification. Never signal a reused group leader."""
    import psutil
    try:
        if psutil.Process(pid).create_time() != created:
            raise OSError("changed report owner")
    except psutil.NoSuchProcess:
        pass  # Descendants may outlive the original leader.
    except psutil.Error:
        raise OSError("unverified report owner") from None
    os.killpg(pid, sig)


@contextmanager
def report_files(root, manifest):
    """Descriptors and every ancestor remain bound through caller publication/read."""
    from .native_observation_reader import _safe, _identity
    validate_manifest(manifest)
    root = Path(root)
    try:
        if not root.is_absolute() or root.resolve(strict=True) != root:
            raise ValueError
        ancestors = {p: _identity(_safe(p, True)) for p in (root, *root.parents)}
        with ExitStack() as stack:
            held, content = [], {}
            for file in manifest['files']:
                path = root / file['name']
                before = _identity(_safe(path))
                if before[2] != file['size']:
                    raise ValueError
                descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0))
                stack.callback(os.close, descriptor)
                current = _identity(os.fstat(descriptor))
                if current[:3] != before[:3] or current[-1] != 1:
                    raise ValueError
                chunks, remaining = [], file['size']
                while remaining:
                    chunk = os.read(descriptor, min(65536, remaining))
                    if not chunk:
                        raise ValueError
                    chunks.append(chunk); remaining -= len(chunk)
                raw = b''.join(chunks)
                if os.read(descriptor, 1) or hashlib.sha256(raw).hexdigest() != file['sha256']:
                    raise ValueError
                raw.decode('utf-8', errors='strict')
                if file['name'].endswith('.json'):
                    strict_json(raw)
                held.append((path, descriptor, before, current)); content[file['name']] = raw
            yield content
            for path, descriptor, before, current in held:
                if _identity(_safe(path)) != before or _identity(os.fstat(descriptor)) != current:
                    raise ValueError
            if any(_identity(_safe(p, True))[:2] != identity[:2] for p, identity in ancestors.items()):
                raise ValueError
    except ReportError:
        raise
    except Exception:
        raise ReportError('conflict') from None


def _output_names(sections):
    return BASE_NAMES + ['section_%02d.md' % i for i in range(1, sections + 1)]


def output_manifest(root, sections):
    from .native_observation_reader import _safe
    files = []
    for name in _output_names(sections):
        path = Path(root) / name
        details = _safe(path)
        if not 1 <= details.st_size <= FILE_BYTES:
            raise ReportError('result_too_large')
        with path.open('rb') as handle:
            raw = handle.read(FILE_BYTES + 1)
        if len(raw) != details.st_size:
            raise ReportError('conflict')
        files.append(dict(name=name, size=len(raw), sha256=hashlib.sha256(raw).hexdigest()))
    return validate_manifest(dict(schema_version=1, files=files))


def _append_claim_review(root, sections, context):
    from .native_observation_reader import _identity, _safe
    from .report_claim_passages import claim_review_block
    paths = [root / name for name in _output_names(sections)]
    before = {path: _identity(_safe(path)) for path in paths}
    report_path = root / 'full_report.md'
    metadata_path = root / artifact_name('metadata', None)
    report_size, metadata_size = before[report_path][2], before[metadata_path][2]
    total = sum(stamp[2] for stamp in before.values())
    budget = min(FILE_BYTES - report_size, FILE_BYTES - metadata_size, (TOTAL_BYTES - total) // 2)
    if budget <= 0 or min(report_size, metadata_size) < 1:
        return

    flags = os.O_RDWR | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    opened = {}
    with ExitStack() as stack:
        def read(path):
            handle = stack.enter_context(os.fdopen(os.open(path, flags), 'r+b'))
            appeared = _identity(os.fstat(handle.fileno()))
            if appeared[:3] != before[path][:3] or appeared[-1] != 1:
                raise ReportError('conflict')
            size = before[path][2]
            raw = handle.read(size + 1)
            if len(raw) != size:
                raise ReportError('conflict')
            opened[path] = (handle, appeared)
            return handle, raw

        report, raw_report = read(report_path)
        markdown = raw_report.decode('utf-8')
        block = claim_review_block(markdown, context, budget)
        if not block:
            return
        metadata, raw_metadata = read(metadata_path)
        saved = strict_json(raw_metadata)
        embedded = saved.get('markdown_content') if isinstance(saved, dict) else None
        # The inherited text-mode writer can expand LF on Windows.
        if not isinstance(embedded, str) or markdown not in (embedded, embedded.replace('\n', os.linesep)):
            raise ReportError('conflict')
        saved['markdown_content'] = markdown + block.decode('utf-8')
        new_metadata = json.dumps(saved, ensure_ascii=False, indent=2).replace('\n', os.linesep).encode('utf-8')
        if len(new_metadata) > FILE_BYTES or total - metadata_size + len(new_metadata) + len(block) > TOTAL_BYTES:
            return
        if any(_identity(_safe(path)) != stamp for path, stamp in before.items()) or any(
                _identity(os.fstat(handle.fileno())) != stamp for handle, stamp in opened.values()):
            raise ReportError('conflict')
        metadata.seek(0)
        metadata.write(new_metadata)
        metadata.truncate()
        report.seek(report_size)
        report.write(block)


def _await_control(connection, cancelled, action, deadline):
    """Prompt action-bound acknowledgement, then grant on the unchanged clock."""
    if action not in ('go', 'admitted', 'access'):
        raise ReportError('report_uncertain')
    acknowledgement_deadline = min(deadline, time.monotonic() + 10)
    def receive(until):
        while True:
            if cancelled.is_set():
                raise ReportError('report_cancelled')
            remaining = until - time.monotonic()
            if remaining <= 0:
                raise ReportError('timeout')
            try:
                if connection.poll(min(0.1, remaining)):
                    frame = connection.recv()
                    if cancelled.is_set():
                        raise ReportError('report_cancelled')
                    if time.monotonic() >= until:
                        raise ReportError('timeout')
                    return frame
            except (EOFError, OSError):
                raise ReportError('report_uncertain') from None
    if receive(acknowledgement_deadline) != ('checking', action):
        raise ReportError('report_uncertain')
    if receive(deadline) != (action,):
        raise ReportError('report_uncertain')


def _failure_code(code, fallback='report_uncertain'):
    if not FAILURE_CODES and type(code) is str and code in (
            'report_provider_timeout', 'report_provider_transport', 'report_provider_response',
            'report_outline_validation', 'report_tool_execution', 'report_section_validation',
            'report_unsupported_citation', 'report_persistence'):
        return 'report_failed'
    if type(code) is str and (code in FAILURE_CODES or code in (
            'report_failed', 'report_cancelled', 'timeout', 'conflict', 'result_too_large', 'report_uncertain')):
        return code
    return fallback


def _child(connection, cancelled, frozen, factory, operation, deadline):
    """All preflight runs before inherited imports or transport construction."""
    model = None
    try:
        if os.name != 'nt':
            os.setsid()  # Own the entire Unix descendant group before readiness.
        identity = validate_identity(frozen['identity'])
        context = validate_context(frozen['context'], identity['binding'])
        if (digest(context) != identity['context_sha256'] or digest(context['graph']) != identity['source_projection_sha256']
                or type(factory) is not BoundedReportModelFactory or not factory.configured()
                or factory.limits != identity['limits']
                or hashlib.sha256(pickle.dumps(factory)).hexdigest() != frozen['configuration']['factory_sha256']):
            raise ReportError('conflict')
        operation = Path(operation)
        from .native_observation_reader import _safe
        if not operation.is_absolute() or operation.resolve(strict=True) != operation:
            raise ReportError('conflict')
        for parent in (operation, *operation.parents):
            _safe(parent, True)
        work, output = operation / 'work', operation / 'output'
        if work.exists() or output.exists():
            raise ReportError('conflict')
        work.mkdir(); output.mkdir()
        _safe(work, True); _safe(output, True)
        os.chdir(work)
        connection.send(('ready',))
        _await_control(connection, cancelled, 'go', deadline)

        def checkpoint():
            if cancelled.is_set():
                raise ReportError('report_cancelled')
            if time.monotonic() >= deadline:
                raise ReportError('timeout')

        def first_call():
            checkpoint()
            connection.send(('first',))
            _await_control(connection, cancelled, 'admitted', deadline)
            checkpoint()

        def authorize_access():
            checkpoint()
            connection.send(('access',))
            _await_control(connection, cancelled, 'access', deadline)
            checkpoint()

        # Globals are assigned only in this spawned operation process.
        from .report_agent import ReportManager, ReportStatus
        from ..utils.locale import set_locale
        from .report_dependencies import create_connected_report_agent
        ReportManager.REPORTS_DIR = str(output)
        set_locale(identity['options']['output_language'])
        checkpoint()
        # The first call has its own durable admission handshake. Recheck
        # later requests even when the fixture transport has no gateway.
        access = {}
        if 'source_context' in context:
            access['request_admission'] = lambda number: authorize_access() if number > 1 else None
        model = factory.create(deadline=deadline, checkpoint=checkpoint, first_call=first_call, **access)
        agent = create_connected_report_agent(context, requirement=identity['options']['requirement'],
            output_language=identity['options']['output_language'], model_client=model, include_claim_review=True)
        if 'source_context' in context:
            agent.authorize_tool = authorize_access
        report_id = identity['report_id']

        def progress(stage, percent, _message):
            checkpoint()
            known = ReportManager.get_progress(report_id) or {}
            completed = len(known.get('completed_sections', []))
            outline = output / report_id / 'outline.json'
            total = len(strict_json(outline.read_bytes())['sections']) if outline.exists() else 0
            connection.send(('progress', dict(stage=stage if stage in ('planning', 'researching', 'writing', 'publishing', 'generating') else 'generating',
                percent=max(0, min(99, int(percent))), completed_sections=min(completed, total), total_sections=total)))

        report = agent.generate_report(report_id=report_id, progress_callback=progress)
        checkpoint()
        if report.status != ReportStatus.COMPLETED or report.outline is None:
            connection.send(('failed', _failure_code(report.error, 'report_failed')))
            return
        root = output / report_id
        (root / 'native_evidence.json').write_bytes(encoded(native_evidence(context, identity['context_sha256'])))
        _append_claim_review(root, len(report.outline.sections), context)
        checkpoint()
        manifest = output_manifest(root, len(report.outline.sections))
        with report_files(root, manifest) as content:
            validate_full_report(content['full_report.md'].decode('utf-8'), context)
            for name in content:
                if name.startswith('section_'):
                    validate_references(content[name].decode('utf-8'), context, require_native=False)
            agent.zep_tools.restore_evidence(strict_json(content['retrieval_evidence.json']))
        model.close(); model = None
        checkpoint()
        _pin_terminal(frozen, manifest)
        try:
            connection.send(('done', manifest))
        except (EOFError, OSError):
            if '_terminal_slot' not in frozen:
                raise
    except BaseException as error:
        try:
            code = getattr(error, 'code', None)
            if isinstance(error, TimeoutError):
                code = 'timeout'
            elif isinstance(error, OSError) and not isinstance(error, ConnectionError):
                code = 'report_persistence'
            connection.send(('failed', _failure_code(code, 'report_failed')))
        except BaseException:
            pass
    finally:
        if model is not None:
            try:
                model.close()
            except BaseException:
                pass
        connection.close()


@dataclass(frozen=True)
class ProcessOutcome:
    state: str
    cleanup: dict
    error_code: str | None
    manifest: dict | None


def _managed_windows_factory(factory):
    if os.name != 'nt' or type(factory) is not BoundedReportModelFactory:
        return False
    import sys
    from .report_gateway import GatewayTransportFactory
    managed = sys.modules.get(__package__ + '.managed_research_startup')
    return (type(factory.transport_factory) is GatewayTransportFactory
            or type(factory.transport_factory) is getattr(managed, '_LocalReportTransportFactory', None))


class ReportProcess:
    """One local owner; never restarted or resumed after lost owner state."""
    def __init__(self, *, frozen, model_factory, operation_root):
        self.frozen, self.factory, self.root = frozen, model_factory, Path(operation_root)

    def run(self, *, checkpoint, first_call, progress, cancelled, heartbeat=None, reauthorize=None, deadline=None):
        if 'source_context' in self.frozen.get('context', {}) and not callable(reauthorize):
            raise ReportError('conflict')
        ceiling_deadline = time.monotonic() + self.frozen['identity']['limits']['max_run_seconds']
        deadline = ceiling_deadline if deadline is None else min(deadline, ceiling_deadline)
        if _managed_windows_factory(self.factory):
            return self._run_managed_windows(checkpoint, first_call, progress, cancelled, heartbeat,
                                             reauthorize, deadline)
        import psutil
        ctx = multiprocessing.get_context('spawn')
        parent, child = ctx.Pipe(duplex=True)
        event = ctx.Event()
        slot = ctx.RawArray('c', 4096)
        missing_terminal = clean_exit = False
        process = ctx.Process(target=_child, args=(child, event, dict(self.frozen, _terminal_slot=slot),
                              self.factory, str(self.root), deadline),
                              name='mf-report-' + self.frozen['identity']['report_id'][:8])
        state, code, manifest = 'uncertain', 'report_uncertain', None
        owned, ready, first_admitted, job, job_closed = {}, False, False, None, True
        try:
            def admission_checkpoint():
                if cancelled():
                    event.set()
                    raise ReportError('report_cancelled')
                if time.monotonic() >= deadline:
                    raise ReportError('timeout')
                checkpoint()
                if time.monotonic() >= deadline:
                    raise ReportError('timeout')
            admission_checkpoint()
            process.start(); child.close()
            if os.name == 'nt':
                from ..utils.owned_process import _WindowsJob
                job = _WindowsJob()
                job.assign(SimpleNamespace(_handle=process._popen._handle))
                job_closed = False
            root_process = psutil.Process(process.pid)
            owned[root_process.pid] = root_process.create_time()
            handshake = min(deadline, time.monotonic() + 10)
            while time.monotonic() < deadline:
                if heartbeat is not None:
                    heartbeat()
                _track_descendants(root_process, owned)
                if cancelled():
                    event.set(); state, code = 'cancelled', 'report_cancelled'; break
                checkpoint()
                if not ready and time.monotonic() >= handshake:
                    code = 'timeout'; break
                frame_ready = parent.poll(0.1)
                if not frame_ready and not process.is_alive():
                    # A terminal frame can arrive between the poll and child exit.
                    frame_ready = parent.poll(0)
                    if not frame_ready:
                        missing_terminal = first_admitted
                        break
                    if time.monotonic() >= (deadline if ready else handshake):
                        code = 'timeout'; break
                if frame_ready:
                    try:
                        message = parent.recv()
                    except EOFError:
                        missing_terminal = first_admitted
                        break
                    if time.monotonic() >= (deadline if ready else handshake):
                        code = 'timeout'
                        break
                    if message == ('ready',) and not ready:
                        parent.send(('checking', 'go'))
                        if os.name != 'nt' and os.getpgid(process.pid) != process.pid:
                            raise ReportError('report_uncertain')
                        if reauthorize is not None:
                            reauthorize()
                        admission_checkpoint(); parent.send(('go',)); ready = True
                    elif message == ('first',) and ready and not first_admitted:
                        parent.send(('checking', 'admitted'))
                        if reauthorize is not None:
                            reauthorize()
                        admission_checkpoint(); first_call(); admission_checkpoint(); parent.send(('admitted',)); first_admitted = True
                    elif (message == ('access',) and ready and 'source_context' in self.frozen['context']
                          and callable(reauthorize)):
                        parent.send(('checking', 'access'))
                        reauthorize()
                        admission_checkpoint()
                        parent.send(('access',))
                    elif type(message) is tuple and len(message) == 2 and message[0] == 'progress' and ready:
                        progress(message[1])
                    elif type(message) is tuple and len(message) == 2 and message[0] == 'done' and ready and first_admitted:
                        manifest = validate_manifest(message[1]); state, code = 'completed', None; break
                    elif type(message) is tuple and len(message) == 2 and message[0] == 'failed':
                        code = _failure_code(message[1])
                        state = 'cancelled' if code == 'report_cancelled' else ('uncertain' if code in ('timeout', 'report_uncertain') else 'failed')
                        break
                    else:
                        raise ReportError('invalid_reply')
            else:
                code = 'timeout'
        except BaseException as error:
            code = getattr(error, 'code', 'report_uncertain')
            if code not in ('conflict', 'unauthorized', 'report_cancelled', 'timeout', 'result_too_large'):
                code = 'report_uncertain'
            state = 'cancelled' if code == 'report_cancelled' else 'uncertain'
        finally:
            # One total cleanup deadline; no extension to obtain a passing result.
            cleanup_deadline = time.monotonic() + 20
            event.set()
            if process.pid is not None:
                process.join(timeout=min(1, max(0, cleanup_deadline - time.monotonic())))
                if job is not None:
                    try:
                        job.terminate_and_wait(cleanup_deadline)
                        job.close(); job_closed = True
                    except BaseException:
                        job_closed = False
                        state, code = 'uncertain', 'report_uncertain'
                        try:
                            job.close()
                        except BaseException:
                            pass
                elif ready and os.name != 'nt':
                    try:
                        _signal_owned_group(process.pid, owned[process.pid], signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    except OSError:
                        job_closed = False
                        state, code = 'uncertain', 'report_uncertain'
                if job is not None:
                    owned = _remaining_cleanup_targets(process, owned, job_closed=job_closed)
                if job is None or process.pid in owned:
                    try:
                        current = psutil.Process(process.pid)
                        if owned.get(current.pid) == current.create_time():
                            for descendant in current.children(recursive=True):
                                owned.setdefault(descendant.pid, descendant.create_time())
                    except psutil.NoSuchProcess:
                        pass
                    except psutil.Error:
                        job_closed = False
                        state, code = 'uncertain', 'report_uncertain'
                for pid, created in reversed(list(owned.items())):
                    try:
                        target = psutil.Process(pid)
                        if target.create_time() == created and target.is_running():
                            target.terminate()
                    except psutil.NoSuchProcess:
                        pass
                    except psutil.Error:
                        state, code = 'uncertain', 'report_uncertain'
                process.join(timeout=min(2, max(0, cleanup_deadline - time.monotonic())))
                if ready and os.name != 'nt':
                    try:
                        _signal_owned_group(process.pid, owned[process.pid], signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    except OSError:
                        job_closed = False
                        state, code = 'uncertain', 'report_uncertain'
                for pid, created in reversed(list(owned.items())):
                    try:
                        target = psutil.Process(pid)
                        if target.create_time() == created and target.is_running():
                            target.kill()
                            remaining = cleanup_deadline - time.monotonic()
                            if pid != process.pid and remaining > 0:
                                target.wait(timeout=remaining)
                    except psutil.NoSuchProcess:
                        pass
                    except psutil.Error:
                        state, code = 'uncertain', 'report_uncertain'
                process.join(timeout=max(0, cleanup_deadline - time.monotonic()))
            parent.close(); child.close()
            closed = (process.pid is None or not process.is_alive()) and job_closed
            for pid, created in owned.items():
                try:
                    target = psutil.Process(pid)
                    if target.create_time() == created and target.is_running():
                        closed = False
                except psutil.NoSuchProcess:
                    pass
                except psutil.Error:
                    closed = False
            if ready and os.name != 'nt':
                # A vanished root is not proof its descendant group is empty.
                for candidate in psutil.process_iter(['pid', 'status']):
                    try:
                        if os.getpgid(candidate.pid) == process.pid and candidate.status() != psutil.STATUS_ZOMBIE:
                            closed = False
                    except (ProcessLookupError, psutil.NoSuchProcess):
                        pass
                    except (OSError, psutil.Error):
                        closed = False
            if process.pid is not None and not process.is_alive():
                clean_exit = process.exitcode == 0
                if state == 'completed' and not clean_exit:
                    state, code = 'uncertain', 'report_uncertain'
                process.close()
        cleanup = dict(known=True, pending=not closed, owner_thread_alive=not closed)
        if not closed:
            return ProcessOutcome('uncertain', cleanup, 'report_uncertain', None)
        if missing_terminal and clean_exit and time.monotonic() < deadline and not cancelled():
            manifest = _terminal_manifest(slot, self.frozen['identity'], validate_manifest)
            if manifest is not None:
                state, code = 'completed', None
        return ProcessOutcome(state, cleanup, code, manifest if state == 'completed' else None)

    def _run_managed_windows(self, checkpoint, first_call, progress, cancelled, heartbeat, reauthorize, deadline):
        import queue
        import subprocess
        import sys
        import tempfile
        import threading
        from uuid import UUID

        from ..utils.owned_process import OwnedProcess
        from .native_observation_reader import _safe
        from .report_gateway import GatewayTransportFactory
        from .report_windows_child import BOOTSTRAP_BYTES, CONTROL_BYTES, receive, send

        owner = OwnedProcess()
        directory = None
        threads = []
        outgoing, incoming = queue.Queue(8), queue.Queue(64)
        writer_fault, reader_fault, reader_done = threading.Event(), threading.Event(), threading.Event()
        stop_io = threading.Event()
        state, code, manifest = 'uncertain', 'report_uncertain', None
        process = None
        writer_started = ending = False
        terminal_at = None

        def admission_checkpoint():
            if cancelled():
                raise ReportError('report_cancelled')
            if time.monotonic() >= deadline:
                raise ReportError('timeout')
            checkpoint()
            if time.monotonic() >= deadline:
                raise ReportError('timeout')

        def write_pipe(bootstrap):
            try:
                with process.stdin as stream:
                    if stop_io.is_set():
                        return
                    send(stream, bootstrap, BOOTSTRAP_BYTES)
                    while True:
                        try:
                            frame = outgoing.get(timeout=0.1)
                        except queue.Empty:
                            if stop_io.is_set():
                                return
                            continue
                        if frame is None:
                            return
                        if not stop_io.is_set() or frame == ('cancel',):
                            send(stream, frame, CONTROL_BYTES)
            except Exception:
                writer_fault.set()

        def read_pipe():
            try:
                while True:
                    frame = receive(process.stdout, RESULT_BYTES)
                    if frame is None:
                        return
                    if type(frame) is not list:
                        raise ValueError
                    while not stop_io.is_set():
                        try:
                            incoming.put(tuple(frame), timeout=0.1)
                            break
                        except queue.Full:
                            continue
                    if stop_io.is_set():
                        return
            except Exception:
                reader_fault.set()
            finally:
                reader_done.set()

        try:
            admission_checkpoint()
            identity = validate_identity(self.frozen['identity'])
            pinned = self.frozen['configuration']['factory_sha256']
            port = self.factory.transport_factory.port
            if (type(port) is not int or not 1 <= port <= 65535 or self.factory.limits != DEFAULT_LIMITS
                    or identity['limits'] != DEFAULT_LIMITS or not self.factory.configured()
                    or hashlib.sha256(pickle.dumps(self.factory)).hexdigest() != pinned):
                raise ReportError('conflict')
            if (not self.root.is_absolute() or self.root.resolve(strict=True) != self.root
                    or self.root.name != UUID(identity['report_id']).hex):
                raise ReportError('conflict')
            for ancestor in (self.root, *self.root.parents):
                _safe(ancestor, True)
            bootstrap = dict(version=1, operation=str(self.root), deadline=float(deadline),
                             port=port, model=self.factory.model_name,
                             frozen=dict(identity=identity, context=self.frozen['context'],
                                         configuration=dict(factory_sha256=pinned)))
            if type(self.factory.transport_factory) is GatewayTransportFactory:
                # The writer sends this private frame only after Job ownership.
                bootstrap.update(version=2, token=self.factory.transport_factory.token)
            if len(encoded(bootstrap)) > BOOTSTRAP_BYTES:
                raise ReportError('result_too_large')

            script = Path(__file__).resolve(strict=True).with_name('report_windows_child.py')
            _safe(script, False)
            executable = Path(sys.executable)
            if not executable.is_absolute() or not executable.is_file():
                raise ReportError('report_uncertain')
            system_root = Path(os.environ['SystemRoot'])
            if not system_root.is_absolute() or system_root.resolve(strict=True) != system_root:
                raise ReportError('report_uncertain')
            directory = tempfile.TemporaryDirectory(prefix='')
            owner.bind_private_directory(directory)
            env = dict.fromkeys(('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TMP', 'TEMP', 'TMPDIR'),
                                directory.name)
            env.update(SystemRoot=str(system_root), WINDIR=str(system_root), PATH=str(system_root / 'System32'),
                       NEXAWEAVE_APP_MODE='research_local', PYTHON_DOTENV_DISABLED='1', FLASK_SKIP_DOTENV='1')
            admission_checkpoint()
            process = owner.start(
                subprocess.Popen, [str(executable), '-I', '-B', '-u', str(script)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                cwd=directory.name, env=env, shell=False, close_fds=True, bufsize=0,
            )
            if process is not owner.process or owner.job is None or not owner.started:
                raise ReportError('report_uncertain')
            handshake = min(deadline, time.monotonic() + 10)
            writer = threading.Thread(target=write_pipe, args=(bootstrap,), daemon=True, name='mf-report-writer')
            reader = threading.Thread(target=read_pipe, daemon=True, name='mf-report-reader')
            threads.extend((reader, writer))
            reader.start()
            writer.start()
            writer_started = True
            ready = first_admitted = False
            terminal = None
            while True:
                if terminal is None:
                    if heartbeat is not None:
                        heartbeat()
                    admission_checkpoint()
                if reader_fault.is_set() or writer_fault.is_set():
                    raise ReportError('report_uncertain')
                limit = deadline if ready else handshake
                if terminal_at is not None:
                    limit = min(deadline, terminal_at + 1)
                remaining = limit - time.monotonic()
                if remaining <= 0:
                    raise ReportError('timeout')
                try:
                    message = incoming.get(timeout=min(0.1, remaining))
                except queue.Empty:
                    # Once EOF is observed the reader can no longer enqueue.
                    # Consume a terminal frame already queued behind the poll.
                    if not reader_done.is_set() or not incoming.empty():
                        continue
                    if reader_fault.is_set() or writer_fault.is_set() or terminal is None:
                        raise ReportError('report_uncertain')
                    state, code, manifest = terminal
                    break
                if terminal is not None:
                    raise ReportError('invalid_reply')
                if message == ('ready',) and not ready:
                    outgoing.put_nowait(('checking', 'go'))
                    if reauthorize is not None:
                        reauthorize()
                    admission_checkpoint()
                    outgoing.put_nowait(('go',))
                    ready = True
                elif message == ('first',) and ready and not first_admitted:
                    outgoing.put_nowait(('checking', 'admitted'))
                    if reauthorize is not None:
                        reauthorize()
                    admission_checkpoint()
                    first_call()
                    admission_checkpoint()
                    outgoing.put_nowait(('admitted',))
                    first_admitted = True
                elif (message == ('access',) and ready and 'source_context' in self.frozen['context']
                      and callable(reauthorize)):
                    outgoing.put_nowait(('checking', 'access'))
                    reauthorize()
                    admission_checkpoint()
                    outgoing.put_nowait(('access',))
                elif len(message) == 2 and message[0] == 'progress' and ready:
                    progress(message[1])
                elif len(message) == 2 and message[0] == 'done' and ready and first_admitted:
                    terminal = 'completed', None, validate_manifest(message[1])
                elif len(message) == 2 and message[0] == 'failed':
                    error = _failure_code(message[1])
                    terminal = ('cancelled' if error == 'report_cancelled' else
                                'uncertain' if error in ('timeout', 'report_uncertain') else 'failed'), error, None
                else:
                    raise ReportError('invalid_reply')
                if terminal is not None:
                    terminal_at = time.monotonic()
                    outgoing.put_nowait(None)
                    ending = True
        except BaseException as error:
            code = getattr(error, 'code', 'report_uncertain')
            if code not in ('conflict', 'unauthorized', 'report_cancelled', 'timeout', 'result_too_large'):
                code = 'report_uncertain'
            state = 'cancelled' if code == 'report_cancelled' else 'uncertain'
        finally:
            cleanup_start = time.monotonic() if terminal_at is None else terminal_at
            cleanup_deadline = cleanup_start + 20
            stop_io.set()
            if writer_started and not ending:
                try:
                    outgoing.put_nowait(('cancel',))
                    outgoing.put_nowait(None)
                except queue.Full:
                    pass
            try:
                if process is not None and process.poll() is None:
                    process.wait(timeout=max(0, cleanup_start + 1 - time.monotonic()))
            except BaseException:
                pass  # The Job owner still has to stop and prove closure.
            closed = False
            try:
                if process is not None and state == 'completed' and process.returncode != 0:
                    state, code = 'uncertain', 'report_uncertain'
                if not owner.closed:
                    owner.stop(threads, timeout=max(0, cleanup_deadline - time.monotonic()))
                closed = (owner.closed and owner.job is None and (owner.tree_empty or not owner.started)
                          and not any(thread.is_alive() for thread in threads))
                if owner.process is not None:
                    closed = (closed and owner.process.returncode is not None
                              and owner.process.stdin.closed and owner.process.stdout.closed)
                if directory is not None and closed:
                    owner.cleanup_private_directory(directory)
                    closed = not os.path.lexists(directory.name)
            except BaseException:
                closed = False
            if directory is not None and not closed:
                # Do not let the CPython finalizer remove an uncertain owner's CWD.
                directory._finalizer.detach()
        cleanup = dict(known=True, pending=not closed, owner_thread_alive=not closed)
        if not closed:
            return ProcessOutcome('uncertain', cleanup, 'report_uncertain', None)
        return ProcessOutcome(state, cleanup, code, manifest if state == 'completed' else None)
