"""Synthetic, offline tests. Never execute an installed program or invoke a build."""
from __future__ import annotations

import io
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.personal import package as pkg


class PersonalPackageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.app = self.root / "app with spaces"
        self.app.mkdir()

    def test_discard_one_unstable_inventory(self):
        unstable = pkg.native.InventoryError("directory_changed")
        with patch.object(pkg, "_consistent_inventory", side_effect=[unstable, "second"]) as read:
            self.assertEqual(pkg._inventory(self.app), "second")
            self.assertEqual(read.call_count, 2)
        for problem, count in (("directory_changed", 2), ("unsafe_entry", 1)):
            with patch.object(pkg, "_consistent_inventory", side_effect=pkg.native.InventoryError(problem)) as read:
                with self.assertRaisesRegex(pkg.native.InventoryError, problem):
                    pkg._inventory(self.app)
                self.assertEqual(read.call_count, count)

    def test_directory_diagnostic_has_no_path(self):
        import hashlib
        import json
        observations = []
        name = "private-source-name"
        old = pkg.native.plain(self.app, True)
        changed = (*old[:3], old[3] + 1, *old[4:])
        unstable = set()
        with pkg.progress.tracing(lambda _, line: observations.append(line)):
            pkg._compare_observations({name: old}, {}, {name: changed}, {}, unstable)
        self.assertTrue(unstable)
        self.assertNotIn(name, observations[0])
        self.assertEqual(json.loads(observations[0])["directory_ref"],
                         hashlib.sha256(name.encode()).hexdigest()[:16])

    def test_bulk_hashes_check_each_identity_and_reject_changes(self):
        import hashlib

        for index in range(260):
            (self.app / str(index)).write_bytes(str(index).encode())
        dirs, entries = pkg.native.snapshot(self.app, lambda: None)
        with patch.object(pkg.progress, "event") as emit:
            actual, directories = pkg._inventory(self.app)
        self.assertEqual(directories, sorted(dirs))
        self.assertEqual(actual, {name: hashlib.sha256(name.encode()).hexdigest() for name in entries})
        self.assertEqual([call.args for call in emit.call_args_list],
                         [("inventory", phase) for phase in ("enumerating", "hashing", "rechecking")])
        (self.app / "17").write_bytes(b"changed since enumeration")
        with self.assertRaisesRegex(pkg.native.InventoryError, "entry_changed"):
            pkg._hash_inventory(self.app, entries)

    def test_exclusive_local_paths(self):
        pkg._write(self.app, "one/two", b"old")
        with self.assertRaises(FileExistsError):
            pkg._write(self.app, "one/two", b"new")
        self.assertEqual((self.app / "one/two").read_bytes(), b"old")
        for name in ("../escape", "dir/../escape", "/absolute", "c:/abs", "name:stream",
                     "NUL.txt", "name. ", "one\\two", "name//bad"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                pkg._write(self.app, name, b"forbidden")
        self.assertFalse((self.root / "escape").exists())

    def test_directory_alias_cannot_create_children(self):
        outside = self.root / "outside"
        outside.mkdir()
        try:
            (self.app / "alias").symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("Cannot create directory links on this host")
        with self.assertRaises(ValueError):
            pkg._write(self.app, "alias/nested/file", b"x")
        with self.assertRaises(ValueError):
            pkg._inventory(self.app)
        self.assertEqual(list(outside.iterdir()), [])

    def test_refuses_hard_links(self):
        original = self.root / "not-owned"
        original.write_bytes(b"untouched")
        try:
            os.link(original, self.app / "linked")
        except PermissionError:
            self.skipTest("Hard link creation is disabled on this host")
        with self.assertRaises(ValueError):
            pkg._inventory(self.app)
        self.assertEqual(original.read_bytes(), b"untouched")

    def test_reparse_and_link_count_metadata_without_link_privileges(self):
        original = os.lstat
        target = self.app / "payload"
        target.write_bytes(b"file")
        for attributes, links in ((stat.FILE_ATTRIBUTE_REPARSE_POINT, 1), (0, 2)):
            def inspect(path, *args, **kwargs):
                if Path(path) == target:
                    return SimpleNamespace(st_mode=stat.S_IFREG, st_ino=1, st_nlink=links,
                                           st_file_attributes=attributes)
                return original(path, *args, **kwargs)

            with self.subTest(attributes=attributes, links=links), patch.object(os, "lstat", inspect):
                with self.assertRaisesRegex(ValueError, "unsafe_entry"):
                    pkg._inventory(self.app)

    def test_build_environment_and_offline_cache(self):
        supplied = {"LOCALAPPDATA": str(self.root), "UV_CACHE_DIR": str(self.root),
                    "NPM_CONFIG_CACHE": str(self.root), "UV_NO_VERIFY_HASHES": "1",
                    "UV_INDEX_URL": "private", "PYTHONHOME": "other", "PYTHONPATH": "other",
                    "VITE_KEY": "private", "NODE_OPTIONS": "--inspect", "DEEPSEEK_API_KEY": "private",
                    "NPM_TOKEN": "private", "NPM_CONFIG_USERCONFIG": "real-profile"}
        with patch.dict(os.environ, supplied, clear=True):
            offline = pkg._environment(self.root, True)
            online = pkg._environment(self.root, False)
        self.assertEqual(offline["UV_OFFLINE"], "1")
        self.assertEqual(offline["NPM_CONFIG_OFFLINE"], "true")
        self.assertNotIn("UV_OFFLINE", online)
        self.assertNotIn("NPM_CONFIG_OFFLINE", online)
        for env in (online, offline):
            self.assertEqual(env["UV_PYTHON_DOWNLOADS"], "never")
            self.assertEqual(env["UV_LINK_MODE"], "copy")
            self.assertEqual(env["NPM_CONFIG_CACHE"], str(self.root))
            self.assertEqual(env["NPM_CONFIG_IGNORE_SCRIPTS"], "true")
            self.assertEqual(set(env) & set(supplied),
                             {"LOCALAPPDATA", "UV_CACHE_DIR", "NPM_CONFIG_CACHE", "NPM_CONFIG_USERCONFIG"})
            self.assertNotIn("real-profile", env.values())

    def test_failure_does_not_expose_tool_output(self):
        error = subprocess.CalledProcessError(1, ["sensitive"], output=b"private", stderr=b"private")
        with patch.object(pkg.subprocess, "run", side_effect=error) as run:
            with self.assertRaisesRegex(ValueError, "^npm_ci_failed$"):
                pkg._run("npm_ci", self.root, {}, "node.exe", "npm-cli.js", "ci")
        self.assertFalse(run.call_args.kwargs["shell"])
        self.assertEqual(run.call_args.kwargs["stdin"], subprocess.DEVNULL)

    def test_wrong_lock_refused_before_any_build(self):
        self.assertEqual(set(pkg.src.LOCKS), set(pkg.LOCKS))
        files = {name: ("100644", b"changed") for name in pkg.LOCKS}
        with patch.object(pkg.src, "build_bundle", return_value={"artifact_sha256": "a" * 64}), \
                patch.object(pkg.src, "_verified_members", return_value=(files, {}, {})), \
                patch.object(pkg, "_run") as command:
            with self.assertRaisesRegex(ValueError, "lock_pin_mismatch"):
                pkg._build(self.app, "a" * 40, self.root, {}, ("uv", "node", "npm", "11.0.0"))
            command.assert_not_called()

    def test_ocr_inputs_are_separate_and_pinned(self):
        with patch.dict(os.environ, {"NEXAWEAVE_OCR_DIR": str(self.root)}), \
                patch.object(pkg, "OCR", {"eng.traineddata": pkg.src.digest(b"asset")}):
            with self.assertRaisesRegex(ValueError, "ocr_assets"):
                pkg._ocr(self.app)
            asset = self.root / "eng.traineddata"
            asset.write_bytes(b"asset")
            self.assertEqual(pkg._ocr(self.app), {pkg.OCR_DIRECTORY + "/eng.traineddata": b"asset"})
            asset.write_bytes(b"other")
            with self.assertRaisesRegex(ValueError, "ocr_assets"):
                pkg._ocr(self.app)

    def _fixture(self):
        # Build a small synthetic installation with all required path names.
        self.enterContext(patch.object(pkg, "LOCKS", {p: pkg.src.digest(b"lock") for p in pkg.LOCKS}))
        self.enterContext(patch.object(pkg, "OCR", {p: pkg.src.digest(b"ocr") for p in pkg.OCR}))
        info = dict(schema=pkg.SCHEMA, revision="a" * 40, tree="b" * 40, locks=pkg.LOCKS,
                    qualified_release=False, all44_accepted=False, source_sha256="c" * 64,
                    wheel_sha256="d" * 64, proof_sha256="e" * 64)
        members = {name: b"payload" for name in pkg.runtime.REQUIRED}
        languages = ("en", "ms", "zh")
        members["locales/languages.json"] = pkg.src.canonical_json({k: {"label": k} for k in languages})
        for language in languages:
            members["locales/" + language + ".json"] = pkg.src.canonical_json({"common": {"language": language}})
        members.update({path: b"lock" for path in pkg.LOCKS})
        members[pkg.src.MANIFEST_PATH] = pkg.src.canonical_json({
            **info, "source_revision": info["revision"], "git_tree_id": info["tree"],
        })
        members[pkg.src.INVENTORY_PATH] = b"inventory"
        members["frontend/dist/index.html"] = b"html"
        members["frontend/dist/THIRD-PARTY-NOTICES.txt"] = b"notices"
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            for name, data in members.items():
                archive.writestr(name, data)
        pkg._stage(self.app, stream.getvalue(), b"sql",
                   {pkg.OCR_DIRECTORY + "/" + name: b"ocr" for name in pkg.OCR})
        for label in pkg.PROFILES:
            pkg._write(self.app, f"env/{label}/Scripts/python.exe", b"interpreter")
        files, directories = pkg._inventory(self.app)
        raw = pkg.src.canonical_json(dict(summary=info, files=files, directories=directories))
        pkg._write(self.app, pkg.MANIFEST, raw)
        return {**info, "manifest_sha256": pkg.src.digest(raw)}

    def test_actor_languages_checked_before_lazy_import(self):
        self._fixture()
        pkg.verify_languages(self.app)
        for name in ("languages.json", "ms.json", "en.json", "zh.json"):
            file = self.app / "locales" / name
            good = file.read_bytes()
            file.unlink()
            with self.assertRaisesRegex(ValueError, "language_assets"):
                pkg.verify(self.app)
            file.write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "language_assets"):
                pkg.verify_languages(self.app)
            file.write_bytes(good)

    def test_reopen_without_checkout_or_build_tools_and_detect_drift(self):
        pin = self._fixture()
        with patch.object(pkg.subprocess, "run", side_effect=AssertionError("unexpected process")):
            self.assertEqual(pkg.verify(self.app), pin)
            for name in ("env/backend/Scripts/python.exe", "backend/run.py", "frontend/dist/index.html",
                         "services/knowledge/uv.lock", pkg.GRANTS, pkg.OCR_DIRECTORY + "/msa.traineddata"):
                path = self.app / name
                original = path.read_bytes()
                path.write_bytes(b"x" * len(original))
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, "installation_mismatch"):
                    pkg.verify(self.app)
                path.write_bytes(original)
            (self.app / ".env").write_bytes(b"unexpected")
            with self.assertRaisesRegex(ValueError, "installation_mismatch"):
                pkg.verify(self.app)

    def test_reject_relabelled_revision_and_release_claims(self):
        self._fixture()
        manifest = self.app / pkg.MANIFEST
        doc = pkg.src.parse_json(manifest.read_bytes())
        doc["summary"]["revision"] = "0" * 40
        manifest.write_bytes(pkg.src.canonical_json(doc))
        with self.assertRaisesRegex(ValueError, "installation_identity_mismatch"):
            pkg.verify(self.app)
        doc["summary"]["qualified_release"] = True
        manifest.write_bytes(pkg.src.canonical_json(doc))
        with self.assertRaisesRegex(ValueError, "invalid_installation_manifest"):
            pkg.verify(self.app)


if __name__ == "__main__":
    unittest.main()
