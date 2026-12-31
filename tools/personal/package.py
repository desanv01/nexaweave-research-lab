"""Build a private Windows version from exact Git blobs. No in-place upgrades.

Use a trusted launcher, a quiescent checkout at the requested full SHA and a
private parent directory. The caller owns staging, cleanup and activation.
Keep the returned manifest_sha256 separately and match it before every launch.
An inventory stored next to the files cannot on its own authenticate them.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time
from threading import Event
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import zipfile

from . import progress

if __package__ == "personal":
    from release import runtime_bundle as runtime
else:
    from tools.release import runtime_bundle as runtime

src, native, web = runtime.src, runtime.native, runtime.web

# Reviewed Git blob hashes, independent of the working tree's line endings.
LOCKS = {
    "backend/uv.lock": "6942f538aeabc825b848c2253d39451fc33a1a39d8ee0521f6d290e9f8614c1a",
    "services/knowledge/uv.lock": "9031dd2711743a9f8c399548275d66449033c93710e3ebbeda933df84d406b09",
    "frontend/package-lock.json": "c876dacece535cd1802cb158aa5cb1b2bff949a4d74575769523175fc5a4501b",
    "package-lock.json": "d939cbcfd977fc95bd6f85f3297df20ed5d821605ecf1a08ee89f83cc4591818",
}
OCR_DIRECTORY = "backend/app/utils/ocr_tessdata"
OCR = {
    "eng.traineddata": "7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2",
    "chi_sim.traineddata": "a5fcb6f0db1e1d6d8522f39db4e848f05984669172e584e8d76b6b3141e1f730",
    "msa.traineddata": "e41a3e5febfec50c90371eb1cbb17a48b10cad387900e3420b1f134c1b766cba",
    "LICENSE": "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30",
}
PROFILES = {
    "knowledge": ("services/knowledge", "3.12.13", ("graph", "execution", "source-pdf")),
    "backend": ("backend", "3.11.15", ("native-store", "native-temporal")),
}
# SHA-256 of the canonical {normalized_name: version} selections independently
# verified on Windows for these four locks, including the installed overlay.
SELECTIONS = {
    "backend": "a8b6b1ae97546441170374d5931732aa40ad2d342adf999c669dcc9069fcc377",
    "knowledge": "94abffa0aa8c1a361484cc91c2fe56809e82231a02c89692b8b1f8f32d8f32a6",
}
GRANTS = "tools/release/runtime-grants.sql"
MANIFEST = ".mirofish-release/personal.json"
LIMIT = 32 << 20
SCHEMA = "nexaweave-personal-windows-x64-v1"


def _require(condition, code):
    if not condition:
        raise ValueError(code)


def _directory(path: Path) -> Path:
    _require(path.is_absolute() and not path.drive.startswith("\\\\"), "local_path_required")
    native.boundary(path)
    return path


def _write(root: Path, name: str, data: bytes):
    # No extractall, no merging with existing files, no path traversal.
    target = root / native.safe_path(name)
    parent = target.parent
    pending = []
    while parent != root and not os.path.lexists(parent):
        pending.append(parent)
        parent = parent.parent
    _directory(parent)
    for directory in reversed(pending):
        directory.mkdir()
    with target.open("xb") as stream:
        stream.write(data)


def _read(path: Path, limit=LIMIT) -> bytes:
    return native.read_stable(path, limit, lambda: None, capture=True)[2]


def _ocr(source):
    root = Path(os.environ.get("NEXAWEAVE_OCR_DIR", source / OCR_DIRECTORY))
    try:
        _directory(root)
        result = {}
        for name, pin in OCR.items():
            data = _read(root / name, 5 << 20)
            _require(src.digest(data) == pin, "ocr_hash")
            result[OCR_DIRECTORY + "/" + name] = data
        return result
    except (ValueError, OSError):
        raise ValueError("ocr_assets_missing_or_changed") from None


def _environment(scratch, offline):
    # Explicit cache and interpreter locations are the only build overrides.
    keep = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "PATH", "PATHEXT", "USERPROFILE",
            "LOCALAPPDATA", "APPDATA", "HOMEDRIVE", "HOMEPATH", "OS", "PROGRAMFILES",
            "PROGRAMDATA", "COMSPEC", "NUMBER_OF_PROCESSORS", "ALLUSERSPROFILE"}
    env = {k.upper(): v for k, v in os.environ.items() if k.upper() in keep}
    for key in ("UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR", "NPM_CONFIG_CACHE"):
        if key in os.environ:
            env[key] = str(_directory(Path(os.environ[key])))
    if "NPM_CONFIG_CACHE" not in env:
        env["NPM_CONFIG_CACHE"] = str(_directory(Path(env["LOCALAPPDATA"])) / "npm-cache")
        cache = Path(env["NPM_CONFIG_CACHE"])
        if os.path.lexists(cache):
            _directory(cache)
    env.update(TEMP=str(scratch), TMP=str(scratch), SOURCE_DATE_EPOCH="1704067200",
               UV_LINK_MODE="copy", UV_PYTHON_DOWNLOADS="never", UV_NO_PROGRESS="1",
               PYTHON_DOTENV_DISABLED="1", FLASK_SKIP_DOTENV="1", PYTHONDONTWRITEBYTECODE="1",
               NPM_CONFIG_USERCONFIG=str(scratch / "empty-user.npmrc"),
               NPM_CONFIG_GLOBALCONFIG=str(scratch / "empty-global.npmrc"),
               NPM_CONFIG_UPDATE_NOTIFIER="false", NPM_CONFIG_IGNORE_SCRIPTS="true")
    if offline:
        env.update(UV_OFFLINE="1", NPM_CONFIG_OFFLINE="true")
    return env


def _run(phase, cwd, env, *args):
    try:
        result = subprocess.run(args, cwd=cwd, env=env, shell=False, timeout=1200,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, check=True)
        return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        # Tool diagnostics can include paths, registry URLs and local settings.
        raise ValueError(phase + "_failed") from None


def _tool(name):
    path = shutil.which(name)
    _require(path, name + "_required")
    return runtime.local(Path(path))


def _tools(scratch, env):
    uv, node = _tool("uv.exe"), _tool("node.exe")
    npm = runtime.local(node.parent / "node_modules/npm/bin/npm-cli.js")
    _require(_run("uv", scratch, env, uv, "--version").split()[:2] == [b"uv", b"0.11.25"],
             "uv_0.11.25_required")
    _require(_run("node", scratch, env, node, "--version") == b"v24.14.1", "node_24.14.1_required")
    version = _run("npm", scratch, env, node, npm, "--version")
    _require(re.fullmatch(rb"11\.\d+\.\d+", version), "bundled_npm_11_required")
    return uv, node, npm, version.decode("ascii")


def _build(source, revision, scratch, env, tools):
    uv, node, npm, npm_version = tools
    archive = scratch / "source.zip"
    sha = src.build_bundle(source, revision, archive)["artifact_sha256"]
    files, _, _ = src._verified_members(archive, sha, revision)
    _require({name: src.digest(files[name][1]) for name in src.LOCKS} == LOCKS, "lock_pin_mismatch")
    _require(GRANTS in files and files[".node-version"][1].strip() == b"24.14.1", "source_incomplete")
    root = scratch / "source"
    root.mkdir()
    for name, (_, data) in files.items():
        _write(root, name, data)

    # Invoke npm's JS entry point directly. No shell, batch expansion or lifecycle scripts.
    for project in (root, root / "frontend"):
        _run("npm_ci", project, env, node, npm, "ci", "--ignore-scripts",
             "--include=optional", "--include=dev", "--no-fund", "--no-audit")
    proof = scratch / "proof.json"
    _run("frontend", root, env, node, "frontend/release-build.mjs", "--output", proof)
    web_receipt = web.collect(root, revision, cache=Path(env["NPM_CONFIG_CACHE"]), provenance=proof)

    constraints = scratch / "build-constraints.txt"
    _write(scratch, constraints.name, b"setuptools==84.0.0\n")
    _run("knowledge_wheel", root, env, uv, "--no-config", "build", "--wheel",
         "--build-constraints", constraints, "--python", "3.12.13", "--out-dir", scratch,
         "services/knowledge")
    wheel, = scratch.glob("*.whl")
    args = SimpleNamespace(source=archive, source_sha256=sha, revision=revision,
                           wheel=wheel, wheel_sha256=src.digest(_read(wheel)),
                           proof=proof, proof_sha256=src.digest(_read(proof)),
                           dist=root / "frontend/dist")
    data, identity = runtime.assemble(args)
    summary = dict(revision=revision, tree=identity["git_tree_id"], locks=LOCKS.copy(),
                   qualified_release=False, all44_accepted=False, schema=SCHEMA,
                   source_sha256=sha, runtime_sha256=src.digest(data),
                   wheel_sha256=args.wheel_sha256, proof_sha256=args.proof_sha256,
                   web_sha256=src.digest(web.encode(web_receipt)), npm=npm_version,
                   node="24.14.1", uv="0.11.25")
    return data, files[GRANTS][1], summary


def verify_languages(app):
    """The rule-based actor generator loads sibling locales on first use.

    Check the same layout during assembly and on reopen. No language files
    may be resolved relative to the operator's working directory.
    """
    try:
        root = _directory(app / "locales")
        registry = src.parse_json(_read(root / "languages.json"))
        for tag in ("en", "ms", "zh"):
            name = registry[tag]["label"]
            text = src.parse_json(_read(root / (tag + ".json")))["common"]["language"]
            if not all(isinstance(value, str) and value.strip() for value in (name, text)):
                raise ValueError
    except (KeyError, TypeError, ValueError, OSError, native.InventoryError):
        raise ValueError("language_assets") from None


def _stage(app, data, grants, ocr):
    expected = {}
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for member in archive.infolist():
            raw = archive.read(member)
            _write(app, member.filename, raw)
            expected[member.filename] = src.digest(raw)
    for path, raw in {GRANTS: grants, **ocr}.items():
        _write(app, path, raw)
        expected[path] = src.digest(raw)
    verify_languages(app)
    return expected


def _environment_files(app, uv, env, label):
    project, version, extras = PROFILES[label]
    prefix = app / "env" / label
    py = prefix / "Scripts/python.exe"
    wheel, = (app / "services/knowledge/dist").glob("*.whl")
    options = [arg for extra in extras for arg in ("--extra", extra)]
    child = dict(env, UV_PROJECT_ENVIRONMENT=str(prefix))
    _require(not os.path.lexists(prefix), "environment_exists")
    _run(label + "_sync", app / project, child, uv, "--no-config", "sync", "--locked",
         "--no-dev", "--no-install-project", "--no-build-package", "torch", "--python", version,
         *options)
    _run(label + "_overlay", app, child, uv, "--no-config", "pip", "install", "--offline",
         "--no-deps", "--python", py, wheel)
    _run(label + "_check", app, child, uv, "--no-config", "pip", "check", "--offline", "--python", py)

    # Check installed files, RECORDs, startup hooks and the complete overlay
    # before executing either new interpreter or making the OASIS correction.
    report = native.Inventory(SimpleNamespace(
        venv=prefix, profile=label, lock=app / project / "uv.lock", expected=None,
        generated=None, overlay_wheel=wheel, oasis_wheel=None, timeout=1200)).build()
    packages = {c["name"]: c["version"] for c in report["components"]}
    _require(report["status"] == "complete" and report["lock_sha256"] == LOCKS[project + "/uv.lock"]
             and src.digest(src.canonical_json(packages)) == SELECTIONS[label], label + "_inventory")
    files = {f"env/{label}/" + f["path"]: f["sha256"] for f in report["files"]}
    if label == "backend":
        _require(packages.get("torch") == "2.13.0" and packages.get("camel-ai") == "0.2.78"
                 and packages.get("camel-oasis") == "0.2.5", "native_package_mismatch")
        target = "env/backend/" + native.WINDOWS_SITE + "/" + native.TARGET
        _require(files.get(target) == native.BEFORE[1], "unexpected_oasis_source")
        for action in ("--apply", "--check"):
            _run("oasis_patch", app, child, py, "-IB", "tools/apply_native_import_patch.py", action)
        files[target] = native.AFTER[1]
    imports = "import flask, torch" if label == "backend" else "import graphiti_core"
    probe = (
        "import sys, platform, tempfile, struct, psycopg, pymupdf, temporalio, nexaweave_knowledge\n"
        "with tempfile.TemporaryFile() as file: file.write(b'check')\n"
        + imports + "\n"
        "print(platform.python_version(), sys.implementation.name, struct.calcsize('P'), "
        "sys.prefix != sys.base_prefix)\n"
    )
    output = _run(label + "_probe", app, child, py, "-IB", "-c", probe)
    _require(output == (version + " cpython 8 True").encode(), label + "_interpreter_mismatch")
    return files, packages


def _inventory(app):
    # Directory metadata can settle after a Windows process exits. Discard
    # the entire unstable traversal, never relax the final two-pass equality.
    boundary = native.boundary(app)
    baseline = None
    for attempt in range(2):
        try:
            result = _consistent_inventory(app, baseline)
            _require(native.boundary(app) == boundary, "installation_changed")
            return result
        except native.InventoryError as error:
            if attempt or str(error) != "directory_changed":
                raise
            baseline = getattr(error, "baseline", None)
            progress.event("inventory", "retry", reason="directory_changed", fields=error.fields)
            time.sleep(.35)
            _require(native.boundary(app) == boundary, "installation_changed")


def _compare_observations(dirs, entries, after_dirs, after_entries, unstable):
    if dirs.keys() != after_dirs.keys() or entries.keys() != after_entries.keys():
        raise native.InventoryError("installation_changed", fields={"paths"})
    for name, old in entries.items():
        if old != after_entries[name]:
            raise native.InventoryError("installation_changed", fields=native.changed_fields(old, after_entries[name]))
    for name, old in dirs.items():
        if old != after_dirs[name]:
            # Identify the changed relative directory without exposing its name.
            ref = hashlib.sha256(name.encode("utf-8")).hexdigest()[:16]
            progress.event("inventory", "changed", directory_ref=ref,
                           fields=native.changed_fields(old, after_dirs[name]))
        native.check_directory(old, after_dirs[name], unstable)


def _hash_inventory(app, entries):
    """Overlap Windows file opens without relaxing either snapshot or the handle checks."""
    names = [name for name in entries if name != MANIFEST]
    stopped = Event()

    def read_batch(batch):
        result = {}
        try:
            for name in batch:
                if stopped.is_set():
                    break
                result[name] = native.read_stable(
                    app / name, native.MAX_BYTES, lambda: None, expected=entries[name])[0]
        except BaseException:
            stopped.set()
            raise
        return result

    if len(names) < 256:
        return read_batch(names)
    # Only four tasks, even for a full Python installation. Wait for all open
    # handles to close before returning or allowing the caller to handle an error.
    workers = 4
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="inventory") as pool:
        groups = pool.map(read_batch, (names[i::workers] for i in range(workers)))
        values = {name: digest for group in groups for name, digest in group.items()}
    return {name: values[name] for name in names}


def _consistent_inventory(app, baseline=None):
    # Enumerate independently. Manifest paths never determine what we open.
    root = native.boundary(app)
    unstable = set()
    progress.event("inventory", "enumerating")
    dirs, entries = native.snapshot(app, lambda: None, unstable=unstable)
    if baseline:
        # Time may have settled between attempts. A path, identity, mode,
        # link-count or file change during the wait is never retryable.
        _compare_observations(*baseline, dirs, entries, set())
    progress.event("inventory", "hashing")
    hashes = _hash_inventory(app, entries)
    progress.event("inventory", "rechecking")
    _require(root == native.boundary(app), "installation_changed")
    after_dirs, after_entries = native.snapshot(app, lambda: None, unstable=unstable)
    _compare_observations(dirs, entries, after_dirs, after_entries, unstable)
    if unstable:
        error = native.InventoryError("directory_changed", fields=unstable)
        error.baseline = (dirs, entries)
        raise error
    return hashes, sorted(dirs)


def verify(app: Path) -> dict:
    """Read-only. Does not require build tools or run any installed code."""
    _directory(app)
    verify_languages(app)
    _directory(app / ".mirofish-release")
    raw = _read(app / MANIFEST)
    document = src.parse_json(raw)
    info = document.get("summary")
    _require(isinstance(info, dict) and info.get("schema") == SCHEMA
             and info.get("qualified_release") is False and info.get("all44_accepted") is False
             and info.get("locks") == LOCKS and src.HEX40.fullmatch(str(info.get("revision")))
             and src.HEX40.fullmatch(str(info.get("tree"))), "invalid_installation_manifest")
    files, directories = _inventory(app)
    required = {*runtime.REQUIRED, GRANTS, src.MANIFEST_PATH, src.INVENTORY_PATH,
                "frontend/dist/index.html", "frontend/dist/THIRD-PARTY-NOTICES.txt",
                *("env/" + label + "/Scripts/python.exe" for label in PROFILES)}
    pins = {**LOCKS, **{OCR_DIRECTORY + "/" + name: pin for name, pin in OCR.items()}}
    _require(required <= files.keys() and all(files.get(k) == v for k, v in pins.items())
             and files == document.get("files") and directories == document.get("directories")
             and raw == _read(app / MANIFEST), "installation_mismatch")
    runtime_info = src.parse_json(_read(app / src.MANIFEST_PATH))
    _require(runtime_info.get("source_revision") == info["revision"]
             and runtime_info.get("git_tree_id") == info["tree"]
             and runtime_info.get("qualified_release") is False
             and all(runtime_info.get(k) == info.get(k) and src.HEX64.fullmatch(str(info.get(k)))
                     for k in ("source_sha256", "wheel_sha256", "proof_sha256")),
             "installation_identity_mismatch")
    return {**info, "manifest_sha256": src.digest(raw)}


def install(source: Path, app: Path, revision: str, offline: bool = False) -> dict:
    """Create one non-relocatable installation in a new absolute directory."""
    _require(os.name == "nt" and platform.machine().lower() in ("amd64", "x86_64")
             and sys.version_info[:2] == (3, 12) and sys.maxsize > 2**32, "windows_x64_python312_required")
    _require(type(offline) is bool and isinstance(revision, str) and src.HEX40.fullmatch(revision),
             "invalid_install_request")
    _directory(source)
    runtime.local(app, new=True)
    native.safe_path(app.name)
    _require(not app.is_relative_to(source), "destination_inside_source")
    ocr = _ocr(source)
    with TemporaryDirectory(prefix="nw-", dir=app.parent) as directory:
        scratch = Path(directory)
        env = _environment(scratch, offline)
        tools = _tools(scratch, env)
        data, grants, info = _build(source, revision, scratch, env, tools)
        runtime.local(app, new=True)
        app.mkdir()
        expected = _stage(app, data, grants, ocr)
        (app / "env").mkdir()
        packages = {}
        for label in PROFILES:
            files, packages[label] = _environment_files(app, tools[0], env, label)
            expected.update(files)
    actual, directories = _inventory(app)
    _require(expected == actual, "post_install_mismatch")
    info.update(offline=offline, files=len(actual), packages={k: len(v) for k, v in packages.items()})
    raw = src.canonical_json(dict(summary=info, packages=packages, files=actual, directories=directories),
                             max_bytes=LIMIT)
    _write(app, MANIFEST, raw)
    return {**info, "manifest_sha256": src.digest(raw)}
