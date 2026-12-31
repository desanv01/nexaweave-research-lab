"""Offline adversarial and interruption cases for the Windows personal coordinator."""
from pathlib import Path
import http.client
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.personal import authority, control, recovery
from tools.personal.browser import Browser


class PersonalRecovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name).resolve()
        env = patch.dict(os.environ, {"LOCALAPPDATA": str(self.path)})
        env.start()
        self.addCleanup(env.stop)
        self.root = self.path / "installation"
        self.folder = self.root / ("a" * 16)
        self.data = self.folder / "data"
        self.data.mkdir(parents=True)
        recovery.record(self.data / "binding.json", {"project": "0a828a0e-fc72-4512-b75c-87a384487c5b"})

    def test_writer_fence_and_newer_spending(self):
        with authority.writer(self.root, self.folder, activate=True):
            pass
        other = self.path / "other"
        with authority.writer(self.root, self.folder) as row:
            row["latest"] = "last"
        with self.assertRaisesRegex(ValueError, "stale_project"):
            with authority.writer(other, self.folder, activate=True, recovery_pin="stale"):
                self.fail()
        with authority.writer(other, self.folder, activate=True, recovery_pin="last"):
            pass
        with self.assertRaisesRegex(ValueError, "stale_project"):
            with authority.writer(self.root, self.folder):
                self.fail()

    def test_reviewed_prelaunch_upgrade_requires_empty_history_and_exact_pair(self):
        import hashlib
        empty = [0, hashlib.sha256(b"").hexdigest()]
        tables = dict.fromkeys(recovery._HISTORY, empty)
        for origin, old in [(control.PRELAUNCH, recovery._PRELAUNCH_RECORD),
                            (control.PR317[1], recovery._PR317_RECORD)]:
            def accepted(rows, source=origin, before=old, after=recovery._UPDATED_RECORD):
                return recovery._prelaunch_transition(
                    dict(revision=source, inventory=dict(tables=rows)), before, after)
            self.assertTrue(accepted(tables))
            self.assertFalse(accepted(tables, source="f"*40))
            self.assertFalse(accepted(tables, before="a"*64))
            self.assertFalse(accepted(tables, after="b"*64))
            for key in tables:
                self.assertFalse(accepted({k:v for k,v in tables.items() if k != key}))
                self.assertFalse(accepted({**tables, key: [1, empty[1]]}))

    def test_document_only_transition_never_relabels_a_run_or_hold(self):
        import hashlib
        origin, before, after = recovery._DOCUMENT_TRANSITION
        empty = [0, hashlib.sha256(b"").hexdigest()]
        tables = dict.fromkeys(recovery._DOCUMENT_ONLY, empty)
        def accepted(rows, source=origin, old=before, new=after):
            return recovery._prelaunch_transition(
                dict(revision=source, inventory=dict(tables=rows)), old, new)
        self.assertTrue(accepted(tables))
        self.assertFalse(accepted(tables, source="1"*40))
        self.assertFalse(accepted(tables, old="1"*64))
        self.assertFalse(accepted(tables, new="2"*64))
        for key in recovery._DOCUMENT_ONLY:
            with self.subTest(table=key):
                self.assertFalse(accepted({k:v for k,v in tables.items() if k != key}))
                for wrong in ([1, empty[1]], [False, empty[1]], [0, "0"*64]):
                    self.assertFalse(accepted({**tables, key: wrong}))

    def test_relocation_preserves_launch_record_only_for_matching_code(self):
        app = self.folder / "app"
        path = app / recovery._RECORD
        path.parent.mkdir(parents=True)
        def manifest(char):
            return "module.py,sha256=original,10\n" + "".join(
                f"{recovery._DIST}/{name}.json,sha256={char * 43},100\n"
                for name in ("direct_url", "uv_cache"))
        path.write_bytes(manifest("a").encode())
        old = recovery.runtime_record(self.folder, app)
        path.write_bytes(manifest("b").encode())
        self.assertEqual(recovery.runtime_record(self.folder, app, restored=old), old)
        recovery.record(self.folder / "launch-record.json", old)
        self.assertEqual(recovery.runtime_record(self.folder, app), old)
        for invalid in (manifest("b").replace("original", "other"),
                        manifest("b").replace("uv_cache", "direct_url"),
                        manifest("b") + "new.py,sha256=extra,1\n"):
            path.write_bytes(invalid.encode())
            with self.assertRaisesRegex(ValueError, "runtime_"):
                recovery.runtime_record(self.folder, app)

    def test_backup_corruption_and_independent_fingerprint(self):
        stores = self.folder / "stores"
        stores.mkdir()
        recovery.record(stores / "stores.json", {"format": 1})
        recovery.record(self.folder / "backup.json", {
            "data": recovery.files(self.data), "stores": recovery.files(stores), "format": 1, "sealed": True
        })
        pin = recovery.sha(self.folder / "backup.json")
        recovery.verify(self.folder, pin)
        with self.assertRaisesRegex(ValueError, "backup_identity"):
            recovery.verify(self.folder, "0" * 64)
        (self.data / "another").write_bytes(b"foreign")
        with self.assertRaisesRegex(ValueError, "backup_changed"):
            recovery.verify(self.folder, pin)

    def test_damaged_database_magic_and_wal(self):
        file = self.data / "temporal.db"
        conn = sqlite3.connect(file)
        conn.execute("CREATE TABLE demo(value TEXT)")
        conn.close()
        recovery.files(self.data, sqlite=True)
        (self.data / "temporal.db-wal").write_bytes(b"pending")
        with self.assertRaisesRegex(ValueError, "sqlite_busy"):
            recovery.files(self.data, sqlite=True)
        file.write_bytes(b"broken")
        with self.assertRaisesRegex(ValueError, "sqlite_invalid"):
            recovery.files(self.data, sqlite=True)

    def test_busy_and_unknown_storage(self):
        with recovery.exclusive(self.root):
            with self.assertRaisesRegex(ValueError, "already_running"):
                with recovery.exclusive(self.root):
                    self.fail()
        with self.assertRaisesRegex(ValueError, "unknown_installation"):
            with control.installation(self.root, create=True):
                self.fail()

    def test_partial_stage_keeps_previous(self):
        pending = {"phase": "provision", "key": self.folder.name}
        state = {"live": False, "pending": pending, "active": "b" * 16}
        owner = control.Controller(self.root, state)
        with self.assertRaisesRegex(ValueError, "not_verified"):
            owner.activate()
        owner.abandon_stage()
        self.assertTrue(self.data.is_dir())
        self.assertEqual(owner.state["active"], state["active"])
        self.assertIsNone(owner.state["pending"])

    def test_changed_stage_is_not_resumed(self):
        recovery.record(self.folder / "evidence.json", {"changed": True})
        pending = {"phase": "ready", "key": self.folder.name, "evidence": "0" * 64}
        state = {"live": False, "pending": pending, "active": "b" * 16}
        with self.assertRaisesRegex(ValueError, "stage_modified"):
            control.Controller(self.root, state).activate()
        self.assertEqual(state["active"], "b" * 16)

    def test_no_secret_on_disk_or_repeated_pair(self):
        (self.data / "index.html").write_text("<head></head>", encoding="utf-8")
        codes = []
        with Browser() as server:
            server.launch(self.data, {"port": 5021, "token": "synthetic"}, lambda key, pin: codes.append(pin))
            conn = http.client.HTTPConnection(server.address, timeout=3)
            conn.request("GET", "/research")
            self.assertNotIn(b"synthetic", conn.getresponse().read())
            conn.request("GET", "/../binding.json")
            self.assertEqual(conn.getresponse().status, 404)
            pin = codes[0]
            for origin, status in [("http://example.invalid", 403), (server.origin, 200), (server.origin, 403)]:
                conn.request("POST", "/_local/pair", body=pin, headers={"Origin": origin, "X-NexaWeave-Pair": "1"})
                result = conn.getresponse()
                self.assertEqual(result.status, status)
                if status == 200:
                    self.assertEqual(json.loads(result.read())["token"], "synthetic")
            conn.close()
