"""Spawn target for one trusted native session. No native/provider imports here."""
from __future__ import annotations
from nexaweave_configuration import environment

import hashlib
import ipaddress
import json
import os
import socket
from time import monotonic
from uuid import UUID

from .native_interview_protocol import (FRAME_BYTES, MAX_ANSWER_BYTES, OWNER_WINDOW_SECONDS,
    base_fields, command as interview_command, frame, private_text, timestamp, unframe, validate_frame)
from .native_run_contracts import NativeRunRequest

MAX_MESSAGE = 4096
_GO = frozenset({"kind", "run_id", "attempt_id", "instance_id"})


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
        session = None
        outcome = "failed"
        evidence = hashlib.sha256(b"native-session-failed").hexdigest()
        try:
            stage = 'create'
            session = factory.create_session(request)
            stage = 'validate'
            factory.validate(request)
            stage = 'start'
            if activity_pipe is None:
                session.start()
            else:
                from app.services.activity_channel import attached
                with attached(activity_pipe):
                    session.start()
            _check_intervention(request, factory, session, base, activity_pipe)
            if actor_pipe is not None:
                stage = 'actor_boundary'
                from app.services.actor_owner import serve_live
                serve_live(actor_pipe, connection, session, base)
            if private_pipe is not None:
                _serve_interview(connection, private_pipe, request, attempt, instance, factory, session)
            outcome = "completed"
        except Exception as error:
            if actor_pipe is not None:
                from app.services.actor_owner import report_failure
                report_failure(actor_pipe, session, stage, error)
            outcome = "failed"
        finally:
            if session is not None:
                try:
                    session.close()
                except Exception:
                    outcome = "failed"
            if outcome == "completed":
                try:
                    evidence = factory.evidence(request)
                except Exception:
                    outcome = "failed"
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
