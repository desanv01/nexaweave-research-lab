"""Exercise the real backup seal, recovery and activation with offline store and package doubles."""
import os
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.personal import authority, control, recovery, runtime


HEAD = "e48b01081e125cc699428391cf622fb0511727a8"
MERGE = "99914a8ef1057bb578155a8d03870a69b3b2f973"
TREE = "24cdaa50853c6e87d3a98486729b323f7390d334"
TARGET = "a" * 40
ASSETS = dict(temporal="", embedding="", weights="", tessdata="")


def install_overlay(source, app, revision, *, offline):
    record = app / recovery._RECORD
    record.parent.mkdir(parents=True)
    record.write_text("module.py,sha256=original,10\n" + "".join(
        f"{recovery._DIST}/{name}.json,sha256={'b' * 43},100\n"
        for name in ("direct_url", "uv_cache")), encoding="utf-8")
    return {"revision": revision, "tree": "c" * 40, "manifest_sha256": "d" * 64}


class PersonalOriginTests(unittest.TestCase):
    def test_playback_census_requires_bound_observer_and_rechecks_authority(self):
        from unittest.mock import Mock
        service = Mock(return_value=b'{"result":3}')
        read = runtime._with_census(service)
        with patch.object(runtime, "_group_counts", return_value=(12, 8)) as counts:
            with self.assertRaises(ValueError):
                read("read", "activity_census", b"{}")
            service.assert_not_called()
            self.assertEqual(read("observe", "activity_census", b"{}"),
                             b'{"edges":8,"nodes":12,"result":3}')
            service.assert_called_once_with("observe", "activity_verify_complete", b"{}")
            counts.assert_called_once_with(service.settings, {"result": 3})
            service.authorize.side_effect = ValueError("revoked")
            with self.assertRaises(ValueError):
                read("observe", "activity_census", b"{}")

    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.base)}))
        self.enterContext(patch.object(control, "revision", return_value=TARGET))
        self.enterContext(patch.object(control, "Stores"))
        self.enterContext(patch.object(runtime, "Runtime"))
        inventory = {"tables": {"ledger": [1, "unchanged"]}, "graph": {"nodes": 1}}
        for module in (control, recovery):
            self.enterContext(patch.object(module, "inventory", return_value=inventory))
        self.verify = self.enterContext(patch.object(control.package, "verify"))
        self.install = self.enterContext(patch.object(control.package, "install", side_effect=install_overlay))

    def original(self, revision, tree=TREE):
        case = Path(tempfile.mkdtemp(dir=self.base))
        folder = case / "original" / ("1" * 16)
        pin = install_overlay(case, folder / "app", revision, offline=True)
        pin["tree"] = tree
        self.verify.return_value = pin
        recovery.record(folder / "installed.json", pin)
        recovery.record(folder / "evidence.json", {"launch_pin": None})
        (folder / "data").mkdir()
        recovery.record(folder / "data/binding.json", {"project": str(uuid4())})
        with authority.writer(folder.parent, folder, activate=True):
            pass
        state = dict(active=folder.name, live=False, pending=None)
        return control.Controller(folder.parent, state), case / "backup"

    def test_upgrade_and_fresh_restore_preserve_sealed_origin(self):
        for revision in (HEAD, MERGE, control.BASE, control.PREVIEW, *control.REPORT_PREVIEWS,
                         control.PAIRED_PREVIEW, control.CONTEXT_PREVIEW, control.PLAYBACK_PREVIEW,
                         control.ATTRIBUTION_PREVIEW, control.FIELD_PREVIEW, control.OUTLINE_PREVIEW,
                         control.RECOVERY_PREVIEW, control.READER_PREVIEW, control.BRIEF_PREVIEW, TARGET):
            for restore in (False, True):
                with self.subTest(revision=revision, restore=restore):
                    tree = {control.PAIRED_PREVIEW: control.PAIRED_TREE,
                            control.CONTEXT_PREVIEW: control.CONTEXT_TREE,
                            control.PLAYBACK_PREVIEW: control.PLAYBACK_TREE,
                            control.ATTRIBUTION_PREVIEW: control.ATTRIBUTION_TREE,
                            control.FIELD_PREVIEW: control.FIELD_TREE,
                            control.OUTLINE_PREVIEW: control.OUTLINE_TREE,
                            control.RECOVERY_PREVIEW: control.RECOVERY_TREE,
                            control.READER_PREVIEW: control.READER_TREE,
                            control.BRIEF_PREVIEW: control.BRIEF_TREE}.get(revision, TREE)
                    old, backup = self.original(revision, tree)
                    previous = old.active()
                    if restore:
                        fingerprint = old.backup(backup)
                        owner = self.enterContext(control.installation(backup.parent / "fresh", create=True))
                    else:
                        fingerprint = None
                        owner = old
                    owner.stage(self.base / "source", TARGET, ASSETS, offline=True, backup=backup,
                                fingerprint=fingerprint, restore_authorized=restore)
                    transition = owner.state["latest_transition"]
                    self.assertEqual(transition["revision"], TARGET)
                    self.assertEqual(transition["fingerprint"], fingerprint or owner.state["last_backup"]["pin"])
                    body = recovery.verify(backup, transition["fingerprint"])
                    self.assertEqual(body["revision"], revision)
                    self.assertEqual(recovery.files(owner.active() / "data"), body["data"])
                    self.assertEqual(owner.state["previous"], None if restore else previous.name)
                    if restore:
                        with self.assertRaisesRegex(ValueError, "stale_project"):
                            with authority.writer(old.root, previous):
                                self.fail("The previous writer must be fenced")

    def test_unknown_commit_refused_even_with_matching_tree_and_valid_seal(self):
        for revision in (HEAD[:-1] + "9", MERGE[:-1] + "4"):
            with self.subTest(revision=revision):
                old, backup = self.original(revision)
                with self.assertRaisesRegex(ValueError, "unsupported_upgrade"):
                    old.stage(self.base / "source", TARGET, ASSETS, backup=backup)
                self.assertFalse(backup.exists())
                fingerprint = old.backup(backup)
                with control.installation(backup.parent / "fresh", create=True) as owner:
                    with self.assertRaisesRegex(ValueError, "unsupported_upgrade"):
                        owner.stage(self.base / "source", TARGET, ASSETS, backup=backup,
                                    fingerprint=fingerprint, restore_authorized=True)
                    self.assertIsNone(owner.state["pending"])
                    self.assertIsNone(owner.state["active"])
        self.install.assert_not_called()

    def test_wrong_installed_tree_stops_before_backup(self):
        old, backup = self.original(MERGE, tree="0" * 40)
        with self.assertRaisesRegex(ValueError, "damaged_installation"):
            old.stage(self.base / "source", TARGET, ASSETS, backup=backup)
        self.assertFalse(backup.exists())
        self.install.assert_not_called()

    def test_retest_readers_require_the_exact_installed_tree(self):
        for revision, tree in control.RETEST_READERS.items():
            with self.subTest(revision=revision):
                self.assertIn(revision, control.COMPATIBLE_ORIGINS)
                old, backup = self.original(revision, tree)
                self.assertEqual(control.application(old.active())[1], revision)
                old, backup = self.original(revision, "0" * 40)
                with self.assertRaisesRegex(ValueError, "damaged_installation"):
                    old.stage(self.base / "source", TARGET, ASSETS, backup=backup)
                self.assertFalse(backup.exists())

    def staged_upgrade(self):
        old, backup = self.original(HEAD)
        original = old.active()
        recovery.record(original / "settings.json", ASSETS)

        def install(*args, **kwargs):
            pin = install_overlay(*args, **kwargs)
            manifest = args[1] / control.package.MANIFEST
            manifest.parent.mkdir(parents=True, exist_ok=True)
            recovery.record(manifest, {"distribution": "fixture"})
            pin["manifest_sha256"] = recovery.sha(manifest)
            return pin

        self.install.side_effect = install
        old.stage(self.base / "source", TARGET, ASSETS, backup=backup)
        current = old.active()
        self.verify.side_effect = lambda app: json.loads((app.parent / "installed.json").read_bytes())
        seal = old.state["latest_transition"]["fingerprint"]
        return old, original, current, backup, seal

    def test_exact_reader_rollback_keeps_both_slots_and_revokes_restore_eligibility(self):
        old, original, current, backup, seal = self.staged_upgrade()
        old.rollback()
        self.assertEqual(old.active(), original)
        self.assertTrue((current / "data/binding.json").is_file())
        self.assertEqual(recovery.verify(backup, seal)["revision"], HEAD)
        with authority.writer(old.root, original) as lease:
            self.assertIsNone(lease["latest"])

    def test_rollback_under_writer_refuses_changed_receipt_then_reseals_current_history(self):
        old, original, current, backup, seal = self.staged_upgrade()
        baseline = recovery.verify(backup, seal)
        with authority.writer(old.root, current), patch.object(control, "Stores") as factory, \
                self.assertRaisesRegex(ValueError, "already_running"):
            old.rollback()
        factory.assert_not_called()
        newer = dict(baseline["inventory"], tables={"ledger": [2, "latest-receipt"]})
        with patch.object(control, "inventory", return_value=newer), \
                patch.object(recovery, "inventory", return_value=newer):
            with self.assertRaisesRegex(ValueError, "newer_research"):
                old.rollback()
            self.assertEqual(old.active(), current)
            latest = backup.parent / "latest"
            pin = old.backup(latest)
            self.assertEqual(recovery.verify(latest, pin)["inventory"], newer)
            self.assertEqual(recovery.verify(backup, seal), baseline)
        with patch.object(control, "inventory", return_value=dict(baseline["inventory"], graph={"nodes": 2})), \
                self.assertRaisesRegex(ValueError, "newer_research"):
            old.rollback()
        self.assertEqual(old.active(), current)

    def test_reader_mismatch_before_restore_leaves_backup_and_destination_data_untouched(self):
        old, backup = self.original(HEAD)
        seal = old.backup(backup)
        body = recovery.verify(backup, seal)
        dest = backup.parent / "candidate"
        install_overlay(self.base, dest / "app", TARGET, offline=True)
        path = dest / "app" / recovery._RECORD
        path.write_bytes(path.read_bytes().replace(b"original", b"different"))
        stores = control.Stores(dest)
        stores.reset_mock()
        with self.assertRaises(recovery.ReaderMismatch) as refused:
            recovery.recover(dest, dest / "app", stores, backup, seal)
        self.assertNotEqual(refused.exception.source, refused.exception.target)
        stores.restore.assert_not_called()
        self.assertFalse((dest / "data").exists())
        self.assertFalse((dest / "launch-record.json").exists())
        self.assertEqual(recovery.verify(backup, seal), body)

    def test_known_origin_still_requires_fingerprint_and_authorization(self):
        old, backup = self.original(HEAD)
        fingerprint = old.backup(backup)
        with control.installation(backup.parent / "fresh", create=True) as owner:
            with self.assertRaisesRegex(ValueError, "backup_identity"):
                owner.stage(self.base / "source", TARGET, ASSETS, backup=backup,
                            fingerprint="0" * 64, restore_authorized=True)
            with self.assertRaisesRegex(ValueError, "confirm_current_authority"):
                owner.stage(self.base / "source", TARGET, ASSETS, backup=backup, fingerprint=fingerprint)
            self.assertIsNone(owner.state["pending"])
        self.install.assert_not_called()
