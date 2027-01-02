"""Fresh installed migrations and protected source readback across restart."""

import base64
import hashlib
import http.client
import json
import os
from contextlib import contextmanager
from importlib.resources import files
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import time
from textwrap import indent
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict
import pytest

from nexaweave_knowledge.bindings import ScopeBindingStore
from nexaweave_knowledge.contracts import KnowledgeScope, Layer
from nexaweave_storage import ProjectStore, SourceStore
from nexaweave_storage.validation import canonical_payload
from test_project_store import snapshot
from tools.run_installed_readiness_tests import (
    MANAGED_ADDRESS, MANAGED_FIXTURE, MANAGED_PROTECTED_NATIVE_SELECTION, MANAGED_PROTECTED_NATIVE_WITNESS,
    MANAGED_REPORT_SELECTION, MANAGED_REPORT_WITNESS,
    MANAGED_SELECTION, MANAGED_WITNESS,
    MIGRATIONS, PG_DATABASE, PG_HOST, PG_PORT, PG_USER, RETAINED_OCR_SELECTION, ROOT, owned_process,
)
from tools.run_unit_tests import _unit_environment


pytestmark = pytest.mark.postgres
MANAGED_RETAINED_NATIVE_SELECTION = "NEXAWEAVE_W55_MANAGED_RETAINED_NATIVE_SHUTDOWN"
MANAGED_RETAINED_NATIVE_WITNESS = "installed_managed_retained_native_shutdown_passed"

# Startup, process observation and stdin shutdown follow the accepted PR139
# source HTTP fixture. This case needs no dependency on that test module.
_HTTP_CHILD = r'''
import builtins
import json
import os
from pathlib import Path
from contextlib import AsyncExitStack, redirect_stdout
import runpy
import signal
import subprocess
import sys
import threading

def mark_startup(stage):
    try:
        with open("source-http-startup.stage", "ab") as stream:
            stream.write(stage + b"\n")
    except OSError:
        pass


mark_startup(b"child_setup")
root = Path(os.environ.pop("SOURCE_HTTP_TEST_ROOT"))
sys.path[:0] = [str(root / "backend"), str(root)]
from tools.run_unit_tests import LoopbackOnlySockets

managed = os.environ.pop("SOURCE_HTTP_TEST_MANAGED", "") == "1"
observe_report = os.environ.pop("SOURCE_HTTP_TEST_MANAGED_REPORT", "") == "1"
observe_ocr = os.environ.pop("SOURCE_HTTP_TEST_RETAINED_OCR", "") == "1"
observe_retained_native = os.environ.pop("SOURCE_HTTP_TEST_ACTIVE_NATIVE", "") == "1"
observe_protected_native = os.environ.pop("SOURCE_HTTP_TEST_PROTECTED_NATIVE", "") == "1"
shutdown_peer = os.environ.pop("SOURCE_HTTP_TEST_SHUTDOWN_PEER", "")
shutdown_peer = int(shutdown_peer) if managed and shutdown_peer else None
late_peer = os.environ.pop("SOURCE_HTTP_TEST_LATE_PEER", "")
late_peer = int(late_peer) if shutdown_peer is not None and late_peer else None
if observe_retained_native and (os.name != "nt" or shutdown_peer is None or late_peer is not None
                                or observe_report or observe_ocr):
    raise RuntimeError("active native fixture selection mismatch")
if observe_protected_native and (os.name != "nt" or shutdown_peer is None or late_peer is not None
                                 or observe_report or observe_ocr or observe_retained_native):
    raise RuntimeError("protected native fixture selection mismatch")
shutdown_socket = None
late_socket = None
late_reply = threading.local()
late_release = threading.Event()
shutdown_lock = threading.Lock()
shutdown_marks = set()
restart_witness = os.environ.pop("SOURCE_HTTP_TEST_RESTART_OWNER", "") == "1"
if managed:
    sys.argv.append("--managed-research-local")
guard = LoopbackOnlySockets()
guard.install()
original = builtins.__import__
blocked = ("nexaweave_knowledge", "graphiti_core", "openai", "neo4j", "camel",
           "oasis", "torch", "transformers", "temporalio", "pymupdf", "fitz")
if managed:
    blocked = tuple(name for name in blocked if name not in {"nexaweave_knowledge", "temporalio"})
if observe_report:
    blocked = tuple(name for name in blocked if name != "openai")


def mark_shutdown(stage):
    if shutdown_peer is None and not observe_report:
        return
    with shutdown_lock:
        if stage not in shutdown_marks:
            shutdown_marks.add(stage)
            try:
                with open("source-http-shutdown.stage", "ab") as stream:
                    stream.write(stage + b"\n")
            except OSError:
                pass


class ObservedWorker:
    def __init__(self, context, role):
        self.context = context
        self.role = role

    async def __aenter__(self):
        return await self.context.__aenter__()

    async def __aexit__(self, *exc):
        mark_shutdown(self.role + b"_exit_enter")
        result = await self.context.__aexit__(*exc)
        mark_shutdown(self.role + b"_exit_return")
        return result


class ObservedWorkerStack(AsyncExitStack):
    worker_count = 0

    async def enter_async_context(self, context):
        roles = (b"prep", b"native", b"report") if observe_report else (b"prep", b"native")
        if self.worker_count < len(roles):
            context = ObservedWorker(context, roles[self.worker_count])
            self.worker_count += 1
        return await super().enter_async_context(context)


native_drain_wrapped = False
active_startup_wrapped = False
protected_launch_wrapped = False
active_native_witness = None
active_native_host = None


def wire_active_native_startup(startup):
    from hashlib import sha256

    run_workers, serve = startup._run_workers, startup._serve

    async def observed_workers(config_class, settings, host, port, connect, *args, **kwargs):
        global active_native_witness
        assert active_native_witness is None and settings.principal == "owner"
        fixture_dir = root / "services" / "knowledge" / "tests"
        helper = fixture_dir / "managed_native_shutdown_witness.py"
        assert helper.resolve(strict=True) == helper
        with helper.open("rb") as stream:
            raw = stream.read(9028)
        assert len(raw) == 9027 and sha256(raw).hexdigest() == (
            "ffb8b7471a4d8156c3d2a47ea9ce3360e2ac9b3f4c2175986e8fc22526c918a9"
        )
        sys.path.insert(0, str(fixture_dir))
        import managed_native_shutdown_witness
        assert Path(managed_native_shutdown_witness.__file__) == helper
        active_native_witness = managed_native_shutdown_witness.ManagedNativeShutdownWitness(
            connect, Path.cwd() / "held-native", project_id=settings.scope["project_id"],
            project_revision=int(os.environ["NEXAWEAVE_MANAGED_PROJECT_REVISION"]),
            principal=settings.principal,
        )
        return await run_workers(config_class, settings, host, port, connect, *args, **kwargs)

    async def observed_serve(app, host, port, *, recovery):
        assert active_native_witness is not None and active_native_host is not None
        launcher = sys.modules["__main__"]
        original_file = launcher.__file__
        assert launcher.__spec__ is None
        # Windows spawn must reload the guarded fixture, never the serving launcher.
        launcher.__file__ = str(Path.cwd() / "source-http-child.py")
        try:
            await active_native_witness.start(active_native_host)
        finally:
            launcher.__file__ = original_file
        mark_shutdown(b"native_owner_running")
        return await serve(app, host, port, recovery=recovery)

    startup._run_workers, startup._serve = observed_workers, observed_serve


def observe_native_driver_launch():
    from nexaweave_execution.native_process_driver import NativeProcessDriver
    from nexaweave_execution.native_run_contracts import NativeRunUnavailable

    launch = NativeProcessDriver.launch
    stage_notes = {
        "native_launch_stage=spawn", "native_launch_stage=ready_setup", "native_launch_stage=ready_wait",
        "native_launch_stage=ready_queue_overflow", "native_launch_stage=ready_timeout",
        "native_launch_stage=ready_eof", "native_launch_stage=ready_frame_read_error",
        "native_launch_stage=ready_invalid_frame_or_identity", "native_launch_stage=ready_liveness",
        "native_launch_stage=ready_drain", "native_launch_stage=ready_ownership",
    }

    def observed_launch(self, *args, **kwargs):
        emit({"event": "native_launch", "stage": "entered"})
        try:
            child = launch(self, *args, **kwargs)
        except NativeRunUnavailable as error:
            stage = next((note for note in getattr(error, "__notes__", ()) if note in stage_notes), "unclassified")
            emit({"event": "native_launch", "stage": stage})
            raise
        emit({"event": "native_launch", "stage": "ready"})
        return child

    NativeProcessDriver.launch = observed_launch


def imports(name, *args, **kwargs):
    global native_drain_wrapped, active_startup_wrapped, protected_launch_wrapped
    if any(name == item or name.startswith(item + ".") for item in blocked):
        raise AssertionError("metadata backend imported a provider or runtime")
    imported = original(name, *args, **kwargs)
    if shutdown_peer is not None or observe_report:
        if name == "app.services.managed_research_startup":
            startup = sys.modules[name]
            startup.AsyncExitStack = ObservedWorkerStack
            if observe_protected_native and not protected_launch_wrapped:
                protected_launch_wrapped = True
                observe_native_driver_launch()
            if observe_retained_native and not active_startup_wrapped:
                wire_active_native_startup(startup)
                active_startup_wrapped = True
        elif name == "nexaweave_execution.temporal_native_host" and not native_drain_wrapped:
            host_type = sys.modules[name].TemporalNativeHost
            drain_retained = host_type.drain_retained
            if observe_retained_native:
                native_init = host_type.__init__

                def observed_native_init(self, **kwargs):
                    global active_native_host
                    assert active_native_witness is not None and active_native_host is None
                    assert kwargs.get("allow_dispatch") is None
                    kwargs.update(supervisor_factory=active_native_witness.supervisor_factory,
                                  allow_dispatch=active_native_witness.allow_dispatch)
                    native_init(self, **kwargs)
                    active_native_host = self

                host_type.__init__ = observed_native_init

            async def observed_drain(self, *args, **kwargs):
                mark_shutdown(b"native_drain_enter")
                result = await drain_retained(self, *args, **kwargs)
                if observe_retained_native:
                    assert self is active_native_host
                    await active_native_witness.verify_drained(self, result)
                    mark_shutdown(b"native_drain_complete")
                elif (result.admission_closed and result.complete
                        and result.retained_count == result.closed_count == int(observe_protected_native)
                        and result.pending_run_ids == ()):
                    mark_shutdown(b"native_drain_complete")
                return result

            host_type.drain_retained = observed_drain
            native_drain_wrapped = True
    return imported


builtins.__import__ = imports
lock = threading.Lock()
events = sys.stdout


def emit(event):
    with lock:
        if observe_protected_native:
            # The real native child shares stdout. Keep fixture evidence on its own stream.
            with open("source-http-events.jsonl", "a", encoding="utf-8") as event_log:
                print(json.dumps(event, separators=(",", ":")), file=event_log)
        else:
            print(json.dumps(event, separators=(",", ":")), file=events, flush=True)


python = Path(os.environ["KNOWLEDGE_PYTHON"])
read_bootstrap = Path(os.environ["KNOWLEDGE_BOOTSTRAP_SCRIPT"])
source_bootstrap = read_bootstrap.with_name("source_bootstrap.py")
event_bootstrap = read_bootstrap.with_name("native_observation_event_bootstrap.py")
read_session_bootstrap = read_bootstrap.with_name("read_session_bootstrap.py")
report_session_children = set()
report_bootstrap = (root / "backend/app/services/report_windows_child.py") if observe_report and os.name == "nt" else None
report_home_keys = {"HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TMP", "TEMP", "TMPDIR"}
direct_report_child = None
direct_report_owner = None
direct_report_marks = set()
direct_report_stop_stage = "unseen"
direct_report_pre_stop = "unknown"
allowed = {
    "HOME", "TMPDIR", "TMP", "TEMP", "GRAPHITI_TELEMETRY_ENABLED", "PYTHONNOUSERSITE",
    "PATH", "LANG", "SystemRoot", "WINDIR", "USERPROFILE", "KNOWLEDGE_PRINCIPAL",
    "KNOWLEDGE_DISPLAY_GRAPH_ID", "KNOWLEDGE_BOUND_SCOPE_JSON", "KNOWLEDGE_PG_HOST",
    "KNOWLEDGE_PG_PORT", "KNOWLEDGE_PG_DATABASE", "KNOWLEDGE_PG_USER", "KNOWLEDGE_PG_PASSWORD",
}


parser_worker = root / "backend/app/utils/parser_worker.py"
parser_allowed = {"HOME", "TMPDIR", "TMP", "TEMP", "PATH", "SystemRoot", "WINDIR", "USERPROFILE"}
parser_children = set()


restart_owner = None
restart_report = None
restart_stop_code = None
restart_call_code = None
restart_cleanup_stages = {
    "job_snapshot_pin", "job_terminate", "job_process_wait", "job_active_zero",
    "job_process_handle_close", "job_teardown", "job_close", "root_reap",
    "io_thread_join", "pipe_close", "root_handle_close",
}


def witness_restart_transport(namespace):
    global restart_stop_code, restart_call_code
    if restart_call_code is not None:
        return
    owner_type = namespace.get("OwnedProcess")
    client_type = namespace.get("KnowledgeProcessClient")
    if owner_type is None or client_type is None:
        return
    start = owner_type.start
    restart_stop_code = owner_type.stop.__code__
    restart_call_code = client_type.call.__code__

    def observed_start(owner, popen, args, **kwargs):
        global restart_owner, restart_report
        if (restart_owner is not None or popen is not subprocess.Popen or len(args) != 5
                or Path(args[0]) != python or args[1:4] != ["-I", "-u", "-B"]
                or Path(args[4]) != source_bootstrap):
            return start(owner, popen, args, **kwargs)
        restart_owner = owner
        restart_report = {
            "popen": "not_called", "cwd_length": None, "start": "entered",
            "stop_seen": False, "cleanup_stage": "none",
        }

        def observed_popen(command, **options):
            cwd = options.get("cwd")
            length = len(os.fspath(cwd)) if cwd is not None else None
            if length is not None and length <= 32767:
                restart_report["cwd_length"] = length
            try:
                process = popen(command, **options)
            except BaseException as error:
                winerror = getattr(error, "winerror", None)
                restart_report["popen"] = str(winerror) if winerror in (5, 87, 206, 267) else "other"
                raise
            restart_report["popen"] = "returned"
            return process

        try:
            process = start(owner, observed_popen, args, **kwargs)
        except BaseException:
            restart_report["start"] = "raised"
            raise
        else:
            restart_report["start"] = "returned"
            return process

    owner_type.start = observed_start


def report_run(frame):
    return (frame is not None and frame.f_globals.get("__name__") == "app.services.report_process"
            and frame.f_code.co_qualname == "ReportProcess._run_managed_windows")


def direct_mark(stage, verified):
    if stage not in direct_report_marks:
        direct_report_marks.add(stage)
        emit({"event": "report_direct_" + stage, "verified": verified})


def bounded_report_exit(child):
    code = child.returncode
    return code if type(code) is int and -(2**31) <= code < 2**32 else "unknown"


def observe_direct_report(frame, event, result, module, name):
    global direct_report_stop_stage, direct_report_pre_stop
    if report_bootstrap is None or direct_report_child is None or event not in ("call", "return"):
        return
    parent = frame.f_back
    values = frame.f_locals
    child = direct_report_child
    owner = direct_report_owner
    if (module == "app.utils.owned_process" and name == "start" and event == "return"
            and report_run(parent) and values.get("self") is owner):
        direct_mark("owned", result is child and owner.process is child and owner.started and owner.job is not None)
    elif (module == "app.utils.owned_process" and name == "stop"
            and report_run(parent) and values.get("self") is owner):
        if event == "call":
            direct_report_pre_stop = bounded_report_exit(child)
        else:
            stage = values.get("failure_stage")
            direct_report_stop_stage = (
                stage if stage in restart_cleanup_stages else "none" if stage is None else "other"
            )
    elif (module == "app.services.report_windows_child" and name == "send" and event == "call"
            and parent is not None
            and parent.f_code.co_qualname == "ReportProcess._run_managed_windows.<locals>.write_pipe"
            and parent.f_globals.get("__name__") == "app.services.report_process"
            and values.get("stream") is child.stdin and values.get("limit") == frame.f_globals.get("BOOTSTRAP_BYTES")):
        direct_mark("bootstrap", "owned" in direct_report_marks and owner.process is child
                    and owner.started and owner.job is not None)
    elif (module == "queue" and name == "put_nowait" and event == "call" and report_run(parent)
            and values.get("self") is parent.f_locals.get("outgoing") and values.get("item", False) is None
            and parent.f_locals.get("terminal_at") is not None):
        terminal = parent.f_locals.get("terminal")
        direct_mark("terminal", type(terminal) is tuple and terminal[:2] == ("completed", None))
    elif (module == "app.services.report_process" and event == "return"
            and frame.f_code.co_qualname == "ReportProcess._run_managed_windows.<locals>.read_pipe"
            and values.get("process") is child and "frame" in values and values["frame"] is None):
        direct_mark("eof", values["reader_done"].is_set() and not values["reader_fault"].is_set())
    elif report_run(frame) and event == "return" and values.get("process") is child:
        threads, directory = values["threads"], values["directory"]
        emit(dict(
            event="report_custody", stop_stage=direct_report_stop_stage, exit_before_stop=direct_report_pre_stop,
            exit_code=bounded_report_exit(child), owner_matches=owner.process is child, owner_closed=owner.closed,
            job_empty=owner.tree_empty, job_released=owner.job is None,
            stdin_closed=child.stdin.closed, stdout_closed=child.stdout.closed,
            threads_joined=len(threads) == 2 and all(not thread.is_alive() for thread in threads),
            directory_removed=directory is not None and not os.path.lexists(directory.name),
            close_enqueued=values["ending"], writer_fault=values["writer_fault"].is_set(),
            reader_fault=values["reader_fault"].is_set(),
        ))
        direct_mark("cleanup", type(result) is frame.f_globals.get("ProcessOutcome")
                    and result.state == "completed"
                    and result.cleanup == {"known": True, "pending": False, "owner_thread_alive": False}
                    and child.poll() == 0 and owner.process is child and owner.closed
                    and owner.tree_empty and owner.job is None
                    and child.stdin.closed and child.stdout.closed
                    and len(threads) == 2 and all(not thread.is_alive() for thread in threads)
                    and directory is not None and not os.path.lexists(directory.name))


def observe_late_reply(frame, event, result):
    name = frame.f_code.co_name
    if event == "call" and name == "_validate_reply":
        call = frame.f_back
        local = call.f_locals
        process = local.get("process")
        directory = local.get("private_directory")
        client = local.get("self")
        if (call.f_globals.get("__name__") != "app.services.knowledge_transport"
                or call.f_code.co_name != "call" or client is not frame.f_locals.get("self")
                or Path(client._script) != source_bootstrap or Path(client._python) != python
                or local.get("completed") != {"writer_done", "reader_done"}
                or process is None or process.poll() != 0 or directory is None
                or not Path(directory.name).is_dir()
                or not isinstance(frame.f_locals.get("raw"), bytes)
                or frame.f_locals["raw"] is not local.get("body")
                or frame.f_locals.get("request_id") != local.get("request_id")
                or getattr(late_reply, "call", None) is not None):
            mark_shutdown(b"late_reply_mismatch")
            return
        late_reply.call = call
        mark_shutdown(b"late_reply_waiting")
        late_reply.released = late_release.wait(8)
        if not late_reply.released:
            mark_shutdown(b"late_reply_timeout")
    elif event == "return" and frame is getattr(late_reply, "call", None):
        late_reply.call = None
        local = frame.f_locals
        if (not late_reply.released or local.get("failure") is not None
                or result is None or result is not local.get("response")):
            mark_shutdown(b"late_reply_refused")
            return
        try:
            reply = json.loads(result)
            ok = type(reply) is dict and reply.get("ok") is True
        except (UnicodeError, ValueError, TypeError):
            ok = False
        if not ok:
            mark_shutdown(b"late_reply_refused")
            return
        mark_shutdown(b"late_reply_validated")
        owner, process = local["owner"], local["process"]
        if (owner.process is process and owner.started and owner.closed and owner.tree_empty and owner.job is None
                and process.poll() == 0 and process.stdin.closed and process.stdout.closed
                and len(local["threads"]) == 2 and all(not thread.is_alive() for thread in local["threads"])
                and not os.path.lexists(local["private_directory"].name)):
            mark_shutdown(b"late_owner_closed")
        else:
            mark_shutdown(b"late_owner_unclosed")


from tools.observe_project_access import GrantProcesses
grants = GrantProcesses()
def observe(frame, event, _result):
    if grants.observe(frame, event):
        return
    global shutdown_socket, late_socket, direct_report_child, direct_report_owner
    module, name = frame.f_globals.get("__name__", ""), frame.f_code.co_name
    if observe_report:
        observe_direct_report(frame, event, _result, module, name)
    if shutdown_peer is not None and module == "app.services.managed_research_startup":
        if event == "call" and name == "_interrupt_http" and shutdown_socket is frame.f_locals["connection"]:
            mark_shutdown(b"socket_interrupt")
        if event == "return" and name == "set_stop" and frame.f_locals["stop"].done():
            mark_shutdown(b"loop_stop_set")
        if event == "return" and name == "finish":
            request = frame.f_locals["self"].request
            if shutdown_socket is request:
                mark_shutdown(b"socket_finished")
            if late_socket is request:
                mark_shutdown(b"late_socket_finished")
        if (event == "return" and name == "_interrupt_http" and late_socket is not None
                and late_socket is frame.f_locals["connection"] and b"loop_stop_set" in shutdown_marks):
            mark_shutdown(b"late_socket_interrupted")
            late_release.set()
    if late_socket is not None and getattr(late_reply, "socket", None) is late_socket:
        # The source client overrides validation, and the facade validates again
        # after the transport call closes. Hold only the transport invocation.
        if (module == "app.services.knowledge_source_client" and event == "call"
                and name == "_validate_reply" and frame.f_back is not None
                and frame.f_back.f_globals.get("__name__") == "app.services.knowledge_transport"
                and frame.f_back.f_code.co_name == "call"):
            observe_late_reply(frame, event, _result)
        elif module == "app.services.knowledge_transport" and event == "return" and name == "call":
            observe_late_reply(frame, event, _result)
    if event != "return":
        return
    if restart_witness:
        if module == "app.services.knowledge_transport" and name == "<module>":
            witness_restart_transport(frame.f_globals)
        if restart_owner is not None and frame.f_code is restart_stop_code:
            if frame.f_locals.get("self") is restart_owner:
                restart_report["stop_seen"] = True
                stage = frame.f_locals.get("failure_stage")
                if stage is not None:
                    restart_report["cleanup_stage"] = stage if stage in restart_cleanup_stages else "other"
        if (restart_owner is not None and frame.f_code is restart_call_code
                and frame.f_locals.get("owner") is restart_owner and frame.f_locals.get("failure") is not None):
            owner = restart_owner
            try:
                emit(dict(restart_report, event="restart_owner", has_process=owner.process is not None,
                          started=owner.started, closed=owner.closed, tree_empty=owner.tree_empty,
                          job_present=owner.job is not None))
            except (OSError, ValueError):
                pass
    if managed and module == "app.services.managed_research_startup" and name == "setup":
        request = frame.f_locals["self"].request
        try:
            peer = request.getpeername()
        except OSError:
            pass
        else:
            if peer == ("127.0.0.1", shutdown_peer):
                shutdown_socket = request
            if peer == ("127.0.0.1", late_peer):
                late_socket = request
                late_reply.socket = request
            emit({"event": "http_accepted", "peer_port": peer[1]})
    if module == "subprocess" and name == "__init__":
        child = frame.f_locals.get("self")
        if isinstance(child, subprocess.Popen):
            args, env = frame.f_locals.get("args", []), frame.f_locals.get("env") or {}
            safe = (
                len(args) == 5 and Path(args[0]) == python and args[1:4] == ["-I", "-u", "-B"]
                and Path(args[4]) == source_bootstrap and bool(env) and not set(env) - allowed
            )
            if observe_report:
                kind = "other"
                if report_bootstrap is not None and len(args) == 5 and Path(args[4]) == report_bootstrap:
                    launch = frame.f_back
                    parent = launch.f_back if launch is not None else None
                    owner = launch.f_locals.get("self") if launch is not None else None
                    cwd = frame.f_locals.get("cwd")
                    system_root = os.environ.get("SystemRoot")
                    system_root = str(Path(system_root)) if system_root else None
                    expected = dict.fromkeys(report_home_keys, cwd)
                    expected.update(SystemRoot=system_root, WINDIR=system_root,
                                    PATH=str(Path(system_root) / "System32") if system_root else None,
                                    NEXAWEAVE_APP_MODE="research_local",
                                    PYTHON_DOTENV_DISABLED="1", FLASK_SKIP_DOTENV="1")
                    safe = (
                        Path(args[0]) == Path(sys.executable) and args[1:4] == ["-I", "-B", "-u"]
                        and report_run(parent) and launch.f_globals.get("__name__") == "app.utils.owned_process"
                        and launch.f_code.co_qualname == "OwnedProcess.start"
                        and owner is parent.f_locals.get("owner")
                        and direct_report_child is None and bool(cwd) and bool(system_root)
                        and cwd == parent.f_locals["directory"].name and env == expected
                        and frame.f_locals.get("stdin") == frame.f_locals.get("stdout") == subprocess.PIPE
                        and frame.f_locals.get("stderr") == subprocess.DEVNULL
                        and frame.f_locals.get("shell") is False and frame.f_locals.get("close_fds") is True
                        and frame.f_locals.get("bufsize") == 0
                        and frame.f_locals.get("creationflags", 0) & 0x00000004 != 0
                    )
                    if safe:
                        direct_report_child, direct_report_owner = child, owner
                    emit({"event": "report_spawn", "safe": safe, "kind": "direct_report"})
                    return
                if len(args) >= 5 and Path(args[4]) == event_bootstrap:
                    kind = {(): "write", ("--read-completed",): "completed_read"}.get(
                        tuple(args[5:]), "other")
                elif len(args) == 5:
                    kind = {
                        read_bootstrap: "graph", source_bootstrap: "source", read_session_bootstrap: "graph_session",
                    }.get(Path(args[4]), "other")
                    if kind == "graph_session":
                        report_session_children.add(child)
                safe = (
                    kind != "other" and Path(args[0]) == python and args[1:4] == ["-I", "-u", "-B"]
                    and bool(env) and not set(env) - allowed - {
                        "KNOWLEDGE_NEO4J_URI", "KNOWLEDGE_NEO4J_USER", "KNOWLEDGE_NEO4J_PASSWORD",
                    }
                )
                emit({"event": "report_spawn", "safe": safe, "kind": kind})
            elif (observe_ocr and len(args) == 5 and Path(args[0]) == Path(sys.executable)
                    and args[1:4] == ["-I", "-u", "-B"] and Path(args[4]) == parser_worker):
                parser_children.add(child)
                cwd = frame.f_locals.get("cwd")
                safe = (bool(cwd) and bool(env) and not set(env) - parser_allowed
                        and all(env.get(key) == cwd for key in ("HOME", "TMPDIR", "TMP", "TEMP", "USERPROFILE"))
                        and bool(env.get("PATH")))
                emit({"event": "parser_spawn", "safe": safe})
            else:
                emit({"event": "spawn", "safe": safe})
    if observe_ocr and module == "app.utils.parser_process" and name == "_stop_and_reap":
        owner = frame.f_locals["owner"]
        child = owner.process
        observed = child in parser_children
        parser_children.discard(child)
        memory = owner.terminal_job_memory
        emit({"event": "parser_cleanup", "closed": (
            observed and owner.closed and owner.tree_empty and owner.job is None
            and child.poll() == 0 and child.stdin.closed and child.stdout.closed
            and all(not thread.is_alive() for thread in frame.f_locals["threads"])
            and memory is not None and memory[0] == 268435456 and 0 < memory[1] <= memory[2] <= memory[0]
        )})
    if observe_report and module == "app.services.knowledge_read_session" and name == "_finish":
        session = frame.f_locals["self"]
        child = session._process
        if child in report_session_children and "failure" in frame.f_locals:
            report_session_children.remove(child)
            owner = session._owner
            directory = session._directory
            emit({"event": "report_session_cleanup", "closed": (
                owner.process is child and owner.closed
                and (os.name != "nt" or (owner.tree_empty and owner.job is None))
                and not frame.f_locals["aborted"] and frame.f_locals["failure"] is None
                and session._closing and not session.cleanup_failures and not session._protocol_failed
                and child.poll() == 0 and child.stdin.closed and child.stdout.closed
                and len(session._threads) == 2 and all(not thread.is_alive() for thread in session._threads)
                and directory is not None and not Path(directory.name).exists()
            )})
    if module == "app.services.knowledge_transport" and name == "_stop_owned":
        owner = frame.f_locals.get("owner")
        child = getattr(owner, "process", None)
        threads = frame.f_locals.get("threads", [])
        emit({"event": "cleanup", "closed": (
            owner is not None and owner.closed
            and (os.name != "nt" or (owner.tree_empty and owner.job is None))
            and child is not None and child.poll() is not None
            and child.stdin.closed and child.stdout.closed
            and all(not thread.is_alive() for thread in threads)
        )})


if restart_witness:
    transport = sys.modules.get("app.services.knowledge_transport")
    if transport is not None:
        witness_restart_transport(vars(transport))
sys.setprofile(observe)
threading.setprofile(observe)
from werkzeug import serving

make_server = serving.make_server
server = None
shutdown_thread = None


def observe_late_http(app):
    def observed(environ, start_response):
        if late_socket is None or getattr(late_reply, "socket", None) is not late_socket:
            return app(environ, start_response)

        def observe_status(status, headers, exc_info=None):
            if (status == "200 OK" and dict(headers).get("Cache-Control") == "no-store"
                    and environ.get("REQUEST_METHOD") == "GET"
                    and environ.get("PATH_INFO") == "/api/source/library/" + os.environ["KNOWLEDGE_DISPLAY_GRAPH_ID"]
                    and b"late_owner_closed" in shutdown_marks):
                mark_shutdown(b"late_http_accepted")
            else:
                mark_shutdown(b"late_http_refused")
            return start_response(status, headers, exc_info)

        return app(environ, observe_status)

    return observed


def owned_listener(host, port, *args, **kwargs):
    global server, shutdown_thread
    mark_startup(b"listener_entered")
    if server is not None or host != "127.0.0.1" or port != 0:
        raise RuntimeError("protected listener admission mismatch")
    mark_startup(b"listener_admitted")
    if late_peer is not None:
        args = (observe_late_http(args[0]), *args[1:])
    server = make_server(host, port, *args, **kwargs)
    mark_startup(b"listener_bound")
    if server.server_address != ("127.0.0.1", server.server_port) or server.server_port <= 0:
        raise RuntimeError("protected listener identity mismatch")

    if shutdown_peer is not None or observe_report:
        shutdown_server, close_server = server.shutdown, server.server_close
        serve = server.serve_forever
        serve_context = threading.local()

        def observed_serve(*args, **kwargs):
            # Werkzeug also calls server_close inside serve_forever. That
            # close races the return of shutdown on a separate pool thread.
            # Scope this flag to the call, since the pool can reuse the same
            # thread for the launcher's subsequent explicit close.
            serve_context.active = True
            try:
                return serve(*args, **kwargs)
            finally:
                serve_context.active = False

        def observed_shutdown():
            result = shutdown_server()
            mark_shutdown(b"http_shutdown_returned")
            return result

        def observed_close():
            result = close_server()
            # Only the explicit managed close records the drain. The fixture
            # fallback runs in the main thread after runpy unwinds.
            if (threading.current_thread() is not threading.main_thread()
                    and not getattr(serve_context, "active", False)):
                mark_shutdown(b"http_drained")
            return result

        server.serve_forever = observed_serve
        server.shutdown, server.server_close = observed_shutdown, observed_close

    managed_stop = signal.getsignal(signal.SIGTERM) if managed else None
    if managed and not callable(managed_stop):
        raise RuntimeError("managed launcher did not install its ordinary shutdown handler")

    def stop():
        if observe_protected_native:
            # Keep the pipe unread while the real Windows native child is starting.
            intent = Path("protected-native-stop.intent")
            poll = threading.Event()
            while not intent.is_file():
                poll.wait(0.025)
            with intent.open("rb") as stream:
                if stream.read(3) != b"x\n":
                    raise RuntimeError("protected native stop intent differs")
            emit({"event": "native_stop", "stage": "intent"})
        stop_byte = sys.stdin.buffer.read(1)
        if stop_byte == b"x":
            mark_shutdown(b"stop_read")
            if observe_protected_native:
                emit({"event": "native_stop", "stage": "read"})
        if managed:
            # Windows process-delivered SIGTERM kills the child. The fixture
            # invokes the installed handler to exercise its graceful path.
            managed_stop(signal.SIGTERM, None)
        else:
            server.shutdown()

    shutdown_thread = threading.Thread(target=stop, daemon=True)
    shutdown_thread.start()
    emit({"event": "ready", "port": server.server_port})
    return server


serving.make_server = owned_listener


def temporal_connect_category(error):
    # Inspect only a bounded string argument, then emit a fixed category.
    if type(error) is not RuntimeError or not error.args or type(error.args[0]) is not str:
        return "temporal_unknown"
    signature = error.args[0][:1024].casefold()
    if any(marker in signature for marker in ("getsysteminfo", "get_system_info", "get system info")):
        return "temporal_get_system_info"
    if signature.startswith(("failed to initialize runtime", "failed to create runtime",
                             "failed to create core runtime", "there is no reactor running")):
        return "temporal_runtime"
    if any(marker in signature for marker in ("tonic::transport::error", "error trying to connect",
                                               "tcp connect error", "failed to create channel")):
        return "temporal_channel"
    return "temporal_unknown"


def mark_managed_failure(error):
    launcher = root / "backend/run.py"
    startup = root / "backend/app/services/managed_research_startup.py"
    stage = "unclassified"
    kinds = {
        SystemExit: "exit", ValueError: "value", KeyError: "key",
        OSError: "os", FileNotFoundError: "os", PermissionError: "os",
        ImportError: "import", ModuleNotFoundError: "import", AttributeError: "attribute",
        TypeError: "type", AssertionError: "assertion", TimeoutError: "timeout",
        RuntimeError: "runtime",
    }
    trace = error.__traceback__
    # Match an owned function and its exact refusal. Preserve bounded numeric
    # diagnostics for unfamiliar paths without exposing exception text.
    for _ in range(40):
        if trace is None:
            break
        frame = trace.tb_frame
        file = Path(frame.f_code.co_filename)
        line = trace.tb_lineno
        if file == launcher and 1 <= line <= 999:
            stage = f"launcher:{line}"
            if (frame.f_code.co_name == "main" and type(error) is SystemExit
                    and error.code == "Managed research startup refused"
                    and error.__context__ is not None):
                error = error.__context__
                trace = error.__traceback__
                continue
        elif file == startup and 1 <= line <= 999:
            stage = f"startup:{line}"
            function = frame.f_code.co_name
            if (function == "_verify_installed_overlay" and type(error) is ValueError
                    and error.args == ("managed overlay identity mismatch",)):
                stage = "overlay_record"
            elif (function == "_verify_local_neo4j" and type(error) is ValueError
                    and error.args == ("managed graph reads require a direct loopback Bolt target",)):
                stage = "direct_bolt"
            elif (function == "_verify_knowledge_child" and type(error) is ValueError
                    and error.args == ("knowledge interpreter identity mismatch",)):
                setting = frame.f_locals.get("setting")
                if setting == "KNOWLEDGE_PYTHON_SHA256":
                    stage = "child_executable"
                elif setting == "KNOWLEDGE_PYVENV_SHA256":
                    stage = "child_pyvenv"
            elif function == "_run_workers":
                import linecache
                if linecache.getline(str(file), line).strip().startswith("client = await Client.connect("):
                    stage = "temporal_connect"
        elif frame.f_code is imports.__code__ and type(error) is AssertionError:
            stage = "blocked_import"
        trace = trace.tb_next
    category = temporal_connect_category(error) if stage == "temporal_connect" else kinds.get(type(error), "other")
    try:
        with open("source-http-managed-failure.stage", "xb") as stream:
            stream.write(f"{stage}/{category}\n".encode("ascii"))
    except OSError:
        pass


try:
    with redirect_stdout(sys.stderr):
        mark_startup(b"launcher_entered")
        try:
            runpy.run_path(str(root / "backend/run.py"), run_name="__main__")
            mark_shutdown(b"launcher_returned")
        except (Exception, SystemExit) as error:
            if managed:
                try:
                    mark_managed_failure(error)
                except Exception:
                    # A diagnostic failure cannot replace the launch failure.
                    pass
            raise
    if server is None or shutdown_thread is None:
        raise RuntimeError("launcher returned without an owned listener")
    shutdown_thread.join(timeout=2)
    if shutdown_thread.is_alive():
        raise RuntimeError("launcher shutdown did not close")
finally:
    if server is not None:
        server.server_close()
    sys.setprofile(None)
    threading.setprofile(None)
    grants.verify()
    emit({"event": "shutdown", "loopback_blocked": guard.blocked_attempts})
    guard.restore()
'''

_CATALOGS = (
    ("mf_app", "nexaweave_storage", "sql_sha256", "catalog_sha256", MIGRATIONS["nexaweave_storage"]),
    ("mf_knowledge", "nexaweave_knowledge", "checksum", "schema_checksum", MIGRATIONS["nexaweave_knowledge"]),
    ("mf_execution", "nexaweave_execution", "checksum", "schema_checksum", ("0001_budget_admission.sql",)),
    ("mf_preparation", "nexaweave_execution", "checksum", "schema_checksum",
     ("preparations_0001.sql", "preparations_0002.sql")),
    ("mf_native_execution", "nexaweave_execution", "sql_sha256", "catalog_sha256",
     ("native_runs_0001.sql", "native_runs_0002.sql", "native_runs_0003.sql", "native_runs_0004.sql")),
    ("mf_native_launch", "nexaweave_execution", "checksum", "schema_checksum",
     ("native_launch_0001.sql", "native_launch_0002.sql", "native_launch_0003.sql",
      "native_launch_0004.sql", "native_launch_0005.sql", "native_launch_0006.sql")),
    ("mf_actor", "nexaweave_execution", "checksum", "schema_checksum", ("actor_0001.sql",)),
    ("mf_activity", "nexaweave_execution", "checksum", "schema_checksum", ("activity_0001.sql", "activity_0002.sql")),
    ("mf_report", "nexaweave_execution", "checksum", "schema_checksum", ("report_0001.sql",)),
    ("mf_followup", "nexaweave_execution", "checksum", "schema_checksum", ("followup_0001.sql",)),
)


def _migration_receipts(connect):
    receipts = {}
    with connect() as connection:
        for schema, package, sql_digest, catalog_digest, migrations in _CATALOGS:
            rows = connection.execute(
                f"SELECT version,{sql_digest},{catalog_digest} "
                f"FROM {schema}.schema_migrations ORDER BY version"
            ).fetchall()
            resources = files(package).joinpath("migrations")
            expected = [
                (version, hashlib.sha256(resources.joinpath(name).read_text("utf-8").encode("utf-8")).hexdigest())
                for version, name in enumerate(migrations, 1)
            ]
            assert [(version, sql.strip()) for version, sql, _ in rows] == expected
            assert all(re.fullmatch(r"[0-9a-f]{64}", catalog.strip()) for _, _, catalog in rows)
            receipts[schema] = rows
    return receipts


def _operator(directory, dsn, module, *args, refused=False):
    env = _unit_environment(directory)
    env["NEXAWEAVE_APPSTORE_DSN"] = dsn
    command = [sys.executable, "-I", "-B", "-m", module, *args]
    with owned_process(command, cwd=directory, env=env, stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        output, errors = process.communicate(timeout=45)
        assert process.returncode == (2 if refused else 0)
    if refused:
        assert not output and errors.startswith(b"operator_bootstrap_refused")
        return None
    assert not errors and len(output) <= 4096
    return json.loads(output) if output else None


def _events(path):
    try:
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    except (OSError, ValueError):
        return []


def _get(port, route, token=None, *, payload=None, timeout=65):
    headers = {"Authorization": "Bearer " + token} if token else {}
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request("POST" if body is not None else "GET", route, body=body, headers=headers)
        response = connection.getresponse()
        raw = response.read(4 * 1024 * 1024 + 1025)
        assert len(raw) <= 4 * 1024 * 1024 + 1024
        return response.status, response.headers, json.loads(raw)
    finally:
        connection.close()


_HTTP_STARTUP_STAGES = frozenset({
    b"child_setup", b"launcher_entered", b"listener_entered", b"listener_admitted", b"listener_bound",
})


def _last_http_startup_stage(directory):
    try:
        with (directory / "source-http-startup.stage").open("rb") as stream:
            data = stream.read(128)
    except OSError:
        return "no_stage"
    for stage in reversed(data.split(b"\n")[:-1]):
        if stage in _HTTP_STARTUP_STAGES:
            return stage.decode("ascii")
    return "no_stage"


def _managed_failure_site(directory):
    try:
        with (directory / "source-http-managed-failure.stage").open("rb") as stream:
            data = stream.read(64)
    except OSError:
        return "no_site"
    match = re.fullmatch(
        rb"(?:(launcher|startup):([1-9][0-9]{0,2})|(?:child_executable|child_pyvenv|overlay_record|direct_bolt|temporal_connect|blocked_import|unclassified))"
        rb"/(?:exit|value|key|os|import|attribute|type|assertion|timeout|runtime|other|"
        rb"temporal_runtime|temporal_channel|temporal_get_system_info|temporal_unknown)\n", data,
    )
    if match is None:
        return "invalid_site"
    return data[:-1].decode("ascii")


_SHUTDOWN_MARKS = frozenset({
    b"stop_read", b"loop_stop_set", b"socket_interrupt", b"socket_finished",
    b"http_shutdown_returned", b"http_drained", b"native_drain_enter", b"native_drain_complete",
    b"native_exit_enter", b"native_exit_return", b"prep_exit_enter", b"prep_exit_return", b"launcher_returned",
    b"report_exit_enter", b"report_exit_return", b"native_owner_running",
    b"late_reply_waiting", b"late_socket_interrupted", b"late_reply_validated", b"late_owner_closed",
    b"late_http_accepted", b"late_socket_finished", b"late_reply_mismatch", b"late_reply_timeout",
    b"late_reply_refused", b"late_owner_unclosed", b"late_http_refused",
})


def _managed_shutdown_marks(directory):
    try:
        with (directory / "source-http-shutdown.stage").open("rb") as stream:
            raw = stream.read(513)
    except OSError:
        return []
    if len(raw) > 512:
        return []
    return [stage.decode("ascii") for stage in raw.split(b"\n")[:-1] if stage in _SHUTDOWN_MARKS]


def _note_managed_shutdown(error, directory, stop_sent):
    marks = ["stop_sent"] if stop_sent else []
    marks.extend(_managed_shutdown_marks(directory))
    error.add_note("managed_shutdown=" + (",".join(marks) or "no_stage"))


def _note_restart_owner(error, directory):
    reports = [event for event in _events(directory / "source-http-events.jsonl")
               if type(event) is dict and event.get("event") == "restart_owner"]
    if len(reports) != 1:
        error.add_note("restart_owner=" + ("invalid_stage" if reports else "no_stage"))
        return
    value = {key: item for key, item in reports[0].items() if key != "event"}
    choices = {
        "popen": {"not_called", "returned", "5", "87", "206", "267", "other"},
        "start": {"entered", "returned", "raised"},
        "cleanup_stage": {"none", "other", "job_snapshot_pin", "job_terminate", "job_process_wait",
                          "job_active_zero", "job_process_handle_close", "job_teardown", "job_close",
                          "root_reap", "io_thread_join", "pipe_close", "root_handle_close"},
    }
    bits = {"has_process", "started", "closed", "tree_empty", "job_present", "stop_seen"}
    if (set(value) != (set(choices) | bits | {"cwd_length"})
            or any(type(value[key]) is not str or value[key] not in allowed for key, allowed in choices.items())
            or any(type(value[key]) is not bool for key in bits)
            or (value["cwd_length"] is not None and (
                type(value["cwd_length"]) is not int or not 0 <= value["cwd_length"] <= 32767))):
        error.add_note("restart_owner=invalid_stage")
        return
    error.add_note("restart_owner=" + json.dumps(value, separators=(",", ":"), sort_keys=True))


@contextmanager
def _host(directory, scope, display, pg, *, managed=None, refused=False, shutdown_peer=None,
          restart_witness=False, ocr_parser_calls=None, report_writes=None, late_peer=None, retained_native=False,
          protected_native=False):
    directory.mkdir()
    env = _unit_environment(directory)
    for key in list(env):
        key_upper = key.upper()
        if key_upper.startswith(("PG", "KNOWLEDGE_", "LLM_", "OPENAI_", "DEEPSEEK_", "ZEP_", "TEMPORAL_",
                                 "NEXAWEAVE_MANAGED_")) or key_upper in {
            "PYTHONPATH", "PYTHONHOME", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
            "MIROFISH_APP_MODE", "MIROFISH_ALLOWED_ORIGINS",
        }:
            env.pop(key)
    token = secrets.token_hex(32)
    env.update(
        SOURCE_HTTP_TEST_ROOT=str(ROOT),
        NEXAWEAVE_APP_MODE="research_local",
        PYTHON_DOTENV_DISABLED="1",
        FLASK_SKIP_DOTENV="1",
        FLASK_HOST="127.0.0.1",
        FLASK_PORT="0",
        FLASK_DEBUG="0",
        NEXAWEAVE_ALLOWED_ORIGINS="http://localhost:3000",
        KNOWLEDGE_READ_TOKEN=token,
        KNOWLEDGE_PYTHON=os.environ["KNOWLEDGE_PYTHON"],
        KNOWLEDGE_BOOTSTRAP_SCRIPT=os.environ["KNOWLEDGE_BOOTSTRAP_SCRIPT"],
        KNOWLEDGE_PRINCIPAL="owner",
        KNOWLEDGE_DISPLAY_GRAPH_ID=display,
        KNOWLEDGE_BOUND_SCOPE_JSON=scope.model_dump_json(),
        KNOWLEDGE_PG_HOST=pg["host"],
        KNOWLEDGE_PG_PORT=pg["port"],
        KNOWLEDGE_PG_DATABASE=pg["dbname"],
        KNOWLEDGE_PG_USER=pg["user"],
        KNOWLEDGE_PG_PASSWORD=pg["password"],
        # The read-host validator requires this syntax. The observed metadata
        # child environment allows no graph settings.
        KNOWLEDGE_NEO4J_URI="bolt://127.0.0.1:17687",
        KNOWLEDGE_NEO4J_USER="neo4j",
        KNOWLEDGE_NEO4J_PASSWORD="unused-owned-source-fixture",
    )
    env.pop("SOURCE_HTTP_TEST_MANAGED_REPORT", None)
    if report_writes is not None:
        for key in list(env):
            if key.upper().startswith("NEXAWEAVE_OBSERVATION_"):
                env.pop(key)
    if managed is not None:
        env.update(managed, SOURCE_HTTP_TEST_MANAGED="1")
    if report_writes is not None:
        assert managed is not None and not refused
        env["SOURCE_HTTP_TEST_MANAGED_REPORT"] = "1"
    if ocr_parser_calls is not None:
        assert os.name == "nt" and managed is None and not refused and not restart_witness
        env["SOURCE_HTTP_TEST_RETAINED_OCR"] = "1"
        if ocr_parser_calls:
            env["NEXAWEAVE_SCANNED_PDF_OCR_ENABLED"] = "1"
    env.pop("SOURCE_HTTP_TEST_RESTART_OWNER", None)
    if restart_witness:
        assert os.name == "nt" and directory.name == "restart" and managed is None and not refused
        env["SOURCE_HTTP_TEST_RESTART_OWNER"] = "1"
    env.pop("SOURCE_HTTP_TEST_SHUTDOWN_PEER", None)
    if shutdown_peer is not None:
        assert managed is not None and not refused
        env["SOURCE_HTTP_TEST_SHUTDOWN_PEER"] = str(shutdown_peer)
    env.pop("SOURCE_HTTP_TEST_LATE_PEER", None)
    if late_peer is not None:
        assert shutdown_peer is not None and late_peer != shutdown_peer and report_writes is None
        env["SOURCE_HTTP_TEST_LATE_PEER"] = str(late_peer)
    env.pop("SOURCE_HTTP_TEST_ACTIVE_NATIVE", None)
    if retained_native:
        assert (os.environ.get(MANAGED_RETAINED_NATIVE_SELECTION) == "1" and shutdown_peer is not None
                and late_peer is None and report_writes is None and ocr_parser_calls is None and not restart_witness)
        env["SOURCE_HTTP_TEST_ACTIVE_NATIVE"] = "1"
    env.pop("SOURCE_HTTP_TEST_PROTECTED_NATIVE", None)
    if protected_native:
        assert (os.environ.get(MANAGED_PROTECTED_NATIVE_SELECTION) == "1" and shutdown_peer is not None
                and late_peer is None and report_writes is None and ocr_parser_calls is None
                and not restart_witness and not retained_native)
        env.update(SOURCE_HTTP_TEST_PROTECTED_NATIVE="1", NEXAWEAVE_NATIVE_TEST_OFFLINE="1")
    output = directory / "source-http-events.jsonl"
    stdout = directory / "source-http-stdout.log" if protected_native else output
    errors = directory / "source-http-errors.log"
    # Keep the reviewed fixture out of the Windows process command line.
    child_script = directory / "source-http-child.py"
    with child_script.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write('if __name__ == "__main__":\n' + indent(_HTTP_CHILD, "    ") if retained_native else _HTTP_CHILD)
    command = [os.environ["NEXAWEAVE_WORKBENCH_BACKEND_PYTHON"], "-I", "-u", child_script.name]
    with stdout.open("wb") as out, errors.open("wb") as err:
        with owned_process(command, cwd=directory, env=env, stdin=subprocess.PIPE, stdout=out, stderr=err) as process:
            if refused:
                process.stdin.close()
                assert process.wait(timeout=20) == 1
                assert _events(output) == [{"event": "shutdown", "loopback_blocked": 0}]
                with errors.open("rb") as stream:
                    assert b"Managed research startup refused" in stream.read(2048)
                yield _managed_failure_site(directory)
                return
            try:
                deadline = time.monotonic() + 20
                failure = None
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        failure = "early_exit"
                        break
                    ready = [event for event in _events(output) if event["event"] == "ready"]
                    if ready:
                        break
                    time.sleep(0.05)
                else:
                    failure = "deadline"
                if failure is not None:
                    label = "managed" if managed is not None else (
                        "restart" if directory.name == "restart" else "first"
                    )
                    stage = _last_http_startup_stage(directory)
                    if managed is not None:
                        stage += f", {_managed_failure_site(directory)}"
                    pytest.fail(f"metadata HTTP readiness failed ({label}, {failure}, {stage})", pytrace=False)
                assert len(ready) == 1
                yield ready[0]["port"], token, output
            finally:
                primary = sys.exception()
                stop_sent = False
                try:
                    if process.poll() is None:
                        process.stdin.write(b"x")
                        process.stdin.flush()
                        if protected_native:
                            pending_intent = directory / "protected-native-stop.pending"
                            with pending_intent.open("xb") as intent:
                                intent.write(b"x\n")
                            pending_intent.rename(directory / "protected-native-stop.intent")
                        stop_sent = True
                        process.wait(timeout=10)
                except (OSError, subprocess.SubprocessError) as error:
                    if shutdown_peer is not None:
                        _note_managed_shutdown(primary if primary is not None else error, directory, stop_sent)
                    if primary is None or (shutdown_peer is None and not restart_witness):
                        raise
                finally:
                    pending = sys.exception()
                    try:
                        process.stdin.close()
                    except OSError:
                        if (shutdown_peer is None and not restart_witness) or (primary is None and pending is None):
                            raise
            assert process.returncode == 0
    events = _events(output)
    # Upload adds the persisted authority read before the OCR probe and commit.
    source_calls = 1 + int(late_peer is not None) if ocr_parser_calls is None else 2 + ocr_parser_calls
    session_calls = direct_calls = 0
    if report_writes is not None:
        observed = [event for event in events if event["event"] == "report_spawn"]
        source_calls = len(observed)
        assert 1 <= source_calls <= 128 and all(item["safe"] for item in observed)
        kinds = [item["kind"] for item in observed]
        assert kinds.count("write") == report_writes
        session_calls = kinds.count("graph_session")
        direct_calls = kinds.count("direct_report")
        assert direct_calls == (report_writes if os.name == "nt" else 0)
        expected_direct = ["owned", "bootstrap", "terminal", "eof", "cleanup"] if direct_calls else []
        direct = [event for event in events if event["event"].startswith("report_direct_")]
        assert direct == [{"event": "report_direct_" + stage, "verified": True} for stage in expected_direct]
        assert "completed_read" in kinds and session_calls > 0
        assert [event for event in events if event["event"] == "report_session_cleanup"] == [
            {"event": "report_session_cleanup", "closed": True}
        ] * session_calls
        stages = (
            "http_shutdown_returned", "http_drained", "report_exit_enter", "report_exit_return",
            "native_drain_enter", "native_drain_complete", "native_exit_enter", "native_exit_return",
            "prep_exit_enter", "prep_exit_return", "launcher_returned",
        )
        marks = _managed_shutdown_marks(directory)
        assert tuple(mark for mark in marks if mark in stages) == stages
    assert [event for event in events if event["event"] == "spawn"] == [
        {"event": "spawn", "safe": True}
    ] * (source_calls if report_writes is None else 0)
    assert [event for event in events if event["event"] == "cleanup"] == [
        {"event": "cleanup", "closed": True}
    ] * (source_calls - session_calls - direct_calls)
    if ocr_parser_calls is not None:
        assert [event for event in events if event["event"] == "parser_spawn"] == [
            {"event": "parser_spawn", "safe": True}
        ] * ocr_parser_calls
        assert [event for event in events if event["event"] == "parser_cleanup"] == [
            {"event": "parser_cleanup", "closed": True}
        ] * ocr_parser_calls
    assert events[-1] == {"event": "shutdown", "loopback_blocked": 0}


def _protected_list(directory, pg, scope, display, *, restart_witness=False):
    try:
        with _host(directory, scope, display, pg, restart_witness=restart_witness) as (port, token, events):
            status, _, health = _get(port, "/health")
            assert status == 200 and health["status"] == "ok" and health["mode"] == "research_local"
            route = "/api/source/library/" + display
            status, _, denied = _get(port, route)
            assert status == 401 and denied == {"success": False, "error": {"code": "unauthorized"}}
            assert [event["event"] for event in _events(events)] == ["ready"]
            status, headers, response = _get(port, route, token)
            assert status == 200 and response["success"] is True
            assert headers["Cache-Control"] == "no-store"
            return response["data"]
    except Exception as error:
        if restart_witness:
            _note_restart_owner(error, directory)
        raise


def _managed_settings(artifact, account_id, runtime_sha256):
    assert os.name == "nt"
    temporal = os.environ.get(MANAGED_ADDRESS)
    assert temporal == MANAGED_FIXTURE
    backend = Path(os.environ["NEXAWEAVE_WORKBENCH_BACKEND_PYTHON"])
    record = (backend.parent.parent / "Lib" / "site-packages"
              / "nexaweave_knowledge-0.1.0.dist-info" / "RECORD")
    bootstrap = Path(os.environ["KNOWLEDGE_BOOTSTRAP_SCRIPT"])
    knowledge_python = Path(os.environ["KNOWLEDGE_PYTHON"])
    knowledge_venv = knowledge_python.parent.parent / "pyvenv.cfg"
    return {
        "NEXAWEAVE_MANAGED_OVERLAY_RECORD_SHA256": hashlib.sha256(record.read_bytes()).hexdigest(),
        "NEXAWEAVE_MANAGED_KNOWLEDGE_BOOTSTRAP_SHA256": hashlib.sha256(bootstrap.read_bytes()).hexdigest(),
        "NEXAWEAVE_MANAGED_KNOWLEDGE_PYTHON_SHA256": hashlib.sha256(knowledge_python.read_bytes()).hexdigest(),
        "NEXAWEAVE_MANAGED_KNOWLEDGE_PYVENV_SHA256": hashlib.sha256(knowledge_venv.read_bytes()).hexdigest(),
        "NEXAWEAVE_MANAGED_RUNTIME_SHA256": runtime_sha256,
        "NEXAWEAVE_MANAGED_PROJECT_REVISION": "1",
        "NEXAWEAVE_MANAGED_TEMPORAL_ADDRESS": temporal,
        "NEXAWEAVE_MANAGED_TEMPORAL_NAMESPACE": "default",
        "NEXAWEAVE_MANAGED_QUEUE_PREFIX": "w81-managed-" + uuid4().hex,
        "NEXAWEAVE_MANAGED_BUDGET_ACCOUNT_ID": str(account_id),
        "KNOWLEDGE_PREPARATION_ARTIFACT_ROOT": str(artifact),
    }


def _qualify_managed_startup(directory, connect, pg, scope, display, expected):
    from nexaweave_execution.budget import BudgetLedger

    artifact = directory / "managed-artifacts"
    artifact.mkdir()
    ledger = BudgetLedger(connect)
    account = ledger.create_account("owner", scope.project_id, uuid4(), 16)
    settings = _managed_settings(artifact, account.account_id, "a" * 64)
    refusal_sites = {}
    for name, expected_site, overrides in (
        ("overlay", "overlay_record/value", {"NEXAWEAVE_MANAGED_OVERLAY_RECORD_SHA256": "0" * 64}),
        ("interpreter", "child_executable/value", {"NEXAWEAVE_MANAGED_KNOWLEDGE_PYTHON_SHA256": "0" * 64}),
        ("routed-bolt", "direct_bolt/value", {"KNOWLEDGE_NEO4J_URI": "neo4j://127.0.0.1:17687"}),
        ("nonloopback-bolt", "direct_bolt/value", {"KNOWLEDGE_NEO4J_URI": "bolt://192.0.2.1:17687"}),
    ):
        invalid = dict(settings, **overrides)
        with _host(directory / ("managed-refused-" + name), scope, display, pg,
                   managed=invalid, refused=True) as site:
            if site != expected_site:
                refusal_sites[name] = (expected_site, site)

    # Keep the accepted incomplete request open through launcher shutdown.
    # The harness's 10s process deadline is shorter than the HTTP idle timeout.
    with socket.socket() as incomplete, socket.socket() as late:
        incomplete.bind(("127.0.0.1", 0))
        late.bind(("127.0.0.1", 0))
        shutdown_peer, late_peer = incomplete.getsockname()[1], late.getsockname()[1]
        with _host(directory / "managed", scope, display, pg, managed=settings,
                   shutdown_peer=shutdown_peer, late_peer=late_peer) as (port, token, events):
            assert _get(port, "/health")[2]["mode"] == "research_local"
            prep_status = "/api/preparation/" + display + "/status"
            native_status = "/api/native-launch/status/" + display
            prep = {"schema_version": 1, "operation_id": str(uuid4()), "plan_sha256": "a" * 64}
            launch = {"schema_version": 1, "launch_id": str(uuid4()), "launch_sha256": "a" * 64}
            for route, payload in ((prep_status, prep), (native_status, launch)):
                assert _get(port, route, payload=payload)[0] == 401
                status, headers, response = _get(port, route, token, payload=payload)
                assert status == 404 and headers["Cache-Control"] == "no-store"
                assert response == {"success": False, "error": {"code": "not_found"}}
            report_status = "/api/connected-report/status/" + display
            report = {"schema_version": 1, "report_id": str(uuid4()), "plan_sha256": "a" * 64}
            status, headers, response = _get(port, report_status, token, payload=report)
            assert status == 503 and headers["Cache-Control"] == "no-store"
            assert response == {"success": False, "error": {"code": "report_unavailable"}}
            assert [event["event"] for event in _events(events) if event["event"] != "http_accepted"] == ["ready"]
            status, _, response = _get(port, "/api/source/library/" + display, token)
            assert status == 200 and response == {"success": True, "data": expected}

            incomplete.settimeout(3)
            incomplete.connect(("127.0.0.1", port))
            incomplete.sendall(b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\n")
            accepted = {"event": "http_accepted", "peer_port": incomplete.getsockname()[1]}
            deadline = time.monotonic() + 3
            while accepted not in _events(events):
                assert time.monotonic() < deadline, "incomplete HTTP request never reached the launcher"
                time.sleep(0.05)
            late.settimeout(3)
            late.connect(("127.0.0.1", port))
            late.sendall((f"GET /api/source/library/{display} HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                          f"Authorization: Bearer {token}\r\nConnection: close\r\n\r\n").encode("ascii"))
            deadline = time.monotonic() + 8
            # Exiting the host sends its normal stop byte while the real reply
            # is held. Observe in-process acceptance because shutdown closes the socket.
            while True:
                marks = _managed_shutdown_marks(directory / "managed")
                if "late_reply_waiting" in marks:
                    break
                if "late_reply_mismatch" in marks or time.monotonic() >= deadline:
                    pytest.fail(f"late source reply never reached validation: {marks}", pytrace=False)
                time.sleep(0.05)
        marks = _managed_shutdown_marks(directory / "managed")
        order = (
            "late_reply_waiting", "stop_read", "loop_stop_set", "late_socket_interrupted",
            "late_reply_validated", "late_owner_closed", "late_http_accepted", "late_socket_finished",
            "http_drained", "native_drain_enter", "native_drain_complete", "native_exit_enter",
            "native_exit_return", "prep_exit_enter", "prep_exit_return", "launcher_returned",
        )
        before_http_drained = ("socket_finished", "http_shutdown_returned")
        failures = {"late_reply_mismatch", "late_reply_timeout", "late_reply_refused",
                    "late_owner_unclosed", "late_http_refused"}
        assert not failures.intersection(marks), f"late protected reply failed: {marks}"
        assert set(before_http_drained + order) <= set(marks), f"managed shutdown markers missing: {marks}"
        assert all(marks.index(stage) < marks.index("http_drained") for stage in before_http_drained), (
            f"managed HTTP shutdown order differed: {marks}"
        )
        assert tuple(stage for stage in marks if stage in order) == order, (
            f"managed worker shutdown order differed: {marks}"
        )
    assert ledger.status("owner", account.account_id) == account
    assert list(artifact.iterdir()) == []
    assert refusal_sites == {}, f"managed refusal sites differed: {refusal_sites}"


def _installed_database(tmp_path):
    if os.environ.get("NEXAWEAVE_W81_INSTALLED_READINESS") != "1":
        pytest.skip("requires the guarded installed readiness entry")
    if any(key.upper().startswith("PG") for key in os.environ):
        pytest.fail("ambient libpq settings", pytrace=False)
    dsn = os.environ.get("PROJECT_STORE_POSTGRES_TEST_DSN", "")
    try:
        pg = conninfo_to_dict(dsn)
    except (psycopg.ProgrammingError, ValueError):
        pytest.fail("fresh disposable PostgreSQL identity required", pytrace=False)
    if not (
        pg.get("host") == PG_HOST and pg.get("port") == str(PG_PORT)
        and pg.get("dbname") == PG_DATABASE and pg.get("user") == PG_USER
        and pg.get("connect_timeout") == "3" and bool(pg.get("password"))
        and set(pg) == {"host", "port", "dbname", "user", "password", "connect_timeout"}
    ):
        pytest.fail("fresh disposable PostgreSQL identity required", pytrace=False)

    def connect():
        return psycopg.connect(
            dsn, autocommit=True,
            options="-c statement_timeout=10000 -c lock_timeout=5000 -c idle_in_transaction_session_timeout=15000",
        )

    with connect() as connection:
        assert connection.execute(
            "SELECT current_database(),current_user,pg_get_userbyid(datdba) "
            "FROM pg_database WHERE datname=current_database()"
        ).fetchone() == (PG_DATABASE, PG_USER, PG_USER)
        assert connection.execute(
            "SELECT NOT EXISTS (SELECT 1 FROM pg_namespace WHERE left(nspname,3)='mf_')"
        ).fetchone() == (True,), "fixture already contains application schemas"
    bootstrap = "nexaweave_execution.operator_bootstrap"
    authority = ("--database", PG_DATABASE, "--owner-role", PG_USER)
    _operator(tmp_path, dsn, bootstrap, "migrate", "--database", "wrong_fixture",
              "--owner-role", PG_USER, refused=True)
    with connect() as connection:
        assert connection.execute(
            "SELECT NOT EXISTS (SELECT 1 FROM pg_namespace WHERE left(nspname,3)='mf_')"
        ).fetchone() == (True,)
    installed = _operator(tmp_path, dsn, bootstrap, "migrate", *authority)
    assert installed == {"schema_version": 1, "status": "ready", "catalogs": [catalog[0] for catalog in _CATALOGS]}
    receipts = _migration_receipts(connect)
    assert _operator(tmp_path, dsn, bootstrap, "migrate", *authority) == installed
    assert _migration_receipts(connect) == receipts
    return connect, pg, receipts


def _installed_source_binding(tmp_path):
    connect, pg, receipts = _installed_database(tmp_path)
    dsn = os.environ["PROJECT_STORE_POSTGRES_TEST_DSN"]
    bootstrap = "nexaweave_execution.operator_bootstrap"
    authority = ("--database", PG_DATABASE, "--owner-role", PG_USER)
    workspace, project, graph = uuid4(), uuid4(), uuid4()
    projects, bindings = ProjectStore(connect), ScopeBindingStore(connect)
    project_input = tmp_path / "project.json"
    initial, evidence, digest = canonical_payload(snapshot(), [], "proj_1")
    project_input.write_text(json.dumps({
        "schema_version": 1, "principal": "owner", "workspace_id": str(workspace),
        "project_id": str(project), "display_id": "proj_1", "revision": 1,
        "snapshot": initial, "evidence": list(evidence), "digest": digest, "binary_migration": False,
    }, ensure_ascii=False), encoding="utf-8")
    project_args = ("--principal", "owner", "--workspace-id", str(workspace), "--project-id", str(project))
    _operator(tmp_path, dsn, "nexaweave_storage", "import-project", *project_args,
              "--display-id", "proj_1", "--input", str(project_input))
    before = projects.get("owner", project)
    assert before.revision == 1 and before.workspace_id == workspace
    scope = KnowledgeScope(workspace_id=workspace, project_id=project, graph_id=graph, layer=Layer.source)
    display = "source_" + graph.hex
    bind_args = (*authority, *project_args, "--graph-id", str(graph), "--display-graph-id", display)
    _operator(tmp_path, dsn, bootstrap, "bind-source", *bind_args, "--workspace-id", str(uuid4()), refused=True)
    state = _operator(tmp_path, dsn, bootstrap, "bind-source", *bind_args)
    assert state == {"schema_version": 1, "status": "bound", "principal": "owner",
                     "display_graph_id": display, "scope": scope.model_dump(mode="json")}
    assert _operator(tmp_path, dsn, bootstrap, "bind-source", *bind_args) == state
    _operator(tmp_path, dsn, bootstrap, "bind-source", *bind_args, "--graph-id", str(uuid4()), refused=True)
    binding = bindings.resolve("owner", display)
    return connect, pg, scope, display, before, binding, receipts


_RESTORED_EVENT_SEED = r'''
import json
import os
from pathlib import Path
import sys
from uuid import UUID

root = Path(os.environ.pop("REPORT_TEST_ROOT"))
sys.path[:0] = [str(root), str(root / "backend"), str(root / "backend/tests"),
               str(root / "services/knowledge/tests")]
from tools.run_unit_tests import LoopbackOnlySockets

guard = LoopbackOnlySockets()
guard.install()
try:
    import psycopg
    from test_native_observations_authority import seed_receipt_event

    def connect():
        return psycopg.connect(
            os.environ["PROJECT_STORE_POSTGRES_TEST_DSN"], autocommit=True,
            options="-c statement_timeout=10000 -c lock_timeout=5000 -c idle_in_transaction_session_timeout=15000",
        )

    from app.services.native_observations_client import stage_operation_id
    from app.services.native_observations_host import NativeObservationsHost
    from nexaweave_storage import SourceStore

    launch, locator, target, _ = seed_receipt_event(
        connect, Path.cwd() / "artifacts", recorded_at_utc="2026-01-01T00:00:00.000000+00:00")
    reference = {key: locator[key] for key in ("schema_version", "launch_id", "launch_sha256", "platform")}
    reference.update(offset=0, limit=1)
    _, prepared, _, _ = NativeObservationsHost(launch_host=launch)._authority(reference)
    revision = prepared.frozen["public"]["source"]["source_revision"]
    retained = SourceStore(connect).get_source("owner", target.project_id, UUID(revision))
    if guard.blocked_attempts:
        raise RuntimeError("seed used a non-loopback socket")
    print("nexaweave_managed_report_seed=" + json.dumps({"scope": launch.scope_dto, "target": target.model_dump(mode="json"),
                      "display": launch.display_graph_id, "account": str(launch.preparation.account_id),
                      "runtime": launch.runtime_sha256, "locator": locator,
                      "operation_id": str(stage_operation_id(locator["launch_id"], locator["record_index"])),
                      "evidence": str(retained.passages[0].evidence_id),
                      "project_revision": prepared.project_revision}, separators=(",", ":")))
finally:
    guard.restore()
'''


def _managed_report_seed(directory):
    return _managed_backend_seed(directory, _RESTORED_EVENT_SEED, "managed_report_seed")


def _managed_backend_seed(directory, script, label):
    env = _unit_environment(directory)
    for key in list(env):
        if key.upper().startswith(("PG", "KNOWLEDGE_", "LLM_", "OPENAI_", "DEEPSEEK_", "ZEP_", "TEMPORAL_")):
            env.pop(key)
    env.update(
        REPORT_TEST_ROOT=str(ROOT),
        PROJECT_STORE_POSTGRES_TEST_DSN=os.environ["PROJECT_STORE_POSTGRES_TEST_DSN"],
        PYTHON_DOTENV_DISABLED="1",
        GRAPHITI_TELEMETRY_ENABLED="false",
    )
    command = [os.environ["NEXAWEAVE_WORKBENCH_BACKEND_PYTHON"], "-I", "-u", "-c", script]
    with owned_process(command, cwd=directory, env=env, stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        output, _ = process.communicate(timeout=40)
        if process.returncode or len(output) > 4096:
            pytest.fail(label + "_failed", pytrace=False)
    marker = ("nexaweave_" + label + "=").encode("ascii")
    receipts = [line[len(marker):] for line in output.splitlines() if line.startswith(marker)]
    if len(receipts) != 1:
        pytest.fail(label + "_missing_or_ambiguous_receipt", pytrace=False)
    try:
        return json.loads(receipts[0])
    except ValueError:
        pytest.fail(label + "_invalid_receipt", pytrace=False)


@contextmanager
def _scripted_report_model(source_ref, native_ref):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread

    model_name = "installed-scripted-report"
    calls = {"total": 0, "outline": 0, "prose": 0, "refused": 0}

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(2)
            super().setup()

        def log_message(self, *_args):
            pass

        def do_POST(self):
            calls["total"] += 1
            try:
                response = self.reply()
                code = 200
            except (KeyError, TypeError, ValueError, OSError):
                calls["refused"] += 1
                response, code = {"error": {"message": "scripted report request refused"}}, 400
            raw = json.dumps(response).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def reply(self):
            length = int(self.headers.get("Content-Length", "0"))
            if self.path != "/v1/chat/completions" or not 0 < length <= 262144 or calls["total"] > 64:
                raise ValueError
            payload = json.loads(self.rfile.read(length))
            tokens = payload.get("max_tokens", payload.get("max_completion_tokens"))
            if (payload["model"] != model_name or payload.get("stream") is not False
                    or type(tokens) is not int or not 1 <= tokens <= 4096):
                raise ValueError
            messages = "\n".join(message["content"] for message in payload["messages"])
            if source_ref not in messages or native_ref not in messages:
                raise ValueError
            if payload.get("response_format") is not None:
                calls["outline"] += 1
                content = json.dumps({
                    "title": "Recorded evidence report", "summary": "Source and native evidence are distinct.",
                    "sections": [{"title": "Retained source"}, {"title": "Observed action"}],
                })
            else:
                slot = calls["prose"] % 4
                calls["prose"] += 1
                if slot < 2:
                    content = '<tool_call>' + json.dumps({
                        "name": ["quick_search", "panorama_search"][slot], "parameters": {"query": "source"},
                    }) + '</tool_call>'
                elif slot == 2:
                    content = '<tool_call>' + json.dumps({
                        "name": "recorded_native_events",
                        "parameters": {"platform": "twitter", "offset": int(native_ref.split(":")[2]), "limit": 1},
                    }) + '</tool_call>'
                else:
                    content = (f"Final Answer: Retained source [[{source_ref}]]. "
                               f"Observed restored action [[{native_ref}]].")
            return {
                "id": "chatcmpl-managed-report-fixture", "object": "chat.completion", "created": 0,
                "model": model_name, "choices": [{
                    "index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop",
                }], "usage": {"prompt_tokens": 128, "completion_tokens": 128, "total_tokens": 256},
            }

    class Server(HTTPServer):
        def handle_error(self, *_args):
            calls["refused"] += 1

    with Server(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        worker.start()
        try:
            yield server.server_port, model_name, calls
        finally:
            server.shutdown()
            worker.join(timeout=3)
            assert not worker.is_alive()


def test_installed_managed_selected_event_report(tmp_path, record_property):
    if os.environ.get(MANAGED_REPORT_SELECTION) != "1":
        pytest.skip("requires the exact managed selected-event report selector")
    from neo4j import GraphDatabase
    from nexaweave_execution.budget import BudgetLedger, ReservationState
    from nexaweave_execution.report_contracts import ReportBudgetReceipt, digest
    from nexaweave_execution.report_store import ReportStore
    from nexaweave_knowledge.operations import Ledger
    from uuid import UUID

    connect, pg, migrations = _installed_database(tmp_path)
    directory = tmp_path / "evt"
    directory.mkdir()
    seed = _managed_report_seed(directory)
    scope = KnowledgeScope.model_validate_json(json.dumps(seed["scope"]))
    target = KnowledgeScope.model_validate_json(json.dumps(seed["target"]))
    display, locator, account = seed["display"], seed["locator"], UUID(seed["account"])
    budget = BudgetLedger(connect)
    baseline = budget.status("owner", account)
    ledger = Ledger(connect)
    reports = ReportStore(connect)
    report_id = uuid4()
    report_root = tmp_path / "reports"
    report_root.mkdir()
    settings = _managed_settings(directory / "artifacts", account, seed["runtime"])
    graph = {
        "URI": "bolt://127.0.0.1:17687", "USER": "neo4j",
        "PASSWORD": os.environ["KNOWLEDGE_TEST_PASSWORD"],
    }
    for key, value in graph.items():
        settings["KNOWLEDGE_NEO4J_" + key] = value
        settings["NEXAWEAVE_OBSERVATION_NEO4J_" + key] = value
    child = Path(os.environ["KNOWLEDGE_BOOTSTRAP_SCRIPT"]).with_name("native_observation_event_bootstrap.py")
    settings.update(
        NEXAWEAVE_OBSERVATION_EVENTS_ENABLED="1",
        NEXAWEAVE_OBSERVATION_ARTIFACT_ROOT=settings["KNOWLEDGE_PREPARATION_ARTIFACT_ROOT"],
        NEXAWEAVE_OBSERVATION_RUNTIME_SHA256=seed["runtime"],
        NEXAWEAVE_OBSERVATION_CHILD_SHA256=hashlib.sha256(child.read_bytes()).hexdigest(),
        NEXAWEAVE_MANAGED_REPORT_ENABLED="1",
        NEXAWEAVE_MANAGED_REPORT_ARTIFACT_ROOT=str(report_root),
        NEXAWEAVE_MANAGED_PROJECT_REVISION=str(seed["project_revision"]),
        NEXAWEAVE_MANAGED_REPORT_CEILING_MICROUSD="4",
    )
    source_ref = "source:" + seed["evidence"]
    native_ref = f"native:twitter:{locator['record_index']}:{locator['record_sha256']}"
    groups = [scope.group_id, target.group_id]
    group_query = "MATCH (n) WHERE n.group_id IN $groups "
    with GraphDatabase.driver(graph["URI"], auth=(graph["USER"], graph["PASSWORD"]),
                              connection_timeout=3, connection_acquisition_timeout=3,
                              max_transaction_retry_time=0) as driver:
        def query(statement, **params):
            rows, _, _ = driver.execute_query(statement, parameters_=params)
            return rows

        assert [row["total"] for row in query(group_query + "RETURN count(n) AS total", groups=groups)] == [0]
        with _scripted_report_model(source_ref, native_ref) as (model_port, model_name, calls):
            settings["NEXAWEAVE_MANAGED_REPORT_PORT"] = str(model_port)
            settings["NEXAWEAVE_MANAGED_REPORT_MODEL"] = model_name
            try:
                subject, organization, episode, edge = map(str, (uuid4(), uuid4(), uuid4(), uuid4()))
                query(
                    "CREATE (a:Entity {uuid:$subject,group_id:$group,name:'Recorded actor'}), "
                    "(b:Entity {uuid:$organization,group_id:$group,name:'Retained source'}), "
                    "(e:Episodic {uuid:$episode,group_id:$group,created_at:datetime($stamp)}), "
                    "(o:MiroFishIngest {uuid:$episode,group_id:$group,status:'complete',"
                    "evidence_ids:[$evidence],asserted_valid_at:datetime($stamp)}) "
                    "CREATE (e)-[:MENTIONS]->(a), (e)-[:MENTIONS]->(b), "
                    "(a)-[:RELATES_TO {uuid:$edge,group_id:$group,name:'DOCUMENT_FACT',"
                    "fact:'Retained source assertion',episodes:[$episode],"
                    "created_at:datetime($stamp),valid_at:datetime($stamp)}]->(b)",
                    subject=subject, organization=organization, episode=episode, edge=edge,
                    group=scope.group_id, evidence=seed["evidence"], stamp="2026-01-01T00:00:00Z",
                )
                with _host(tmp_path / "live", scope, display, pg, managed=settings,
                           report_writes=1) as (port, token, live_events):
                    def send(service, action, payload):
                        status, headers, body = _get(
                            port, f"/api/{service}/{action}/{display}", token, payload=payload)
                        assert headers["Cache-Control"] == "no-store"
                        return status, body

                    def accepted(service, action, payload):
                        status, body = send(service, action, payload)
                        if status != 200 or body.get("success") is not True:
                            pytest.fail(f"managed_report_{service}_{action}_refused", pytrace=False)
                        return body["data"]

                    def event(action, payload):
                        return accepted("native-observations", action, payload)

                    def report_data(action, payload):
                        return accepted("connected-report", action, payload)

                    def report_status(phase, payload, events_path):
                        started = time.monotonic()
                        try:
                            status, body = send("connected-report", "status", payload)
                        except (OSError, http.client.HTTPException):
                            status, body, code = 0, None, "no_response"
                        except (AssertionError, KeyError, ValueError):
                            status, body, code = 0, None, "invalid_reply"
                        else:
                            if status == 200 and type(body) is dict and body.get("success") is True:
                                return body["data"]
                            code = "unrecognized_reply"
                            if type(body) is dict and set(body) == {"success", "error"} and body["success"] is False:
                                error = body["error"]
                                if type(error) is dict and set(error) == {"code"} and type(error["code"]) is str:
                                    allowed = {
                                        "invalid_request", "invalid_reply", "unauthorized", "origin_denied", "not_found",
                                        "conflict", "tombstoned", "busy", "result_too_large", "report_unavailable",
                                        "model_calls_disabled", "budget_denied", "report_failed", "report_cancelled",
                                        "report_uncertain", "timeout", "transport_failure", "internal_error",
                                    }
                                    if error["code"] in allowed:
                                        code = error["code"]
                        elapsed = time.monotonic() - started
                        brackets = ((1, "under_1s"), (5, "1_to_5s"), (14, "5_to_14s"),
                                    (17, "14_to_17s"), (30, "17_to_30s"), (65, "30_to_65s"))
                        elapsed_band = next((label for bound, label in brackets if elapsed < bound), "65s_or_more")
                        relay = {key: min(calls[key], 128) for key in ("total", "outline", "prose", "refused")}

                        flags = ("dispatch_claimed", "owner_claimed", "first_possible_request")
                        durable = dict(state="unavailable", **{key: -1 for key in flags})
                        try:
                            row = reports.get("owner", report_id, payload["plan_sha256"])
                        except Exception:
                            pass  # Preserve the HTTP refusal if the diagnostic read is unavailable.
                        else:
                            states = {"planned", "queued", "generating", "completed", "failed", "cancelled", "uncertain"}
                            durable["state"] = next((state for state in states if row.state == state), "other")
                            for key in flags:
                                value = getattr(row, key, None)
                                durable[key] = int(value) if type(value) is bool else -1

                        phases = dict.fromkeys(("write", "completed_read", "graph", "graph_session", "source", "other",
                                                "direct_report", "unsafe_spawn", "cleanup", "unclosed",
                                                "session_cleanup", "session_unclosed"), 0)
                        direct = dict.fromkeys(("owned", "bootstrap", "terminal", "eof", "cleanup"), 0)
                        try:
                            with events_path.open("rb") as stream:
                                sample = stream.read(32769)
                        except OSError:
                            sample, event_sample = b"", "unavailable"
                        else:
                            event_sample = "capped" if len(sample) > 32768 else "read"
                        for line in sample[:32768].split(b"\n")[:-1]:
                            try:
                                marker = json.loads(line)
                            except (ValueError, RecursionError):
                                continue
                            if type(marker) is not dict:
                                continue
                            if marker.get("event") == "report_spawn":
                                kind = marker.get("kind")
                                if type(kind) is not str or kind not in ("write", "completed_read", "graph", "graph_session",
                                                                         "source", "direct_report"):
                                    kind = "other"
                                phases[kind] += 1
                                phases["unsafe_spawn"] += int(marker.get("safe") is not True)
                            elif marker.get("event") == "cleanup":
                                phases["cleanup"] += 1
                                phases["unclosed"] += int(marker.get("closed") is not True)
                            elif marker.get("event") == "report_session_cleanup":
                                phases["session_cleanup"] += 1
                                phases["session_unclosed"] += int(marker.get("closed") is not True)
                            elif type(marker.get("event")) is str and marker["event"].startswith("report_direct_"):
                                name = marker["event"].removeprefix("report_direct_")
                                if name in direct:
                                    direct[name] = 1 if marker.get("verified") is True else -1
                        evidence = dict(
                            phase=phase, http_status=status if type(status) is int and 100 <= status <= 599 else 0,
                            code=code, elapsed=elapsed_band, durable=durable, relay=relay, event_sample=event_sample,
                            owned={key: min(count, 128) for key, count in phases.items()}, direct=direct,
                        )
                        pytest.fail("managed_report_status_refused " + json.dumps(evidence, separators=(",", ":")),
                                    pytrace=False)

                    staged = event("stage-event", locator)
                    operation = UUID(seed["operation_id"])
                    assert staged["operation_id"] == str(operation)
                    request = dict(locator, expected_fingerprint=staged["fingerprint"])
                    pending = ledger.get(target, operation)
                    assert pending.state.value == "pending" and pending.current_attempt is None
                    assert pending.fingerprint == staged["fingerprint"]
                    assert event("event-status", request)["completion_barrier_open"] is False
                    declared = {
                        "schema_version": 1, "report_id": str(report_id), "launch_id": locator["launch_id"],
                        "launch_sha256": locator["launch_sha256"],
                        "requirement": "Distinguish retained source and the recorded restored action.",
                        "output_language": "en",
                        "native_windows": [{"platform": "twitter", "offset": locator["record_index"], "count": 1}],
                        "native_event": dict({key: request[key] for key in (
                            "platform", "record_index", "record_sha256", "expected_fingerprint")}, schema_version=1),
                    }
                    assert send("connected-report", "plan", declared) == (
                        409, {"success": False, "error": {"code": "conflict"}})
                    assert ledger.get(target, operation) == pending
                    assert calls["total"] == 0 and budget.status("owner", account) == baseline
                    dispatched = event("dispatch-event", request)
                    saved = ledger.get(target, operation)
                    assert saved.state.value == "completed" and saved.current_attempt is not None
                    assert dispatched["receipt"] == saved.receipt.json_value()
                    planned = report_data("plan", declared)
                    assert planned["state"] == "planned"
                    binding = planned["binding"]["native_event"]
                    assert binding["attempt_id"] == str(saved.current_attempt)
                    assert binding["operation_id"] == str(operation)
                    assert binding["receipt"] == saved.receipt.json_value()
                    assert calls["total"] == 0 and budget.status("owner", account) == baseline
                    report_ref = {"schema_version": 1, "report_id": str(report_id),
                                  "plan_sha256": planned["plan_sha256"]}
                    report_data("start", report_ref)
                    deadline = time.monotonic() + 120
                    initial = report_status("initial", report_ref, live_events)
                    assert initial["state"] in {"queued", "generating", "completed"}
                    observed = reports.get("owner", report_id, planned["plan_sha256"])
                    # Protected Status reauthorizes the exact event and its graph.
                    # Observe completion without dispatching repeated graph reads
                    # while the same fixture-owned report child is starting.
                    while observed.state in {"queued", "generating"} and time.monotonic() < deadline:
                        time.sleep(0.5)
                        observed = reports.get("owner", report_id, planned["plan_sha256"])
                    if observed.state != "completed":
                        pytest.fail(
                            f"managed_report_incomplete state={observed.state} "
                            f"dispatched={observed.dispatch_claimed} owned={observed.owner_claimed} "
                            f"first_request_possible={observed.first_possible_request} "
                            f"relay_calls={calls['total']} relay_refused={calls['refused']}",
                            pytrace=False,
                        )
                    result = report_status("terminal", report_ref, live_events)
                    assert result["state"] == "completed"
                    assert result["cleanup"] == {"known": True, "pending": False, "owner_thread_alive": False}
                    assert result["receipt_sha256"] == digest(result["receipt"])
                    with connect() as connection:
                        capacity = budget._row(connection, account, report_id)
                    assert capacity.state == ReservationState.settled
                    assert type(capacity.receipt) is ReportBudgetReceipt
                    assert capacity.receipt.report_receipt_sha256 == result["receipt_sha256"]
                    download = dict(report_ref, kind="report", section_index=None)
                    artifact = report_data("download", download)["artifact"]
                    raw = base64.b64decode(artifact["content_base64"], validate=True)
                    assert len(raw) == artifact["size"] and hashlib.sha256(raw).hexdigest() == artifact["sha256"]
                    assert f"[[{native_ref}]]".encode("ascii") in raw
                    assert f"[[{source_ref}]]".encode("ascii") in raw
                    assert 0 < calls["outline"] < calls["total"] <= 64 and calls["refused"] == 0
                    settled_calls, settled_budget = dict(calls), budget.status("owner", account)

                episode = str(target.episode_uuid(operation))
                change = (
                    "MATCH (:Episodic {group_id:$group,uuid:$episode})-[:MENTIONS]->"
                    "(p:NativePost {group_id:$group}) SET p.summary=$value RETURN count(p) AS total"
                )
                with _host(tmp_path / "cold", scope, display, pg, managed=settings,
                           report_writes=0) as (port, token, cold_events):
                    reopened = report_status("cold", report_ref, cold_events)
                    assert reopened["receipt_sha256"] == result["receipt_sha256"]
                    assert report_data("download", download)["artifact"] == artifact
                    drift = {"group": target.group_id, "episode": episode}
                    assert [row["total"] for row in query(change, **drift, value="fixture drift")] == [1]
                    try:
                        status, error = send("connected-report", "download", download)
                        assert (status, error) in (
                            (409, {"success": False, "error": {"code": "conflict"}}),
                            (503, {"success": False, "error": {"code": "report_unavailable"}}),
                        )
                    finally:
                        assert [row["total"] for row in query(change, **drift, value="restored action")] == [1]
                    assert report_data("download", download)["artifact"] == artifact
                    assert ledger.get(target, operation) == saved
                    assert calls == settled_calls and budget.status("owner", account) == settled_budget
            finally:
                query(group_query + "DETACH DELETE n", groups=groups)
                assert [row["total"] for row in query(group_query + "RETURN count(n) AS total", groups=groups)] == [0]
    assert _migration_receipts(connect) == migrations
    record_property(MANAGED_REPORT_WITNESS, "passed")


def test_clean_installed_migrations_and_owned_metadata_restart(tmp_path, record_property):
    managed = os.environ.get(MANAGED_SELECTION) == "1"
    connect, pg, scope, display, before, binding, receipts = _installed_source_binding(tmp_path)
    project, workspace = scope.project_id, scope.workspace_id
    projects, bindings, sources = ProjectStore(connect), ScopeBindingStore(connect), SourceStore(connect)
    source_revision = uuid4()
    text, name = "Owned readiness 猫", "W8.1 fixture"
    retained = sources.ingest_text("owner", project, source_revision, name, text, [
        {"evidence_id": str(uuid4()), "start": 0, "end": len(text)},
    ])

    first = _protected_list(tmp_path / "first", pg, scope, display)
    assert first["has_more"] is False and first["graph_ingestion_executed"] is False
    assert first["sources"] == [{
        "project_id": str(project),
        "source_revision": str(source_revision),
        "source_name": name,
        "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "byte_length": len(text.encode("utf-8")),
        "codepoint_length": len(text),
        "recorded_at": retained.recorded_at.isoformat(),
    }]
    assert _protected_list(tmp_path / "restart", pg, scope, display, restart_witness=managed) == first
    if managed:
        _qualify_managed_startup(tmp_path, connect, pg, scope, display, first)
    assert projects.get("owner", project) == before
    assert projects.history("owner", project) == [before]
    assert bindings.resolve("owner", display) == binding
    assert sources.get_source("owner", project, source_revision) == retained
    assert _migration_receipts(connect) == receipts
    if managed:
        record_property(MANAGED_WITNESS, "passed")


def test_installed_managed_retained_native_shutdown(tmp_path, record_property):
    if os.environ.get(MANAGED_RETAINED_NATIVE_SELECTION) != "1":
        pytest.skip("requires the exact managed retained native shutdown selector")
    assert os.name == "nt" and os.environ.get(MANAGED_SELECTION) == "1"
    assert all(os.environ.get(flag, "0") == "0" for flag in (MANAGED_REPORT_SELECTION, RETAINED_OCR_SELECTION))
    from nexaweave_execution.budget import BudgetLedger

    connect, pg, scope, display, before, binding, receipts = _installed_source_binding(tmp_path)
    artifact = tmp_path / "managed-artifacts"
    artifact.mkdir()
    ledger = BudgetLedger(connect)
    account = ledger.create_account("owner", scope.project_id, uuid4(), 16)
    settings = _managed_settings(artifact, account.account_id, "a" * 64)
    directory = tmp_path / "managed"

    with socket.socket() as incomplete:
        incomplete.bind(("127.0.0.1", 0))
        peer = incomplete.getsockname()[1]
        with _host(directory, scope, display, pg, managed=settings, shutdown_peer=peer,
                   retained_native=True) as (port, token, events):
            assert _managed_shutdown_marks(directory) == ["native_owner_running"]
            assert _get(port, "/health")[2]["mode"] == "research_local"
            status, headers, response = _get(port, "/api/source/library/" + display, token)
            assert status == 200 and headers["Cache-Control"] == "no-store"
            assert response["success"] is True and response["data"]["sources"] == []

            incomplete.settimeout(3)
            incomplete.connect(("127.0.0.1", port))
            incomplete.sendall(b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\n")
            accepted = {"event": "http_accepted", "peer_port": peer}
            deadline = time.monotonic() + 3
            while accepted not in _events(events):
                assert time.monotonic() < deadline, "incomplete HTTP request never reached the launcher"
                time.sleep(0.05)

        marks = _managed_shutdown_marks(directory)
        order = (
            "native_owner_running", "stop_read", "loop_stop_set", "http_drained", "native_drain_enter",
            "native_drain_complete", "native_exit_enter", "native_exit_return", "prep_exit_enter",
            "prep_exit_return", "launcher_returned",
        )
        assert tuple(mark for mark in marks if mark in order) == order, f"managed native shutdown order differed: {marks}"
        assert all(mark in marks and marks.index(mark) < marks.index("http_drained")
                   for mark in ("socket_finished", "http_shutdown_returned")), f"managed HTTP shutdown order differed: {marks}"

    assert ProjectStore(connect).get("owner", scope.project_id) == before
    assert ScopeBindingStore(connect).resolve("owner", display) == binding
    assert ledger.status("owner", account.account_id) == account
    assert list(artifact.iterdir()) == [] and _migration_receipts(connect) == receipts
    record_property(MANAGED_RETAINED_NATIVE_WITNESS, "passed")


_NATIVE_READY_SEED = r'''
from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import sys

root = Path(os.environ.pop("REPORT_TEST_ROOT"))
sys.path[:0] = [str(root), str(root / "backend"), str(root / "backend/tests"),
               str(root / "services/knowledge/tests")]
from tools.run_unit_tests import LoopbackOnlySockets

guard = LoopbackOnlySockets()
guard.install()
try:
    import psycopg
    from test_native_launch_store import migrate_all
    from test_preparation_store import real_host, reference, request
    from test_provider_neutral_preparation import ScriptedChat

    class FirstHourChat(ScriptedChat):
        def create(self, **kwargs):
            reply = super().create(**kwargs)
            message = reply.choices[0].message
            data = json.loads(message.content)
            if "agent_configs" in data:
                for agent in data["agent_configs"]:
                    agent.update(activity_level=1.0, active_hours=[0])
            if "total_simulation_hours" in data:
                data.update(agents_per_hour_min=1, agents_per_hour_max=1, off_peak_hours=[1])
            message.content = json.dumps(data, ensure_ascii=False)
            return reply

    def connect():
        return psycopg.connect(
            os.environ["PROJECT_STORE_POSTGRES_TEST_DSN"], autocommit=True,
            options="-c statement_timeout=10000 -c lock_timeout=5000 -c idle_in_transaction_session_timeout=15000",
        )

    artifact = Path.cwd() / "artifacts"
    artifact.mkdir()
    with redirect_stdout(sys.stderr):
        migrate_all(connect)
        prep, scope, retained, _, wires, _ = real_host(connect, artifact, cap=40, chat=FirstHourChat())
        payload = request(retained)
        payload["options"].update(platforms=["twitter"], max_rounds=1)
        plan = prep.plan(payload)
        prep.start(reference(plan))
        prep.generate(wires[0])
    row = prep.store.get("owner", plan["operation_id"], plan["plan_sha256"])
    with (artifact / row.receipt["simulation_id"] / "simulation_config.json").open("rb") as config:
        raw = config.read(262145)
    assert len(raw) <= 262144
    settings = json.loads(raw)
    assert settings["time_config"]["agents_per_hour_min"] >= 1 and 0 not in settings["time_config"]["off_peak_hours"]
    assert any(agent["activity_level"] == 1.0 and 0 in agent["active_hours"]
               for agent in settings["agent_configs"])
    assert (row.state == "ready" and row.model_calls_started and row.receipt is not None
            and row.frozen["public"]["options"]["platforms"] == ["twitter"] and row.project_revision == 1)
    assert prep.root == artifact and not guard.blocked_attempts
    print("nexaweave_managed_native_ready_seed=" + json.dumps({
        "scope": scope.model_dump(mode="json"), "display": prep.display_graph_id, "account": str(prep.account_id),
        "preparation": {key: plan[key] for key in ("operation_id", "plan_sha256")},
    }, separators=(",", ":")))
finally:
    guard.restore()
'''


_PROTECTED_NATIVE_LIMITS = dict(max_calls=2, max_input_bytes=262144, max_output_tokens=4096, max_run_seconds=90)


@contextmanager
def _held_protected_native_model():
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Event, Thread

    model = "installed-owned-native"
    admitted, disconnected = Event(), Event()
    counts = dict(requests=0, refused=0)

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(2)
            super().setup()

        def log_message(self, *_args):
            pass

        def do_POST(self):
            counts["requests"] += 1
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if (counts["requests"] != 1 or self.path != "/v1/chat/completions"
                        or not 0 < length <= _PROTECTED_NATIVE_LIMITS["max_input_bytes"]
                        or self.headers.get("Authorization") != "Bearer local"
                        or self.headers.get("Transfer-Encoding") is not None):
                    raise ValueError
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError
                payload = json.loads(raw)
                if (payload["model"] != model or payload["stream"] is not False
                        or payload["max_tokens"] != _PROTECTED_NATIVE_LIMITS["max_output_tokens"]
                        or type(payload["messages"]) is not list or not payload["messages"]
                        or type(payload["tools"]) is not list
                        or not any(tool["type"] == "function" and tool["function"]["name"] == "create_post"
                                   for tool in payload["tools"])):
                    raise ValueError
            except (KeyError, TypeError, ValueError, OSError):
                counts["refused"] += 1
                self.send_response(400)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            # Hold the first real OASIS request until the cancelled child drops it.
            admitted.set()
            try:
                self.connection.settimeout(18)
                if self.connection.recv(1):
                    raise ValueError
            except ConnectionResetError:
                disconnected.set()
            except (OSError, ValueError):
                counts["refused"] += 1
            else:
                disconnected.set()

    class Server(HTTPServer):
        def handle_error(self, *_args):
            counts["refused"] += 1

    with Server(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        worker.start()
        try:
            yield server.server_port, model, admitted, disconnected, counts
        finally:
            server.shutdown()
            worker.join(timeout=3)
            assert not worker.is_alive()


def _qualify_managed_protected_native_start(directory, connect, pg, scope, display, *, artifact_root,
                                            account, runtime_sha256, preparation, launch_id):
    """Exercise one real managed launch after the fixture commits the exact READY input."""
    from nexaweave_execution.budget import BudgetLedger, ReservationState
    from nexaweave_execution.native_launch_contracts import LaunchAuthorityError, NativeBudgetReceipt
    from nexaweave_execution.native_launch_store import NativeLaunchStore
    from nexaweave_execution.native_run_contracts import NativeRunDenied, RunState
    from nexaweave_execution.native_run_store import NativeRunStore

    assert os.environ.get(MANAGED_PROTECTED_NATIVE_SELECTION) == "1"
    assert os.name == "nt" and os.environ.get(MANAGED_SELECTION) == "1"
    assert all(os.environ.get(flag, "0") == "0"
               for flag in (MANAGED_REPORT_SELECTION, RETAINED_OCR_SELECTION, MANAGED_RETAINED_NATIVE_SELECTION))
    launches, runs, budget = NativeLaunchStore(connect), NativeRunStore(connect), BudgetLedger(connect)
    initial_budget = budget.status("owner", account)
    assert initial_budget.project_id == scope.project_id
    with pytest.raises(LaunchAuthorityError) as absent:
        launches.get("owner", launch_id)
    assert absent.value.code == "not_found"
    with pytest.raises(NativeRunDenied):
        runs.get("owner", launch_id)
    settings = _managed_settings(artifact_root, account, runtime_sha256)

    with _held_protected_native_model() as (model_port, model, admitted, disconnected, counts), socket.socket() as pending:
        prefix = "NEXAWEAVE_MANAGED_NATIVE_"
        settings.update({prefix + key.upper(): str(value) for key, value in _PROTECTED_NATIVE_LIMITS.items()})
        settings.update({prefix + "ENABLED": "1", prefix + "PORT": str(model_port), prefix + "MODEL": model,
                         prefix + "CEILING_MICROUSD": "2", prefix + "TIMEOUT_SECONDS": "15"})
        pending.bind(("127.0.0.1", 0))
        peer = pending.getsockname()[1]
        with _host(directory, scope, display, pg, managed=settings, shutdown_peer=peer,
                   protected_native=True) as (port, token, events):
            assert _managed_shutdown_marks(directory) == []
            assert _get(port, "/api/source/library/" + display, token)[0] == 200
            plan = dict(schema_version=1, launch_id=str(launch_id), preparation=preparation)
            assert _get(port, "/api/native-launch/plan/" + display, payload=plan)[0] == 401

            def native(action, payload, *, timeout=16):
                status, headers, reply = _get(port, f"/api/native-launch/{action}/" + display, token,
                                              payload=payload, timeout=timeout)
                assert status == 200 and headers["Cache-Control"] == "no-store" and reply["success"] is True
                return reply["data"]

            review = native("plan", plan)
            assert review["state"] == "planned" and review["receipt"] is None and review["workflow"] is None
            assert review["authorization"] == {"model_calls_enabled": True}
            assert review["request"]["platforms"] == ["twitter"] and review["model_label"] == model
            assert review["limits"] == _PROTECTED_NATIVE_LIMITS and review["ceiling_microusd"] == "2"
            assert budget.status("owner", account) == initial_budget and counts == dict(requests=0, refused=0)
            ref = dict(schema_version=1, launch_id=str(launch_id), launch_sha256=review["launch_sha256"])

            started = native("start", ref)
            assert started["request"] == review["request"] and started["workflow"] is not None
            from nexaweave_execution.native_run_contracts import NativeRunDenied

            def deadline_failure(phase, snapshot):
                stages = [event["stage"] for event in _events(events) if event["event"] == "native_launch"]
                state = snapshot.state.value if snapshot else "unavailable"
                child_bound = bool(snapshot and snapshot.child)
                outcome = snapshot.receipt.outcome if snapshot and snapshot.receipt else "none"
                pytest.fail(
                    f"Protected native {phase}: state={state}; child_bound={child_bound}; "
                    f"receipt={outcome}; driver={stages}; requests={counts['requests']}; refused={counts['refused']}",
                    pytrace=False,
                )

            attachment_deadline = time.monotonic() + 60
            snapshot = None
            while time.monotonic() < attachment_deadline:
                try:
                    snapshot = runs.get("owner", launch_id)
                except NativeRunDenied:
                    snapshot = None
                if snapshot is not None:
                    if snapshot.state is RunState.running and snapshot.child is not None:
                        break
                    if snapshot.state not in (RunState.declared, RunState.starting, RunState.running):
                        deadline_failure("ended before child attachment", snapshot)
                time.sleep(0.15)
            else:
                deadline_failure("did not attach an owned child", snapshot)

            # Cold engine import follows attachment. Give it the existing run budget;
            # the model transport timeout begins when the owned peer receives its request.
            peer_deadline = time.monotonic() + _PROTECTED_NATIVE_LIMITS["max_run_seconds"]
            while not admitted.is_set():
                remaining = peer_deadline - time.monotonic()
                if remaining > 0 and admitted.wait(min(0.25, remaining)):
                    break
                snapshot = runs.get("owner", launch_id)
                if remaining <= 0 or counts["refused"] or snapshot.state is not RunState.running:
                    claimed = any(artifact_root.rglob(".native_prepared_start_claim"))
                    engine_logging = any(artifact_root.rglob("simulation.log"))
                    deadline_failure(f"peer unavailable (start_claim={claimed}, engine_log={engine_logging})", snapshot)
            running = runs.get("owner", launch_id)
            assert running.state is RunState.running and running.receipt is None
            assert running.attempt_id is not None and running.owner_id is not None and running.child is not None
            assert running.request.to_wire() == review["request"]
            status = native("status", ref)
            assert status["state"] == "running" and status["workflow"] == started["workflow"]
            assert status["cleanup"]["known"] is True and status["cleanup"]["owner_thread_alive"] is True
            assert not disconnected.is_set() and counts == dict(requests=1, refused=0)
            assert native("cancel", ref)["cancel_requested"] is True

            deadline = time.monotonic() + 10
            while True:
                remaining = deadline - time.monotonic()
                assert remaining > 0, "the managed native cancellation did not settle before the deadline"
                status = native("status", ref, timeout=remaining)
                if (status["state"] == "cancelled" and status["cleanup"]
                        == dict(known=True, pending=False, owner_thread_alive=False)):
                    break
                assert status["state"] in {"queued", "running", "cancelled"} and time.monotonic() < deadline
                time.sleep(0.05)
            assert status["workflow"] == started["workflow"] and status["cancel_requested"] is True
            assert disconnected.wait(2), "the cancelled native child did not close its provider connection"
            history_route = f"/api/operations/{display}/recent"
            for _ in range(2):
                code, headers, page = _get(port, history_route, token,
                    payload={"operation_id": str(launch_id)}, timeout=8)
                assert code == 200 and headers["Cache-Control"] == "no-store"
                saved, = page["data"]["items"]
                assert saved["kind"] == "native" and saved["operation_id"] == str(launch_id)
                assert saved["fingerprint"] == review["launch_sha256"]
                assert saved["work"] == "cancelled" and saved["charge"] == "settled"
                assert saved["delivery"] == "verified" and saved["actions"] == ["check"]
            assert counts == dict(requests=1, refused=0)

            pending.settimeout(3)
            pending.connect(("127.0.0.1", port))
            pending.sendall(b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\n")
            accepted = {"event": "http_accepted", "peer_port": peer}
            deadline = time.monotonic() + 3
            while accepted not in _events(events):
                assert time.monotonic() < deadline
                time.sleep(0.05)

        marks = _managed_shutdown_marks(directory)
        order = ("stop_read", "loop_stop_set", "http_drained", "native_drain_enter", "native_drain_complete",
                 "native_exit_enter", "native_exit_return", "prep_exit_enter", "prep_exit_return", "launcher_returned")
        assert tuple(mark for mark in marks if mark in order) == order, f"managed native shutdown order differed: {marks}"
        assert all(mark in marks and marks.index(mark) < marks.index("http_drained")
                   for mark in ("socket_finished", "http_shutdown_returned"))
        assert counts == dict(requests=1, refused=0)
        native_events = [event for event in _events(events) if event["event"] in {"native_launch", "native_stop"}]
        assert native_events == [
            {"event": "native_launch", "stage": "entered"},
            {"event": "native_launch", "stage": "ready"},
            {"event": "native_stop", "stage": "intent"},
            {"event": "native_stop", "stage": "read"},
        ]

    terminal = runs.get("owner", launch_id)
    assert terminal.state is RunState.cancelled and terminal.lease_until is None and terminal.cancel_requested
    assert (terminal.request, terminal.attempt_id, terminal.owner_id, terminal.child) == (
        running.request, running.attempt_id, running.owner_id, running.child)
    receipt = terminal.receipt
    assert receipt is not None and receipt.outcome == "cancelled" and receipt.to_wire() == status["receipt"]
    assert (receipt.run_id, receipt.attempt_id, receipt.instance_id, receipt.request_fingerprint) == (
        launch_id, running.attempt_id, running.child.instance_id, running.request.fingerprint)
    launch = launches.get("owner", launch_id, review["launch_sha256"])
    assert launch.state == "cancelled" and launch.receipt == status["receipt"] and launch.workflow == started["workflow"]
    reservation = budget.native_reservation("owner", account, running.request, launch.launch_sha256)
    assert reservation.state is ReservationState.settled and reservation.attempt_id == launch.budget_attempt_id
    assert reservation.ceiling_microusd == 2 and type(reservation.receipt) is NativeBudgetReceipt
    assert reservation.receipt.launch_sha256 == launch.launch_sha256 and reservation.receipt.native_receipt == receipt


def test_installed_managed_protected_native_start(tmp_path, record_property):
    if os.environ.get(MANAGED_PROTECTED_NATIVE_SELECTION) != "1":
        pytest.skip("requires the exact managed protected native Start selector")
    from nexaweave_execution.preparation_store import PreparationStore
    from uuid import UUID

    connect, pg, migrations = _installed_database(tmp_path)
    seed_dir = tmp_path / "seed"
    seed_dir.mkdir()
    seed = _managed_backend_seed(seed_dir, _NATIVE_READY_SEED, "managed_native_ready_seed")
    assert set(seed) == {"scope", "display", "account", "preparation"}
    scope = KnowledgeScope.model_validate_json(json.dumps(seed["scope"]))
    display = seed["display"]
    preparation = seed["preparation"]
    assert set(preparation) == {"operation_id", "plan_sha256"}
    store = PreparationStore(connect)
    ready = store.get("owner", preparation["operation_id"], preparation["plan_sha256"])
    assert ready.state == "ready" and ready.model_calls_started and ready.project_id == scope.project_id
    _qualify_managed_protected_native_start(
        tmp_path / "managed", connect, pg, scope, display, artifact_root=seed_dir / "artifacts",
        account=UUID(seed["account"]), runtime_sha256="c" * 64, preparation=preparation, launch_id=uuid4(),
    )
    assert store.get("owner", preparation["operation_id"], preparation["plan_sha256"]) == ready
    assert _migration_receipts(connect) == migrations
    record_property(MANAGED_PROTECTED_NATIVE_WITNESS, "passed")


def test_installed_research_local_ocr_upload_and_restart(tmp_path):
    if os.environ.get(RETAINED_OCR_SELECTION) != "1":
        pytest.skip("requires the explicit installed retained OCR selector")
    assert os.name == "nt"
    from nexaweave_storage.pdf import PdfAllBlank, extract_pdf
    from test_source_library_http_integration import _owned_scan_pdf

    connect, pg, scope, display, before, binding, receipts = _installed_source_binding(tmp_path)
    scan = _owned_scan_pdf()
    with pytest.raises(PdfAllBlank) as blank:
        extract_pdf(scan)
    assert blank.value.page_count == 1
    revision = str(uuid4())
    scan_sha256 = hashlib.sha256(scan).hexdigest()
    request = {
        "schema_version": 2, "source_revision": revision, "source_name": "owned scan.pdf",
        "format": "pdf", "content": base64.b64encode(scan).decode("ascii"), "input_sha256": scan_sha256,
    }
    with _host(tmp_path / "first", scope, display, pg, ocr_parser_calls=1) as (port, token, _):
        status, _, health = _get(port, "/health")
        assert status == 200 and health["status"] == "ok" and health["mode"] == "research_local"
        assert "source_retention" in health["capabilities"]
        status, headers, reply = _get(port, "/api/source/retain-original/" + display, token, payload=request)
        assert status == 200 and reply["success"] is True
        assert headers["Cache-Control"] == "no-store" and headers["X-Content-Type-Options"] == "nosniff"
        receipt = reply["data"]
        assert receipt["schema_version"] == 2 and receipt["binary_retained"] is True
        assert receipt["graph_ingestion_executed"] is False
        assert receipt["source"]["source_revision"] == revision
        assert receipt["binary"]["sha256"] == scan_sha256 and receipt["binary"]["byte_length"] == len(scan)
        extraction = receipt["extraction"]
        assert extraction["ocr_performed"] is True and extraction["page_count"] == 1
        text, = extraction["page_text"]
        assert [" ".join(line.split()) for line in text.splitlines() if line.strip()] == [
            "PUBLIC LIBRARY NOTICE", "MEETING AT 10 AM",
        ]
        passage, = receipt["passages"]
        assert (passage["page"], passage["start"], passage["end"]) == (1, 0, len(text))
        assert passage["excerpt_sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()

    with _host(tmp_path / "restart", scope, display, pg, ocr_parser_calls=0) as (port, token, _):
        status, headers, reopened = _get(port, f"/api/source/original/{display}/{revision}", token)
        assert status == 200 and reopened["success"] is True
        assert headers["Cache-Control"] == "no-store" and headers["X-Content-Type-Options"] == "nosniff"
        assert reopened["data"]["binary"] == receipt["binary"]
        assert base64.b64decode(reopened["data"]["content_base64"], validate=True) == scan
        status, _, retained = _get(port, f"/api/source/item/{display}/{revision}", token)
        assert status == 200 and retained["success"] is True
        assert retained["data"]["source"] == receipt["source"]
        assert retained["data"]["text"] == text and retained["data"]["passages"] == [passage]

    assert ProjectStore(connect).history("owner", scope.project_id) == [before]
    assert ScopeBindingStore(connect).resolve("owner", display) == binding
    assert _migration_receipts(connect) == receipts
