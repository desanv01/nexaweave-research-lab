"""Authenticated loopback requests for the installed single-owner services.

No pickle, HTTP redirect, configurable target host, automatic retry or implicit
fallback to Bolt. The service identity is checked before sending a payload.
Keys and endpoint configuration are provisioned outside request data.
"""
from __future__ import annotations

import hmac
import os
import re
import secrets
import socket
import threading
import time

_MAGIC = b"NWG1"
_MAX = 4 * 1024 * 1024 + 1024


class Unavailable(RuntimeError):
    pass


def _key(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{64}", value):
        raise ValueError("invalid service grant")
    return bytes.fromhex(value)


def _name(value):
    if not isinstance(value, str) or not re.fullmatch("[a-z][a-z_]{0,30}", value):
        raise ValueError("invalid operation")
    return value.encode("ascii").ljust(32, b"\0")


def _port(value):
    if type(value) is not int or not 1024 <= value <= 65535:
        raise ValueError("invalid service port")
    return value


def endpoint_port(endpoint):
    hit = re.fullmatch(r"bolt://127\.0\.0\.1:([1-9][0-9]{3,4})", endpoint)
    if not hit:
        raise ValueError("local graph endpoint required")
    return _port(int(hit[1]))


def _mac(key, tag, context, value=b""):
    digest = hmac.new(key, _MAGIC + tag + context, "sha256")
    digest.update(value)
    return digest.digest()


class _Wire:
    def __init__(self, stream, limit, timeout):
        self.stream = stream
        self.limit = limit
        self.deadline = time.monotonic() + timeout

    def arm(self):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise Unavailable()
        self.stream.settimeout(left)

    def read(self, size):
        result = bytearray()
        while len(result) < size:
            self.arm()
            chunk = self.stream.recv(min(size - len(result), 65536))
            if not chunk:
                raise Unavailable()
            result.extend(chunk)
        return bytes(result)

    def send(self, data):
        self.arm()
        self.stream.sendall(data)

    def put(self, key, tag, context, data):
        if type(data) is not bytes or not 0 < len(data) <= self.limit:
            raise Unavailable()
        header = len(data).to_bytes(4, "big")
        self.send(header + _mac(key, tag, context + header, data))
        self.send(data)

    def get(self, key, tag, context):
        header = self.read(4)
        size = int.from_bytes(header, "big")
        if not 0 < size <= self.limit:
            raise Unavailable()
        signature = self.read(32)
        data = self.read(size)
        if not hmac.compare_digest(signature, _mac(key, tag, context + header, data)):
            raise Unavailable()
        return data


def call(endpoint, role, key, op, payload, *, limit=_MAX, timeout=110):
    """One attempt. A lost reply is uncertain and requires operation reconciliation."""
    try:
        port = endpoint_port(endpoint)
        secret = _key(key)
        hello = _MAGIC + _name(role) + _name(op) + secrets.token_bytes(32)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
            client.settimeout(min(timeout, 3))
            client.connect(("127.0.0.1", port))
            wire = _Wire(client, limit, timeout)
            wire.send(hello)
            context = hello + wire.read(32)
            if not hmac.compare_digest(wire.read(32), _mac(secret, b"S", context)):
                raise Unavailable()
            wire.put(secret, b"Q", context, payload)
            client.shutdown(socket.SHUT_WR)
            return wire.get(secret, b"R", context)
    except (ValueError, TypeError, OSError, Unavailable):
        raise Unavailable("local graph service unavailable") from None


def _respond(stream, keys, handler, limit, timeout):
    wire = _Wire(stream, limit, min(timeout, 5))
    hello = wire.read(100)
    role = hello[4:36].rstrip(b"\0").decode("ascii")
    op = hello[36:68].rstrip(b"\0").decode("ascii")
    if hello[:68] != _MAGIC + _name(role) + _name(op) or role not in keys:
        raise Unavailable()
    secret = keys[role]
    challenge = secrets.token_bytes(32)
    context = hello + challenge
    wire.send(challenge + _mac(secret, b"S", context))
    wire.deadline = time.monotonic() + timeout
    request = wire.get(secret, b"Q", context)
    wire.arm()
    if stream.recv(1):
        raise Unavailable()
    response = handler(role, op, request)
    wire.put(secret, b"R", context, response)


def serve(port, keys, handler, *, limit=_MAX, timeout=110, stop=None, ready=None):
    """Bound concurrent operations. Finish active handlers on an orderly stop."""
    secrets_by_role = {role: _key(k) for role, k in keys.items()}
    if not keys or len(set(secrets_by_role.values())) != len(keys):
        raise ValueError("distinct service grants required")
    slots = threading.BoundedSemaphore(4)
    stop = stop or threading.Event()

    def process(stream):
        try:
            with stream:
                _respond(stream, secrets_by_role, handler, limit, timeout)
        except Exception:
            # Do not disclose command content, credentials or database diagnostics.
            pass
        finally:
            slots.release()

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        if os.name == "nt":
            server.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        server.bind(("127.0.0.1", _port(port)))
        server.listen(4)
        server.settimeout(.25)
        if ready is not None:
            ready.set()
        while not stop.is_set():
            try:
                stream, _ = server.accept()
            except socket.timeout:
                continue
            if not slots.acquire(blocking=False):
                stream.close()
                continue
            try:
                threading.Thread(target=process, args=(stream,), daemon=False).start()
            except BaseException:
                stream.close()
                slots.release()
                raise
    for _ in range(4):
        slots.acquire()
