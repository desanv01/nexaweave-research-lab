"""Synthetic fixtures only. No Docker, database connections or real secrets."""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.release import service_profile as sp


PROJECT = "nwq-1234567890abcdef"


class ServiceProfileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name).resolve()
        self.spec = sp.template()
        self.run = sp.Run(PROJECT, "confined", self.directory)

    def test_private_defaults_match_pinned_fixtures(self):
        for name, (alias, secret, host, port) in sp.SERVICES.items():
            fixture = "knowledge" if name == "neo4j" else "operations"
            source = sp.ROOT / "infra" / f"compose.{fixture}-test.yml"
            service = self.spec["services"][name]
            self.assertIn("image: " + service["image"], source.read_text(encoding="utf-8"))
            self.assertNotIn("ports", service)
            self.assertNotIn("expose", service)
            self.assertEqual(sp.service_relay.PORTS[name], host)
            self.assertIn(f"/dev/tcp/127.0.0.1/{port} ", sp.service_relay.SCRIPTS[name])
            self.assertEqual(service["networks"], [alias])
            self.assertEqual(service["secrets"], [secret])
            self.assertEqual(service["pull_policy"], "never")
            self.assertNotIn("volumes", service)
            subnet = "10.252.249.0/28" if name == "postgres" else "10.252.249.16/28"
            self.assertEqual(self.spec["networks"][alias], dict(
                driver="bridge", internal=True, ipam={"config": [{"subnet": subnet}]}))
            self.assertIn("/run/secrets/" + secret, service["environment"].values())
        self.assertNotIn("POSTGRES_PASSWORD", self.spec["services"]["postgres"]["environment"])
        self.assertNotIn("NEO4J_AUTH", self.spec["services"]["neo4j"]["environment"])

    def test_mount_injection_blocked_before_docker(self):
        self.spec["services"]["neo4j"]["volumes"] = ["C:/data:/data"]
        fake = Mock()
        fake.read_text.return_value = json.dumps(self.spec)
        with patch.object(sp, "COMPOSE", fake), patch.object(sp, "docker") as docker:
            with self.assertRaisesRegex(sp.Refused, "template_changed"):
                self.run.execute("up")
            docker.assert_not_called()

    def test_directory_exclusive_and_files_regular(self):
        for path in (Path("relative"), sp.ROOT, self.directory / ".."):
            with self.assertRaises(sp.Refused):
                sp.check_directory(path)
        for name in self.spec["secrets"]:
            (self.directory / name).write_bytes(b"x" * 32)
        sp.check_directory(self.directory)
        (self.directory / "unexpected").mkdir()
        with self.assertRaisesRegex(sp.Refused, "unexpected_directory"):
            sp.check_directory(self.directory)

    def fixture(self, name):
        alias, secret, host, port = sp.SERVICES[name]
        network = dict(Id="a" * 64, Name=PROJECT + "_" + alias, Internal=True,
                       Driver="bridge", Containers={"b" * 64: {}},
                       Labels={"com.docker.compose.network": alias})
        bindings = {f"{port}/tcp": None}
        row = dict(
            Id="b" * 64, Image="pinned",
            State=dict(Running=True, Health=dict(Status="healthy")),
            Mounts=[dict(Type="bind", Source=(self.directory / secret).as_posix(),
                         Destination="/run/secrets/" + secret, RW=False)],
            NetworkSettings=dict(Ports=bindings, Networks={network["Name"]: {"NetworkID": network["Id"]}}),
            HostConfig=dict(Privileged=False, SecurityOpt=["no-new-privileges:true"],
                            NetworkMode=network["Name"], PortBindings={},
                            Tmpfs={p.split(":")[0]: "" for p in self.spec["services"][name]["tmpfs"]}),
        )
        return row, network

    def test_rejects_network_mount_and_authority_drift(self):
        for name in sp.SERVICES:
            def check():
                sp.check_service(row, network, name, self.spec["services"][name], self.directory, "pinned")

            row, network = self.fixture(name)
            check()
            for mutate in (
                lambda: network.update(Internal=False),
                lambda: network["Containers"].update(other={}),
                lambda: row["NetworkSettings"]["Networks"].update(other={}),
                lambda: row["NetworkSettings"]["Ports"].update({"7474/tcp": [{"HostIp": "0.0.0.0"}]}),
                lambda: row["HostConfig"].update(Privileged=True),
                lambda: row["HostConfig"].update(PortBindings={"5432/tcp": [
                    {"HostIp": "127.0.0.1", "HostPort": "25432"}]}),
                lambda: row["HostConfig"].update(PublishAllPorts=True),
                lambda: row["HostConfig"].update(Tmpfs={}),
                lambda: row.update(Image="changed"),
                lambda: row["Mounts"][0].update(RW=True),
                lambda: row["Mounts"][0].update(Source="C:/unrelated"),
                lambda: row["Mounts"].append(dict(Type="volume", Destination="/data")),
                lambda: row["Mounts"].append(dict(Type="bind", Destination="/other")),
            ):
                row, network = self.fixture(name)
                mutate()
                with self.assertRaises(sp.Refused):
                    check()

    def test_preexisting_project_and_wrong_profile_never_removed(self):
        with self.assertRaises(sp.Refused):
            sp.Run("production", "confined", self.directory)
        with self.assertRaises(sp.Refused):
            sp.Run(PROJECT, "hosted", self.directory)
        identifier = "e" * 64
        labels = {sp.PROJECT: PROJECT, sp.OWNER: PROJECT + ".hosted-inactive",
                  "com.docker.compose.service": "postgres"}
        with patch.object(sp, "docker", return_value=identifier) as docker, \
                patch.object(sp, "inspect", return_value=dict(Id=identifier, Config=dict(Labels=labels))):
            with self.assertRaisesRegex(sp.Refused, "unowned_resource"):
                self.run.down()
            self.assertEqual(docker.call_count, 1)
            self.assertEqual(docker.call_args.args[:2], ("container", "ls"))

    def test_cleanup_only_by_owned_id_after_partial_start(self):
        with patch.object(self.run, "resources", side_effect=[
            {"postgres": {"Id": "a" * 64}}, {"operations": {"Id": "b" * 64}}, {}, {}
        ]), patch.object(sp, "docker") as docker:
            self.run.down()
            self.assertEqual(docker.call_args_list, [
                call("container", "rm", "--force", "a" * 64), call("network", "rm", "b" * 64)
            ])

    def test_up_refuses_reuse_and_cleans_failed_verification_both_profiles(self):
        image = dict(Os="linux", Architecture="amd64", Config={}, Id="pinned")
        for profile in sp.PROFILES:
            run = sp.Run(PROJECT, profile, self.directory)
            with patch.object(sp, "check_directory"), patch.object(sp, "inspect", return_value=image), \
                    patch.object(run, "resources", return_value={"postgres": {}}) as resources, \
                    patch.object(sp, "docker") as docker, patch.object(run, "down") as down, \
                    patch.object(run, "verify", side_effect=OSError):
                with self.assertRaisesRegex(sp.Refused, "project_in_use"):
                    run.execute("up")
                docker.assert_not_called()
                down.assert_not_called()
                resources.return_value = {}
                with self.assertRaises(OSError):
                    run.execute("up")
                down.assert_called_once_with()
                self.assertIn("--no-build", docker.call_args.args)
                payload = json.loads(docker.call_args.kwargs["payload"])
                for name, item in payload["secrets"].items():
                    self.assertEqual(item, {"file": (self.directory / name).as_posix()})
                for section in ("services", "networks"):
                    for item in payload[section].values():
                        self.assertEqual(item["labels"], {sp.OWNER: PROJECT + "." + profile})

    def test_relay_requires_verified_container_ids(self):
        ids = {"postgres": "a" * 64, "neo4j": "b" * 64}
        image = dict(Os="linux", Architecture="amd64", Config={}, Id="pinned")
        with patch.object(sp, "check_directory"), patch.object(sp, "inspect", return_value=image), \
                patch.object(sp, "desktop", return_value=(["docker"], {})), \
                patch.object(self.run, "verify", side_effect=sp.Refused("port_drift")) as verify, \
                patch.object(sp.service_relay, "run") as relay:
            with self.assertRaisesRegex(sp.Refused, "port_drift"):
                self.run.execute("relay")
            relay.assert_not_called()
            verify.side_effect = None
            verify.return_value = ids
            self.run.execute("verify")
            relay.assert_not_called()
            self.run.execute("relay")
            relay.assert_called_once_with(ids, ["docker"], {}, sp.ROOT)
            relay.side_effect = RuntimeError("private")
            with self.assertRaisesRegex(sp.Refused, "service_relay_failed"):
                self.run.execute("relay")

    def test_redacts_subprocess_errors(self):
        errors = io.StringIO()
        with patch.object(sp, "docker", side_effect=subprocess.TimeoutExpired("private", 1)), \
                contextlib.redirect_stderr(errors):
            status = sp.main(["down", "--project", PROJECT, "--profile", "confined",
                              "--secrets", str(self.directory)])
        self.assertEqual(status, 2)
        self.assertEqual(errors.getvalue(), "service_operation_failed\n")


if __name__ == "__main__":
    unittest.main()
