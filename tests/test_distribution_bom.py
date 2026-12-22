"""Offline synthetic distribution index contracts. No installs or subprocesses."""
from __future__ import annotations

import base64
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.release import distribution_bom as bom

REV = "a" * 40
PIN = "b" * 64


def python_receipt(label, lock):
    info = "Lib/site-packages/widget-1.0.dist-info"
    package = dict(name="widget", version="1.0", purl="pkg:pypi/widget@1.0", dist_info=info,
                   metadata_sha256=PIN, record_sha256=PIN, source="registry", license="MIT",
                   license_text_sha256=PIN, license_expression=None, license_classifiers=[],
                   wheel_sha256=None, requires=[], conditional_requires=["addon"])
    entries = [dict(owner="widget", path=path, kind=kind, sha256=PIN, bytes=1) for path, kind in (
        (info + "/METADATA", "metadata"), (info + "/RECORD", "metadata"), (info + "/LICENSE", "metadata"),
        ("Scripts/widget.exe", "script"), ("Lib/site-packages/widget.pyd", "native"))]
    return dict(schema=bom.py.SCHEMA, status="complete", files=entries, components=[package],
                counts=dict(components=1, files=len(entries), bytes=len(entries), issues=0),
                lock_sha256=bom.digest(lock), selection="compared", generated_pins="unverified",
                profile=label, issues=[], modifications=[])


class DistributionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.src = self.base / "source.zip"
        self.files = {"LICENSE": b"example", "THIRD_PARTY_NOTICES.md": b"notice"}
        self.receipts = {}
        for label, path in bom.PY_LOCKS.items():
            self.files[path] = f'# {label}\n[[package]]\nname="widget"\nversion="1.0"\n'.encode()
            self.receipts[label] = python_receipt(label, self.files[path])
        candidate = self.base / "candidate"
        for prefix in ("", "frontend/"):
            app = {"name": "app", "version": "1.0.0", "dependencies": {"example": "1.0.0"}}
            package = {"name": "example", "version": "1.0.0", "license": "MIT"}
            entry = dict(package, resolved="https://registry.npmjs.org/example/-/example-1.0.0.tgz",
                         integrity="sha512-" + base64.b64encode(bytes(64)).decode())
            lock = dict(app, lockfileVersion=3, packages={"": app, "node_modules/example": entry})
            for name, data in (("package.json", app), ("package-lock.json", lock),
                               ("node_modules/example/package.json", package)):
                path = candidate / prefix / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(bom.encode(data))
                if not name.startswith("node_modules"):
                    self.files[prefix + name] = path.read_bytes()
        self.archive()
        web = bom.npm.collect(candidate, REV)
        path = "frontend/node_modules/example/package.json"
        module = dict(source=path, sha256=bom.digest((candidate / path).read_bytes()), chunks={"a.js": 4})
        web["web"] = {"inputs": [], "modules": {path: module}, "embedded": {"frontend:node_modules/example": ["a.js"]},
                      "files": {"icon.png": {"kind": "public", "sha256": PIN},
                                "index.html": {"kind": "asset", "sha256": PIN},
                                "a.js": {"kind": "chunk", "modules": [path], "sha256": PIN}}}
        self.receipts["web"] = web
        self.service = dict(kind="service", name="graph", dependsOn=["runtime"], version="1.2",
                            files={"COPYING": PIN, "NOTICE": PIN}, sha256=PIN, license="Example")
        self.receipts["external"] = dict(schema=1, components=[self.service])
        self.receipts["extra"] = dict(schema=1, components=[dict(kind="native", name="runtime")])

    def archive(self):
        with zipfile.ZipFile(self.src, "w") as archive:
            archive.comment = REV.encode()
            for name, raw in self.files.items():
                archive.writestr(name, raw)

    def invoke(self, tag="first", *extra, reverse=False):
        target = self.base / tag
        target.mkdir(exist_ok=True)
        args = ["--source", self.src, "--revision", REV, "--output", target / "bom",
                "--evidence", target / "evidence", *extra]
        for label in sorted(self.receipts, reverse=reverse):
            path = self.base / (label + ".json")
            path.write_bytes(bom.encode(self.receipts[label]))
            key = "python" if label in bom.PY_LOCKS else "web" if label == "web" else "external"
            args.extend(["--" + key, path])
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            result = bom.main(list(map(str, args)))
        return result, errors.getvalue()

    def refuse(self, *args):
        status, message = self.invoke("bad", *args)
        self.assertEqual(status, 2)
        self.assertNotIn(str(self.base), message)
        self.assertFalse((self.base / "bad/bom").exists())
        self.assertFalse((self.base / "bad/evidence").exists())

    def test_per_artifact_hashes_references_and_rights(self):
        folder = self.base / "artifacts"
        folder.mkdir()
        self.assertEqual(self.invoke("first", "--artifacts", folder), (0, ""))
        raw = (self.base / "first/bom").read_bytes()
        report = json.loads((self.base / "first/evidence").read_bytes())
        self.assertIn("diagnostic_git_archive", report["gaps"])
        self.assertIn("external:runtime:hash", report["gaps"])
        self.assertFalse(report["qualified_release"])
        self.assertEqual(report["index_sha256"], bom.digest(raw))
        self.assertEqual(len(report["artifacts"]), 7)
        documents = [raw]
        for name, sha in report["artifacts"].items():
            data = (folder / name).read_bytes()
            self.assertEqual(bom.digest(data), sha)
            self.assertIn(sha.encode(), raw)
            documents.append(data)
        for data in documents:
            doc = json.loads(data)
            self.assertEqual(doc["specVersion"], "1.6")
            self.assertEqual(doc["compositions"][0]["aggregate"], "incomplete")
            refs = {doc["metadata"]["component"]["bom-ref"], *(item["bom-ref"] for item in doc["components"])}
            self.assertEqual(len(refs), len(doc["components"]) + 1)
            links = {r["ref"]: r["dependsOn"] for r in doc["dependencies"]}
            self.assertEqual(set(links), refs)
            self.assertTrue(all(set(deps) <= refs for deps in links.values()))
        all_links = {r["ref"]: r["dependsOn"] for r in json.loads(raw)["dependencies"]}
        self.assertEqual(all_links["external:graph"], ["external:runtime"])
        self.assertEqual(all_links["web:a.js"], ["frontend:node_modules/example"])
        self.assertIn("knowledge:widget", all_links)
        self.assertIn("backend:widget", all_links)
        self.assertEqual(report["rights"]["external:graph"]["texts"], self.service["files"])
        self.assertEqual(report["rights"]["knowledge:widget"]["declared"], "MIT")
        self.assertIsNone(report["rights"]["knowledge:widget"]["concluded"])
        self.assertNotIn(str(self.base).encode(), raw)

    def test_instance_changes_separate_from_payload(self):
        self.assertEqual(self.invoke(), (0, ""))
        first = self.base / "first/bom"
        package = self.receipts["backend"]
        package["profile"] = "second"
        package["files"][3]["sha256"] = "c" * 64
        package["files"][1]["sha256"] = package["components"][0]["record_sha256"] = "d" * 64
        self.assertEqual(self.invoke("second", "--compare", first, reverse=True), (0, ""))
        self.assertEqual(first.read_bytes(), (self.base / "second/bom").read_bytes())
        self.assertNotEqual((self.base / "first/evidence").read_bytes(), (self.base / "second/evidence").read_bytes())
        package["files"][4]["sha256"] = "e" * 64
        self.refuse("--compare", first)

    def test_unowned_blocked_diagnostic_and_incomplete_refusal(self):
        receipt = self.receipts["knowledge"]
        receipt["files"][3]["owner"] = None
        self.refuse()
        receipt.update(status="blocked", issues=[{"code": "unowned", "item": "PRIVATE_SENTINEL"}])
        receipt["counts"]["issues"] = 1
        self.assertEqual(self.invoke(), (0, ""))
        self.assertIn(b"knowledge:blocked", (self.base / "first/bom").read_bytes())
        self.assertNotIn(b"PRIVATE_SENTINEL", (self.base / "first/bom").read_bytes())
        receipt["status"] = "incomplete"
        self.refuse()

    def test_wrong_hash_or_revision_or_lock(self):
        self.refuse("--source-sha256", PIN)
        self.refuse("--revision", "1" * 40)
        self.receipts["backend"]["lock_sha256"] = self.receipts["knowledge"]["lock_sha256"]
        self.refuse()

    def test_invalid_external_dependencies_and_duplicates(self):
        self.service["dependsOn"] = ["missing"]
        self.refuse()
        self.service["dependsOn"] = []
        self.receipts["extra"]["components"].append(self.service)
        self.refuse()

    def test_missing_package_and_modified_manifest_refused(self):
        data = self.receipts["web"]
        packages = data["evidence"]["root"]["packages"]
        packages["node_modules/example"]["new.js"] = PIN
        self.refuse()
        del packages["node_modules/example"]["new.js"]
        data["installs"]["frontend"]["components"].clear()
        self.refuse()

    def test_unmapped_or_modified_browser_input_refused(self):
        web = self.receipts["web"]["web"]
        module = next(iter(web["modules"].values()))
        module["sha256"] = PIN
        self.refuse()
        module["sha256"] = self.receipts["web"]["evidence"]["frontend"]["packages"]["node_modules/example"]["package.json"]
        web["embedded"].clear()
        self.refuse()

    def test_bundle_verifier_mandatory_when_manifest_present(self):
        self.files[bom.bundle.MANIFEST_PATH] = b"{}"
        self.archive()
        self.refuse()
        with patch.object(bom.bundle, "_verified_members", return_value=(
                {k: ("100644", v) for k, v in self.files.items()},
                {bom.bundle.INVENTORY_PATH: b'{"schema_version":2}'}, {"git_tree_id": REV})) as verify:
            self.assertEqual(self.invoke("first", "--source-sha256", bom.digest(self.src.read_bytes())), (0, ""))
            verify.assert_called_once()
        self.assertNotIn(b"diagnostic_git_archive", (self.base / "first/bom").read_bytes())

    def test_exclusive_publication(self):
        self.assertEqual(self.invoke(), (0, ""))
        prior = (self.base / "first/bom").read_bytes()
        self.service["version"] = "9"
        self.assertEqual(self.invoke()[0], 2)
        self.assertEqual(prior, (self.base / "first/bom").read_bytes())


if __name__ == "__main__":
    unittest.main()
