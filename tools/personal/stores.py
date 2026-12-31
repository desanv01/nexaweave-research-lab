"""Persistent Docker Desktop stores for one personal Windows generation.

Caller owns the exclusive installation lease, ACLs, the application and scheduler
drain, and the independent seal over the *whole* backup. Never pass a user-supplied
or unauthenticated archive to restore. Both up and restore return operator secrets
for bootstrap only. Rotate ordinary login credentials and reapply database grants
and search_path before admitting the application. The graph dump excludes system.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import subprocess
import time

from . import progress


IMAGES = {
    "postgres": "postgres:18.7-bookworm@sha256:6cac465fdb2d06f43c6ea5460c735aeab0040349dde4999a13b5f50ac48cf774",
    "neo4j": "neo4j:5.26.35-community@sha256:1d8d184679210c332c1ce719bc6b4d17dbed03ee80c419d0c10296fe6ecf3fd5",
}
PORTS = {"postgres": "5432", "neo4j": "7687"}
DATA = {"postgres": "/var/lib/postgresql", "neo4j": "/data"}
SECRET = {"postgres": "postgres_password", "neo4j": "neo4j_auth"}
LABEL = "org.nexaweave.personal"
BRIDGE = {"com.docker.network.bridge.enable_icc": "false",
          "com.docker.network.bridge.enable_ip_masquerade": "false"}
GRAPH_LOG = "/logs:rw,noexec,nosuid,nodev,uid=7474,gid=7474,mode=0700,size=128m"
BOOTSTRAP = """
CREATE ROLE nwmigrate NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD NULL;
CREATE ROLE nwruntime NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD NULL;
CREATE DATABASE nwmanaged OWNER nwmigrate;
REVOKE ALL ON DATABASE nwmanaged FROM PUBLIC;
"""
PG_ID = """SELECT system_identifier, current_setting('server_version_num'),
    current_database(), current_user FROM pg_control_system();"""
GRAPH_ID = """CALL db.info() YIELD id, name
CALL dbms.components() YIELD versions, edition
RETURN id + '|' + name + '|' + versions[0] + '|' + edition AS identity;"""


class StoreError(RuntimeError):
    """A fixed diagnostic safe to report without Docker output or credentials."""


def _require(ok, code):
    if not ok:
        raise StoreError(code)


def _directory(path):
    _require(path.is_absolute() and not path.drive.startswith("\\\\") and ".." not in path.parts
             and not re.search(r'[,"\x00-\x1f:]', str(path)[len(path.drive):]), "unsafe_store_path")
    for parent in (*reversed(path.parents), path):
        info = parent.lstat()
        _require(stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0)
                 & stat.FILE_ATTRIBUTE_REPARSE_POINT, "redirected_store_path")


def _regular(path):
    info = path.lstat()
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size > 0
             and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
             "unsafe_store_file")
    return info.st_size


def _read(path):
    _require(_regular(path) <= 16384, "oversized_store_record")
    return path.read_text(encoding="ascii")


def _record(path, value):
    with path.open("x", encoding="ascii") as out:
        json.dump(value, out, sort_keys=True)
        out.flush()
        os.fsync(out.fileno())


def _digest(path):
    size = _regular(path)
    with path.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    return {"size": size, "sha256": digest}


def _docker(*args, source=None, sink=None, timeout=45):
    _require(os.name == "nt", "docker_desktop_required")
    exe = Path(os.environ["ProgramFiles"]) / "Docker/Docker/resources/bin/docker.exe"
    env = {k: os.environ[k] for k in ("SystemRoot", "ProgramFiles", "TEMP", "TMP", "USERPROFILE")
           if k in os.environ}
    env["PATH"] = str(exe.parent) + ";" + env["SystemRoot"] + r"\System32"
    try:
        result = subprocess.run(
            [str(exe), "--host", "npipe:////./pipe/dockerDesktopLinuxEngine", *args],
            cwd=exe.parent, env=env, timeout=timeout, check=False, creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=source if source else subprocess.DEVNULL,
            stdout=sink if sink else subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise StoreError("docker_unavailable_or_timed_out") from None
    _require(result.returncode == 0, "docker_" + args[0] + "_" + args[1] + "_failed")
    return (result.stdout or b"").decode("utf-8").strip()


def _inspect(kind, ref):
    row, = json.loads(_docker(kind, "inspect", ref))
    return row


def _id(value):
    _require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value), "invalid_resource_id")
    return value


def _name(owner, role):
    return f"nwp-{owner}-{role}"


def _subnet():
    # Desktop's default bridge pool can be exhausted by retained projects.
    # Avoid both Group 16's 10.252.249.x range and every existing Docker route.
    ids = [_id(ref) for ref in _docker("network", "ls", "-q", "--no-trunc").splitlines()]
    used = []
    if ids:
        views = _docker("network", "inspect", "--format", "{{json .IPAM.Config}}", *ids).splitlines()
        _require(len(views) == len(ids), "incomplete_network_inventory")
        for view in views:
            for config in json.loads(view) or []:
                if config.get("Subnet"):
                    used.append(ipaddress.ip_network(config["Subnet"], strict=False))
    choices = [net for block in ("10.252.248.0/24", "10.252.250.0/23")
               for net in ipaddress.ip_network(block).subnets(new_prefix=28)
               if not any(net.overlaps(other) for other in used if other.version == 4)]
    _require(choices, "no_available_store_subnet")
    return str(secrets.choice(choices))


def _image(service):
    ref = IMAGES[service]
    row = _inspect("image", ref)
    _require(row["Os"] == "linux" and row["Architecture"] == "amd64"
             and any(d.endswith("@" + ref.split("@")[1]) for d in row["RepoDigests"])
             and set(row["Config"].get("Volumes") or {}) <= {DATA[service], "/logs"},
             service + "_image_mismatch")
    return row["Id"]


def _published(row, service):
    ports = {k: v for k, v in row["NetworkSettings"]["Ports"].items() if v}
    key = PORTS[service] + "/tcp"
    _require(set(ports) == {key} and len(ports[key]) == 1, "unexpected_store_ports")
    mapping = ports[key][0]
    port = mapping["HostPort"]
    _require(mapping["HostIp"] == "127.0.0.1" and re.fullmatch("[0-9]{4,5}", port)
             and 1024 <= int(port) <= 65535, "unsafe_store_port")
    return port


def _check_mounts(row, service, volume, secret):
    path = secret.as_posix()
    paths = {path}
    if secret.drive:
        suffix = path[0].lower() + path[2:]
        paths.update(prefix + suffix for prefix in ("/run/desktop/mnt/host/", "/host_mnt/"))
    mounts = {m["Destination"]: m for m in row["Mounts"] if m["Type"] != "tmpfs"}
    target = "/run/secrets/" + SECRET[service]
    _require(set(mounts) == {target, DATA[service]}, "unexpected_store_mount")
    data, auth = mounts[DATA[service]], mounts[target]
    _require(data["Type"] == "volume" and data["Name"] == volume and data["RW"]
             and auth["Type"] == "bind" and not auth["RW"]
             and auth["Source"].replace("\\", "/") in paths, "store_mount_mismatch")
    ram = set(row["HostConfig"].get("Tmpfs") or {})
    ram.update(m["Destination"] for m in row["Mounts"] if m["Type"] == "tmpfs")
    _require(ram == ({"/logs"} if service == "neo4j" else {"/etc/ssl/private"}), "unexpected_tmpfs")


def _pg(container, command, *args, **options):
    # The credential is read inside the owned container, never passed via argv.
    return _docker("container", "exec", "-i", container, "sh", "-ec",
                   'export PGPASSWORD="$(cat /run/secrets/postgres_password)"; exec "$@"',
                   "pg", command, "-h", "127.0.0.1", "-U", "postgres", *args, **options)


def _sql(container, sql, database="nwmanaged"):
    return _pg(container, "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-d", database, "-c", sql)


def _identity(service, container):
    if service == "postgres":
        value = _sql(container, PG_ID, "postgres")
        _require(re.fullmatch(r"[0-9]+\|180007\|postgres\|postgres", value), "postgres_version_mismatch")
        return value.split("|")[0]
    output = _docker("container", "exec", container, "sh", "-ec",
                     'auth="$(cat /run/secrets/neo4j_auth)"; export NEO4J_PASSWORD="${auth#neo4j/}"; '
                     'exec cypher-shell -a bolt://127.0.0.1:7687 -u neo4j -d neo4j --format plain "$1"',
                     "graph", GRAPH_ID)
    lines = output.splitlines()
    _require(len(lines) == 2 and lines[0] == "identity", "neo4j_probe_failed")
    value = json.loads(lines[1])
    _require(re.fullmatch(r"[^|\s]+\|neo4j\|5\.26\.35\|community", value), "neo4j_version_mismatch")
    return value.split("|")[0]


def _probe(service, container, port):
    deadline = time.monotonic() + 150
    while True:
        try:
            with socket.create_connection(("127.0.0.1", int(port)), timeout=2):
                pass
            return _identity(service, container)
        except (OSError, StoreError) as exc:
            if time.monotonic() >= deadline or not _inspect("container", container)["State"]["Running"]:
                raise StoreError(service + "_not_ready") from exc
            time.sleep(2)


def _backup_record(folder, identities):
    return {"format": 1, "images": IMAGES, "source": identities,
            "files": {service: _digest(folder / (service + ".dump")) for service in IMAGES}}


def _verify_backup(folder):
    _directory(folder)
    _require({p.name for p in folder.iterdir()} == {"postgres.dump", "neo4j.dump", "stores.json"},
             "incomplete_store_backup")
    record = json.loads(_read(folder / "stores.json"))
    identities = record["source"]
    _require(set(identities) == set(IMAGES) and all(identities.values())
             and record == _backup_record(folder, identities), "store_backup_mismatch")


class Stores:
    """One immutable pair of container IDs and durable volumes per generation."""

    def __init__(self, generation: Path):
        self.root = generation
        self.folder = generation / "private" / "stores"
        self.state = self.folder / "state.json"
        self.reserve_ports = lambda ports: None
        self.opened = {}
        self.cleanup_failed = False

    def _binding(self):
        return hashlib.sha256(os.fsencode(os.path.normcase(str(self.root)))).hexdigest()

    def _load(self, *, ready=True):
        _directory(self.folder)
        state = json.loads(_read(self.state))
        _require(state["format"] == 1 and state["images"] == IMAGES
                 and state["binding"] == self._binding() and re.fullmatch("[a-f0-9]{32}", state["owner"])
                 and set(state["containers"]) <= set(IMAGES), "foreign_store_state")
        if ready:
            _require(set(state["containers"]) == set(IMAGES) and set(state["identity"]) == set(IMAGES),
                     "incomplete_store_setup")
        return state

    def _save(self, state):
        pending = self.folder / ("pending-" + secrets.token_hex(8))
        _record(pending, state)
        pending.replace(self.state)

    def _network(self, state):
        owner = state["owner"]
        row = _inspect("network", _id(state["network"]))
        _require(row["Name"] == _name(owner, "net") and row["Id"] == state["network"]
                 and row["Labels"].get(LABEL) == owner and row["Driver"] == "bridge"
                 and [block["Subnet"] for block in row["IPAM"]["Config"]] == [state["subnet"]]
                 and row["Scope"] == "local" and all(row["Options"].get(k) == v for k, v in BRIDGE.items())
                 and set(row.get("Containers") or {}) <= set(state["containers"].values()), "foreign_store_network")
        return row

    def _volume(self, state, service):
        owner = state["owner"]
        name = _name(owner, service + "-data")
        volume = _inspect("volume", name)
        _require(volume["Name"] == name and volume["Driver"] == "local" and volume["Scope"] == "local"
                 and not volume["Options"] and volume["Labels"].get(LABEL) == owner, "foreign_store_volume")
        users = _docker("container", "ls", "-aq", "--no-trunc", "--filter", "volume=" + name)
        expected = state["containers"].get(service, "")
        _require(users == expected, "store_volume_in_use")
        return name

    def _container(self, state, service):
        owner = state["owner"]
        container = _id(state["containers"][service])
        row = _inspect("container", container)
        host = row["HostConfig"]
        key = PORTS[service] + "/tcp"
        ports = host["PortBindings"] or {}
        _require(row["Id"] == container and row["Name"] == "/" + _name(owner, service)
                 and row["Config"]["Labels"].get(LABEL) == owner and row["Image"] == _image(service)
                 and not host["Privileged"] and not host.get("PublishAllPorts")
                 and not host.get("CapAdd") and not host.get("Devices") and not host.get("VolumesFrom")
                 and host["NetworkMode"] == _name(owner, "net")
                 and host["RestartPolicy"]["Name"] == "no"
                 and set(ports) == {key} and len(ports[key]) == 1 and ports[key][0]["HostIp"] == "127.0.0.1",
                 "foreign_store_container")
        _check_mounts(row, service, self._volume(state, service), self.folder / SECRET[service])
        if row["State"]["Running"]:
            networks = row["NetworkSettings"]["Networks"]
            _require(set(networks) == {host["NetworkMode"]}
                     and networks[host["NetworkMode"]]["NetworkID"] == state["network"], "wrong_store_network")
            _published(row, service)
        return row

    def _create(self):
        _directory(self.root)
        self.folder.parent.mkdir(mode=0o700, exist_ok=True)
        _directory(self.folder.parent)
        _require(not self.folder.exists(), "fresh_store_generation_required")
        for service in IMAGES:
            _image(service)
        subnet = _subnet()
        self.folder.mkdir(mode=0o700)
        for service, name in SECRET.items():
            prefix = "neo4j/" if service == "neo4j" else ""
            with (self.folder / name).open("x", encoding="ascii") as out:
                out.write(prefix + secrets.token_hex(32))
        owner = secrets.token_hex(16)
        label = LABEL + "=" + owner
        state = {"format": 1, "binding": self._binding(), "owner": owner, "containers": {},
                 "images": IMAGES, "identity": {}, "network": None, "subnet": subnet}
        self._save(state)
        network = _name(owner, "net")
        opts = [part for k, v in BRIDGE.items() for part in ("--opt", f"{k}={v}")]
        state["network"] = _id(_docker("network", "create", "--label", label, "--driver", "bridge",
                                       "--subnet", state["subnet"], *opts, network))
        self._save(state)
        self._network(state)
        for service, image in IMAGES.items():
            volume = _name(owner, service + "-data")
            _require(not _docker("volume", "ls", "-q", "--filter", "name=^" + volume + "$"),
                     "preexisting_store_volume")
            _require(_docker("volume", "create", "--driver", "local", "--label", label, volume) == volume,
                     "volume_creation_failed")
            self._volume(state, service)
            secret = SECRET[service]
            if service == "postgres":
                tmpfs = "/etc/ssl/private:ro,noexec,nosuid,nodev,mode=000,size=1m"
                env = ("POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password",
                       "POSTGRES_INITDB_ARGS=--auth-local=scram-sha-256 --auth-host=scram-sha-256",
                       "POSTGRES_HOST_AUTH_METHOD=scram-sha-256")
            else:
                tmpfs = GRAPH_LOG
                env = ("NEO4J_AUTH_FILE=/run/secrets/neo4j_auth", "NEO4J_PLUGINS=[]",
                       "NEO4J_dbms_usage__report_enabled=false", "NEO4J_server_http_enabled=false",
                       "NEO4J_server_https_enabled=false", "NEO4J_server_memory_heap_initial__size=128m",
                       "NEO4J_server_memory_heap_max__size=512m", "NEO4J_server_memory_pagecache_size=128m")
            state["containers"][service] = _id(_docker(
                "container", "create", "--pull=never", "--platform", "linux/amd64", "--label", label,
                "--name", _name(owner, service), "--network", network, "--restart=no", "--log-driver=none",
                "--security-opt", "no-new-privileges:true", "--publish", "127.0.0.1::" + PORTS[service],
                "--mount", f"type=volume,source={volume},target={DATA[service]}",
                "--mount", f"type=bind,source={self.folder / secret},target=/run/secrets/{secret},readonly",
                "--tmpfs", tmpfs, *(part for item in env for part in ("--env", item)), image,
            ))
            self._save(state)
            self._container(state, service)
        return state

    def _open(self, state, *, fresh=False):
        self._network(state)
        passwords = {}
        for service, name in SECRET.items():
            raw = _read(self.folder / name)
            prefix = "neo4j/" if service == "neo4j" else ""
            _require(re.fullmatch(prefix + "[a-f0-9]{64}", raw), "invalid_store_secret")
            passwords[service] = raw.removeprefix(prefix)
        ports = {}

        def probe(service, container, port):
            # The calling thread alone owns the durable session journal.
            with progress.stage(service, durable=False):
                identity = _probe(service, container, port)
                if not fresh:
                    _require(identity == state["identity"][service], "changed_store_identity")
                return identity

        # Serialize ownership checks, starts and durable port reservations.
        # Only the independent, read-only readiness probes may overlap.
        probes = {}
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="store-probe") as pool:
            for service in IMAGES:
                with progress.stage("start_" + service):
                    row = self._container(state, service)
                    if not row["State"]["Running"]:
                        _docker("container", "start", row["Id"], timeout=90)
                        row = self._container(state, service)
                    ports[service] = _published(row, service)
                    self.opened[service] = row["Id"]
                    self.reserve_ports([int(ports[service])])
                    progress.event(service, "owned", port=int(ports[service]), container=row["Id"])
                probes[service] = pool.submit(copy_context().run, probe, service, row["Id"], ports[service])
            for service, future in probes.items():
                identity = future.result()
                if fresh:
                    state["identity"][service] = identity
        self._network(state)
        return {"KNOWLEDGE_PG_HOST": "127.0.0.1", "KNOWLEDGE_PG_PORT": ports["postgres"],
                "KNOWLEDGE_PG_DATABASE": "nwmanaged", "KNOWLEDGE_PG_USER": "postgres",
                "KNOWLEDGE_PG_PASSWORD": passwords["postgres"],
                "KNOWLEDGE_NEO4J_URI": "bolt://127.0.0.1:" + ports["neo4j"],
                "KNOWLEDGE_NEO4J_USER": "neo4j", "KNOWLEDGE_NEO4J_PASSWORD": passwords["neo4j"]}

    def _start(self, archive=None):
        fresh = archive is not None or not self.folder.exists()
        _require(not fresh or archive is not None or not (self.root / "data/binding.json").exists(),
                 "missing_store_state")
        state = self._create() if fresh else self._load()
        try:
            if archive is not None:
                self._offline(state, archive / "neo4j.dump", load=True)
            env = self._open(state, fresh=fresh)
            pg = state["containers"]["postgres"]
            if fresh:
                # CREATE DATABASE needs its own command outside a transaction.
                for statement in BOOTSTRAP.strip().splitlines():
                    _sql(pg, statement, "postgres")
                if archive is not None:
                    with (archive / "postgres.dump").open("rb") as source:
                        _pg(pg, "pg_restore", "--single-transaction", "--exit-on-error", "-d", "nwmanaged",
                            source=source, timeout=1800)
                    _verify_backup(archive)
            _require(_sql(pg, "SELECT datdba::regrole FROM pg_database WHERE datname=current_database()")
                     == "nwmigrate", "wrong_database_owner")
            if fresh:
                self._save(state)
            return env
        except BaseException:
            self.down()
            raise

    def up(self) -> dict[str, str]:
        """Create once or reopen the owned pair. Re-read ports after each start."""
        return self._start()

    def _stop(self, state, service):
        _require(service not in self.opened or state["containers"][service] == self.opened[service],
                 "foreign_store_container")
        row = self._container(state, service)
        if row["State"]["Running"]:
            if "NetworkSettings" in row:
                self.reserve_ports([int(_published(row, service))])
            _docker("container", "stop", "--time", "120", row["Id"], timeout=150)
            status = _inspect("container", row["Id"])["State"]
            _require(not status["Running"] and status["ExitCode"] == 0 and not status["OOMKilled"],
                     service + "_unclean_shutdown")
        elif service in self.opened:
            _require(row["State"].get("ExitCode") == 0 and row["State"].get("OOMKilled") is False,
                     service + "_unclean_shutdown")
        self.opened.pop(service, None)

    def down(self):
        """Stop both verified containers without deleting either volume."""
        try:
            self._down()
        except BaseException:
            # Startup and the enclosing manager both attempt cleanup. A later
            # already-stopped response cannot prove an earlier stop was clean.
            self.cleanup_failed = True
            raise
        _require(not self.cleanup_failed, "shutdown_unconfirmed")

    def _down(self):
        if not self.folder.exists():
            _require(not self.opened, "missing_store_state")
            return
        state = self._load(ready=False)
        failures = []
        for service in state["containers"]:
            try:
                with progress.stage("stop_" + service):
                    self._stop(state, service)
            except Exception as exc:
                failures.append(str(exc) if isinstance(exc, StoreError) else service + "_unclean_shutdown")
        _require(not failures, ",".join(failures))
        _require(not self.opened, "missing_store_state")

    def _offline(self, state, path, *, load):
        _require(not self._container(state, "neo4j")["State"]["Running"], "graph_still_running")
        volume = self._volume(state, "neo4j")
        args = ("container", "run", "--rm", "--pull=never", "--network", "none", "--log-driver=none",
                "--security-opt", "no-new-privileges:true", "--label", LABEL + "=" + state["owner"],
                "--mount", f"type=volume,source={volume},target=/data", "--tmpfs", GRAPH_LOG,
                "--env", "HEAP_SIZE=256m")
        command = (IMAGES["neo4j"], "neo4j-admin", "database")
        if load:
            with path.open("rb") as source:
                _docker(*args, "-i", *command, "load", "neo4j", "--from-stdin", source=source, timeout=1800)
        else:
            with path.open("xb") as sink:
                _docker(*args, *command, "dump", "neo4j", "--to-stdout", sink=sink, timeout=1800)
        self._volume(state, "neo4j")

    def dump(self, emptydir: Path):
        """Caller holds a quiescent maintenance boundary. Leave the pair stopped."""
        _directory(emptydir)
        _require(not any(emptydir.iterdir()) and not emptydir.is_relative_to(self.root), "new_backup_required")
        state = self._load()
        self._network(state)
        pg = state["containers"]["postgres"]
        try:
            for service in IMAGES:
                row = self._container(state, service)
                _require(row["State"]["Running"] and _identity(service, row["Id"]) == state["identity"][service],
                         "backup_source_changed")
            self._stop(state, "neo4j")
            idle = """SELECT count(*) FROM pg_stat_activity WHERE datname=current_database()
                      AND backend_type='client backend' AND pid<>pg_backend_pid()"""
            _require(_sql(pg, idle) == "0", "active_postgres_clients")
            with (emptydir / "postgres.dump").open("xb") as sink:
                _pg(pg, "pg_dump", "--format=custom", "-d", "nwmanaged", sink=sink, timeout=1800)
            _require(_sql(pg, idle) == "0", "active_postgres_clients")
            self._stop(state, "postgres")
            self._offline(state, emptydir / "neo4j.dump", load=False)
        finally:
            self.down()
        _record(emptydir / "stores.json", _backup_record(emptydir, state["identity"]))

    def restore(self, dumpdir: Path) -> dict[str, str]:
        """Load independently authenticated archives into fresh isolated stores."""
        _require(not dumpdir.is_relative_to(self.root), "external_backup_required")
        _verify_backup(dumpdir)
        return self._start(dumpdir)

    def retire(self, *, synthetic_owner: str):
        """Irreversible. Only for a stopped synthetic fixture matched to its original owner receipt."""
        state = self._load(ready=False)
        _require(state["owner"] == synthetic_owner, "retirement_owner_mismatch")
        if state["network"]:
            network = self._network(state)
            _require(not network.get("Containers"), "stop_before_retirement")
        rows = {s: self._container(state, s) for s in state["containers"]}
        _require(all(not row["State"]["Running"] for row in rows.values()), "stop_before_retirement")
        # A failed create can leave a labelled volume without its container.
        labelled = "label=" + LABEL + "=" + synthetic_owner
        volumes = set(_docker("volume", "ls", "-q", "--filter", labelled).splitlines())
        available = {s for s in IMAGES if _name(synthetic_owner, s + "-data") in volumes}
        _require(len(available) == len(volumes) and set(rows) <= available, "foreign_store_volume")
        for service in available:
            self._volume(state, service)
        for service, row in rows.items():
            _docker("container", "rm", row["Id"])
            del state["containers"][service]
            state["identity"] = {}
            self._save(state)
        for service in available:
            volume = self._volume(state, service)
            _docker("volume", "rm", volume)
        if state["network"]:
            _docker("network", "rm", network["Id"])
            state["network"] = None
            self._save(state)
