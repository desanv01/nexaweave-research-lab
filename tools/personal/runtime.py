"""One verified Windows installation, one bound project and one owned process tree."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import ctypes
import http.client
import json
import math
import os
from pathlib import Path
import re
import runpy
import secrets
import signal
import socket
import sqlite3
import struct
import subprocess
import sys
import threading
import time
from uuid import uuid4

if __package__:
    from . import progress
    from .recovery import clean, record, require, sha

_HOST = "127.0.0.1"
_FLASH = "deepseek-flash"
_EMBEDDING = "qwen3-embedding-0.6b-q8"


def _key():
    return secrets.token_hex(32)


def _private_env(scratch):
    result = dict(HOME=str(scratch), USERPROFILE=str(scratch), TMP=str(scratch), TEMP=str(scratch),
                  TMPDIR=str(scratch), LOCALAPPDATA=str(scratch), APPDATA=str(scratch),
                  XDG_CONFIG_HOME=str(scratch), TEMPORAL_CLI_DISABLE_UPDATE_CHECK='true',
                  NO_PROXY='*', GOMAXPROCS='3', PYTHON_DOTENV_DISABLED="1", FLASK_SKIP_DOTENV="1",
                  GRAPHITI_TELEMETRY_ENABLED="false", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                  HF_HUB_DISABLE_TELEMETRY="1", TOKENIZERS_PARALLELISM="false")
    if os.name == "nt":
        system = os.environ["SystemRoot"]
        result.update(SystemRoot=system, WINDIR=system, PATH=str(Path(system) / "System32"))
    return result


def _local_file(path):
    path = clean(path)
    require(path.is_file() and path.stat().st_nlink == 1, "untrusted_runtime_file")
    return path


def _load(path):
    require(_local_file(path).stat().st_size <= 16384, "oversized_runtime_file")
    return json.loads(path.read_bytes())


def _credential(path):
    # Accept one reviewed dotenv assignment. Never source the operator's environment.
    path = Path(path)
    if path.stat().st_size > 16384 or path.stat().st_nlink != 1 or path.resolve(strict=True) != path:
        raise ValueError("invalid_credential")
    values = re.findall(r"(?m)^[ \t]*DEEPSEEK_API_KEY[ \t]*=[ \t]*(['\"]?)([A-Za-z0-9_-]{16,256})\1[ \t]*$",
                        path.read_text("utf-8-sig"))
    if len(values) != 1:
        raise ValueError("invalid_credential")
    return values[0][1]


def personal_windows(account, price):
    """Private build, scoped to the reviewed trial. No client-selected limits."""
    from hashlib import sha256
    if sha256(account.encode("ascii")).hexdigest() != "fba30d1a7c7b35efbb068b40d0c668f99d3ea6a034230e9b455be8725c62e5f5":
        return {}

    def reserve(count, wire, output, factor):
        # Include maximum serialization overhead per message and tool entry,
        # output tokens and per-request rounding. Keep protocol guards intact.
        input_cost = (wire * factor + 256) * price["input_per_million"]
        output_cost = output * price["output_per_million"]
        return str(count * ((input_cost + output_cost + 999999) // 1000000 + price.get("per_item", 0)))

    # Ingestion reserves an initial request and grows atomically as needed.
    # All fixed-shape jobs cover their full server-side transport bounds.
    return {
        "KNOWLEDGE_INGESTION_CEILING_MICROUSD": reserve(1, 65536, 4096, 1),
        "NEXAWEAVE_MANAGED_PREPARATION_CEILING_MICROUSD": reserve(304, 262144 + 4096, 4096, 2),
        "NEXAWEAVE_MANAGED_NATIVE_CEILING_MICROUSD": reserve(32, 65536, 1024, 3),
        "NEXAWEAVE_MANAGED_REPORT_CEILING_MICROUSD": reserve(64, 262144, 4096, 2),
        "NEXAWEAVE_MANAGED_FOLLOWUP_CEILING_MICROUSD": reserve(8, 1048576, 4096, 2),
    }


def _hosted(assets):
    # A key is never authority. Missing or expired dispatch terms preserve
    # local reading, including the report and follow-up history hosts.
    require(assets["profile"] in {"confined", "hosted"}, "profile")
    if assets["profile"] != "hosted" or not assets.get("flash_file") or not assets.get("flash_policy"):
        return {}
    policy = assets["flash_policy"]
    expiry = policy["expires_utc"]
    require(type(expiry) is int and len(str(expiry)) == 10, "expiry")
    if expiry <= time.time():
        return {}
    try:
        path = _local_file(assets["flash_file"])
        _credential(path)
    except (ValueError, OSError):
        return {}
    price, ceiling = policy["price"], policy["ceiling_microusd"]
    require(set(price) <= {"model", "provider", "revision", "input_per_million", "output_per_million",
                           "cached_per_million", "per_item"}
            and price["model"] == _FLASH and price["provider"] == "deepseek"
            and re.fullmatch("[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}", price["revision"])
            and type(ceiling) is int and 1 <= ceiling < 2**63, "flash_policy")
    for name, minimum in (("input_per_million", 300000), ("output_per_million", 1200000),
                          ("cached_per_million", 6000), ("per_item", 0)):
        if name == "cached_per_million" and price.get(name) is None:
            continue
        value = price.get(name, 0)
        require(type(value) is int and minimum <= value < 2**63, "flash_tariff")
    platforms = assets.get("platforms", "twitter,reddit")
    require(platforms in ("twitter", "reddit", "twitter,reddit"), "platforms")
    result = dict(NEXAWEAVE_HOSTED_ALLOWED="1", NEXAWEAVE_HOSTED_EXPIRES_UTC=str(expiry),
                  NEXAWEAVE_PRICE_GENERATION=json.dumps(price, sort_keys=True),
                  NEXAWEAVE_DEEPSEEK_KEY_FILE=str(path),
                  KNOWLEDGE_INGESTION_CEILING_MICROUSD=str(ceiling),
                  KNOWLEDGE_MODEL_CALLS_AUTHORIZED="true", KNOWLEDGE_OPERATING_PROFILE="hybrid",
                  KNOWLEDGE_LLM_BASE_URL="https://api.deepseek.com", KNOWLEDGE_LLM_MODEL=_FLASH,
                  KNOWLEDGE_LOCAL_EMBEDDING="true", KNOWLEDGE_EMBEDDING_API_KEY="local",
                  KNOWLEDGE_LLM_API_KEY="graph-service-only",
                  NEXAWEAVE_MANAGED_NATIVE_PLATFORMS=platforms,
                  NEXAWEAVE_MANAGED_NATIVE_MAX_CALLS="32", NEXAWEAVE_MANAGED_NATIVE_MAX_INPUT_BYTES="65536",
                  NEXAWEAVE_MANAGED_NATIVE_MAX_OUTPUT_TOKENS="1024",
                  NEXAWEAVE_MANAGED_NATIVE_MAX_RUN_SECONDS="600", NEXAWEAVE_MANAGED_NATIVE_TIMEOUT_SECONDS="15")
    for role in ("PREPARATION", "NATIVE", "REPORT", "FOLLOWUP"):
        prefix = "NEXAWEAVE_MANAGED_" + role + "_"
        result.update({prefix + "ENABLED": "1", prefix + "ROUTE": "deepseek", prefix + "MODEL": _FLASH,
                       prefix + "CEILING_MICROUSD": str(ceiling)})
    return result


def _ports(count):
    listeners = []
    try:
        for _ in range(count):
            sock = socket.socket()
            listeners.append(sock)
            sock.bind((_HOST, 0))
        return [sock.getsockname()[1] for sock in listeners]
    finally:
        for sock in listeners:
            sock.close()


def _listeners():
    count = ctypes.c_uint32()
    table = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    args = (ctypes.byref(count), False, socket.AF_INET, 3, 0)  # TCP_TABLE_OWNER_PID_LISTENER
    require(table(None, *args) == 122 and count.value <= 16 * 1024**2, "listener_inventory")
    for _ in range(3):
        require(4 <= count.value <= 16 * 1024**2, "listener_inventory")
        buffer = ctypes.create_string_buffer(count.value)
        code = table(buffer, *args)
        if code != 122:
            break
    require(code == 0, "listener_inventory")
    rows = []
    for i in range(struct.unpack_from("<I", buffer)[0]):
        _, address, local_port, _, _, pid = struct.unpack_from("<6I", buffer, 4 + i * 24)
        if address in (0, 0x0100007f):
            rows.append((socket.ntohs(local_port & 0xffff), address, pid))
    return rows


def _listener(owner, port):
    # Reject ambiguous listeners before handing a bearer to a venv child.
    found = [(address, pid) for number, address, pid in _listeners() if number == port]
    if not found:
        return False
    require(len(found) == 1 and found[0][0] == 0x0100007f
            and found[0][1] in owner.job._process_ids(time.monotonic() + 3), "listener_owner")
    return True


def _process_birth(pid, *, job=None):
    """Pin one process for both job membership and birth time. Never signal it."""
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000 | 0x100000, False, pid)  # query limited + synchronize
    if not handle:
        require(ctypes.get_last_error() == 87, "process_inventory")  # invalid PID
        if job is not None:
            require(pid not in job._process_ids(time.monotonic() + 3), "process_inventory")
        return None
    try:
        if job is not None:
            require(job.handle, "process_inventory")
            member = wintypes.BOOL()
            require(kernel.IsProcessInJob(handle, job.handle, ctypes.byref(member)), "process_inventory")
            if not member.value:
                # The job's snapshot can race an exit and PID reuse. Keep
                # this handle pinned until the job confirms the PID is gone.
                require(pid not in job._process_ids(time.monotonic() + 3), "process_inventory")
                return None
        times = [wintypes.FILETIME() for _ in range(4)]
        require(kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)), "process_inventory")
        status = kernel.WaitForSingleObject(handle, 0)
        require(status in (0, 258), "process_inventory")
        if status == 0:
            return None
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    finally:
        kernel.CloseHandle(handle)


def confirm_children(rows):
    """A recycled PID is unrelated. A matching process may outlive its listener."""
    require(type(rows) is list and len(rows) <= 256, "process_inventory")
    for row in rows:
        require(type(row) is list and len(row) == 2
                and type(row[0]) is int and 0 < row[0] <= 0xffffffff
                and type(row[1]) is int and 0 < row[1] < 2**64, "process_inventory")
        require(_process_birth(row[0]) != row[1], "child_running")


def confirm_released(ports):
    # A replacement listener can delay reconciliation. Never signal its PID.
    if not ports:
        return
    deadline = time.monotonic() + 5
    while any(port in ports for port, _, _ in _listeners()):
        require(time.monotonic() < deadline, "listener_busy")
        time.sleep(.2)


def _http(port, path, *, token=None, payload=None, status=200, revision=None, timeout=40, owner=None):
    headers = {"Authorization": "Bearer " + token} if token else {}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    if revision:
        headers["X-Project-Revision"] = revision
    connection = http.client.HTTPConnection(_HOST, port, timeout=timeout)
    try:
        if owner is not None:
            connection.connect()
            require(owner.process.poll() is None and _listener(owner, port), "listener_owner")
            # Do not reconnect implicitly to another process with these headers.
            connection.auto_open = False
        connection.request("GET" if payload is None else "POST", path,
                           None if payload is None else json.dumps(payload), headers)
        reply = connection.getresponse()
        require(status is None or reply.status == status, "readiness_" + path.split("/")[2 if path.startswith("/api/") else 1]
                + "_" + str(reply.status))
        body = reply.read(8 * 1024**2 + 1)
        require(len(body) <= 8 * 1024**2, "oversized_readiness")
        if status is None:
            return reply.status, reply.getheader("X-Project-Revision"), json.loads(body)
        return json.loads(body)
    finally:
        connection.close()


def _project_reads(read, library, display, revision):
    """Independent read-only checks after binding. Join every listener before teardown."""
    checks = (("library", library, None), ("graph", "/api/graph/data/" + display, None),
              ("catalog", "/api/transfer/catalog/" + display, {}))
    trace = progress.current()

    def check(kind, path, payload):
        require(read(path, payload=payload, revision=revision)["success"] is True, "readiness")
        if trace:
            trace.emit("authorized_reads", kind)

    with ThreadPoolExecutor(max_workers=len(checks), thread_name_prefix="readiness") as pool:
        futures = [pool.submit(check, *options) for options in checks]
        for future in futures:
            future.result()


def _allowance(read, display, revision, revalidate):
    """One bounded retry of an authorized read. Never retry admissions or sends."""
    path = "/api/operations/" + display + "/allowance"
    deadline = time.monotonic() + 30
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        require(remaining > 0, "transport_timeout")
        try:
            status, delivered, body = read(path, payload={}, revision=revision, status=None,
                                           timeout=min(12, remaining))
        except (OSError, http.client.HTTPException) as exc:
            reason = "transport_timeout" if isinstance(exc, TimeoutError) else "transport_unavailable"
        else:
            require(isinstance(body, dict), "allowance_invalid")
            code = body.get("error", {}).get("code") if isinstance(body.get("error"), dict) else None
            require(status not in (401, 403, 404, 410), "access_denied_project")
            if (status, code, delivered) == (503, "evidence_unavailable", None):
                reason = "evidence_unavailable"
            else:
                require(delivered == revision, "binding_changed")
                if status == 200:
                    data = body.get("data")
                    require(body.get("success") is True and isinstance(data, dict)
                            and data.get("currency") == "USD" and isinstance(data.get("operations"), list)
                            and all(isinstance(data.get(k), str) and re.fullmatch("[0-9]+", data[k])
                                    for k in ("accounted", "reserved", "uncertain")), "allowance_invalid")
                    return True
                require(body.get("success") is False, "allowance_invalid")
                # A disputed charge blocks dispatch. An independently authenticated
                # project can still be opened with generation disabled.
                if (status, code) in ((503, "unavailable"), (409, "conflict")):
                    progress.event("allowance", "limited", reason="ledger_unavailable")
                    return False
                require((status, code) == (409, "busy"), "allowance_invalid")
                reason = "busy"
        if attempt:
            if reason == "busy":
                progress.event("allowance", "limited", reason=reason)
                return False
            raise ValueError(reason)
        progress.event("allowance", "retry", reason=reason)
        time.sleep(.5)
        remaining = deadline - time.monotonic()
        require(remaining > 0, "transport_timeout")
        revalidate(timeout=min(10, remaining))


def _wait_parent():
    # A synchronous CRT read holds a descriptor lock during native DLL
    # initialization on Windows. Poll the private pipe for EOF instead.
    if os.name != "nt":
        os.read(sys.stdin.fileno(), 1)
        return
    import msvcrt
    pipe = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdin.fileno()))
    peek = ctypes.WinDLL("kernel32", use_last_error=True).PeekNamedPipe
    size = ctypes.c_uint32()
    while peek(pipe, None, 0, None, ctypes.byref(size), None) and not size.value:
        time.sleep(.15)


def _with_census(service):
    """Extend the personal graph service with a read-only playback check."""
    def handle(role, operation, raw):
        if operation != "activity_census":
            return service(role, operation, raw)
        if role != "observe":
            raise ValueError("operation denied")
        # The existing authenticated read verifies the launch, owner, scope,
        # terminal receipt and every expected node and incident relationship.
        reply = json.loads(service(role, "activity_verify_complete", raw))
        nodes, edges = _group_counts(service.settings, reply)
        service.authorize()
        return json.dumps(dict(reply, nodes=nodes, edges=edges), sort_keys=True,
                          separators=(",", ":")).encode("ascii")
    return handle


def _group_counts(settings, reply):
    # A separate census also detects disconnected extras. The client cannot
    # choose a graph ID, query, connection or principal.
    from uuid import UUID
    from neo4j import GraphDatabase
    from nexaweave_execution import activity_journal as journal
    from nexaweave_execution.native_launch_store import NativeLaunchStore
    row = NativeLaunchStore(settings.connection).get(
        settings.principal, UUID(reply["run_id"]), reply["launch_sha256"])
    with journal._transaction(settings.connection, snapshot=True) as conn:
        origin = journal._authority(conn, row.request, settings.scope.model_dump(mode="json"))
        group = origin.scope.group_id
    with GraphDatabase.driver(settings.neo4j_uri, auth=(settings.neo4j_user, settings.neo4j_password),
                              connection_timeout=3, connection_acquisition_timeout=5,
                              max_transaction_retry_time=0) as driver:
        with driver.session(default_access_mode="READ") as session:
            with session.begin_transaction(timeout=15) as tx:
                nodes = tx.run("MATCH (n {group_id:$group}) RETURN count(n) AS n",
                               group=group).single(strict=True)["n"]
                edges = tx.run("MATCH (a)-[r]->(b) WHERE a.group_id=$group OR b.group_id=$group "
                               "OR r.group_id=$group RETURN count(r) AS n",
                               group=group).single(strict=True)["n"]
                return nodes, edges


def _bind_checkpoint_readers(backend):
    """Load the same inert checkpoint readers used by the launch host.

    The isolated graph interpreter only has the knowledge wheel. A child
    census also verifies its producer's files in ActivityJournal._prefix.
    Use the installed source directory, never a project or request path.
    """
    root = Path(backend).resolve(strict=True)
    sys.path.insert(0, str(root))
    try:
        from app.services import native_paired_checkpoint_bundle, native_twitter_restore
        for module in (native_paired_checkpoint_bundle, native_twitter_restore):
            if Path(module.__file__).resolve(strict=True).parent != root / "app" / "services":
                raise ValueError("unexpected_checkpoint_reader")
    finally:
        sys.path.pop(0)


def _child(role, backend, port):
    # EOF is a private control channel. Use the existing managed SIGTERM
    # handler (thread-safe loop notification) and graph broker stop event.
    stop = threading.Event()

    def watch():
        _wait_parent()
        stop.set()
        if role == "backend":
            while not callable(handler := signal.getsignal(signal.SIGTERM)):
                time.sleep(.05)
            handler(signal.SIGTERM, None)

    threading.Thread(target=watch, daemon=True).start()
    if role == "backend":
        sys.argv = [str(Path(backend) / "run.py"), "--managed-research-local"]
        runpy.run_path(sys.argv[0], run_name="__main__")
        return
    from nexaweave_knowledge import graph_channel
    if role == "graph":
        _bind_checkpoint_readers(backend)
        serve = graph_channel.serve
        graph_channel.serve = lambda port, keys, handler: serve(port, keys, _with_census(handler), stop=stop)
        if "NEXAWEAVE_GRAPH_INGEST_KEY" in os.environ:
            os.environ["KNOWLEDGE_LLM_API_KEY"] = _credential(os.environ["NEXAWEAVE_DEEPSEEK_KEY_FILE"])
        sys.argv = ["graph_service", "research_local", port]
        from nexaweave_knowledge import graph_service
        raise SystemExit(graph_service.main())
    if role != "transfer":
        raise ValueError("unexpected_service")
    from functools import partial
    graph_channel.serve = partial(graph_channel.serve, stop=stop)
    sys.argv = ["transfer_service"]
    sys.path.insert(0, backend)
    from app.services import transfer_service
    transfer_service.main()


class Runtime:
    """The caller verifies the app and holds the exclusive generation lock."""

    def __init__(self, generation: Path, app: Path, assets: dict, stores: dict):
        self.generation = clean(generation)
        self.app, self.assets, self.stores = clean(app), assets, stores
        self.data = clean(generation / "data")
        self.secret = clean(generation / "private" / "runtime.json")
        self.binding = clean(self.data / "binding.json")
        self.scratch = clean(generation / "scratch")
        self.backend = app / "env/backend/Scripts/python.exe"
        self.knowledge = app / "env/knowledge/Scripts/python.exe"
        self.children = []
        self.cleanup_failures = []
        self.reserve_ports = lambda ports: None
        self.track_children = None
        self.env = _private_env(self.scratch)

    def _pg(self, *, privileged=False):
        values = {key: str(self.stores["KNOWLEDGE_PG_" + key]) for key in ("HOST", "PORT", "DATABASE")}
        if privileged:
            return dict(values, USER=self.stores["KNOWLEDGE_PG_USER"], PASSWORD=self.stores["KNOWLEDGE_PG_PASSWORD"])
        return dict(values, USER="nwruntime", PASSWORD=_load(self.secret)["password"])

    def _helper(self, action, identity, **options):
        request = dict(action=action, identity=identity, pg=self._pg(privileged=action == "provision"), **options)
        self.scratch.mkdir(parents=True, exist_ok=True)
        result = subprocess.run([self.knowledge, "-IB", Path(__file__).with_name("provision.py")],
                                env=self.env, cwd=self.scratch, input=json.dumps(request).encode(),
                                capture_output=True, timeout=240)
        if result.returncode:
            try:
                reason = json.loads(result.stdout)
                if re.fullmatch("[A-Za-z0-9_]{1,80}", reason["error"]) and type(reason["line"]) is int:
                    raise RuntimeError(f"{action}_{reason['error']}_{reason['line']}")
            except (ValueError, KeyError, TypeError):
                pass
            raise RuntimeError(action + "_failed")
        return json.loads(result.stdout)

    def provision(self):
        require(not self.children and not self.cleanup_failures, "runtime_active")
        self.data.mkdir(exist_ok=True)
        self.secret.parent.mkdir(exist_ok=True)
        new = not self.binding.exists()
        if new:
            identity = {key: str(uuid4()) for key in ("workspace", "project", "graph", "account")}
            identity["principal"] = "owner_" + uuid4().hex
        else:
            identity = _load(self.binding)
        password = _key()
        result = self._helper("provision", identity, initialize=new, password=password,
                              allowance=self.assets.get("allowance_microusd", 1_000_000),
                              grants=str(self.app / "tools/release/runtime-grants.sql"))
        if new:
            record(self.binding, dict(identity, grant_revision=result["grant_revision"]))
        record(self.secret, {"password": password})
        return result

    def _begin_launch(self, role, args, env, port):
        owner = self.owner_type()
        options = {}
        if role == "temporal":
            # CTRL_BREAK must work from a windowed desktop launcher too. The
            # private console has no shared process group or visible window.
            startup = subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = subprocess.SW_HIDE
            options.update(creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=startup)
        try:
            proc = owner.start(subprocess.Popen, args, env={**self.env, **env}, cwd=self.scratch,
                               stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options)
        except BaseException as error:
            if getattr(error, "outcome_unknown", False) or getattr(error, "cleanup_stage", None):
                self.cleanup_failures.append(role)
            raise
        self.children.append((role, owner, port))
        if self.track_children:
            self.track_children(owner.job, [proc.pid])
        progress.event(role, "owned", pid=proc.pid, port=port)
        return role, owner, proc, port, time.monotonic() + 120

    def _await_listeners(self, *children):
        ready = set()
        while True:
            for role, owner, proc, port, end in children:
                require(proc.poll() is None, role + "_exited")
                if role in ready:
                    continue
                if time.monotonic() >= end:
                    raise RuntimeError(role + "_not_listening")
                if _listener(owner, port):
                    ready.add(role)
            if len(ready) == len(children):
                break
            time.sleep(.2)
        # Never let durable journaling for one broker consume the other's
        # readiness budget. Both process roots are owned before this wait.
        if self.track_children:
            for role, owner, proc, port, end in children:
                self.track_children(owner.job, owner.job._process_ids(time.monotonic() + 3))

    def _spawn(self, role, args, env, port):
        self._await_listeners(self._begin_launch(role, args, env, port))

    def _services(self, graph, transfer, backend):
        # Graph and transfer are independent loopback brokers. Overlap their
        # interpreter imports only. One thread still owns the journal, process
        # handles and reverse shutdown order, even if the second launch fails.
        def begin(name, settings):
            port, env = settings
            binary = self.knowledge if name == "graph" else self.backend
            args = [binary, "-IB", Path(__file__).resolve(), name, self.app / "backend", str(port)]
            with progress.stage("launch_" + name):
                return self._begin_launch(name, args, env, port)

        graph_child = begin("graph", graph)
        transfer_child = begin("transfer", transfer)
        with progress.stage("brokers"):
            self._await_listeners(graph_child, transfer_child)
        backend_child = begin("backend", backend)
        with progress.stage("backend"):
            self._await_listeners(backend_child)

    def _temporal(self, port, http, metrics):
        source = _local_file(self.assets["temporal"])
        # Run the pinned CLI from the owner's private generation, including
        # when the supplied download directory has a different integrity level.
        cli = clean(self.secret.parent / "temporal.exe")
        if not cli.exists():
            import shutil
            with source.open("rb") as incoming, cli.open("xb") as output:
                shutil.copyfileobj(incoming, output)
        require(sha(_local_file(cli)) == sha(source), "temporal_mismatch")
        for suffix in ("", "-journal", "-wal", "-shm"):
            path = clean(self.data / ("temporal.db" + suffix))
            if path.exists():
                _local_file(path)
        version = subprocess.run([cli, "--version"], env=self.env, cwd=self.scratch,
                                 capture_output=True, timeout=15, check=True)
        require(re.search(rb"\b1\.11\.0\b", version.stdout), "temporal_version")
        self._spawn("temporal", [sys.executable, "-IB", Path(__file__).resolve(), "temporal", cli, "server", "start-dev", "--headless", "--ip", _HOST,
                                "--port", str(port), "--http-port", str(http), "--metrics-port", str(metrics),
                                "--db-filename", self.data / "temporal.db"], {}, port)
        address = f"{_HOST}:{port}"
        for _ in range(40):
            response = subprocess.run([cli, "operator", "cluster", "health", "--address", address,
                                       "--command-timeout", "2s"], env=self.env, cwd=self.scratch,
                                      capture_output=True, timeout=8)
            if response.returncode == 0:
                return address
            time.sleep(.5)
        raise RuntimeError("temporal_health")

    def _embed(self, port):
        self._spawn("embedding", [_local_file(self.assets["embedding"]), "-m", _local_file(self.assets["weights"]),
                                 "--offline", "--host", _HOST, "--port", str(port), "--alias", _EMBEDDING,
                                 "--embedding", "--pooling", "last", "--n-gpu-layers", "0", "--threads", "4",
                                 "--ctx-size", "2048", "--parallel", "1", "--no-webui", "--log-disable",
                                 "--batch-size", "2048", "--ubatch-size", "2048"], {}, port)
        for _ in range(120):
            try:
                if _http(port, "/health").get("status") == "ok":
                    break
            except (ValueError, OSError):
                pass
            time.sleep(.5)
        else:
            raise RuntimeError("embedding_health")
        result = _http(port, "/v1/embeddings", payload=dict(input=["Library seats"], model=_EMBEDDING,
                                                            encoding_format="float"))
        vector = result["data"][0]["embedding"]
        require(result.get("model", _EMBEDDING) == _EMBEDDING and len(vector) == 1024
                and all(type(x) in (int, float) and math.isfinite(x) for x in vector)
                and any(vector), "embedding_probe")
        return f"http://{_HOST}:{port}/v1"

    def _settings(self, identity, state, *, backend, graph, transfer, address, embedding):
        bootstrap = self.knowledge.parent.parent / "Lib/site-packages/nexaweave_knowledge/read_bootstrap.py"
        overlay = self.backend.parent.parent / "Lib/site-packages/nexaweave_knowledge-0.1.0.dist-info/RECORD"
        overlay_sha = runtime_sha = sha(overlay)
        if clean(self.generation / "launch-record.json").exists():
            import hashlib
            from .recovery import runtime_record
            runtime_sha = hashlib.sha256(runtime_record(self.generation, self.app).encode()).hexdigest()
        preparation, reports, turns = (clean(self.data / name) for name in ("preparation", "reports", "followups"))
        for path in (preparation, reports, turns):
            path.mkdir(exist_ok=True)
        pg = {"KNOWLEDGE_PG_" + key: value for key, value in self._pg().items()}
        bolt = {key: self.stores[key] for key in ("KNOWLEDGE_NEO4J_URI", "KNOWLEDGE_NEO4J_USER",
                                                   "KNOWLEDGE_NEO4J_PASSWORD")}
        require(re.fullmatch(r"bolt://127\.0\.0\.1:[1-9]\d{3,4}", bolt["KNOWLEDGE_NEO4J_URI"]), "bolt")
        origin = self.assets["origin"]
        require(re.fullmatch(r"http://127\.0\.0\.1:[1-9]\d{3,4}", origin), "origin")
        common = dict(pg, KNOWLEDGE_PRINCIPAL=identity["principal"], KNOWLEDGE_DISPLAY_GRAPH_ID=state["display_graph"],
                      KNOWLEDGE_BOUND_SCOPE_JSON=json.dumps(state["scope"], separators=(",", ":")))
        managed = dict(NEXAWEAVE_APP_MODE="research_local", FLASK_DEBUG="0", FLASK_HOST=_HOST,
                       NEXAWEAVE_ALLOWED_ORIGINS=origin, KNOWLEDGE_PYTHON=str(self.knowledge),
                       KNOWLEDGE_BOOTSTRAP_SCRIPT=str(bootstrap), NEXAWEAVE_MANAGED_PG_OWNER="nwmigrate",
                       NEXAWEAVE_MANAGED_PROJECT_REVISION=str(state["revision"]),
                       NEXAWEAVE_MANAGED_BUDGET_ACCOUNT_ID=identity["account"])
        transfer_grant = dict(NEXAWEAVE_TRANSFER_ENDPOINT=f"bolt://{_HOST}:{transfer}", NEXAWEAVE_TRANSFER_KEY=_key())
        # Full archives include only manifest-pinned artifacts from this generation.
        # Transfer runs in a separate, sanitized process and never inherits backend paths.
        artifacts = dict(KNOWLEDGE_PREPARATION_ARTIFACT_ROOT=str(preparation),
                         NEXAWEAVE_MANAGED_REPORT_ARTIFACT_ROOT=str(reports),
                         NEXAWEAVE_MANAGED_FOLLOWUP_ARTIFACT_ROOT=str(turns))
        transfer_env = {**common, **managed, **bolt, **transfer_grant, **artifacts, "KNOWLEDGE_READ_TOKEN": _key()}
        observed = dict(NEXAWEAVE_OBSERVATION_ARTIFACT_ROOT=str(preparation),
                        NEXAWEAVE_OBSERVATION_RUNTIME_SHA256=runtime_sha,
                        KNOWLEDGE_RESEARCH_NATIVE_ROOT=str(preparation),
                        KNOWLEDGE_INGESTION_ENABLED="true", KNOWLEDGE_INGESTION_ACCOUNT_ID=identity["account"],
                        KNOWLEDGE_RESEARCH_EMBEDDING_MODEL=_EMBEDDING,
                        KNOWLEDGE_RESEARCH_EMBEDDING_BASE_URL=embedding,
                        KNOWLEDGE_RESEARCH_EMBEDDING_DIMENSION="1024")
        dispatch = _hosted(self.assets)
        if dispatch:
            dispatch.update(personal_windows(identity["account"], self.assets["flash_policy"]["price"]))
        keys = dict(NEXAWEAVE_GRAPH_READ_KEY=_key(), NEXAWEAVE_GRAPH_OBSERVE_KEY=_key(),
                    NEXAWEAVE_GRAPH_VERIFY_KEY=_key())
        if dispatch:
            dispatch.update(KNOWLEDGE_EMBEDDING_BASE_URL=embedding, KNOWLEDGE_EMBEDDING_MODEL=_EMBEDDING,
                            KNOWLEDGE_EMBEDDING_DIMENSION="1024", NEXAWEAVE_GRAPH_INGEST_KEY=_key())
        graph_env = {**common, **observed, **bolt, **keys, "NEXAWEAVE_GRAPH_REVISION": state["grant_revision"],
                     **{key: value for key, value in dispatch.items() if not key.startswith("NEXAWEAVE_MANAGED_")}}
        endpoint = f"bolt://{_HOST}:{graph}"
        backend_env = {**common, **managed, **observed, **transfer_grant, **dispatch}
        backend_env.update(
            KNOWLEDGE_READ_TOKEN=_key(), SECRET_KEY=_key(), FLASK_PORT=str(backend),
            KNOWLEDGE_NEO4J_URI=endpoint, KNOWLEDGE_NEO4J_USER="nw_read",
            KNOWLEDGE_NEO4J_PASSWORD=keys["NEXAWEAVE_GRAPH_READ_KEY"],
            NEXAWEAVE_GRAPH_VERIFY_KEY=keys["NEXAWEAVE_GRAPH_VERIFY_KEY"],
            NEXAWEAVE_OBSERVATION_EVENTS_ENABLED="1", NEXAWEAVE_OBSERVATION_NEO4J_URI=endpoint,
            NEXAWEAVE_OBSERVATION_NEO4J_USER="nw_observe",
            NEXAWEAVE_OBSERVATION_NEO4J_PASSWORD=keys["NEXAWEAVE_GRAPH_OBSERVE_KEY"],
            NEXAWEAVE_OBSERVATION_CHILD_SHA256=sha(bootstrap.with_name("native_observation_event_bootstrap.py")),
            NEXAWEAVE_MANAGED_TEMPORAL_ADDRESS=address, NEXAWEAVE_MANAGED_TEMPORAL_NAMESPACE="default",
            NEXAWEAVE_MANAGED_QUEUE_PREFIX="nw-" + state["scope"]["project_id"],
            **artifacts,
            NEXAWEAVE_MANAGED_RUNTIME_SHA256=runtime_sha,
            NEXAWEAVE_MANAGED_OVERLAY_RECORD_SHA256=overlay_sha,
            NEXAWEAVE_MANAGED_KNOWLEDGE_PYTHON_SHA256=sha(self.knowledge),
            NEXAWEAVE_MANAGED_KNOWLEDGE_PYVENV_SHA256=sha(self.knowledge.parent.parent / "pyvenv.cfg"),
            NEXAWEAVE_MANAGED_KNOWLEDGE_BOOTSTRAP_SHA256=sha(bootstrap),
            NEXAWEAVE_SCANNED_PDF_OCR_ENABLED="1")
        return graph_env, transfer_env, backend_env

    def start(self):
        require(os.name == "nt" and not self.children and not self.cleanup_failures, "windows_idle_required")
        with progress.stage("project"):
            identity = _load(self.binding)
            state = self._helper("inspect", identity)
        self.owner_type = runpy.run_path(str(self.app / "backend/app/utils/owned_process.py"))["OwnedProcess"]
        temporal, http, metrics, embed, graph, transfer, backend = _ports(7)
        self.reserve_ports([temporal, http, metrics, embed, graph, transfer, backend])
        try:
            with progress.stage("temporal"):
                address = self._temporal(temporal, http, metrics)
            with progress.stage("embedding"):
                embedding = self._embed(embed)
            graph_env, transfer_env, backend_env = self._settings(
                identity, state, backend=backend, graph=graph, transfer=transfer, address=address, embedding=embedding)
            self._services((graph, graph_env), (transfer, transfer_env), (backend, backend_env))
            token, display = backend_env["KNOWLEDGE_READ_TOKEN"], state["display_graph"]
            library = "/api/source/library/" + display
            owner = self.children[-1][1]
            with progress.stage("health"):
                health = _http(backend, "/health", owner=owner)
                require(health["status"] == "ok" and health["mode"] == "research_local", "managed_health")
                _http(backend, library, status=401, owner=owner)

            def read(path, **options):
                return _http(backend, path, token=token, owner=owner, **options)

            def binding(**options):
                with progress.stage("binding"):
                    status, delivered, body = read("/api/projects/binding", status=None, **options)
                    require(status == 200 and body.get("success") is True, "access_denied_project")
                    receipt = body["data"]
                    require(receipt["project_id"] == identity["project"] and receipt["graph_id"] == display
                            and receipt["revision"] == delivered == identity["grant_revision"]
                            and receipt["mode"] == "research_local" and receipt["can_initialize"] is False,
                            "binding_changed")

            binding()
            self.verify_pair = lambda: binding(timeout=8)
            with progress.stage("authorized_reads"):
                _project_reads(read, library, display, identity["grant_revision"])
            progress.event("allowance", "begin")
            try:
                available = _allowance(read, display, identity["grant_revision"], binding)
            except Exception as exc:
                progress.event("allowance", "failed", reason=str(exc))
                raise
            if available:
                progress.event("allowance", "ok")
            self.check()
            return dict(port=backend, token=token, graph=display, project=state["display_project"], allowance_ready=available,
                        generation_enabled="NEXAWEAVE_HOSTED_ALLOWED" in backend_env)
        except BaseException:
            self.stop()
            raise

    def check(self):
        require(len(self.children) == 5, "incomplete_runtime")
        for role, owner, port in self.children:
            require(owner.process.poll() is None and _listener(owner, port), role + "_lost")

    def close_admissions(self):
        # The managed backend maps private pipe EOF to recovery.begin(), which
        # fences new admissions before draining admitted work and late replies.
        for role, owner, _ in self.children:
            if role == "backend":
                owner.process.stdin.close()

    def stop(self):
        while self.children:
            role, owner, _ = self.children.pop()
            try:
                try:
                    with progress.stage("drain_" + role):
                        owner.process.stdin.close()
                        if role != "embedding":
                            require(owner.wait_for_exit(185) == 0, role + "_drain")
                finally:
                    with progress.stage("stop_" + role):
                        owner.stop([], timeout=10)
                if role == "temporal":
                    with progress.stage("checkpoint"):
                        _checkpoint(self.data / "temporal.db")
            except Exception:
                self.cleanup_failures.append(role)
        if self.cleanup_failures:
            raise RuntimeError("cleanup_unconfirmed_" + "_".join(self.cleanup_failures))


def _checkpoint(database):
    # Temporal's sqlite WAL is part of its durable state. Only checkpoint
    # after the owned tree is gone and refuse a busy or damaged database.
    db = sqlite3.connect(_local_file(database).as_uri() + "?mode=rw", uri=True, timeout=5)
    try:
        require(db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0, "temporal_busy")
        require(db.execute("PRAGMA quick_check").fetchall() == [("ok",)], "temporal_integrity")
    finally:
        db.close()


def _scheduler(command):
    # The private Windows console belongs to this Job. Only signal our
    # owned, still-live CLI group, after all managed workers have drained.
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP) as child:
        closed = threading.Event()
        def wait_for_shutdown():
            _wait_parent()
            closed.set()
        threading.Thread(target=wait_for_shutdown, daemon=True).start()
        while not closed.wait(.2):
            if child.poll() is not None:
                raise SystemExit(2)
        if child.poll() is not None:
            raise SystemExit(2)
        try:
            child.send_signal(signal.CTRL_BREAK_EVENT)
            child.wait(timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            child.kill()
            child.wait(timeout=10)
            raise SystemExit(3)


if __name__ == "__main__":
    if sys.argv[1] == "temporal":
        _scheduler(sys.argv[2:])
    else:
        _child(*sys.argv[1:])
