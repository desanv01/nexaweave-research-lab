"""Small synthetic inventories. No package imports, provider calls or external fixtures."""
from __future__ import annotations

import base64
import contextlib
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.release import python_inventory as inventory


def record(payload, info):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    for path, raw in payload.items():
        encoded = base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).rstrip(b"=").decode()
        writer.writerow([path, "sha256=" + encoded, len(raw)])
    writer.writerow([info + "/RECORD", "", ""])
    return stream.getvalue().encode()


def fingerprint(raw):
    return len(raw), hashlib.sha256(raw).hexdigest()


class PythonInventoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name).resolve()
        self.root = self.work / "environment"
        self.site = self.root / "Lib/site-packages"
        self.scripts = self.root / "Scripts"
        self.scripts.mkdir(parents=True)
        (self.root / "pyvenv.cfg").write_bytes(b"include-system-site-packages = false\n")
        self.lock = self.work / "uv.lock"
        self.lock.write_bytes(b'version = 1\n[[package]]\nname = "demo"\nversion = "1.0"\n')
        self.output = self.work / "measurement.json"
        self.info = "demo-1.0.dist-info"

    def install(self, payload, name="demo", v="1.0", headers="", *, wheel=False):
        info = f"{name.replace('-', '_')}-{v}.dist-info"
        payload = {**payload, info + "/METADATA": (
            f"Metadata-Version: 2.4\nName: {name}\nVersion: {v}\nLicense-Expression: MIT\n{headers}\n").encode(),
            info + "/WHEEL": b"Wheel-Version: 1.0\nTag: py3-none-any\n"}
        payload[info + "/RECORD"] = record(payload, info)
        for path, raw in payload.items():
            target = self.site / path.replace("\\", "/")
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_bytes(raw)
        if wheel:
            file = self.work / (name + ".whl")
            with zipfile.ZipFile(file, "w") as archive:
                for path, raw in payload.items():
                    archive.writestr(path, raw)
            return file

    def check(self, status, *extra, output=None):
        output = output or self.output
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            rc = inventory.main(["--profile", "fixture", "--venv", str(self.root), "--lock", str(self.lock),
                                 "--output", str(output), *map(str, extra)])
        self.assertEqual(rc, {"complete": 0, "blocked": 1, "incomplete": 2}[status], stderr.getvalue())
        self.assertNotIn(str(self.work), stderr.getvalue())
        receipt = json.loads(output.read_bytes())
        self.assertEqual(receipt["status"], status)
        return receipt

    def test_windows_record_and_generated_files_are_all_measured(self):
        self.install({r"fitz\__init__.py": b"raise AssertionError", "a,b.dll": b"library",
                      r"..\..\Scripts\demo.exe": b"script", self.info + "/licenses/LICENSE": b"license"})
        (self.site / "_virtualenv.py").write_bytes(b"raise AssertionError")
        (self.site / "_virtualenv.pth").write_bytes(b"import _virtualenv\n")
        (self.site / "fitz/__pycache__").mkdir()
        (self.site / "fitz/__pycache__/__init__.cpython-312.pyc").write_bytes(b"bytecode")
        (self.scripts / "python.exe").write_bytes(b"launcher")
        expected = self.work / "selection.json"
        expected.write_bytes(b'{"demo":"1.0"}')
        receipt = self.check("complete", "--expected", expected)
        self.assertEqual(receipt["counts"]["generated"], 5)
        self.assertEqual(receipt["counts"]["by_kind"]["native"], 1)
        self.assertEqual(receipt["counts"]["files"], sum(p.is_file() for p in self.root.rglob("*")))
        self.assertEqual(receipt["components"][0]["license_expression"], "MIT")
        self.assertEqual(receipt["components"][0]["license_files"],
                         ["Lib/site-packages/" + self.info + "/licenses/LICENSE"])
        paths = {f["path"]: f for f in receipt["files"]}
        self.assertEqual(paths["Lib/site-packages/fitz/__init__.py"]["record_path"], r"fitz\__init__.py")
        self.assertEqual(paths["Scripts/demo.exe"]["owner"], "demo")
        other = self.work / "repeat.json"
        self.check("complete", "--expected", expected, output=other)
        self.assertEqual(self.output.read_bytes(), other.read_bytes())
        self.assertNotIn(str(self.work).encode(), other.read_bytes())

    def test_windows_setuptools_startup_is_exact(self):
        raw = (inventory.SHIM + " \n").encode()
        site = "Lib/site-packages"
        claims = {site + "/_distutils_hack/__init__.py": "setuptools"}
        self.assertEqual(inventory.digest(raw), inventory.WINDOWS_SETUPTOOLS_PTH)
        validate = inventory.validate_pth
        self.assertTrue(validate(raw, "setuptools", site, claims, set()))
        self.assertFalse(validate(raw, "other", site, claims, set()))
        self.assertFalse(validate(raw, "setuptools", site, {}, set()))
        self.assertFalse(validate(raw + b"import other\n", "setuptools", site, claims, set()))
        self.assertFalse(validate(raw, "setuptools", "lib/python3.11/site-packages",
                                  {"lib/python3.11/site-packages/_distutils_hack/__init__.py": "setuptools"}, set()))

        # A matching RECORD alone cannot authorize changed executable startup code.
        hook = b"test hook"
        self.lock.write_bytes(b'version = 1\n[[package]]\nname = "setuptools"\nversion = "84.2.1"\n')

        def install(content=raw, extra=None):
            self.install({"distutils-precedence.pth": content, "_distutils_hack/__init__.py": hook,
                          **(extra or {})}, "setuptools", "84.2.1")

        install()
        self.assertIn("unsafe_startup", {i["code"] for i in self.check("blocked")["issues"]})
        with patch.object(inventory, "WINDOWS_SETUPTOOLS_HOOK", inventory.digest(hook)):
            self.check("complete", output=self.work / "valid.json")
            install(content=raw.replace(b" \n", b"\n"))
            self.check("blocked", output=self.work / "altered.json")
            install(extra={"extra.pth": raw})
            self.check("blocked", output=self.work / "duplicate.json")

    def test_windows_setuptools_startup_rejects_other_version(self):
        self.lock.write_bytes(b'version = 1\n[[package]]\nname = "setuptools"\nversion = "84.2.2"\n')
        hook = b"test hook"
        self.install({"distutils-precedence.pth": (inventory.SHIM + " \n").encode(),
                      "_distutils_hack/__init__.py": hook}, "setuptools", "84.2.2")
        with patch.object(inventory, "WINDOWS_SETUPTOOLS_HOOK", inventory.digest(hook)):
            self.assertIn("unsafe_startup", {i["code"] for i in self.check("blocked")["issues"]})

    def test_posix_and_real_generated_pin(self):
        self.scripts.rename(self.root / "bin")
        self.site = self.root / "lib/python3.12/site-packages"
        self.install({"../../../bin/demo": b"script"})
        pins = self.work / "pins.json"
        pins.write_text(json.dumps({"pyvenv.cfg": inventory.digest((self.root / "pyvenv.cfg").read_bytes())}))
        self.check("complete", "--generated", pins)
        (self.root / "bin/python3").write_bytes(b"other")
        receipt = self.check("blocked", "--generated", pins, output=self.work / "changed.json")
        self.assertEqual(receipt["issues"][0]["code"], "generated_difference")

    def test_unowned_native_duplicate_and_changed_file_are_retained(self):
        self.install({"demo.dll": b"clean", "module.py": b"module"})
        (self.site / "demo.dll").write_bytes(b"other")
        (self.site / "module.py").unlink()
        (self.root / ".hidden.pyd").write_bytes(b"hidden")
        (self.site / "foreign.py").write_bytes(b"foreign")
        (self.scripts / "unlisted.exe").write_bytes(b"script")
        receipt = self.check("blocked")
        self.assertEqual(receipt["counts"]["unowned"], 3)
        self.assertEqual({item["code"] for item in receipt["issues"]},
                         {"record_missing", "record_difference", "unowned"})

    def test_selection_lock_and_unconditional_requirements(self):
        self.install({}, v="1.1", headers="Requires-Dist: other>=2\nRequires-Dist: maybe; extra == 'dev'\n")
        expected = self.work / "expected.json"
        expected.write_bytes(b'{"demo":"1.0","other":"2.0"}')
        receipt = self.check("blocked", "--expected", expected)
        self.assertEqual({i["code"] for i in receipt["issues"]},
                         {"not_in_lock", "missing_dependency", "missing_selected_version"})
        self.assertEqual(receipt["components"][0]["conditional_requires"], ["maybe"])

    def test_no_permissive_record_escapes(self):
        for path in ("../x", "../../../Scripts/x", "../../bin/x", "../../Scripts/d/x", "../..//x",
                     "a//b", "a/../b", "a/./x", r"\\server\folder", r"C:\file", "file:stream", "/etc/x",
                     "name.", "NUL.txt", "COM1", "a\\..\\x"):
            with self.subTest(path=path), self.assertRaises(inventory.InventoryError):
                inventory.record_path(path, inventory.WINDOWS_SITE)
        with self.assertRaises(inventory.InventoryError):
            inventory.record_path(r"fitz\__init__.py", "lib/python3.12/site-packages")

    def test_reject_case_and_separator_alias_in_record(self):
        self.install({"demo/a.py": b"one"})
        with (self.site / self.info / "RECORD").open("ab") as stream:
            stream.write(b"Demo\\a.py,,\n")
        self.assertEqual(self.check("incomplete")["reason"], "duplicate_owner")

    def test_reject_link_and_preserve_its_target(self):
        self.install({})
        os.link(self.lock, self.site / "link")
        self.assertEqual(self.check("incomplete")["reason"], "unsafe_entry")
        self.assertTrue(self.lock.exists())

    def test_refuse_startup_and_editable_source_without_disclosing_origin(self):
        self.install({"demo.pth": b"import never_import_this\n", self.info + "/direct_url.json":
                      b'{"url":"file:///private/location","dir_info":{"editable":true}}'})
        receipt = self.check("blocked")
        self.assertEqual({i["code"] for i in receipt["issues"]}, {"source_reference", "unsafe_startup"})
        self.assertNotIn("private/location", self.output.read_text())

    def test_overlay_requires_identical_wheel_payload(self):
        wheel = self.install({"knowledge/__init__.py": b"original"}, inventory.KNOWLEDGE, "0.1.0", wheel=True)
        receipt = self.check("complete", "--overlay-wheel", wheel)
        self.assertEqual(receipt["components"][0]["source"], "overlay")
        self.install({"knowledge/__init__.py": b"replacement"}, inventory.KNOWLEDGE, "0.1.0")
        changed = self.check("blocked", "--overlay-wheel", wheel, output=self.work / "other.json")
        self.assertEqual(changed["issues"][0]["code"], "wheel_difference")

    def test_only_the_exact_guarded_patch_and_locked_wheel(self):
        target = inventory.TARGET
        original, after = b"original", b"approved"
        wheel = self.install({target: original, "oasis/other.py": b"clean"}, "camel-oasis", "0.2.5", wheel=True)
        size, sha = fingerprint(wheel.read_bytes())
        with self.lock.open("ab") as stream:
            stream.write(('[[package]]\nname = "camel-oasis"\nversion = "0.2.5"\n'
                          f'wheels = [{{ hash = "sha256:{sha}", size = {size} }}]\n').encode())
        with patch.object(inventory, "BEFORE", fingerprint(original)), patch.object(inventory, "AFTER", fingerprint(after)):
            (self.site / target).write_bytes(after)
            missing = self.check("blocked")
            self.assertEqual(missing["issues"][0]["code"], "original_wheel_required")
            good = self.check("complete", "--oasis-wheel", wheel, output=self.work / "verified.json")
            self.assertEqual(good["modifications"][0]["wheel_sha256"], sha)
            (self.site / target).write_bytes(b"intermediate")
            rejected = self.check("blocked", "--oasis-wheel", wheel, output=self.work / "intermediate.json")
            self.assertFalse(rejected["modifications"])
            (self.site / target).write_bytes(after)
            (self.site / "oasis/other.py").write_bytes(b"wrong")
            changed = self.check("blocked", "--oasis-wheel", wheel, output=self.work / "other.json")
            self.assertIn("wheel_difference", {i["code"] for i in changed["issues"]})
            with wheel.open("ab") as stream:
                stream.write(b"x")
            bad = self.check("incomplete", "--oasis-wheel", wheel, output=self.work / "bad.json")
            self.assertEqual(bad["reason"], "unlocked_oasis_wheel")

    def test_mutation_after_hash_is_incomplete(self):
        self.install({"demo.py": b"original"})
        reconcile = inventory.Inventory.reconcile

        def mutate(instance):
            (self.site / "demo.py").write_bytes(b"changed")
            return reconcile(instance)

        with patch.object(inventory.Inventory, "reconcile", mutate):
            result = self.check("incomplete")
        self.assertEqual(result["reason"], "unstable_tree")
        self.assertNotIn("files", result)

    def test_timeout_interrupt_and_exclusive_output(self):
        self.install({})
        self.assertEqual(self.check("incomplete", "--timeout", "0.000000001")["reason"], "timeout")
        prior = self.output.read_bytes()
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(inventory.main(["--profile", "demo", "--venv", str(self.root),
                                             "--lock", str(self.lock), "--output", str(self.output)]), 2)
        self.assertEqual(self.output.read_bytes(), prior)
        with patch.object(inventory.os, "fsync", side_effect=[KeyboardInterrupt, None]):
            interrupted = self.check("incomplete", output=self.work / "interrupted.json")
        self.assertEqual(interrupted["reason"], "KeyboardInterrupt")
        self.assertFalse(list(self.work.glob(".inventory-*")))


if __name__ == "__main__":
    unittest.main()
