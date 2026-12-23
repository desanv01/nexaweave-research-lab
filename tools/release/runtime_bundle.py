"""Build or verify the portable application ZIP offline from independently pinned inputs.

Use absolute local paths on a quiescent copy. The UI receipt must already have
passed web_inventory. This tool checks its committed inputs and all output
bytes. Installed dependencies, services and OCR data are supplied separately.
Verification regenerates the entire ZIP and never extracts or executes it.
"""
from __future__ import annotations

import argparse
import io
from email.parser import BytesHeaderParser
import json
import os
from pathlib import Path
import stat
import sys
import tomllib
import zipfile

if __package__:
    from . import python_inventory as native, source_bundle as src, web_inventory as web
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from release import python_inventory as native, source_bundle as src, web_inventory as web


SCRIPTS = (
    "action_logger", "native_activity", "native_dependencies", "native_interview_cursor",
    "native_seed_posts", "run_parallel_simulation", "run_reddit_simulation",
    "run_twitter_simulation", "simulation_action_trace",
)
REQUIRED = (
    "LICENSE", *src.RETAINED_NOTICE_PATHS, "docs/upstream/import-notes.md", "docs/release/distribution.md",
    "docs/upstream/archive-manifest.json", "docs/upstream/patches.json",
    "backend/app/__init__.py", "backend/app/config.py", "backend/run.py",
    "backend/app/services/managed_imports.py", "backend/app/services/managed_postgres.py",
    "backend/app/services/graph_authority.py", "backend/app/services/transfer_service.py",
    "backend/app/services/managed_research_startup.py", "backend/app/services/native_controls.py",
    *("backend/scripts/" + name + ".py" for name in SCRIPTS),
    "services/knowledge/pyproject.toml", "backend/pyproject.toml", *src.LOCKS,
    "frontend/package.json", "package.json", ".python-version", ".node-version",
    "locales/languages.json", "locales/en.json", "locales/ms.json", "locales/zh.json",
    "tools/apply_native_import_patch.py", "tools/report_installed_knowledge.py",
    "tools/measure_research.py", "tools/score_research.py", "tools/run_research_measurement.py",
)
WEB_INPUTS = {"frontend/" + name for name in (
    "vite.config.js", "release-build.mjs", "package.json", "package-lock.json",
)}
KNOWLEDGE = "services/knowledge/src/"
CHILDREN = {"nexaweave_knowledge/" + name + ".py" for name in (
    "read_bootstrap", "read_runtime", "stdio", "source_bootstrap", "graph_channel", "graph_service",
)}


def require(condition, code):
    if not condition:
        src.fail(code)


def local(path, **kwargs):
    require(not path.drive.startswith("\\\\"), "local_path_required")
    return src.trusted_path(path, **kwargs)


def pinned(reader, path, sha, limit):
    require(src.HEX64.fullmatch(sha), "hash_invalid")
    data = reader.read(local(path), limit)
    require(src.digest(data) == sha, "input_hash_mismatch")
    return data


def knowledge_wheel(files, filename, data):
    project = tomllib.loads(files["services/knowledge/pyproject.toml"][1].decode())["project"]
    name = native.KNOWLEDGE
    version = native.version(project["version"])
    stem = name.replace("-", "_") + "-" + version
    info = stem + ".dist-info"
    require(project["name"] == name and filename == stem + "-py3-none-any.whl", "wheel_identity")
    expected = {path.removeprefix(KNOWLEDGE): (len(raw), src.digest(raw))
                for path, (_, raw) in files.items() if path.startswith(KNOWLEDGE)}
    require(CHILDREN <= expected.keys() and all(p.endswith((".py", ".sql")) for p in expected),
            "wheel_source_invalid")
    # Admit only the pure Python wheel's known generated metadata. No entry
    # points, installation schemes, startup hooks or additional payloads.
    metadata = {info + "/" + path for path in ("METADATA", "WHEEL", "top_level.txt", "RECORD")}
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = archive.infolist()
        require(len(members) <= src.MAX_FILES and all(
            m.filename in expected or m.filename in metadata for m in members), "wheel_member")
        require(all(m.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                    and not m.flag_bits & 1 and m.file_size <= src.MAX_FILE_BYTES
                    for m in members), "wheel_encoding")
        records = native.wheel_files(data, name, version)
        wheel = BytesHeaderParser().parsebytes(archive.read(info + "/WHEEL"))
        require(not wheel.defects and wheel.get_all("Wheel-Version") == ["1.0"]
                and wheel.get_all("Root-Is-Purelib") == ["true"]
                and wheel.get_all("Tag") == ["py3-none-any"], "wheel_platform")
        native.metadata_fields(archive.read(info + "/METADATA"), info)
        require({p: record for p, record in records.items() if p not in metadata} == expected,
                "wheel_source_mismatch")
    return "services/knowledge/dist/" + filename


def frontend(files, reader, dist, proof):
    receipt = src.parse_json(proof)
    rows = receipt.get("files")
    modules = receipt.get("modules")
    require(type(receipt.get("schema")) is int and receipt["schema"] == 1
            and isinstance(rows, dict) and {"index.html", "icon.png"} <= rows.keys()
            and len(rows) <= src.MAX_FILES and isinstance(modules, dict) and modules, "ui_proof")
    require(rows["index.html"]["kind"] == "asset" and rows["icon.png"]["kind"] == "public"
            and any(item["kind"] == "chunk" and item.get("entry") is True and path.endswith(".js")
                    for path, item in rows.items()), "ui_missing_entry")
    hashes = {}

    def check_input(item):
        path = web.safe(item["source"])
        if not path.startswith("frontend/node_modules/"):
            require(path in files, "ui_source_missing")
            if path not in hashes:
                hashes[path] = src.digest(files[path][1])
            require(hashes[path] == item["sha256"], "ui_source_mismatch")
        return path

    require({check_input(i) for i in receipt["inputs"]} == WEB_INPUTS, "ui_build_inputs")
    for key, module in modules.items():
        web.module_origin(key, module)
        check_input(module)
    require(web.NOTICES in rows and rows[web.NOTICES]["kind"] == "asset"
            and rows[web.NOTICES].get("inputs"), "missing_notices")
    require("frontend/src/main.js" in hashes, "ui_entry_missing")
    local(dist, directory=True)
    result = {}
    total = 0
    for path, kind in reader.tree(dist):
        if kind == "directory":
            continue
        native.safe_path(src.safe_name(path))
        require(path in rows and (path in ("index.html", "icon.png", web.NOTICES) or
                path.startswith("assets/") and path.endswith((
                    ".js", ".css", ".svg", ".png", ".jpg", ".webp", ".woff", ".woff2", ".ttf"
                ))), "ui_file_set")
        item = rows[path]
        require(item["kind"] in ("public", "asset", "chunk"), "ui_kind")
        inputs = {check_input(inp) for inp in item.get("inputs", [])}
        if item["kind"] == "public":
            source = "frontend/public/" + path
            require(inputs == {source} and item["sha256"] == hashes[source], "ui_public_mismatch")
        if path == "index.html":
            require("frontend/index.html" in inputs, "ui_html_source")
        data = reader.read(dist / path, src.MAX_FILE_BYTES)
        total += len(data)
        require(total <= src.MAX_SOURCE_BYTES, "ui_limit")
        require(type(item["size"]) is int and len(data) == item["size"]
                and src.digest(data) == item["sha256"], "ui_file_mismatch")
        result["frontend/dist/" + path] = ("100644", data)
    require(len(result) == len(rows), "ui_file_set")
    return result


def assemble(args):
    files, generated, manifest = src._verified_members(
        local(args.source), args.source_sha256, args.revision)
    inventory = generated[src.INVENTORY_PATH]
    require(src.parse_json(inventory)["schema_version"] == src.INVENTORY_SCHEMA_VERSION,
            "current_inventory_required")
    require(set(REQUIRED) <= files.keys(), "runtime_source_missing")
    payload = {path: item for path, item in files.items() if path in REQUIRED
               or path.startswith("backend/app/") and path.endswith(".py")
               and not path.startswith("backend/app/utils/ocr_tessdata/")}
    reader = web.Reader()
    wheel = pinned(reader, args.wheel, args.wheel_sha256, native.MAX_WHEEL)
    wheel_path = knowledge_wheel(files, args.wheel.name, wheel)
    payload[wheel_path] = ("100644", wheel)
    proof = pinned(reader, args.proof, args.proof_sha256, 32 << 20)
    payload.update(frontend(files, reader, args.dist, proof))
    reader.finish()
    total = sum(len(data) for _, data in payload.values())
    require(total <= src.MAX_SOURCE_BYTES and len(payload) <= src.MAX_FILES, "payload_limit")
    paths = {native.folded(native.safe_path(path)) for path in payload}
    require(len(paths) == len(payload) and not any(
        parent.as_posix() in paths for path in paths for parent in Path(path).parents
    ), "path_collision")
    identity = {
        "artifact_kind": "portable-application", "qualified_release": False, "all44_accepted": False,
        "source_revision": args.revision, "git_tree_id": manifest["git_tree_id"],
        "source_sha256": args.source_sha256, "wheel_sha256": args.wheel_sha256,
        "proof_sha256": args.proof_sha256, "inventory_sha256": src.digest(inventory),
        "payload_file_count": len(payload), "payload_total_bytes": total,
    }
    metadata = src.canonical_json({
        **identity, "schema_version": 1, "wheel_path": wheel_path,
        "external_prerequisites": ["interpreters", "Python dependencies", "local services",
                                   "OCR engine and language data", "embedding model"],
        "files": [{"path": path, "mode": mode, "size": len(data), "sha256": src.digest(data)}
                  for path, (mode, data) in sorted(payload.items())],
    })
    return src._zip(payload, (metadata, inventory)), identity


def write_new(path, data):
    # Exclusive create. On failure remove only the same regular file we created.
    with local(path, new=True).open("xb") as stream:
        owned = os.fstat(stream.fileno())
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        except OSError:
            stream.close()
            current = path.lstat()
            if stat.S_ISREG(current.st_mode) and os.path.samestat(owned, current):
                path.unlink()
            raise


class Parser(argparse.ArgumentParser):
    def error(self, message):
        src.fail("arguments_invalid")


def main(argv=None):
    try:
        parser = Parser(description=__doc__, allow_abbrev=False)
        commands = parser.add_subparsers(dest="operation", required=True)
        for operation in ("build", "verify"):
            command = commands.add_parser(operation, allow_abbrev=False)
            command.add_argument("--revision", required=True)
            command.add_argument("--dist", type=Path, required=True)
            for name in ("source", "wheel", "proof"):
                command.add_argument("--" + name, type=Path, required=True)
                command.add_argument("--" + name + "-sha256", required=True)
            if operation == "build":
                command.add_argument("--output", type=Path, required=True)
            else:
                command.add_argument("--artifact", type=Path, required=True)
                command.add_argument("--sha256", "--expected-sha256", required=True)
        args = parser.parse_args(argv)
        data, identity = assemble(args)
        if args.operation == "build":
            require(not args.output.is_relative_to(args.dist), "output_inside_dist")
            write_new(args.output, data)
        else:
            actual = pinned(web.Reader(), args.artifact, args.sha256, src.MAX_ARTIFACT_BYTES)
            require(actual == data, "runtime_mismatch")
        result = {"ok": True, **identity, "artifact_sha256": src.digest(data),
                  "operation": args.operation}
    except (src.BundleError, native.InventoryError, web.InventoryError) as error:
        result = {"ok": False, "error": str(error), "qualified_release": False}
    except Exception:
        result = {"ok": False, "error": "operation_failed", "qualified_release": False}
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
