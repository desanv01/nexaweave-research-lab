"""Opt-in, locally owned Temporal composition for protected research startup."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib.metadata as metadata
import importlib.util
import os
import pickle
from pathlib import Path
import re
import signal
import socket
import sys
from threading import Lock
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace
from uuid import UUID

from .knowledge_read_facade import KnowledgeReadFacade, ReadHostSettings
from .graph_authority import restricted_graph, same_graph_authority


_PREFIX = "NEXAWEAVE_MANAGED_"
_PACKAGE_NAMES = frozenset({"nexaweave_execution", "nexaweave_knowledge", "nexaweave_storage"})
_MAX_PINNED_BYTES = 16 * 1024 * 1024
_CHILD_FILES = (
    ("read_bootstrap.py", 762, "c9813d78cffa1452f296fa8e9a9d999ed62f26a64e5348321bbd4c96ca1cf73d"),
    ("read_runtime.py", 7776, "9e646a82aed3ef7103187f5f1776f2041daaa619e6c72cc8544610b784c02d32"),
    ("stdio.py", 3372, "070de56d1bb0630c31ad306fd06081167ecd5db97e6503e3ffed12476bcc6993"),
    ("source_bootstrap.py", 2801, "852b7de8d1bb7def8183d8fc8ac87e852f98738ab62278f75a507502690274f9"),
)


def _sha_setting(name):
    value = os.environ[_PREFIX + name]
    if re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError("invalid managed digest")
    return value


def _bounded_file(path, available):
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError("invalid managed file")
    with path.open("rb") as stream:
        data = stream.read(available + 1)
    if len(data) > available:
        raise ValueError("managed file budget exceeded")
    return data


def _verify_installed_overlay():
    if (sys.platform != "win32" or sys.implementation.name != "cpython"
            or sys.version_info[:3] != (3, 11, 15) or sys.prefix == sys.base_prefix):
        raise ValueError("unqualified managed interpreter")
    versions = {
        "camel-oasis": "0.2.5", "camel-ai": "0.2.78", "neo4j": "5.23.0",
        "psycopg": "3.3.6", "psycopg-binary": "3.3.6",
        "temporalio": "1.33.0", "nexaweave-knowledge": "0.1.0",
    }
    site = Path(sys.prefix).resolve(strict=True) / "Lib" / "site-packages"
    for name, expected in versions.items():
        dist = metadata.distribution(name)
        if dist.version != expected or Path(dist.locate_file("")).resolve(strict=True) != site:
            raise ValueError("unqualified managed installation")
    dist = metadata.distribution("nexaweave-knowledge")
    entries = dist.files or ()
    records = [entry for entry in entries if len(entry.parts) == 2
               and entry.parts[0] == "nexaweave_knowledge-0.1.0.dist-info"
               and entry.name == "RECORD"]
    if len(records) != 1:
        raise ValueError("missing managed overlay record")
    record = _bounded_file(site / records[0], 256 * 1024)
    if hashlib.sha256(record).hexdigest() != _sha_setting("OVERLAY_RECORD_SHA256"):
        raise ValueError("managed overlay identity mismatch")
    remaining = _MAX_PINNED_BYTES
    checked = set()
    for entry in entries:
        if entry.parts[0] not in _PACKAGE_NAMES or entry.suffix not in {".py", ".sql"}:
            continue
        path = site / entry
        if not path.is_relative_to(site / entry.parts[0]) or ".." in entry.parts:
            raise ValueError("invalid managed overlay path")
        data = _bounded_file(path, remaining)
        remaining -= len(data)
        actual = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode("ascii").rstrip("=")
        if entry.size != len(data) or entry.hash is None or entry.hash.mode != "sha256" or entry.hash.value != actual:
            raise ValueError("managed overlay file mismatch")
        checked.add(entry.as_posix())
    for module in _PACKAGE_NAMES:
        name = f"{module}/__init__.py"
        spec = importlib.util.find_spec(module)
        if spec is None or spec.origin is None or Path(spec.origin) != site / name or name not in checked:
            raise ValueError("managed overlay import origin mismatch")


def _verify_knowledge_child(settings):
    binary = Path(settings.python)
    prefix = binary.parent.parent
    if (binary.name.lower() != "python.exe" or binary.parent.name.lower() != "scripts"
            or prefix.resolve(strict=True) != prefix
            or binary.resolve(strict=True) == Path(sys.executable).resolve(strict=True)
            or prefix == Path(sys.prefix).resolve(strict=True)):
        raise ValueError("separate installed knowledge interpreter required")
    # Pin the executable invoked by the existing transport and its venv binding.
    for path, maximum, setting in (
        (binary, _MAX_PINNED_BYTES, "KNOWLEDGE_PYTHON_SHA256"),
        (prefix / "pyvenv.cfg", 16 * 1024, "KNOWLEDGE_PYVENV_SHA256"),
    ):
        if hashlib.sha256(_bounded_file(path, maximum)).hexdigest() != _sha_setting(setting):
            raise ValueError("knowledge interpreter identity mismatch")

    package = prefix / "Lib" / "site-packages" / "nexaweave_knowledge"
    if Path(settings.bootstrap) != package / "read_bootstrap.py":
        raise ValueError("knowledge bootstrap does not belong to the configured interpreter")
    if _sha_setting("KNOWLEDGE_BOOTSTRAP_SHA256") != _CHILD_FILES[0][2]:
        raise ValueError("knowledge bootstrap configuration mismatch")
    for name, size, digest in _CHILD_FILES:
        data = _bounded_file(package / name, size)
        if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("knowledge child file mismatch")


def _verify_local_neo4j(settings):
    uri = settings.child_environment["KNOWLEDGE_NEO4J_URI"]
    match = re.fullmatch(r"bolt://(?:127\.0\.0\.1|\[::1\])(?::([1-9][0-9]{0,4}))?", uri)
    if match is None or (match[1] is not None and int(match[1]) > 65535):
        raise ValueError("managed graph reads require a direct loopback Bolt target")


def _bounded_temporal_settings():
    address = os.environ[_PREFIX + "TEMPORAL_ADDRESS"]
    match = re.fullmatch(r"127\.0\.0\.1:([1-9][0-9]{0,4})", address)
    namespace = os.environ[_PREFIX + "TEMPORAL_NAMESPACE"]
    queue = os.environ[_PREFIX + "QUEUE_PREFIX"]
    if (match is None or int(match[1]) > 65535
            or re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", namespace) is None
            or re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", queue) is None):
        raise ValueError("invalid managed Temporal settings")
    return address, namespace, queue


@dataclass(frozen=True)
class _LocalReportTransportFactory:
    port: int

    def __call__(self, *, max_retries, timeout):
        import httpx
        from openai import OpenAI

        client = httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False)
        try:
            return OpenAI(
                base_url=f"http://127.0.0.1:{self.port}/v1",
                api_key="local", timeout=timeout, max_retries=max_retries, http_client=client,
            )
        except BaseException:
            client.close()
            raise


def _research_route(kind, model):
    route = os.environ.get(_PREFIX + kind + "_ROUTE", "loopback")
    if route == "loopback":
        raw = os.environ[_PREFIX + kind + "_PORT"]
        if not re.fullmatch(r"[1-9][0-9]{0,4}", raw) or int(raw) > 65535:
            raise ValueError("invalid managed port")
        return _LocalReportTransportFactory(int(raw))
    if route != "deepseek" or _PREFIX + kind + "_PORT" in os.environ:
        raise ValueError("ambiguous managed route")
    from .research_transport import hosted_terms
    from .report_gateway import HostedReportTransportFactory
    try:
        terms = hosted_terms(kind, model)
    except Exception:
        # Missing or revoked dispatch authority must not hide existing files.
        return _ReadOnlyRoute()
    return HostedReportTransportFactory(terms)


@dataclass(frozen=True)
class _ReadOnlyRoute:
    def __call__(self, **_):
        raise ValueError("managed generation disabled")


def _research_guard(kind, account, runtime, factory):
    if type(factory.transport_factory) is _ReadOnlyRoute:
        return lambda: False
    key = _PREFIX + kind + "_ROUTE"
    route = os.environ.get(key, "loopback")
    names = ["MODEL", "CEILING_MICROUSD", "ARTIFACT_ROOT"]
    if route == "loopback":
        names.append("PORT")
    base = _settings_guard(kind, account, runtime, *names)

    def allowed():
        if not base() or os.environ.get(key, "loopback") != route:
            return False
        try:
            return _research_route(kind, factory.model_name) == factory.transport_factory
        except Exception:
            return False
    return allowed


def _managed_report_settings(settings, preparation_root, runtime):
    enabled = os.environ.get(_PREFIX + "REPORT_ENABLED", "0")
    if enabled == "0" and _PREFIX + "REPORT_ARTIFACT_ROOT" not in os.environ:
        return None
    if enabled not in {"0", "1"}:
        raise ValueError("invalid managed report mode")

    from nexaweave_execution.native_owned_binding import _safe_ancestors
    from .connected_report_client import DEFAULT_LIMITS
    from .native_observations_event_runtime import EventRuntime
    from .report_models import BoundedReportModelFactory

    artifact_root = Path(os.environ[_PREFIX + "REPORT_ARTIFACT_ROOT"])
    if (not artifact_root.is_absolute() or not _safe_ancestors(artifact_root)
            or not artifact_root.is_dir() or artifact_root.resolve(strict=True) != artifact_root
            or artifact_root.parent == artifact_root
            or artifact_root.is_relative_to(preparation_root) or preparation_root.is_relative_to(artifact_root)):
        raise ValueError("distinct owned report artifact root required")
    model_name = os.environ.get(_PREFIX + "REPORT_MODEL", "read-only") if enabled == "0" else os.environ[_PREFIX + "REPORT_MODEL"]
    ceiling_raw = "1" if enabled == "0" else os.environ[_PREFIX + "REPORT_CEILING_MICROUSD"]
    if (re.fullmatch(r"[1-9][0-9]{0,18}", ceiling_raw) is None or int(ceiling_raw) > 2**63 - 1):
        raise ValueError("invalid managed report port or ceiling")
    model = BoundedReportModelFactory(
        _ReadOnlyRoute() if enabled == "0" else _research_route("REPORT", model_name), model_name, dict(DEFAULT_LIMITS),
    )
    if not model.configured() or len(pickle.dumps(model)) > 65536:
        raise ValueError("invalid managed report model")
    events = EventRuntime.capture(settings)
    if (events is None or events.root != preparation_root or events.runtime_sha256 != runtime
            or not same_graph_authority(settings.child_environment, events.environment)):
        raise ValueError("matching managed report event authority required")
    events._check_script()
    return artifact_root, int(ceiling_raw), model, events


def _settings_guard(kind, account, runtime, *fields):
    names = [_PREFIX + kind + "_" + field for field in fields]
    pinned = {key: os.environ.get(key) for key in names}
    if None in pinned.values():
        raise ValueError("missing managed model setting")
    pinned.update({_PREFIX + kind + "_ENABLED": "1", _PREFIX + "BUDGET_ACCOUNT_ID": str(account),
                   _PREFIX + "RUNTIME_SHA256": runtime})

    def allowed():
        return all(os.environ.get(key) == value for key, value in pinned.items())
    if not allowed():
        raise ValueError("managed authorization mismatch")
    return allowed


def _local_settings(kind, account, runtime, *additional):
    from .native_launch_models import ManagedLocalNativeBackend

    prefix = _PREFIX + kind + "_"
    allowed = _settings_guard(kind, account, runtime, "PORT", "MODEL", "CEILING_MICROUSD", *additional)
    port, model = os.environ[prefix + "PORT"], os.environ[prefix + "MODEL"]
    ceiling = os.environ[prefix + "CEILING_MICROUSD"]
    if (re.fullmatch(r"[1-9][0-9]{0,4}", port) is None
            or not ManagedLocalNativeBackend(int(port), model).configured()
            or re.fullmatch(r"[1-9][0-9]{0,18}", ceiling) is None or int(ceiling) > 2**63 - 1):
        raise ValueError("invalid managed model settings")
    return int(port), model, int(ceiling), allowed


def _managed_preparation_settings(account, runtime, recovery):
    if os.environ.get(_PREFIX + "PREPARATION_ENABLED", "0") == "0":
        return None
    from .native_launch_models import ManagedPreparationChat

    terms = None
    route_key = _PREFIX + "PREPARATION_ROUTE"
    if os.environ.get(route_key, "loopback") == "loopback":
        port, model, ceiling, guard = _local_settings("PREPARATION", account, runtime)
        endpoint = f"http://127.0.0.1:{port}/v1"

        def allowed():
            return guard() and os.environ.get(route_key, "loopback") == "loopback"
    else:
        from .research_transport import hosted_terms
        model = os.environ[_PREFIX + "PREPARATION_MODEL"]
        try:
            terms = hosted_terms("PREPARATION", model)
        except Exception:
            if os.environ.get(route_key) != "deepseek":
                raise
            return None
        price = os.environ[_PREFIX + "PREPARATION_CEILING_MICROUSD"]
        if (_PREFIX + "PREPARATION_PORT" in os.environ
                or not re.fullmatch(r"[1-9][0-9]{0,18}", price) or int(price) > 2**63 - 1):
            raise ValueError("invalid hosted preparation")
        guard = _settings_guard("PREPARATION", account, runtime, "MODEL", "CEILING_MICROUSD", "ROUTE")
        port, ceiling, endpoint = None, int(price), "https://api.deepseek.com"

        def allowed():
            try:
                return (guard() and _PREFIX + "PREPARATION_PORT" not in os.environ
                        and hosted_terms("PREPARATION", model) == terms)
            except Exception:
                return False
    authorize = recovery.guard(allowed)

    def client():
        if not authorize():
            raise ValueError("managed preparation disabled")
        if terms is None:
            return ManagedPreparationChat(port, model, authorize)
        return ManagedPreparationChat(None, model, authorize, terms_sha256=terms)

    return dict(authorize=authorize, chat_client_factory=client, model_name=model,
                base_url=endpoint, ceiling_microusd=ceiling)


def _managed_followup_settings(account, runtime, preparation_root, report_settings):
    enabled = os.environ.get(_PREFIX + "FOLLOWUP_ENABLED", "0")
    if enabled == "0" and _PREFIX + "FOLLOWUP_ARTIFACT_ROOT" not in os.environ:
        return None
    if enabled not in ("0", "1"):
        raise ValueError("invalid managed follow-up mode")
    if report_settings is None:
        raise ValueError("managed follow-up requires a report host")
    from nexaweave_execution.native_owned_binding import _safe_ancestors
    from .connected_followup_client import DEFAULT_LIMITS
    from .report_models import BoundedReportModelFactory

    if enabled == "0":
        model, ceiling = os.environ.get(_PREFIX + "FOLLOWUP_MODEL", "read-only"), 1
    elif os.environ.get(_PREFIX + "FOLLOWUP_ROUTE", "loopback") == "loopback":
        _, model, ceiling, _ = _local_settings("FOLLOWUP", account, runtime, "ARTIFACT_ROOT")
    else:
        model = os.environ[_PREFIX + "FOLLOWUP_MODEL"]
        raw = os.environ[_PREFIX + "FOLLOWUP_CEILING_MICROUSD"]
        if not re.fullmatch(r"[1-9][0-9]{0,18}", raw) or int(raw) > 2**63 - 1:
            raise ValueError("invalid managed follow-up ceiling")
        ceiling = int(raw)
    root = Path(os.environ[_PREFIX + "FOLLOWUP_ARTIFACT_ROOT"])
    if (not root.is_absolute() or not _safe_ancestors(root) or not root.is_dir()
            or root.resolve(strict=True) != root or root.parent == root or any(
                root.is_relative_to(other) or other.is_relative_to(root)
                for other in (preparation_root, report_settings[0]))):
        raise ValueError("distinct owned follow-up root required")
    route = _ReadOnlyRoute() if enabled == "0" else _research_route("FOLLOWUP", model)
    factory = BoundedReportModelFactory(route, model, dict(DEFAULT_LIMITS))
    allowed = _research_guard("FOLLOWUP", account, runtime, factory)
    if not factory.configured() or len(pickle.dumps(factory)) > 65536:
        raise ValueError("invalid managed follow-up model")
    return root, ceiling, factory, allowed


def _managed_native_settings(account, runtime):
    enabled = os.environ.get(_PREFIX + "NATIVE_ENABLED", "0")
    if enabled == "0":
        return None
    if enabled != "1":
        raise ValueError("invalid managed native mode")

    from .native_launch_models import BoundedNativeModelFactory, ManagedLocalNativeBackend

    names = ("PORT", "MODEL", "CEILING_MICROUSD", "MAX_CALLS", "MAX_INPUT_BYTES", "MAX_OUTPUT_TOKENS",
             "MAX_RUN_SECONDS", "TIMEOUT_SECONDS")
    keys = {name: _PREFIX + "NATIVE_" + name for name in names}
    pinned = {key: os.environ.get(key) for key in keys.values()}
    pinned.update({_PREFIX + "NATIVE_ENABLED": "1", _PREFIX + "BUDGET_ACCOUNT_ID": str(account),
                   _PREFIX + "RUNTIME_SHA256": runtime})
    platforms_key = _PREFIX + "NATIVE_PLATFORMS"
    pinned[platforms_key] = os.environ.get(platforms_key)
    platforms = tuple(os.environ.get(platforms_key, "twitter").split(","))

    def number(name):
        value = pinned[keys[name]]
        if value is None or re.fullmatch(r"[1-9][0-9]{0,18}", value) is None:
            raise ValueError("invalid managed native numeric setting")
        return int(value)

    ceiling = number("CEILING_MICROUSD")
    limits = {name.lower(): number(name) for name in
              ("MAX_CALLS", "MAX_INPUT_BYTES", "MAX_OUTPUT_TOKENS", "MAX_RUN_SECONDS")}
    route_key = _PREFIX + "NATIVE_ROUTE"
    route = os.environ.get(route_key, "loopback")
    if route == "loopback":
        backend = ManagedLocalNativeBackend(number("PORT"), pinned[keys["MODEL"]])
    elif route == "deepseek" and pinned[keys["PORT"]] is None:
        from .native_launch_models import ManagedHostedNativeBackend
        from .research_transport import hosted_terms
        name = pinned[keys["MODEL"]]
        try:
            terms = hosted_terms("NATIVE", name)
        except Exception:
            return None
        backend = ManagedHostedNativeBackend(name, terms)
    else:
        raise ValueError("invalid managed native route")
    model = BoundedNativeModelFactory(
        platforms, limits, backend, mode="local" if route == "loopback" else "hosted",
        transport_timeout_seconds=number("TIMEOUT_SECONDS"),
        cooperative_transport=True,
    )

    def authorize():
        if os.environ.get(route_key, "loopback") != route:
            return False
        if route == "deepseek":
            try:
                if hosted_terms("NATIVE", name) != terms:
                    return False
            except Exception:
                return False
        return all(os.environ.get(key) == value for key, value in pinned.items())

    if (ceiling > 2**63 - 1 or not backend.configured() or not model.configured()
            or not authorize() or len(pickle.dumps(model)) > 65536):
        raise ValueError("invalid managed native configuration")
    return dict(model_label=backend.model, limits=limits, model_factory=model, ceiling_microusd=ceiling,
                authorize=authorize)


def _operator_store(settings):
    import psycopg
    from nexaweave_execution.budget import BudgetLedger
    from nexaweave_knowledge.bindings import ScopeBindingStore
    from nexaweave_storage import ProjectStore
    from .managed_postgres import OWNER_KEY, runtime_factory

    if any(key.upper().startswith("PG") for key in os.environ):
        raise ValueError("managed store requires explicit connection settings")
    pg = settings.child_environment
    if pg["KNOWLEDGE_PG_HOST"] not in {"127.0.0.1", "::1"}:
        raise ValueError("managed store requires an owned loopback database")
    database, owner = pg["KNOWLEDGE_PG_DATABASE"], pg["KNOWLEDGE_PG_USER"]
    scope = settings.scope
    if scope["layer"] != "source" or scope["run_id"] is not None or scope["branch_id"] is not None:
        raise ValueError("managed startup requires the bound source scope")
    account_raw = os.environ[_PREFIX + "BUDGET_ACCOUNT_ID"]
    account = UUID(account_raw)
    if account.int == 0 or str(account) != account_raw:
        raise ValueError("invalid managed account identity")

    def connect():
        return psycopg.connect(
            host=pg["KNOWLEDGE_PG_HOST"], port=int(pg["KNOWLEDGE_PG_PORT"]),
            dbname=database, user=owner, password=pg["KNOWLEDGE_PG_PASSWORD"], connect_timeout=3,
            options="-c statement_timeout=5000 -c lock_timeout=2000 -c idle_in_transaction_session_timeout=10000",
        )

    revision = os.environ[_PREFIX + "PROJECT_REVISION"]
    if re.fullmatch(r"[1-9][0-9]{0,18}", revision) is None or int(revision) > 2**63 - 1:
        raise ValueError("invalid managed project revision")
    if OWNER_KEY in os.environ:
        connect = runtime_factory(settings, os.environ[OWNER_KEY], account, int(revision))
    else:
        with connect() as conn:
            authority = conn.execute(
                "SELECT current_database(), session_user, current_user, pg_get_userbyid(datdba) "
                "FROM pg_catalog.pg_database WHERE datname = current_database()"
            ).fetchone()
            if authority != (database, owner, owner, owner):
                raise ValueError("managed database ownership mismatch")
    binding = ScopeBindingStore(connect).resolve(settings.principal, settings.display_graph_id)
    project = ProjectStore(connect).get(settings.principal, UUID(scope["project_id"]))
    if (binding.scope.model_dump(mode="json") != scope
            or str(project.workspace_id) != scope["workspace_id"]
            or str(project.project_id) != scope["project_id"]
            or project.principal != settings.principal or project.revision != int(revision)):
        raise ValueError("managed project or scope mismatch")
    # Resolve ownership independently from admission. A frozen balance
    # still permits authenticated inspection, exports and reconciliation.
    with connect() as conn:
        account_binding = BudgetLedger._account(conn, settings.principal, account)
    if account_binding[2] != project.project_id:
        raise ValueError("managed budget account ownership mismatch")
    return connect, account


def _native_bridge(loop, temporal, recovery=None):
    methods = {"start": temporal.start, "local_status": temporal.local_status, "cancel": temporal.cancel}
    # This is a pinned lookup of the existing execution, never another Start.
    for name in ("recover", "retry_cleanup"):
        if callable(getattr(temporal, name, None)):
            methods[name] = getattr(temporal, name)

    def call(method, request, reference):
        operation = methods[method]
        if method == "start" and recovery is not None and not recovery.admitting():
            raise RuntimeError("managed admission closed")
        args = (request, reference) if method == "cancel" else (request,)
        # The listener runs on its own threads. A timeout leaves the workflow
        # outcome to durable authority, with no cancellation or redispatch.
        future = asyncio.run_coroutine_threadsafe(operation(*args), loop)
        if recovery is not None:
            recovery.track(future)
        return future.result(timeout=12)

    return call


def _interrupt_http(connection):
    try:
        connection.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


async def _serve(app, host, port, *, recovery=None):
    import io
    from threading import Event
    from time import monotonic
    from werkzeug.serving import WSGIRequestHandler, make_server
    from .managed_recovery import ManagedRecovery

    recovery = recovery or ManagedRecovery()
    sockets = set()
    sockets_lock = Lock()
    closing = Event()

    class ManagedReader(io.RawIOBase):
        def __init__(self, connection, idle_timeout):
            self.connection = connection
            self.idle_timeout = idle_timeout

        def readable(self):
            return True

        def readinto(self, buffer):
            connection = self.connection
            previous_timeout = connection.gettimeout()
            deadline = monotonic() + self.idle_timeout
            try:
                while True:
                    if closing.is_set():
                        raise ConnectionAbortedError("Managed HTTP reader is closing")
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise socket.timeout("timed out")
                    connection.settimeout(min(0.1, remaining))
                    try:
                        size = connection.recv_into(buffer)
                    except socket.timeout:
                        continue
                    except OSError:
                        if closing.is_set():
                            raise ConnectionAbortedError("Managed HTTP reader is closing") from None
                        raise
                    if closing.is_set():
                        raise ConnectionAbortedError("Managed HTTP reader is closing")
                    return size
            finally:
                connection.settimeout(previous_timeout)

    class ManagedRequestHandler(WSGIRequestHandler):
        timeout = 15.0

        def setup(self):
            with sockets_lock:
                if closing.is_set():
                    _interrupt_http(self.request)
                else:
                    sockets.add(self.request)
            try:
                super().setup()
                self.rfile.close()
                self.rfile = io.BufferedReader(ManagedReader(self.connection, self.timeout))
            except BaseException:
                with sockets_lock:
                    sockets.discard(self.request)
                raise

        def finish(self):
            try:
                super().finish()
            finally:
                with sockets_lock:
                    sockets.discard(self.request)

    loop = asyncio.get_running_loop()
    stop = loop.create_future()

    def request_stop(*_):
        loop.call_soon_threadsafe(set_stop)

    def set_stop():
        if not stop.done():
            recovery.begin()
            stop.set_result(None)

    previous_term = signal.signal(signal.SIGTERM, request_stop)
    try:
        server = make_server(host, port, recovery.listener(app), threaded=True, request_handler=ManagedRequestHandler)
        # Wait for admitted request threads while the Temporal loop remains open.
        server.daemon_threads = False
        serving = asyncio.create_task(asyncio.to_thread(server.serve_forever))
        try:
            await asyncio.wait((serving, stop), return_when=asyncio.FIRST_COMPLETED)
        finally:
            primary = sys.exc_info()[1]
            recovery.begin()
            # Stop admission before interrupting accepted socket I/O. A handler
            # whose setup races shutdown gets the same closed admission state.
            with sockets_lock:
                closing.set()
                accepted = tuple(sockets)
            for connection in accepted:
                _interrupt_http(connection)
            try:
                async with asyncio.timeout(recovery.remaining()):
                    try:
                        await asyncio.to_thread(server.shutdown)
                        await serving
                    finally:
                        await asyncio.to_thread(server.server_close)
                    with sockets_lock:
                        if sockets or server.socket.fileno() != -1:
                            raise RuntimeError("managed HTTP cleanup pending")
                    await recovery.late_replies()
            except BaseException:
                if primary is None:
                    raise
                primary.add_note("managed HTTP cleanup pending")
    finally:
        signal.signal(signal.SIGTERM, previous_term)


async def _run_workers(config_class, settings, host, port, connect, account, root, runtime, temporal_config,
                       report_settings, *, native_settings=None):
    from temporalio.client import Client
    from nexaweave_execution.temporal_native_host import TemporalNativeHost
    from nexaweave_execution.temporal_preparation_host import TemporalPreparationHost
    from .. import create_app
    from .durable_native_launch_host import DurableNativeLaunchHost
    from .durable_preparation_host import DurablePreparationHost
    from .knowledge_preparation_facade import KnowledgePreparationFacade
    from .native_launch_facade import NativeLaunchFacade
    from .managed_recovery import ManagedRecovery

    recovery = ManagedRecovery()
    prep_options = _managed_preparation_settings(account, runtime, recovery) or {}
    followup_settings = _managed_followup_settings(account, runtime, root, report_settings)
    native_options = dict(native_settings or {})
    if native_options:
        native_options["authorize"] = recovery.guard(native_options["authorize"])
    reader = KnowledgeReadFacade(settings)
    preparation = DurablePreparationHost(
        settings=settings, connection_factory=connect, read_facade=reader, artifact_root=root,
        account_id=account, **prep_options,
    )
    launch = DurableNativeLaunchHost(
        preparation_host=preparation, connection_factory=connect, runtime_sha256=runtime,
        account_id=account, **native_options,
    )
    address, namespace, queue = temporal_config
    report_facade = followup_facade = None
    async with recovery.workers(AsyncExitStack()) as workers:
        from .run_activity import managed_activity
        observations = workers.enter_context(managed_activity(
            launch, settings, report_settings[3] if report_settings is not None else None))
        async def drain_native(_exc_type, primary_error, _traceback):
            try:
                await recovery.drain_native(native_worker)
            except BaseException:
                if primary_error is None:
                    raise
                primary_error.add_note("managed native owner drain failed")

        async with asyncio.timeout(15):
            client = await Client.connect(address, namespace=namespace)
            prep_worker = TemporalPreparationHost(
                client=client, task_queue=queue + "-preparation", trusted_host=preparation,
                allow_dispatch=prep_options.get("authorize"),
            )
            native_worker = TemporalNativeHost(
                client=client, task_queue=queue + "-native", trusted_principal=settings.principal,
                supervisor_factory=recovery.supervisor_factory(launch.supervisor_factory),
                max_retained=1, max_concurrent_activities=1, allow_dispatch=native_options.get("authorize"),
            )
            loop = asyncio.get_running_loop()
            preparation.scheduler = prep_worker.scheduler_for(loop)
            launch.attach_temporal(native_worker, _native_bridge(loop, native_worker, recovery))
            await workers.enter_async_context(prep_worker.worker())
            await workers.enter_async_context(native_worker.worker())
            workers.push_async_exit(drain_native)
            if report_settings is not None:
                from nexaweave_execution.temporal_report import TemporalReportHost
                from .connected_report_facade import ConnectedReportFacade
                from .durable_report_host import DurableReportHost

                report_root, ceiling, model, events = report_settings
                report_allowed = recovery.guard(_research_guard("REPORT", account, runtime, model))
                reports = DurableReportHost(
                    settings, connect, reader, launch, report_root, account_id=account,
                    ceiling_microusd=ceiling, authorize=report_allowed, model_factory=model,
                    model_label=model.model_name, limits=model.limits, event_runtime=events,
                )
                report_worker = TemporalReportHost(
                    client=client, task_queue=queue + "-report", trusted_host=reports,
                    allow_dispatch=report_allowed,
                )
                reports.scheduler = report_worker.scheduler_for(loop)
                await workers.enter_async_context(report_worker.worker())
                report_facade = ConnectedReportFacade(settings, host=reports)
                if followup_settings is not None:
                    from nexaweave_execution.temporal_followup import TemporalFollowupHost
                    from .connected_followup_facade import ConnectedFollowupFacade
                    from .durable_followup_host import DurableFollowupHost

                    turn_root, turn_ceiling, turn_model, allowed = followup_settings
                    turn_allowed = recovery.guard(lambda: report_allowed() and allowed())
                    turns = DurableFollowupHost(
                        settings, connect, reports, turn_root, account_id=account, authorize=turn_allowed,
                        ceiling_microusd=turn_ceiling, model_factory=turn_model,
                        model_label=turn_model.model_name, limits=turn_model.limits,
                    )
                    turn_worker = TemporalFollowupHost(
                        client=client, task_queue=queue + "-followup", trusted_host=turns,
                        allow_dispatch=turn_allowed,
                    )
                    turns.scheduler = turn_worker.scheduler_for(loop)
                    await workers.enter_async_context(turn_worker.worker())
                    followup_facade = ConnectedFollowupFacade(settings, host=turns)

        app = create_app(
            config_class, read_facade=reader,
            preparation_facade=KnowledgePreparationFacade(settings, host=preparation),
            native_launch_facade=NativeLaunchFacade(settings, host=launch),
            native_observations_facade=observations,
            connected_report_facade=report_facade,
            connected_followup_facade=followup_facade,
        )
        # Report and native authorization are independent of preparation dispatch.
        await _serve(app, host, port, recovery=recovery)


def run_managed(*, config_class, host, port):
    if host not in {"127.0.0.1", "::1"} or type(port) is not int or not 0 <= port <= 65535 or config_class.DEBUG:
        raise ValueError("invalid managed listener settings")
    settings = ReadHostSettings.from_config(config_class)
    _verify_local_neo4j(settings)
    # Only the application host requires the read grant. The separately
    # installed transfer service also uses the loopback URI validator.
    restricted_graph(settings.child_environment)
    _verify_installed_overlay()
    # Only import the execution profile after authenticating the installed overlay.
    from nexaweave_execution.native_isolation import restrict_imports
    restrict_imports(managed_host=True)
    _verify_knowledge_child(settings)
    temporal_config = _bounded_temporal_settings()
    runtime = _sha_setting("RUNTIME_SHA256")
    root = Path(os.environ["KNOWLEDGE_PREPARATION_ARTIFACT_ROOT"])
    if not root.is_absolute() or root.resolve(strict=True) != root or not root.is_dir() or root.parent == root:
        raise ValueError("owned preparation artifact root required")
    connect, account = _operator_store(settings)
    if _PREFIX + "PG_OWNER" in os.environ:
        settings = replace(settings, managed_connect=connect)
    report_settings = _managed_report_settings(settings, root, runtime)
    native_settings = _managed_native_settings(account, runtime)
    try:
        asyncio.run(_run_workers(config_class, settings, host, port, connect, account, root, runtime,
                                 temporal_config, report_settings,
                                 **({"native_settings": native_settings} if native_settings is not None else {})))
    except KeyboardInterrupt:
        pass
