"""Synthetic, offline portable application fixtures. No build subprocesses or installed code."""
from __future__ import annotations

import base64
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.release import runtime_bundle as runtime, source_bundle as src


REVISION = "c" * 40
MIGRATION = "nexaweave_storage/migrations/001.sql"
INFO = "nexaweave_knowledge-0.1.0.dist-info/"
OMIT = (
    "backend/scripts/validate_zep_cloud_integration.py", "backend/scripts/test_profile_format.py",
    "backend/app/utils/ocr_tessdata/eng.traineddata", "tests/sample.py", ".env.example",
)


def make_wheel(payload):
    entries = {INFO + "METADATA": b"Metadata-Version: 2.4\nName: nexaweave-knowledge\nVersion: 0.1.0\n",
               INFO + "WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
               **payload}
    rows = []
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, raw in entries.items():
            value = base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")
            rows.append(f"{name},sha256={value},{len(raw)}\n")
            archive.writestr(name, raw)
        archive.writestr(INFO + "RECORD", "".join(rows) + INFO + "RECORD,,\n")
    return stream.getvalue()


def make_source(files):
    # Exercise the actual source validator including historical baseline
    # reconciliation, both uv locks, both npm locks and the Git tree identity.
    historical = {f"original/{i}.txt": b"baseline" for i in range(128)}
    records = [{"path": p, "imported_path": p, "size": len(raw), "sha256": src.digest(raw)}
               for p, raw in historical.items()]
    files.update(historical)
    files["docs/upstream/archive-manifest.json"] = src.canonical_json({
        "archive_sha256": src.ARCHIVE_SHA256, "file_count": 128, "files": records,
    })
    files["docs/upstream/patches.json"] = src.canonical_json({"entries": []})
    for path in src.LOCKS:
        files[path] = (b'version = 1\npackage = []\n' if path.endswith(".lock") else
                       src.canonical_json({"lockfileVersion": 3, "packages": {}}))
    members = {p: ("100644", raw) for p, raw in files.items()}
    return src._zip(members, src._metadata(members, REVISION, src._tree_id(members)))


class PortableApplication(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / "source.zip"
        self.wheel = self.root / "nexaweave_knowledge-0.1.0-py3-none-any.whl"
        self.proof = self.root / "trusted.json"
        self.output = self.root / "runtime.zip"
        self.dist = self.root / "dist"
        (self.dist / "assets").mkdir(parents=True)
        self.package = {p: b"child\n" for p in runtime.CHILDREN}
        self.package[MIGRATION] = b"SELECT 1;\n"
        self.wheel.write_bytes(make_wheel(self.package))
        files = dict.fromkeys((*runtime.REQUIRED, *runtime.WEB_INPUTS, *OMIT), b"synthetic\n")
        files["services/knowledge/pyproject.toml"] = (
            b'[project]\nname = "nexaweave-knowledge"\nversion = "0.1.0"\n')
        files.update({runtime.KNOWLEDGE + p: data for p, data in self.package.items()})
        files["frontend/src/main.js"] = b"app"
        files["frontend/public/icon.png"] = b"icon"
        files["frontend/index.html"] = b"input"
        files["backend/app/services/testable.py"] = b"service"
        self.source.write_bytes(make_source(files))

        def origin(path):
            return {"source": path, "sha256": src.digest(files[path])}

        def emit(name, data, kind, **fields):
            (self.dist / name).write_bytes(data)
            return {"sha256": src.digest(data), "size": len(data), "kind": kind, **fields}

        self.receipt = {
            "schema": 1, "inputs": [origin(p) for p in sorted(runtime.WEB_INPUTS)],
            "node": "22.0.0", "vite": "7.0.0",
            "files": {
                "icon.png": emit("icon.png", b"icon", "public", inputs=[origin("frontend/public/icon.png")]),
                "index.html": emit("index.html", b"html", "asset", inputs=[origin("frontend/index.html")]),
                "THIRD-PARTY-NOTICES.txt": emit("THIRD-PARTY-NOTICES.txt", b"notice", "asset",
                                                inputs=[origin("LICENSE")]),
                "assets/main.js": emit("assets/main.js", b"ui", "chunk", entry=True,
                                       modules=["frontend/src/main.js"], lazy=[], imports=[], css=[], assets=[]),
            },
            "modules": {"frontend/src/main.js": {
                **origin("frontend/src/main.js"), "chunks": {"assets/main.js": 2}}},
        }
        self.proof.write_bytes(src.canonical_json(self.receipt))

    def invoke(self, *, verify=False, output=None, expected=0, **pins):
        args = ["verify" if verify else "build", "--dist", str(self.dist),
                "--revision", pins.get("revision", REVISION)]
        for key in ("source", "wheel", "proof"):
            path = getattr(self, key)
            args += ["--" + key, str(path), "--" + key + "-sha256",
                     pins.get(key, src.digest(path.read_bytes()))]
        if verify:
            args += ["--artifact", str(self.output), "--sha256",
                     pins.get("artifact", src.digest(self.output.read_bytes()))]
        else:
            args += ["--output", str(output or self.output)]
        captured = io.StringIO()
        with redirect_stdout(captured):
            status = runtime.main(args)
        self.assertEqual(status, expected, captured.getvalue())
        result = json.loads(captured.getvalue())
        self.assertFalse(result["qualified_release"])
        self.assertEqual(result["ok"], expected == 0)
        self.assertNotIn(str(self.root), captured.getvalue())
        return result

    def test_deterministic_and_positive_membership(self):
        built = self.invoke()
        self.assertEqual(built["artifact_sha256"], self.invoke(verify=True)["artifact_sha256"])
        copy = self.root / "second.zip"
        self.invoke(output=copy)
        self.assertEqual(copy.read_bytes(), self.output.read_bytes())
        with zipfile.ZipFile(copy) as archive:
            names = set(archive.namelist())
            self.assertFalse(names.intersection(OMIT))
            self.assertTrue(set(runtime.REQUIRED) <= names)
            self.assertIn("backend/app/services/testable.py", names)
            self.assertEqual(archive.read("frontend/dist/assets/main.js"), b"ui")
            manifest = json.loads(archive.read(src.MANIFEST_PATH))
            self.assertEqual(archive.read(manifest["wheel_path"]), self.wheel.read_bytes())
            self.assertEqual(manifest["source_sha256"], src.digest(self.source.read_bytes()))
            self.assertEqual(manifest["proof_sha256"], src.digest(self.proof.read_bytes()))
            self.assertEqual(names, {row["path"] for row in manifest["files"]} |
                             {src.MANIFEST_PATH, src.INVENTORY_PATH})
            for row in manifest["files"]:
                self.assertEqual(src.digest(archive.read(row["path"])), row["sha256"])

    def test_all_identity_pins_and_recomputed_source(self):
        for key in ("source", "proof", "wheel", "revision"):
            with self.subTest(key=key):
                self.invoke(expected=2, **{key: "0" * (40 if key == "revision" else 64)})
        self.source.write_bytes(self.source.read_bytes() + b"unexpected")
        self.assertEqual(self.invoke(expected=2)["error"], "zip_noncanonical")
        self.assertFalse(self.output.exists())

    def test_rehashed_wheel_with_valid_record_still_needs_source_match(self):
        for payload in ({**self.package, MIGRATION: b"changed"},
                        {p: data for p, data in self.package.items() if p != MIGRATION},
                        {**self.package, "nexaweave_knowledge/stdio.py": b"changed"},
                        {**self.package, "extras.pth": b"hook"},
                        {**self.package, INFO + "entry_points.txt": b"hook"}):
            self.wheel.write_bytes(make_wheel(payload))
            self.assertIn(self.invoke(expected=2)["error"], ("wheel_member", "wheel_source_mismatch"))
        self.assertFalse(self.output.exists())

    def test_rehashed_platform_specific_wheel_is_rejected(self):
        self.wheel.write_bytes(make_wheel({
            **self.package, INFO + "WHEEL":
            b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: cp311-cp311-win_amd64\n",
        }))
        self.assertEqual(self.invoke(expected=2)["error"], "wheel_platform")
        self.assertFalse(self.output.exists())

    def test_dist_is_an_exact_set_and_byte_match(self):
        extra = self.dist / "extra.js"
        extra.write_bytes(b"extra")
        self.assertEqual(self.invoke(expected=2)["error"], "ui_file_set")
        extra.unlink()
        chunk = self.dist / "assets/main.js"
        chunk.write_bytes(b"xx")
        self.assertEqual(self.invoke(expected=2)["error"], "ui_file_mismatch")
        chunk.unlink()
        self.assertEqual(self.invoke(expected=2)["error"], "ui_file_set")
        self.assertFalse(self.output.exists())

    def test_rehashed_receipt_cannot_change_committed_input(self):
        self.receipt["modules"]["frontend/src/main.js"]["sha256"] = "0" * 64
        self.proof.write_bytes(src.canonical_json(self.receipt))
        self.assertEqual(self.invoke(expected=2)["error"], "ui_source_mismatch")

    def test_exclusive_output_and_independent_verification(self):
        self.assertEqual(self.invoke(output=self.dist / "runtime.zip", expected=2)["error"],
                         "output_inside_dist")
        built = self.invoke()
        self.assertEqual(self.invoke(expected=2)["error"], "output_exists")
        self.assertEqual(src.digest(self.output.read_bytes()), built["artifact_sha256"])
        self.invoke(verify=True, artifact="0" * 64, expected=2)
        self.output.write_bytes(self.output.read_bytes() + b"trailing")
        self.assertEqual(self.invoke(verify=True, expected=2)["error"], "runtime_mismatch")


if __name__ == "__main__":
    unittest.main()
