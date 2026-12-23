"""Synthetic, offline npm and browser-delivery evidence fixtures."""
from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.release import web_inventory as web


REVISION = "4" * 40


def write(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)


def js(path, data):
    write(path, json.dumps(data).encode())


class WebInventoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "candidate"
        self.front = self.root / "frontend"
        self.cache = self.base / "cache"
        self.out = self.base / "report.json"
        self.proof = self.base / "provenance.json"
        for root, name in [(self.root, "app"), (self.front, "frontend")]:
            app = {"name": name, "version": "1.0.0",
                   "dependencies": {"a": "1.0.0", "@scope/b": "2.0.0"},
                   "optionalDependencies": {"alt": "1.0.0"}}
            entries = {"": app}
            for path, version, deps in [
                ("a", "1.0.0", {"dependencies": {"@scope/b": "1.0.0"}}),
                ("@scope/b", "2.0.0", {"peerDependencies": {"a": "1.0.0", "missing": "*"},
                                      "peerDependenciesMeta": {"missing": {"optional": True}}}),
                ("a/node_modules/@scope/b", "1.0.0", {}),
                ("alt", "1.0.0", {"optional": True, "os": ["!" + sys.platform]}),
            ]:
                package = path.split("node_modules/")[-1]
                loc = "node_modules/" + path
                manifest = {"name": package, "version": version, "license": "MIT", **deps}
                files = {"package.json": json.dumps(manifest).encode(), "index.js": b"export default 1"}
                files["LICENSE"] = b"fixture license"
                archive = io.BytesIO()
                with tarfile.open(fileobj=archive, mode="w:gz") as tar:
                    for filename, data in files.items():
                        info = tarfile.TarInfo("package/" + filename)
                        info.size = len(data)
                        tar.addfile(info, io.BytesIO(data))
                        if path != "alt":
                            write(root / loc / filename, data)
                pin = hashlib.sha512(archive.getvalue()).digest()
                key = pin.hex()
                cached = self.cache / "_cacache" / "content-v2" / "sha512" / key[:2] / key[2:4] / key[4:]
                write(cached, archive.getvalue())
                if path == "a":
                    self.cached = cached
                entries[loc] = {"version": version, **deps, "integrity": "sha512-" + base64.b64encode(pin).decode(),
                                "resolved": "https://registry.npmjs.org/" + package + "/-/"
                                            + package.split("/")[-1] + "-" + version + ".tgz"}
            js(root / "package.json", app)
            js(root / "package-lock.json", {"name": name, "version": "1.0.0",
                                            "lockfileVersion": 3, "packages": entries})

    def run_cli(self, *args, output=None):
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            result = web.main(["--root", str(self.root), "--revision", REVISION, "--output",
                               str(output or self.out), "--cache", str(self.cache), *map(str, args)])
        return result, stderr.getvalue()

    def refuses(self, reason, *args):
        result, message = self.run_cli(*args)
        self.assertEqual(result, 2)
        self.assertIn(reason, message)
        self.assertNotIn(str(self.base), message)
        self.assertFalse(self.out.exists())

    def edit_lock(self, edit):
        lockfile = self.front / "package-lock.json"
        lock = json.loads(lockfile.read_bytes())
        edit(lock["packages"])
        js(lockfile, lock)

    def test_nested_scoped_packages_and_optional_peer(self):
        self.assertEqual(self.run_cli(), (0, ""))
        data = json.loads(self.out.read_bytes())
        for label in ("root", "frontend"):
            bom = data["installs"][label]
            evidence = data["evidence"][label]
            self.assertEqual(len(bom["components"]), 3)
            self.assertEqual(evidence["declared"], 4)
            self.assertEqual(len(evidence["verifiedArchives"]), 3)
            self.assertEqual(evidence["omitted"]["node_modules/alt"]["reason"], "platform")
            self.assertIn({"ref": label + ":node_modules/a",
                           "dependsOn": [label + ":node_modules/a/node_modules/@scope/b"]}, bom["dependencies"])
            self.assertTrue(any(e["name"] == "missing" and e["to"] is None and e["optional"]
                                for e in evidence["edges"]))
        self.assertEqual(self.run_cli("--compare", self.out, output=self.base / "second.json"), (0, ""))
        self.assertNotIn(str(self.root).encode(), self.out.read_bytes())

    def test_without_cache_is_explicit(self):
        report = web.collect(self.root, REVISION)
        self.assertEqual(report["archiveVerification"], "not_requested")
        self.assertIsNone(report["web"])

    def test_missing_required_package(self):
        self.edit_lock(lambda entries: entries["node_modules/alt"].update(optional=False))
        self.refuses("missing_required_package")

    def test_installed_wrong_cpu(self):
        self.edit_lock(lambda entries: entries["node_modules/a"].update(cpu=["!" + web.target()["cpu"]]))
        self.refuses("incompatible_package")

    def test_missing_required_peer(self):
        self.edit_lock(lambda entries: entries["node_modules/@scope/b"].pop("peerDependenciesMeta"))
        self.refuses("missing_dependency")

    def test_reject_unsafe_names_and_ambiguous_keys(self):
        for bad in ("C:/escaped", "../other", "a\\b", "lib/CON.js", "src/alias.", "/x", "x//y"):
            with self.subTest(bad=bad), self.assertRaises(web.InventoryError):
                web.safe(bad)
        with self.assertRaisesRegex(web.InventoryError, "duplicate_json_key"):
            web.parse(b'{"version":1,"version":2}')

    def test_invalid_integrity_even_on_omission(self):
        self.edit_lock(lambda entries: entries["node_modules/alt"].update(integrity="sha512-A==="))
        self.refuses("invalid_integrity")

    def test_tampered_archive(self):
        write(self.cached, b"untrusted")
        self.refuses("cache_integrity")

    def test_tampered_installed_bytes(self):
        write(self.front / "node_modules/a/index.js", b"altered")
        self.refuses("changed_package_payload")

    def test_unknown_nested_dependency(self):
        write(self.front / "node_modules/a/node_modules/added/package.json", b"{}")
        self.refuses("unlocked_package")

    def test_unowned_installed_file(self):
        write(self.root / "node_modules/a/other.js", b"extra")
        self.refuses("extra_installed_file")

    def test_linked_file(self):
        os.link(self.front / "node_modules/a/index.js", self.base / "external")
        self.refuses("invalid_file")

    def test_atomic_publication(self):
        with patch.object(web.os, "rename" if os.name == "nt" else "link", side_effect=OSError):
            self.refuses("unavailable")
        self.assertEqual(set(self.base.iterdir()), {self.cache, self.root})
        write(self.out, b"preserve")
        self.assertEqual(self.run_cli()[0], 2)
        self.assertEqual(self.out.read_bytes(), b"preserve")

    def create_ui(self):
        dist = self.front / "dist"
        for name in ("index.html", "vite.config.js", "release-build.mjs", "public/icon.png"):
            write(self.front / name, name.encode())

        def source(name):
            return {"source": "frontend/" + name, "sha256": web.digest((self.front / name).read_bytes())}

        files = {}
        for name, raw in [("index.html", b"built"), ("icon.png", b"public/icon.png"),
                          ("assets/main.js", b"module"), ("assets/main.css", b"styles")]:
            write(dist / name, raw)
            files[name] = {"kind": "asset", "inputs": [], "sha256": web.digest(raw), "size": len(raw)}
        files["icon.png"].update(kind="public", inputs=[source("public/icon.png")])
        files["index.html"]["inputs"] = [source("index.html")]
        notice = b"=== a@1.0.0 / LICENSE ===\nfixture license\n\n"
        write(dist / web.NOTICES, notice)
        files[web.NOTICES] = dict(kind="asset", inputs=[source("node_modules/a/LICENSE")],
                                  sha256=web.digest(notice), size=len(notice))
        module = source("node_modules/a/index.js")
        module["chunks"] = {"assets/main.js": 6}
        files["assets/main.js"].update(kind="chunk", modules=[module["source"]], entry=True,
                                       imports=[], lazy=[], css=["assets/main.css"], assets=[])
        js(self.proof, {"schema": 1, "node": "24.14.1", "vite": "7.3.6", "files": files,
                        "inputs": [source(n) for n in ("vite.config.js", "release-build.mjs",
                                                      "package.json", "package-lock.json")],
                        "modules": {module["source"]: module}})
        return dist

    def test_generated_helpers_require_their_recorded_supplier(self):
        for key, name in web.HELPERS.items():
            path = "frontend/node_modules/" + name + "/package.json"
            self.assertEqual(web.module_origin(key, {"source": path}), path)
            with self.assertRaises(web.InventoryError):
                web.module_origin(key, {"source": None})
        with self.assertRaises(web.InventoryError):
            web.module_origin("virtual:unknown", {"source": "frontend/node_modules/vite/package.json"})

    def test_absent_or_rehashed_notice_is_rejected(self):
        dist = self.create_ui()
        proof = json.loads(self.proof.read_bytes())
        item = proof["files"].pop(web.NOTICES)
        (dist / web.NOTICES).unlink()
        js(self.proof, proof)
        self.refuses("missing_notices", "--provenance", self.proof)
        raw = b"incomplete"
        write(dist / web.NOTICES, raw)
        proof["files"][web.NOTICES] = dict(item, size=len(raw), sha256=web.digest(raw))
        js(self.proof, proof)
        self.refuses("notice_difference", "--provenance", self.proof)

    def test_built_files_and_embedded_mapping(self):
        dist = self.create_ui()
        report = self.base / "first.json"
        self.assertEqual(self.run_cli("--provenance", self.proof, output=report), (0, ""))
        self.assertEqual(json.loads(report.read_bytes())["web"]["embedded"],
                         {"frontend:node_modules/a": ["assets/main.js"]})
        write(dist / "assets/main.js", b"tamper")
        self.refuses("changed_distribution", "--provenance", self.proof)

    def test_added_distribution_file(self):
        write(self.create_ui() / "old.js", b"stale")
        self.refuses("distribution_file_set", "--provenance", self.proof)

    def test_stale_build_input(self):
        self.create_ui()
        write(self.front / "vite.config.js", b"changed")
        self.refuses("changed_build_input", "--provenance", self.proof)

    def test_dangling_chunk(self):
        self.create_ui()
        proof = json.loads(self.proof.read_bytes())
        proof["files"]["assets/main.js"]["lazy"] = ["unknown.js"]
        js(self.proof, proof)
        self.refuses("dangling_chunk", "--provenance", self.proof)

    def test_independent_capture_difference(self):
        self.create_ui()
        prior = self.base / "previous.json"
        self.assertEqual(self.run_cli("--provenance", self.proof, output=prior), (0, ""))
        self.refuses("inventory_difference", "--compare", prior)


if __name__ == "__main__":
    unittest.main()
