"""Private transfer broker. No query, connection, path or target selectors on the wire."""
from __future__ import annotations

from dataclasses import replace
import os
import re
import sys
from uuid import UUID

from .research_package import MAX_ENTRY, MAX_SIZE, PIN, decode, encode, require, sha
from .research_transfer import TransferError, service


_MIB = 1024 ** 2
_LIMIT = MAX_SIZE + 2 * _MIB
_TIMEOUT = 180
_READER = "NEXAWEAVE_RECOVERY_READER_OWNER"
_READ = frozenset({"catalog", "status", "open", "replay", "original", "archive", "search", "reexport"})
_WRITE = frozenset({"export", "restore", "cancel", "resume"})
_BINARY = {"export": MAX_SIZE, "reexport": MAX_SIZE, "original": MAX_ENTRY, "archive": MAX_ENTRY}
_EXTRA = {"replay": "run_id", "original": "source_revision", "archive": "sha256", "search": "text"}
_ERRORS = frozenset({"unauthorized", "forbidden", "not_found", "conflict", "invalid_request",
                     "invalid_bundle", "result_too_large", "unavailable"})


def _channel():
    endpoint = os.environ.get("NEXAWEAVE_TRANSFER_ENDPOINT", "")
    key = os.environ.get("NEXAWEAVE_TRANSFER_KEY", "")
    match = re.fullmatch(r"bolt://127\.0\.0\.1:([1-9][0-9]{0,4})", endpoint)
    if not match or not 1024 <= int(match[1]) <= 65535 or not PIN.fullmatch(key):
        raise TransferError("unavailable")
    return endpoint, key, int(match[1])


def _binding(settings, reader):
    if (reader is not (_READER in os.environ) or settings.scope["layer"] != "source"
            or settings.scope["run_id"] is not None or settings.scope["branch_id"] is not None):
        raise TransferError("forbidden")
    # A comparison only. The broker always uses its own startup settings.
    return sha(encode([1, settings.principal, settings.display_graph_id, settings.scope,
                       os.environ.get(_READER)])).encode("ascii")


def _allowed(action, reader):
    if action not in _READ and (reader or action not in _WRITE):
        raise TransferError("forbidden")


def _uuid(value):
    require(type(value) is str and str(UUID(value)) == value)


def _validate(action, params, raw):
    require(type(params) is dict and (action == "restore") == bool(raw))
    if action == "restore":
        require(0 < len(raw) <= MAX_SIZE and set(params) == {"expected", "after"}
                and PIN.fullmatch(params["expected"]))
        if params["after"] is not None:
            _uuid(params["after"])
    elif action == "catalog":
        require(not params)
    elif action == "export":
        require(set(params) in ({"revision", "selection"}, {"revision", "selection", "expected"})
                and type(params["revision"]) is int and params["revision"] > 0)
        if "expected" in params:
            require(PIN.fullmatch(params["expected"]))
        items = params["selection"]
        if items is not None:
            require(type(items) is list and len(items) <= 10_000)
            for item in items:
                _uuid(item)
            require(len(set(items)) == len(items))
    else:
        key = _EXTRA.get(action)
        require(set(params) == ({"operation_id", key} if key else {"operation_id"}))
        _uuid(params["operation_id"])
        if key == "text":
            require(type(params[key]) is str and 0 < len(params[key].strip()) <= 1024)
        elif key == "sha256":
            require(PIN.fullmatch(params[key]))
        elif key:
            _uuid(params[key])


def _response_limit(action):
    return (128 if action in ("open", "replay") else 4) * _MIB


class TransferProxy:
    def __init__(self, settings, *, recovery_read):
        self._reader = recovery_read
        self._binding = _binding(settings, recovery_read)
        self._endpoint, self._key, _ = _channel()
        if (recovery_read and getattr(settings, "managed_connect", None) is not None
                or self._key == settings.child_environment.get("KNOWLEDGE_NEO4J_PASSWORD")
                or self._endpoint == settings.child_environment.get("KNOWLEDGE_NEO4J_URI")):
            raise TransferError("unavailable")

    def catalog(self):
        return self._call("catalog", {})

    def export(self, **params):
        return self._call("export", params)

    def stage(self, raw, expected, after=None):
        return self._call("restore", dict(expected=expected, after=after), raw)

    def operation(self, action, **params):
        return self._call(action, params)

    def _call(self, action, params, raw=b""):
        _allowed(action, self._reader)
        body = encode(params)
        require(len(body) <= _MIB and len(raw) <= MAX_SIZE)
        frame = self._binding + len(body).to_bytes(4, "big") + body + raw
        try:
            from nexaweave_knowledge.graph_channel import call
            result = call(self._endpoint, "transfer", self._key, action, frame,
                          limit=_LIMIT, timeout=_TIMEOUT)
            if result[:1] == b"B":
                require(action in _BINARY and len(result) <= _BINARY[action] + 1)
                return result[1:]
            require(len(result) <= _response_limit(action))
            reply = decode(result)
            if set(reply) == {"error"} and reply["error"] in _ERRORS:
                raise TransferError(reply["error"])
            require(action not in _BINARY and set(reply) == {"success", "data"}
                    and reply["success"] is True)
            return reply["data"]
        except TransferError:
            raise
        except Exception:
            raise TransferError("unavailable") from None


def _grant(settings, connect):
    from .project_access import live_access
    # Reuse the checked factory even for reader permission probes.
    current = live_access(replace(settings, managed_connect=connect), "research_local", in_process=True)
    if type(current) is not dict or current["can_initialize"]:
        raise TransferError("forbidden")
    return current["revision"]


def _handler(settings, *, reader):
    binding = _binding(settings, reader)
    if (settings.child_environment["KNOWLEDGE_NEO4J_USER"] == "nw_read"
            or reader == (settings.managed_connect is not None)):
        raise TransferError("unavailable")
    with service(settings, recovery_read=reader) as ops:
        revision = _grant(settings, ops.connect)

    def check(ops):
        if _binding(settings, reader) != binding or _grant(settings, ops.connect) != revision:
            raise TransferError("forbidden")

    def dispatch(role, action, frame):
        if role != "transfer" or frame[:64] != binding:
            raise TransferError("forbidden")
        _allowed(action, reader)
        size = int.from_bytes(frame[64:68], "big")
        require(0 < size <= _MIB and 68 + size <= len(frame) <= _LIMIT)
        params = decode(frame[68:68 + size])
        raw = frame[68 + size:]
        _validate(action, params, raw)
        with service(settings, recovery_read=reader) as ops:
            check(ops)
            if action == "catalog":
                value = ops.catalog()
            elif action == "export":
                value = ops.export(**params)
            elif action == "restore":
                value = ops.stage(raw, **params)
            else:
                value = ops.operation(action, **params)
            if action in _BINARY:
                require(type(value) is bytes and len(value) <= _BINARY[action])
                result = b"B" + value
            else:
                result = encode(dict(success=True, data=value))
                if len(result) > _response_limit(action):
                    raise TransferError("result_too_large")
            check(ops)
            return result

    def handle(role, action, frame):
        try:
            return dispatch(role, action, frame)
        except TransferError as error:
            code = error.code if error.code in _ERRORS else "unavailable"
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            code = "invalid_bundle" if action == "restore" else "invalid_request"
            if getattr(error, "code", None) == "authority_unavailable":
                code = "unavailable"
        except Exception:
            code = "unavailable"
        return encode(dict(error=code))

    return handle


def main():
    from ..config import Config
    from ..utils.branding import app_mode
    from .managed_imports import install
    if (sys.argv[1:] or Config.DEBUG or app_mode(Config, Config) != "research_local"
            or os.environ.get("PYTHON_DOTENV_DISABLED") != "1"
            or os.environ.get("FLASK_SKIP_DOTENV") != "1"):
        raise TransferError("unavailable")
    install()
    from nexaweave_knowledge.graph_channel import serve
    from .knowledge_read_facade import ReadHostSettings
    from .managed_research_startup import _operator_store, _verify_local_neo4j
    from .managed_postgres import OWNER_KEY
    endpoint, key, port = _channel()
    settings = ReadHostSettings.from_config(Config)
    _verify_local_neo4j(settings)
    reader = _READER in os.environ
    if (settings.child_environment["KNOWLEDGE_NEO4J_URI"] == endpoint
            or settings.child_environment["KNOWLEDGE_NEO4J_USER"] == "nw_read"
            or reader == (OWNER_KEY in os.environ)):
        raise TransferError("unavailable")
    if OWNER_KEY in os.environ:
        connect, _ = _operator_store(settings)
        settings = replace(settings, managed_connect=connect)
    serve(port, {"transfer": key}, _handler(settings, reader=reader), limit=_LIMIT, timeout=_TIMEOUT)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Transfer service startup refused") from None
