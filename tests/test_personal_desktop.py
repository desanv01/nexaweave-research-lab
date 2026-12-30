"""Headless tests of the Windows launcher. Never start a browser, Tk or a service."""
import json
from pathlib import Path
from queue import SimpleQueue
import sys
import tempfile
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.personal import desktop


class DesktopTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.source = self.base / "source"
        self.values = {key: str(self.base / ("测试 Laluan " + key))
                       for key in ("root", "backup", *desktop.TOOLS, *desktop.FLASH)}
        self.values.update(hosted=True, repair=True, offline=True, fingerprint="AB" * 32,
                           owner=True, current=True, isolated=True)

    def request(self, action):
        return desktop._request(self.source, action, self.values)

    def test_localized_actions_and_repairs(self):
        for key in desktop.ACTIONS:
            self.assertIn(key, desktop.TEXT)
            self.assertIn(key + "_help", desktop.TEXT)
        for translations in [*desktop.TEXT.values(), *(row[0] for row in desktop.REPAIRS.values())]:
            self.assertEqual(len(translations), len(desktop.LANGUAGES))
            self.assertTrue(all(text.strip() for text in translations))

    def test_each_task_omits_unrelated_fields_and_grants(self):
        for action in desktop.ACTIONS:
            with self.subTest(action=action):
                request = self.request(action)
                self.assertEqual(request["source"], str(self.source))
                self.assertEqual(request["hosted"], action == "open")
                self.assertEqual(request["restore_authorized"], action == "restore")
                self.assertEqual(request["offline"], action in {"check", "install", "upgrade", "restore"})
                for key in desktop.FLASH:
                    self.assertEqual(request[key], self.values[key] if action == "open" else "")
                self.assertEqual(bool(request["backup"]), action in {"backup", "upgrade", "restore", "verify"})
                self.assertEqual(request["fingerprint"], "ab" * 32 if action in {"restore", "verify"} else "")
                self.assertEqual(bool(request["root"]), action != "verify")

    def test_platforms_are_explicit_and_session_only(self):
        for index, expected in enumerate(("twitter,reddit", "twitter", "reddit")):
            self.values.update(platforms=index)
            self.assertEqual(self.request("open")["platforms"], expected)
            self.assertNotIn("platforms", self.request("backup"))
        self.values.update(platforms=-1)
        with self.assertRaises(ValueError):
            self.request("open")

    def test_local_open_needs_no_key_or_explicit_tools(self):
        self.values.update(hosted=False, repair=False, flash_file="never forward this")
        request = self.request("open")
        for key in desktop.FLASH + desktop.TOOLS:
            self.assertEqual(request[key], "")
        self.values.update(hosted=True)
        with self.assertRaisesRegex(ValueError, "flash_file"):
            self.request("open")
        self.values.update(flash_file=str(self.base / ".env.local"), flash_policy="")
        self.assertTrue(self.request("open")["hosted"])

    def test_restore_needs_current_authority_and_valid_digest(self):
        for key in desktop.CONSENT:
            for missing in (False, "yes", 1):
                with self.subTest(key=key, value=missing), patch.dict(self.values, {key: missing}):
                    with self.assertRaisesRegex(ValueError, key):
                        self.request("restore")
                    self.assertFalse(self.request("verify")["restore_authorized"])
        for invalid in ("", "b" * 63, "G" * 64, "c" * 65):
            self.values["fingerprint"] = invalid
            with self.assertRaisesRegex(ValueError, "pin_error"):
                self.request("restore")

    def test_reject_nonlocal_or_missing_input_before_dispatch(self):
        for value in ("", r"\\server\share", "../relative", str(self.base / ".." / "folder"), "bad\npath"):
            with self.subTest(value=value), patch.dict(self.values, {"weights": value}):
                with self.assertRaisesRegex(ValueError, "weights"):
                    self.request("install")
                self.assertTrue(self.request("backup")["backup"])

    def test_settings_are_bounded_local_and_only_prefill_tool_paths(self):
        settings = self.base / "settings.json"
        settings.write_text(json.dumps({**self.values, "embedding": "relative"}), encoding="utf-8")
        expected = {k: self.values[k] for k in desktop.TOOLS if k != "embedding"}
        self.assertEqual(desktop._settings(self.base), expected)
        for text in ("{}", "[0]", "{", " " * 16384 + json.dumps(expected)):
            settings.write_text(text, encoding="utf-8")
            self.assertEqual(desktop._settings(self.base), {})

    def events(self, action, perform):
        events, stop = SimpleQueue(), Event()
        fake = SimpleNamespace(perform=perform)
        with patch.dict(sys.modules, {"tools.personal.actions": fake}):
            desktop._worker(action, self.request(action), events, stop)
        result = []
        while not events.empty():
            result.append(events.get_nowait())
        return result

    def test_progress_and_pair_rotation_are_allowlisted(self):
        url = "http://127.0.0.1:51432/research?entry=open"

        def perform(action, fields, notify, stop):
            notify("starting", "do not forward")
            notify("local_only")
            notify("pair", "00349513")
            notify("ready", url)
            notify("pair", "65432101")
            notify("pair", "12345678\n")
            notify("pair", "0123456a")
            notify("ready", url + "&token=private")
            notify("ready", "https://example.invalid")
            notify("raw log", "private")
            notify("closing")
            return {"secret": "private", "fingerprint": "incorrect length"}

        self.assertEqual(self.events("open", perform), [
            ("starting", ""), ("local_only", ""), ("pair", "00349513"), ("ready", url),
            ("pair", "65432101"), ("closing", ""), ("done", "")])

    def test_second_pin_replaces_the_visible_code(self):
        ui = desktop._Desktop.__new__(desktop._Desktop)
        field = Mock()
        ui.details = {"pair": [Mock(), field]}
        ui._detail("pair", "00998877")
        field.delete.assert_called_once_with(0, "end")
        field.insert.assert_called_once_with(0, "00998877")
        field.configure.assert_called_with(state="readonly")

    def test_backup_fingerprint_survives_failed_upgrade_without_logging_details(self):
        def perform(action, fields, notify, stop):
            notify("backup_pin", "a" * 64)
            notify("install")
            raise ValueError("flash_policy " + fields["root"])

        self.assertEqual(self.events("upgrade", perform), [
            ("backup_pin", "a" * 64), ("installing", ""), ("failed", "operation_failed")])

    def test_install_identity_displays_verified_hashes_only(self):
        def perform(action, fields, notify, stop):
            notify("backup_origin", "e" * 40)
            notify("native_slot", "0" * 16)
            notify("reader_digest", "a" * 64)
            notify("native_slot", "C:/private-root")
            notify("reader_digest", "b" * 64 + "\n")
            notify("backup_origin", "unknown")
            return {}
        self.assertEqual(self.events("restore", perform), [
            ("backup_origin", "e" * 40), ("native_slot", "0" * 16),
            ("reader_digest", "a" * 64), ("done", "")])

    def test_safe_errors_and_completed_receipts(self):
        self.assertEqual(desktop._failure(ValueError("unfinished_stage")), "unfinished_stage")
        self.assertEqual(desktop._failure(PermissionError("private path")), "access_denied")
        self.assertEqual(desktop._failure(RuntimeError("cleanup_unconfirmed_private")), "shutdown_unconfirmed")
        result = {"revision": "f" * 40, "fingerprint": "b" * 64}
        self.assertEqual(self.events("verify", lambda *args: result), [
            ("revision", "f" * 40), ("backup_pin", "b" * 64), ("done", "")])
