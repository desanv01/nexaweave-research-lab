"""Store lifecycle contracts with synthetic Docker responses only."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
from threading import Barrier, get_ident
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.personal import stores as db


class PersonalStoresTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.base = Path(home.name).resolve()
        self.instance = db.Stores(self.base / "one")
        self.instance.folder.mkdir(parents=True)
        self.archive = self.base / "archive"
        self.archive.mkdir()
        self.state = {
            "format": 1, "binding": self.instance._binding(), "owner": "a" * 32,
            "images": db.IMAGES, "network": "d" * 64, "identity": {"postgres": "101", "neo4j": "graph"},
            "containers": {"postgres": "b" * 64, "neo4j": "c" * 64},
        }
        self.instance._save(self.state)
        for service, name in db.SECRET.items():
            prefix = "neo4j/" if service == "neo4j" else ""
            (self.instance.folder / name).write_text(prefix + "1" * 64, encoding="ascii")
        docker = patch.object(db, "_docker", side_effect=AssertionError("unexpected Docker action"))
        self.docker = docker.start()
        self.addCleanup(docker.stop)

    def backup(self):
        for service in db.IMAGES:
            (self.archive / (service + ".dump")).write_bytes(b"fixture " + service.encode())
        record = db._backup_record(self.archive, self.state["identity"])
        db._record(self.archive / "stores.json", record)

    def test_pins_agree_with_reviewed_profile(self):
        root = Path(__file__).resolve().parents[1]
        config = json.loads((root / "infra/compose.qualification.yml").read_bytes())
        self.assertEqual(db.IMAGES, {s: v["image"] for s, v in config["services"].items()})

    def test_bind_address_must_be_loopback_and_only_one_port(self):
        ports = {"7687/tcp": [{"HostIp": "127.0.0.1", "HostPort": "40001"}], "7474/tcp": None}
        row = {"NetworkSettings": {"Ports": ports}}
        self.assertEqual(db._published(row, "neo4j"), "40001")
        ports["7474/tcp"] = ports["7687/tcp"]
        with self.assertRaises(db.StoreError):
            db._published(row, "neo4j")
        del ports["7474/tcp"]
        ports["7687/tcp"][0]["HostIp"] = "0.0.0.0"
        with self.assertRaises(db.StoreError):
            db._published(row, "neo4j")

    def test_windows_secret_mount_must_be_read_only_and_data_persistent(self):
        secret = self.instance.folder / "neo4j_auth"
        data = {"Type": "volume", "Destination": "/data", "Name": "owned", "RW": True}
        auth = {"Type": "bind", "Destination": "/run/secrets/neo4j_auth",
                "Source": str(secret), "RW": False}
        row = {"Mounts": [data, auth], "HostConfig": {"Tmpfs": {"/logs": ""}}}
        db._check_mounts(row, "neo4j", "owned", secret)
        auth["RW"] = True
        with self.assertRaises(db.StoreError):
            db._check_mounts(row, "neo4j", "owned", secret)
        auth["RW"] = False
        data["Type"] = "tmpfs"
        with self.assertRaises(db.StoreError):
            db._check_mounts(row, "neo4j", "owned", secret)

    def test_private_receipt_cannot_be_reused_from_a_copy(self):
        copy = db.Stores(self.base / "other")
        copy.folder.mkdir(parents=True)
        copy._save(self.state)
        with self.assertRaisesRegex(db.StoreError, "foreign_store_state"):
            copy.down()
        self.docker.assert_not_called()

    def test_incomplete_bootstrap_cannot_reopen(self):
        self.state["identity"].clear()
        self.instance._save(self.state)
        with self.assertRaisesRegex(db.StoreError, "incomplete_store_setup"):
            self.instance.up()
        self.docker.assert_not_called()

    def test_existing_binding_without_store_state_never_initializes(self):
        other = db.Stores(self.base / "existing")
        (other.root / "data").mkdir(parents=True)
        (other.root / "data/binding.json").write_text("{}")
        with self.assertRaisesRegex(db.StoreError, "missing_store_state"):
            other.up()
        self.docker.assert_not_called()

    def test_explicit_subnet_avoids_all_docker_addresses_and_fails_closed(self):
        ids = "a" * 64 + "\n" + "f" * 64
        routes = '[{"Subnet":"10.252.250.0/23"},{"Subnet":"fd00::/8"}]\nnull'
        self.docker.side_effect = [ids, routes, ids, '[{"Subnet":"10.0.0.0/8"}]\nnull']
        subnet = db._subnet()
        self.assertTrue(subnet.startswith("10.252.248.") and subnet.endswith("/28"))
        with self.assertRaisesRegex(db.StoreError, "no_available_store_subnet"):
            db._subnet()

    def test_interrupted_before_network_has_no_resources_to_remove(self):
        self.state.update(network=None, containers={}, identity={})
        self.instance._save(self.state)
        self.docker.side_effect = [""]
        self.instance.retire(synthetic_owner=self.state["owner"])
        self.docker.assert_called_once_with("volume", "ls", "-q", "--filter",
                                            "label=" + db.LABEL + "=" + self.state["owner"])

    def test_volume_rejects_foreign_labels_and_extra_consumers(self):
        owner = self.state["owner"]
        row = {"Name": db._name(owner, "neo4j-data"), "Driver": "local", "Options": None,
               "Scope": "local", "Labels": {db.LABEL: "other"}}
        with patch.object(db, "_inspect", return_value=row):
            with self.assertRaisesRegex(db.StoreError, "foreign_store_volume"):
                self.instance._volume(self.state, "neo4j")
            self.docker.assert_not_called()
            row["Labels"][db.LABEL] = owner
            self.docker.side_effect = None
            self.docker.return_value = self.state["containers"]["neo4j"] + "\n" + "f" * 64
            with self.assertRaisesRegex(db.StoreError, "store_volume_in_use"):
                self.instance._volume(self.state, "neo4j")

    def test_stop_never_removes_resources_and_checks_exit(self):
        pg = self.state["containers"]["postgres"]
        graph = self.state["containers"]["neo4j"]

        def container(state, service):
            return {"Id": state["containers"][service], "State": {"Running": True}}

        self.docker.side_effect = None
        with patch.object(self.instance, "_container", side_effect=container), \
                patch.object(db, "_inspect", return_value={"State": {"Running": False, "ExitCode": 137}}):
            with self.assertRaisesRegex(db.StoreError, "unclean_shutdown"):
                self.instance.down()
        self.assertEqual({call.args for call in self.docker.call_args_list},
                         {("container", "stop", "--time", "120", ref) for ref in [pg, graph]})

    def test_synthetic_retirement_requires_original_owner(self):
        with self.assertRaisesRegex(db.StoreError, "retirement_owner_mismatch"):
            self.instance.retire(synthetic_owner="f" * 32)
        self.docker.assert_not_called()

    def test_reopen_checks_live_identity_before_returning_credentials(self):
        running = {"Id": self.state["containers"]["postgres"], "State": {"Running": True}}
        with patch.object(self.instance, "_network"), patch.object(self.instance, "_container", return_value=running), \
                patch.object(db, "_published", return_value="40100"), patch.object(db, "_probe", return_value="102"):
            with self.assertRaisesRegex(db.StoreError, "changed_store_identity"):
                self.instance._open(self.state)

    def test_probes_overlap_but_only_owner_records_ports(self):
        together = Barrier(2, timeout=5)
        owner = get_ident()
        saved = []

        def probe(service, container, port):
            self.assertNotEqual(get_ident(), owner)
            together.wait()
            self.assertEqual(container, self.state["containers"][service])
            return self.state["identity"][service]

        def container(state, service):
            return {"Id": state["containers"][service], "State": {"Running": True}}

        self.instance.reserve_ports = lambda ports: saved.append((get_ident(), ports))
        with patch.object(self.instance, "_network"), patch.object(self.instance, "_container", side_effect=container), \
                patch.object(db, "_published", side_effect=["40100", "40101"]), patch.object(db, "_probe", side_effect=probe):
            env = self.instance._open(self.state)
        self.assertEqual(saved, [(owner, [40100]), (owner, [40101])])
        self.assertEqual(env["KNOWLEDGE_PG_PORT"], "40100")
        self.assertEqual(env["KNOWLEDGE_NEO4J_URI"], "bolt://127.0.0.1:40101")

    def test_restore_rejects_populated_destination_and_mixed_archives(self):
        self.backup()
        with self.assertRaisesRegex(db.StoreError, "fresh_store_generation_required"):
            self.instance.restore(self.archive)
        (self.archive / "postgres.dump").write_bytes(b"fixture different")
        with self.assertRaisesRegex(db.StoreError, "store_backup_mismatch"):
            self.instance.restore(self.archive)
        (self.archive / "neo4j.dump").unlink()
        with self.assertRaisesRegex(db.StoreError, "incomplete_store_backup"):
            self.instance.restore(self.archive)
        self.docker.assert_not_called()

    def test_dump_requires_both_stores_and_drained_postgres(self):
        def running(state, service):
            return {"Id": state["containers"][service], "State": {"Running": True}}

        with patch.object(self.instance, "_network"), patch.object(self.instance, "_container", side_effect=running), \
                patch.object(db, "_identity", side_effect=["101", "graph"]), patch.object(db, "_sql", return_value="1"), \
                patch.object(self.instance, "_stop") as stop, patch.object(self.instance, "down") as down:
            with self.assertRaisesRegex(db.StoreError, "active_postgres_clients"):
                self.instance.dump(self.archive)
            stop.assert_called_once_with(self.state, "neo4j")
            down.assert_called_once()
        self.assertFalse(any(self.archive.iterdir()))

    def test_dump_seals_only_after_clean_shutdown_and_both_streams(self):
        events = []

        def sql_dump(*args, sink, **kwargs):
            self.assertIn("pg_dump", args)
            events.append("pg_dump")
            sink.write(b"pg")

        def graph_dump(state, path, *, load):
            self.assertFalse(load)
            events.append("graph_dump")
            path.write_bytes(b"graph")

        with patch.object(self.instance, "_network"), \
                patch.object(self.instance, "_container", return_value={"Id": "fixture", "State": {"Running": True}}), \
                patch.object(db, "_identity", side_effect=["101", "graph"]), patch.object(db, "_sql", return_value="0"), \
                patch.object(self.instance, "_stop", side_effect=lambda state, name: events.append("stop " + name)), \
                patch.object(db, "_pg", side_effect=sql_dump), patch.object(self.instance, "_offline", side_effect=graph_dump), \
                patch.object(self.instance, "down", side_effect=lambda: events.append("down")):
            self.instance.dump(self.archive)
        self.assertEqual(events, ["stop neo4j", "pg_dump", "stop postgres", "graph_dump", "down"])
        db._verify_backup(self.archive)
        self.assertNotIn("1" * 64, (self.archive / "stores.json").read_text())

    def test_restore_loads_graph_before_start_and_recreates_disabled_roles(self):
        self.backup()
        events = []

        def query(container, statement, *args):
            events.append(statement)
            return "nwmigrate"

        def restore(*args, source, **kwargs):
            self.assertIn("pg_restore", args)
            self.assertIn("--single-transaction", args)
            self.assertNotIn("--no-owner", args)
            self.assertNotIn("--no-acl", args)
            self.assertEqual(source.read(), b"fixture postgres")
            events.append("pg_restore")

        with patch.object(self.instance, "_create", return_value=self.state), \
                patch.object(self.instance, "_offline", side_effect=lambda *args, load: events.append(("graph", load))), \
                patch.object(self.instance, "_open", side_effect=lambda *args, fresh: events.append(("open", fresh))), \
                patch.object(db, "_sql", side_effect=query), patch.object(db, "_pg", side_effect=restore):
            self.instance.restore(self.archive)
        self.assertEqual(events[:2], [("graph", True), ("open", True)])
        self.assertIn("CREATE ROLE nwmigrate NOLOGIN", events[2])
        self.assertIn("CREATE ROLE nwruntime NOLOGIN", events[3])
        self.assertIn("CREATE DATABASE nwmanaged OWNER nwmigrate", events[4])
        self.assertEqual(events[-2], "pg_restore")


if __name__ == "__main__":
    unittest.main()
