"""Disposable Windows Docker Desktop services for private qualification only.

Run with trusted Python -IBS tools/release/service_profile.py up --profile
confined --project nwq-<16 random lowercase hex digits> --secrets ABSOLUTE_DIR.
Repeat with verify, then relay, and finally down using the same arguments.
Docker publishes no ports. Run relay in the foreground, wait for its
relay_ready JSON line, then close its stdin to release both loopback ports.
Check the final status and exit code before down. Use a new project
per run. Both profiles are offline. Preload the pinned Linux amd64 images.
Use an exclusive, ACL-protected local directory outside the checkout containing
only postgres_password (fresh bootstrap password) and neo4j_auth (neo4j/<fresh
password>). Provision and remove them separately. Do not use 'none'. Keep ACL
and credential validation separate. This launcher never reads their contents.

Only the restricted graph service gets host access to neo4j_auth and Bolt
127.0.0.1:27687. The application receives neither. Separately enforce Windows
account, filesystem and outbound rules. A loopback binding alone cannot
restrict a caller's identity. Use 127.0.0.1:25432/qualification with
qualification_bootstrap only to set up the separate PostgreSQL roles.
Protocol probes establish reachability, not login or authorization. Verify
the broker and role restrictions separately before admitting application use.
Temporary data is lost on stop. Do not run against installed stores.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

if __package__:
    from . import service_relay
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import service_relay


ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "infra" / "compose.qualification.yml"
# JSON is a YAML subset. Bind all fields before Compose can read includes,
# interpolation, env files, build contexts or additional host mounts.
TEMPLATE_SHA256 = "699f4cdb7d80e669fa37f09eac596f4832edb601828455ef412a8707500555b5"
PROFILES = ("confined", "hosted-inactive")
PROJECT = "com.docker.compose.project"
OWNER = "org.nexaweave.qualification"
SERVICES = {
    "postgres": ("operations", "postgres_password", 25432, 5432),
    "neo4j": ("graph", "neo4j_auth", 27687, 7687),
}


class Refused(ValueError):
    """Only fixed diagnostic codes may leave the launcher."""


def require(ok, code):
    if not ok:
        raise Refused(code)


def template():
    data = COMPOSE.read_text(encoding="utf-8").strip().encode("utf-8")
    require(hashlib.sha256(data).hexdigest() == TEMPLATE_SHA256, "template_changed")
    return json.loads(data)


def check_directory(directory):
    require(directory.is_absolute() and not directory.drive.startswith("\\\\")
            and ".." not in directory.parts and not directory.is_relative_to(ROOT)
            and not re.search(r"[$\x00-\x1f:]", directory.as_posix()[len(directory.drive):]),
            "private_directory_required")
    names = {entry[1] for entry in SERVICES.values()}
    for path in (*reversed(directory.parents), directory):
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0)
                & stat.FILE_ATTRIBUTE_REPARSE_POINT, "unsafe_directory")
    require({p.name for p in directory.iterdir()} == names, "unexpected_directory_contents")
    for name in names:
        info = (directory / name).lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 16 <= info.st_size <= 256
                and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                "unsafe_secret_file")


def desktop():
    require(os.name == "nt", "windows_desktop_required")
    exe = Path(os.environ["ProgramFiles"]) / "Docker/Docker/resources/bin/docker.exe"
    env = {k: os.environ[k] for k in ("SystemRoot", "ProgramFiles", "TEMP", "TMP", "USERPROFILE")
           if k in os.environ}
    env.update(COMPOSE_DISABLE_ENV_FILE="1", PATH=str(exe.parent) + ";" + env["SystemRoot"] + r"\System32")
    return [str(exe), "--host", "npipe:////./pipe/dockerDesktopLinuxEngine"], env


def docker(*args, payload=None):
    command, env = desktop()
    result = subprocess.run(
        [*command, *args],
        cwd=ROOT, env=env, input=payload or b"", capture_output=True,
        timeout=220 if payload else 30, check=False,
    )
    require(result.returncode == 0, "docker_command_failed")
    return result.stdout.decode("utf-8").strip()


def inspect(kind, identifier):
    row, = json.loads(docker(kind, "inspect", identifier))
    return row


def check_mounts(row, directory, secret, service):
    expected = {item.split(":", 1)[0] for item in service["tmpfs"]}
    ram = set(row["HostConfig"].get("Tmpfs") or {})
    files = []
    for mount in row["Mounts"]:
        if mount["Type"] == "tmpfs":
            ram.add(mount["Destination"])
        else:
            files.append(mount)
    require(ram == expected and len(files) == 1, "unexpected_mount")
    mount = files[0]
    path = (directory / secret).as_posix()
    sources = {path}
    if directory.drive:
        suffix = directory.drive[0].lower() + path[2:]
        sources.update(prefix + suffix for prefix in ("/run/desktop/mnt/host/", "/host_mnt/"))
    require(mount["Type"] == "bind" and mount["RW"] is False
            and mount["Destination"] == "/run/secrets/" + secret
            and mount["Source"].replace("\\", "/") in sources, "unexpected_secret_mount")


def check_service(row, network, name, service, directory, image_id):
    alias, secret, _, _ = SERVICES[name]
    settings, config = row["NetworkSettings"], row["HostConfig"]
    require(row["State"]["Running"] and row["State"]["Health"]["Status"] == "healthy"
            and row["Image"] == image_id and not config["Privileged"]
            and not config.get("CapAdd") and not config.get("Devices")
            and not config.get("PublishAllPorts") and not config.get("VolumesFrom")
            and config.get("PidMode") != "host" and config.get("IpcMode") != "host"
            and config["NetworkMode"] == network["Name"]
            and "no-new-privileges:true" in (config.get("SecurityOpt") or []),
            "unsafe_container")
    require(network["Internal"] is True and network["Driver"] == "bridge"
            and set(network["Containers"]) == {row["Id"]}
            and set(settings["Networks"]) == {network["Name"]}
            and settings["Networks"][network["Name"]]["NetworkID"] == network["Id"]
            and network["Labels"]["com.docker.compose.network"] == alias, "network_drift")
    require(config["PortBindings"] in (None, {}) and
            all(v is None for v in (settings["Ports"] or {}).values()), "port_drift")
    check_mounts(row, directory, secret, service)


class Run:
    def __init__(self, project, profile, directory):
        require(re.fullmatch(r"nwq-[0-9a-f]{16}", project) and profile in PROFILES, "invalid_scope")
        self.project = project
        self.profile = profile
        self.directory = directory
        self.owner = project + "." + profile

    def resources(self, kind):
        ids = docker(kind, "ls", *(["-a"] if kind == "container" else []),
                     "--quiet", "--no-trunc", "--filter", f"label={PROJECT}={self.project}")
        rows = {}
        for identifier in ids.splitlines():
            require(re.fullmatch("[0-9a-f]{64}", identifier), "invalid_resource_id")
            row = inspect(kind, identifier)
            labels = row["Config"]["Labels"] if kind == "container" else row["Labels"]
            field = "service" if kind == "container" else "network"
            key = labels.get("com.docker.compose." + field)
            allowed = SERVICES if kind == "container" else {s[0] for s in SERVICES.values()}
            require(row["Id"] == identifier and labels.get(PROJECT) == self.project
                    and labels.get(OWNER) == self.owner and key in allowed and key not in rows,
                    "unowned_resource")
            rows[key] = row
        return rows

    def down(self):
        # Delete by immutable ID only. No project-wide deletion, prune, image,
        # volume or host-file removal. A partially created run is valid here.
        containers = self.resources("container")
        networks = self.resources("network")
        for row in containers.values():
            docker("container", "rm", "--force", row["Id"])
        for row in networks.values():
            docker("network", "rm", row["Id"])
        for _ in range(10):
            if not self.resources("container") and not self.resources("network"):
                return
            time.sleep(0.5)
        raise Refused("cleanup_unconfirmed")

    def verify(self, spec, images):
        containers = self.resources("container")
        networks = self.resources("network")
        require(set(containers) == set(SERVICES) and set(networks) == set(spec["networks"]),
                "incomplete_project")
        for name, service in spec["services"].items():
            network = networks[SERVICES[name][0]]
            check_service(containers[name], network, name, service, self.directory, images[name])
        return {name: row["Id"] for name, row in containers.items()}

    def execute(self, action):
        if action == "down":
            self.down()
            return
        require(action in ("up", "verify", "relay"), "invalid_action")
        spec = template()
        check_directory(self.directory)
        images = {}
        for name, service in spec["services"].items():
            image = inspect("image", service["image"])
            require(image["Os"] == "linux" and image["Architecture"] == "amd64"
                    and set(image["Config"].get("Volumes") or {}) <= {
                        item.split(":", 1)[0] for item in service["tmpfs"]}, "unexpected_image")
            images[name] = image["Id"]
        if action in ("verify", "relay"):
            ids = self.verify(spec, images)
            if action == "relay":
                try:
                    service_relay.run(ids, *desktop(), ROOT)
                except Exception:
                    raise Refused("service_relay_failed") from None
            return
        require(not self.resources("container") and not self.resources("network"), "project_in_use")
        for section in ("services", "networks"):
            for item in spec[section].values():
                item["labels"] = {OWNER: self.owner}
        for secret in spec["secrets"]:
            spec["secrets"][secret]["file"] = (self.directory / secret).as_posix()
        try:
            docker("compose", "--project-name", self.project, "--file", "-", "up",
                   "--detach", "--pull", "never", "--no-build", "--no-recreate",
                   "--wait", "--wait-timeout", "180", payload=json.dumps(spec).encode())
            self.verify(spec, images)
        except BaseException:
            try:
                self.down()
            except Exception:
                raise Refused("startup_failed_cleanup_unconfirmed") from None
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("up", "verify", "relay", "down"))
    parser.add_argument("--project", required=True)
    parser.add_argument("--profile", choices=PROFILES, required=True)
    parser.add_argument("--secrets", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        run = Run(args.project, args.profile, args.secrets)
        run.execute(args.action)
    except Refused as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        print("service_operation_failed", file=sys.stderr)
        return 2
    print(json.dumps({"project": run.project, "profile": run.profile, "action": args.action,
                      "status": {"down": "removed", "relay": "released"}.get(args.action, "verified"),
                      "qualified_release": False}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
