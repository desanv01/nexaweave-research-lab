"""Offline runtime contracts. No installed programs, services or provider calls."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.personal import provision, runtime


class PersonalRuntimeTests(unittest.TestCase):
    def test_parallel_reads_preserve_binding_and_wait_for_every_result(self):
        from threading import Barrier
        gate = Barrier(3, timeout=4)
        observed = {}

        def read(path, *, payload, revision):
            gate.wait()
            observed[path] = (payload, revision)
            return {"success": path != "/api/graph/data/demo"}

        with self.assertRaisesRegex(ValueError, "readiness"):
            runtime._project_reads(read, "/library", "demo", "rev")
        self.assertEqual(observed, {"/library": (None, "rev"), "/api/graph/data/demo": (None, "rev"),
                                    "/api/transfer/catalog/demo": ({}, "rev")})

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "private").mkdir()
        self.assets = dict(profile="confined", origin="http://127.0.0.1:34001")
        self.db = dict(KNOWLEDGE_PG_HOST="127.0.0.1", KNOWLEDGE_PG_PORT="35331",
                       KNOWLEDGE_PG_DATABASE="nwmanaged", KNOWLEDGE_PG_USER="postgres",
                       KNOWLEDGE_PG_PASSWORD=runtime._key(), KNOWLEDGE_NEO4J_USER="neo4j",
                       KNOWLEDGE_NEO4J_PASSWORD=runtime._key(), KNOWLEDGE_NEO4J_URI="bolt://127.0.0.1:35332")
        self.instance = runtime.Runtime(self.root, self.root / "app", self.assets, self.db)
        self.state = dict(grant_revision="a" * 64, display_graph="graph_one", revision=2,
                          scope={"project_id": "25f6e4f3-2604-42b1-b246-f15f85bb800a"})
        self.helper = patch.object(self.instance, "_helper", return_value=self.state)
        self.run_helper = self.helper.start()
        self.addCleanup(self.helper.stop)

    def hosted(self):
        path = self.root / "private" / "flash.env"
        self.key = runtime._key()
        path.write_text(f"DEEPSEEK_API_KEY={self.key}\n", encoding="utf-8")
        self.assets.update(profile="hosted", flash_file=path, flash_policy={
            "price": dict(provider="deepseek", model="deepseek-flash", revision="test",
                          input_per_million=300000, output_per_million=1200000),
            "expires_utc": int(time.time()) + 3600, "ceiling_microusd": 10000})

    def settings(self):
        with patch.object(runtime, "sha", return_value="b" * 64):
            return self.instance._settings(runtime._load(self.instance.binding), self.state, backend=20111,
                                           graph=21000, transfer=22000, address="127.0.0.1:23000",
                                           embedding="http://127.0.0.1:24000/v1")

    def test_provision_preserves_identity_rotates_password_and_excludes_secrets(self):
        self.instance.provision()
        self.assertTrue(self.run_helper.call_args.kwargs["initialize"])
        first = self.instance.binding.read_bytes()
        old = runtime._load(self.instance.secret)["password"]
        self.instance.provision()
        self.assertFalse(self.run_helper.call_args.kwargs["initialize"])
        self.assertEqual(self.run_helper.call_args.args[1], json.loads(first))
        self.assertEqual(first, self.instance.binding.read_bytes())
        self.assertNotEqual(old, self.instance._pg()["PASSWORD"])
        self.assertEqual("nwruntime", self.instance._pg()["USER"])
        self.assertNotIn(old.encode(), first)
        self.assertNotIn(self.db["KNOWLEDGE_PG_PASSWORD"].encode(), first)
        self.assertEqual([self.instance.binding], list(self.instance.data.iterdir()))

    def test_failure_never_publishes_a_new_identity_or_credentials(self):
        self.run_helper.side_effect = RuntimeError("refused")
        with self.assertRaisesRegex(RuntimeError, "refused"):
            self.instance.provision()
        self.assertFalse(self.instance.binding.exists())
        self.assertFalse(self.instance.secret.exists())

    def test_grants_reuse_roles_and_policies_but_restore_database_settings(self):
        path = Path(__file__).resolve().parents[1] / "tools/release/runtime-grants.sql"
        for restored in (True, False):
            text = provision._grants(path, restored)
            self.assertNotIn("CREATE ROLE nwruntime", text)
            self.assertIn("SET search_path = pg_catalog", text)
            self.assertIn("GRANT CONNECT ON DATABASE nwmanaged TO nwruntime", text)
            self.assertEqual(0 if restored else 2, text.count("CREATE POLICY"))
            self.assertIn("ALTER ROLE nwmigrate NOLOGIN", text)
        altered = self.root / "other.sql"
        altered.write_text("GRANT ALL ON DATABASE nwmanaged TO nwruntime;", encoding="ascii")
        with self.assertRaises(ValueError):
            provision._grants(altered, False)

    def test_transfer_artifacts_are_scoped_to_active_generation(self):
        self.instance.provision()
        for profile in ("confined", "hosted"):
            if profile == "hosted":
                self.hosted()
            with patch.dict(os.environ, KNOWLEDGE_PREPARATION_ARTIFACT_ROOT="foreign"):
                _, transfer, backend = self.settings()
            for key, folder in (("KNOWLEDGE_PREPARATION_ARTIFACT_ROOT", "preparation"),
                                ("NEXAWEAVE_MANAGED_REPORT_ARTIFACT_ROOT", "reports"),
                                ("NEXAWEAVE_MANAGED_FOLLOWUP_ARTIFACT_ROOT", "followups")):
                self.assertEqual(transfer[key], str(self.root / "data" / folder))
                self.assertEqual(transfer[key], backend[key])
            self.assertNotIn("NEXAWEAVE_DEEPSEEK_KEY_FILE", transfer)
            self.assertNotIn("NEXAWEAVE_HOSTED_ALLOWED", transfer)

    def test_no_ambient_credentials_and_separate_broker_grants(self):
        self.instance.provision()
        with patch.dict(os.environ, PGOPTIONS="x", DEEPSEEK_API_KEY="private", NEXAWEAVE_HOSTED_ALLOWED="1"):
            env = runtime._private_env(self.root)
            self.assertFalse({"PGOPTIONS", "DEEPSEEK_API_KEY", "NEXAWEAVE_HOSTED_ALLOWED"} & env.keys())
            graph, transfer, app = self.settings()
        for env in (graph, transfer, app):
            self.assertNotIn(self.db["KNOWLEDGE_PG_PASSWORD"], env.values())
            self.assertNotIn("NEXAWEAVE_HOSTED_ALLOWED", env)
            self.assertNotIn("NEXAWEAVE_GRAPH_INGEST_KEY", env)
            self.assertEqual("nwruntime", env["KNOWLEDGE_PG_USER"])
        self.assertNotIn(self.db["KNOWLEDGE_NEO4J_PASSWORD"], app.values())
        self.assertEqual("nw_read", app["KNOWLEDGE_NEO4J_USER"])
        self.assertNotIn("NEXAWEAVE_TRANSFER_KEY", graph)
        self.assertNotIn("NEXAWEAVE_GRAPH_READ_KEY", transfer)
        self.assertNotEqual(transfer["KNOWLEDGE_READ_TOKEN"], app["KNOWLEDGE_READ_TOKEN"])
        self.assertEqual(graph["NEXAWEAVE_GRAPH_READ_KEY"], app["KNOWLEDGE_NEO4J_PASSWORD"])
        self.assertEqual(graph["NEXAWEAVE_GRAPH_OBSERVE_KEY"], app["NEXAWEAVE_OBSERVATION_NEO4J_PASSWORD"])
        self.assertEqual(transfer["NEXAWEAVE_TRANSFER_KEY"], app["NEXAWEAVE_TRANSFER_KEY"])
        self.assertEqual(4, len({app["KNOWLEDGE_NEO4J_PASSWORD"], app["NEXAWEAVE_OBSERVATION_NEO4J_PASSWORD"],
                                 app["NEXAWEAVE_GRAPH_VERIFY_KEY"], app["NEXAWEAVE_TRANSFER_KEY"]}))
        self.assertNotEqual(self.settings()[2]["KNOWLEDGE_READ_TOKEN"], app["KNOWLEDGE_READ_TOKEN"])
        self.assertIn("NEXAWEAVE_MANAGED_REPORT_ARTIFACT_ROOT", app)
        self.assertIn("NEXAWEAVE_MANAGED_FOLLOWUP_ARTIFACT_ROOT", app)
        self.assertEqual("1024", graph["KNOWLEDGE_RESEARCH_EMBEDDING_DIMENSION"])

    def test_hosted_requires_key_expiry_pricing_and_matching_model(self):
        self.instance.provision()
        self.hosted()
        graph, transfer, app = self.settings()
        for env in (graph, transfer, app):
            self.assertNotIn(self.key, env.values())
        self.assertNotIn("NEXAWEAVE_DEEPSEEK_KEY_FILE", transfer)
        self.assertEqual(graph["NEXAWEAVE_GRAPH_INGEST_KEY"], app["NEXAWEAVE_GRAPH_INGEST_KEY"])
        for kind in ("REPORT", "FOLLOWUP", "NATIVE", "PREPARATION"):
            self.assertEqual("deepseek-flash", app["NEXAWEAVE_MANAGED_" + kind + "_MODEL"])
            self.assertEqual("deepseek", app["NEXAWEAVE_MANAGED_" + kind + "_ROUTE"])
        self.assertEqual({}, runtime._hosted({**self.assets, "profile": "confined"}))
        self.assertEqual({}, runtime._hosted({**self.assets, "flash_policy": None}))
        self.assertEqual({}, runtime._hosted({**self.assets, "flash_file": self.root / "missing"}))
        policy = self.assets["flash_policy"]
        for update in (dict(provider="other"), dict(model="other"), dict(input_per_million=0),
                       dict(free=True), dict(cached_per_million=1)):
            with patch.dict(policy["price"], update), self.assertRaises(ValueError):
                runtime._hosted(self.assets)
        policy["expires_utc"] = int(time.time()) - 1
        self.assertEqual({}, runtime._hosted(self.assets))

    def test_temporal_checkpoint_preserves_rows_and_rejects_damage(self):
        path = self.root / "temporal.db"
        connection = sqlite3.connect(path)
        connection.executescript("PRAGMA journal_mode=WAL; CREATE TABLE queues(name); INSERT INTO queues VALUES('one');")
        connection.close()
        runtime._checkpoint(path)
        check = sqlite3.connect(path)
        try:
            self.assertEqual([("one",)], check.execute("SELECT name FROM queues").fetchall())
        finally:
            check.close()
        path.write_bytes(b"damaged" * 32)
        with self.assertRaises(sqlite3.DatabaseError):
            runtime._checkpoint(path)

    def test_stop_drains_in_reverse_order_and_attempts_all_owners_on_failure(self):
        stopped = []
        for role in ("embedding", "graph", "backend"):
            owner = Mock()
            owner.stop.side_effect = lambda *a, name=role, **kw: stopped.append(name)
            owner.wait_for_exit.return_value = int(role == "backend")
            self.instance.children.append((role, owner, 33000))
        with self.assertRaisesRegex(RuntimeError, "cleanup_unconfirmed_backend"):
            self.instance.stop()
        self.assertEqual(["backend", "graph", "embedding"], stopped)
        self.assertFalse(self.instance.children)
