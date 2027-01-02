"""Spawn target for one trusted native session. No native/provider imports here."""
from __future__ import annotations
from nexaweave_configuration import environment

import hashlib
import ipaddress
import json
import os
import socket
import sys
from importlib.machinery import PathFinder, SourceFileLoader
from time import monotonic
from uuid import UUID

from .native_interview_protocol import (FRAME_BYTES, MAX_ANSWER_BYTES, OWNER_WINDOW_SECONDS,
    base_fields, command as interview_command, frame, private_text, timestamp, unframe, validate_frame)
from .native_run_contracts import NativeRunRequest

MAX_MESSAGE = 4096
_GO = frozenset({"kind", "run_id", "attempt_id", "instance_id"})

# One private array per spawned owner. Only numeric diagnostic values cross
# this boundary. No interaction with the pipe protocol or proof of completion.
_STAGES = ("ready", "go", "create", "validate", "start", "engine_import",
           "inputs", "graph", "restore", "reset", "seed", "prefix", "round",
           "writer_close", "snapshot", "actor_boundary", "interview", "close",
           "evidence", "terminal", "model_import")
_FAULTS = ("none", "timeout", "import", "permission", "os", "invalid",
           "assertion", "cancelled", "other", "sqlite", "sqlite_integrity",
           "sqlite_operation", "type", "runtime", "key", "attribute")
_trace = None


def trace_stage(stage, deadline=None):
    """Record first entry to each stage and its remaining inner work budget."""
    if _trace is None:
        return
    cells, origin = _trace
    index = _STAGES.index(stage)
    now = monotonic()
    if deadline is not None and not cells[2]:
        cells[0] = int((deadline - origin) * 1000)
    cells[1] = index + 1
    if not cells[5 + index * 2]:
        elapsed = max(0, int((now - origin) * 1000))
        cells[6 + index * 2] = max(0, cells[0] - elapsed) + 1 if cells[0] else 0
        cells[5 + index * 2] = elapsed + 1


def trace_failure(error):
    if _trace is None or _trace[0][2]:
        return
    cells, origin = _trace
    kinds = ((TimeoutError, "timeout"), (ImportError, "import"),
             (PermissionError, "permission"), (OSError, "os"),
             (ValueError, "invalid"), (AssertionError, "assertion"),
             (TypeError, "type"), (RuntimeError, "runtime"), (KeyError, "key"),
             (AttributeError, "attribute"))
    fixed = {("asyncio.exceptions", "CancelledError"): "cancelled",
             ("sqlite3", "IntegrityError"): "sqlite_integrity",
             ("sqlite3", "OperationalError"): "sqlite_operation",
             ("sqlite3", "DatabaseError"): "sqlite"}
    kind = fixed.get((type(error).__module__, type(error).__name__))
    if kind is None:
        kind = next((label for cls, label in kinds if isinstance(error, cls)), "other")
    cells[3] = cells[1]
    cells[4] = max(0, int((monotonic() - origin) * 1000))
    cells[2] = _FAULTS.index(kind)


def traced_child(target, cells, origin, args):
    global _trace
    _trace = cells, origin
    try:
        target(*args)
    finally:
        _trace = None


class _RecommenderFinder:
    """One shot, inside an isolated native owner after admission."""

    def install(self):
        if PathFinder in sys.meta_path and "oasis.social_platform.recsys" not in sys.modules:
            sys.meta_path.insert(sys.meta_path.index(PathFinder), self)

    def remove(self):
        if self in sys.meta_path:
            sys.meta_path.remove(self)

    def find_spec(self, fullname, path=None, target=None):
        # Paired sessions import CAMEL and OASIS while constructing their
        # graph classes, before the explicit native loader is called.
        if fullname in ("camel", "oasis"):
            trace_stage("model_import")
        if fullname != "oasis.social_platform.recsys":
            return None
        self.remove()
        spec = PathFinder.find_spec(fullname, path, target)
        if spec is not None and type(spec.loader) is SourceFileLoader:
            from app.services.native_recommender_import import DeferredRecommender
            spec.loader = DeferredRecommender(spec.loader)
        return spec


def encode_message(value: dict) -> bytes:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=True).encode("ascii")
    if len(raw) > MAX_MESSAGE:
        raise ValueError("oversized control message")
    return raw


def decode_message(raw: bytes, keys: frozenset[str] | None = None) -> dict:
    if len(raw) > MAX_MESSAGE:
        raise ValueError("oversized control message")
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("duplicate control key")
            value[key] = item
        return value
    value = json.loads(raw.decode("ascii"), object_pairs_hook=unique)
    if type(value) is not dict or (keys is not None and set(value) != keys):
        raise ValueError("invalid control message")
    return value


def scrub_child_environment() -> None:
    """Remove inherited provider credentials, proxies, and Python hooks."""
    offline_test = environment.get("NEXAWEAVE_NATIVE_TEST_OFFLINE") == "1"
    runtime_keys = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR",
                    "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                    "VIRTUAL_ENV", "LANG", "LC_ALL", "PYTHONUTF8",
                    "PYTHONIOENCODING", "COMSPEC"}
    for key in list(os.environ):
        if key.upper() not in runtime_keys:
            os.environ.pop(key, None)
    # The accepted backend app.config calls load_dotenv during later import.
    # Keep that inherited import from repopulating provider secrets in this child.
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    if offline_test:
        os.environ["NEXAWEAVE_NATIVE_TEST_OFFLINE"] = "1"
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        os.environ["HF_DATASETS_OFFLINE"] = "1"
        _deny_external_sockets()


def _deny_external_sockets() -> None:
    """Only loopback transport is needed. Hosted calls belong to the parent."""
    scope = ("native offline test" if os.environ.get("NEXAWEAVE_NATIVE_TEST_OFFLINE") == "1"
             else "native worker")

    def local(address):
        if not isinstance(address, tuple) or not address:
            return True  # Unix/local socket addresses.
        host = address[0]
        if host == "localhost":
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except (ValueError, TypeError):
            return False

    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_sendto = socket.socket.sendto
    original_getaddrinfo = socket.getaddrinfo

    def connect(sock, address):
        if not local(address):
            raise OSError(f"external socket denied in {scope}")
        return original_connect(sock, address)

    def connect_ex(sock, address):
        if not local(address):
            raise OSError(f"external socket denied in {scope}")
        return original_connect_ex(sock, address)

    def sendto(sock, data, *args):
        if args and not local(args[-1]):
            raise OSError(f"external socket denied in {scope}")
        return original_sendto(sock, data, *args)

    def getaddrinfo(host, *args, **kwargs):
        if host is not None and not local((host, 0)):
            raise OSError(f"external DNS denied in {scope}")
        return original_getaddrinfo(host, *args, **kwargs)

    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex
    socket.socket.sendto = sendto
    socket.getaddrinfo = getaddrinfo


def _serve_interview(control, private_pipe, request, attempt, instance, factory, session):
    model = session.model_for('twitter')
    boundary = model._audited_interview.boundary
    deadline = min(session._start_deadline - 3, boundary.deadline - 3,
                   monotonic() + OWNER_WINDOW_SECONDS)
    if boundary.calls >= boundary.limits['max_calls'] or deadline <= monotonic():
        return
    base = base_fields(request, attempt, instance)
    control.send_bytes(encode_message({'kind': 'interview_ready', **base, 'deadline': deadline}))
    if not private_pipe.poll(max(0, deadline - monotonic())):
        return
    wire = validate_frame(unframe(private_pipe.recv_bytes(FRAME_BYTES)), 'interview', base, {'command', 'deadline'})
    payload = interview_command(wire['command'])
    expires = timestamp(wire['deadline'])
    if payload['launch_id'] != base['run_id'] or expires > deadline:
        raise ValueError
    reply = {'kind': 'interview_reply', **base,
             'command_id': payload['command_id'], 'agent_id': payload['agent_id'], 'response': None}
    try:
        factory.validate(request)
        if monotonic() >= expires or boundary.calls >= boundary.limits['max_calls']:
            raise ValueError
        before = boundary.calls
        response = session.transient_interview(platform='twitter', agent_id=payload['agent_id'],
                                               prompt=payload['prompt'])
        if (boundary.calls != before + 1 or response['platform'] != 'twitter'
                or response['agent_id'] != payload['agent_id'] or monotonic() >= expires):
            raise ValueError
        answer = private_text(response['response'], MAX_ANSWER_BYTES, MAX_ANSWER_BYTES)
        raw = frame({**reply, 'response': answer})
    except Exception:
        raw = frame(reply)
    private_pipe.send_bytes(raw)


def _check_intervention(request, factory, session, base, activity_pipe):
    """Protected hosts persist the decision through the acknowledged activity channel."""
    if request.schema_version not in (4, 5) or request.intervention is None:
        return
    event = session.intervention_event
    change = request.intervention
    if (event["data"]["intervention"] != change.to_wire()
            or event["actor_id"] != change.actor_id
            or event["platform"] != getattr(change, "platform", "reddit")
            or event["round"] != getattr(change, "round", 1)):
        raise ValueError("missing or mismatched native intervention")
    if activity_pipe is None:
        # Direct native witnesses have no journal. Keep their local diagnostic
        # outside the original DB/log evidence and never alter the checkpoint.
        from app.services.native_recordings import _root

        receipt = encode_message(dict(schema_version=1, **base, event=event,
                                      request_fingerprint=request.fingerprint,
                                      checkpoint_sha256=request.checkpoint_sha256))
        with (_root(factory.output_dir) / "intervention.json").open("xb") as stream:
            if stream.write(receipt) != len(receipt):
                raise OSError("incomplete native intervention receipt")


def child_main(connection, request_bytes: bytes, attempt_text: str,
               instance_text: str, factory, go_timeout: float, private_pipe=None, actor_pipe=None,
               activity_pipe=None) -> None:
    """Validate, announce ready, await one go, then own session through close."""
    try:
        from .native_isolation import restrict_engine
        scrub_child_environment()
        restrict_engine()
        if os.environ.get("NEXAWEAVE_NATIVE_TEST_OFFLINE") != "1":
            _deny_external_sockets()
        request = NativeRunRequest.from_wire(decode_message(request_bytes))
        attempt = UUID(attempt_text)
        instance = UUID(instance_text)
        if str(attempt) != attempt_text or str(instance) != instance_text:
            return
        factory.validate(request)
        base = {"run_id": str(request.run_id), "attempt_id": attempt_text,
                "instance_id": instance_text}
        trace_stage("ready")
        connection.send_bytes(encode_message({"kind": "ready", **base,
            "request_fingerprint": request.fingerprint, "process_id": os.getpid()}))
        if not connection.poll(go_timeout):
            return
        command = decode_message(connection.recv_bytes(MAX_MESSAGE), _GO)
        if any(command[key] != base[key] for key in base):
            return
        if command["kind"] == "cancel":
            return
        if command["kind"] != "go" or connection.poll(0):
            return
        trace_stage("go")
        finder = _RecommenderFinder()
        session = None
        outcome = "failed"
        evidence = hashlib.sha256(b"native-session-failed").hexdigest()
        try:
            stage = 'create'
            trace_stage(stage)
            finder.install()
            session = factory.create_session(request)
            stage = 'validate'
            trace_stage(stage)
            factory.validate(request)
            stage = 'start'
            trace_stage(stage)
            if activity_pipe is None:
                session.start()
            else:
                from app.services.activity_channel import attached
                with attached(activity_pipe):
                    session.start()
            _check_intervention(request, factory, session, base, activity_pipe)
            if actor_pipe is not None:
                stage = 'actor_boundary'
                trace_stage(stage)
                from app.services.actor_owner import serve_live
                serve_live(actor_pipe, connection, session, base)
            if private_pipe is not None:
                trace_stage("interview")
                _serve_interview(connection, private_pipe, request, attempt, instance, factory, session)
            outcome = "completed"
        except Exception as error:
            trace_failure(error)
            if actor_pipe is not None:
                from app.services.actor_owner import report_failure
                report_failure(actor_pipe, session, stage, error)
            outcome = "failed"
        finally:
            finder.remove()
            if session is not None:
                try:
                    trace_stage("close")
                    session.close()
                except Exception as error:
                    trace_failure(error)
                    outcome = "failed"
            if outcome == "completed":
                try:
                    trace_stage("evidence")
                    evidence = factory.evidence(request)
                except Exception as error:
                    trace_failure(error)
                    outcome = "failed"
        trace_stage("terminal")
        connection.send_bytes(encode_message({"kind": "terminal", **base,
            "request_fingerprint": request.fingerprint, "outcome": outcome,
            "evidence_sha256": evidence}))
    except Exception:
        # A missing ready/terminal is uncertainty to the parent. Never expose
        # exception text, model output, or a path through the control channel.
        pass
    finally:
        if activity_pipe is not None:
            activity_pipe.close()
        try:
            if private_pipe is not None:
                private_pipe.close()
        finally:
            if actor_pipe is not None:
                actor_pipe.close()
            connection.close()
