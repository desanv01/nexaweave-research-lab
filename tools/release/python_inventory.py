"""Offline, private inventory of an isolated, quiescent, copy-mode Python venv.

Run with a trusted Python 3.12 interpreter and -I -S. Never import installed
code. The lock, optional selection and optional generated-file pins are
independent trusted inputs. A RECORD proves internal consistency only. Origin,
platform selection, loaded code, advisory coverage and rights need separate
evidence. Exit 0 for a completed reconciliation, 1 for discrepancies and 2 for
incomplete measurement. Progress and volatile timings go only to stderr.
"""
from __future__ import annotations

import argparse
import base64
from collections import Counter
import csv
from email import policy
from email.parser import BytesParser
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import time
import tomllib
import unicodedata
from urllib.parse import quote
import zipfile

SCHEMA = "nexaweave-installed-python-v1"
MAX_ENTRIES = 250_000
MAX_BYTES = 32 << 30
MAX_RECORD = 16 << 20
MAX_METADATA = 4 << 20
MAX_WHEEL = 32 << 20
MAX_JSON = 256 << 20
WINDOWS_SITE = "Lib/site-packages"
DEVICES = {"AUX", "CON", "PRN", "NUL", "CONIN$", "CONOUT$"} | {
    prefix + digit for prefix in ("LPT", "COM") for digit in "123456789¹²³"
}
OASIS = "camel-oasis"
KNOWLEDGE = "nexaweave-knowledge"
TARGET = "oasis/social_platform/recsys.py"
BEFORE = (32183, "5c27e5219599b682a4658455c93adf382c007dfa3757bdaf48c7ff73a4b92345")
AFTER = (33577, "632e411baaba7cf2c6855993905b95a6d3b64c95f6b53049b050e6ebe32ef8e7")
SHIM = ("import os; var = 'SETUPTOOLS_USE_DISTUTILS'; enabled = os.environ.get(var, 'local') == 'local'; "
        "enabled and __import__('_distutils_hack').add_shim();")
INSTALLER_FILES = {"INSTALLER", "REQUESTED", "direct_url.json", "uv_cache.json", "uv_build.json"}


class InventoryError(ValueError):
    """Only fixed, non-sensitive error codes may be printed."""

    def __init__(self, code, *, fields=()):
        super().__init__(code)
        self.fields = fields


def require(condition, code):
    if not condition:
        raise InventoryError(code)


def canonical(data):
    raw = (json.dumps(data, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n").encode()
    require(len(raw) <= MAX_JSON, "output_limit")
    return raw


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def unique_object(raw):
    def pairs(rows):
        result = dict(rows)
        require(len(rows) == len(result), "duplicate_key")
        return result

    result = json.loads(raw, object_pairs_hook=pairs)
    require(isinstance(result, dict), "expected_object")
    return result


def normalized(name):
    require(isinstance(name, str) and len(name) <= 160
            and re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?", name), "invalid_name")
    return re.sub(r"[-_.]+", "-", name).lower()


def version(value):
    require(isinstance(value, str) and re.fullmatch(r"[0-9a-zA-Z][0-9a-zA-Z.!+_-]{0,127}", value),
            "invalid_version")
    return value


def safe_path(path):
    parts = path.split("/")
    require(len(parts) <= 64 and len(path.encode()) <= 1024
            and all(p and not p.endswith((" ", "."))
                    and p.split(".", 1)[0].rstrip().upper() not in DEVICES
                    and not re.search(r'[\x00-\x1f\x7f\\:<>|"?*]', p) for p in parts), "unsafe_path")
    return path


def folded(path):
    return unicodedata.normalize("NFC", path).casefold()


def record_path(raw, site):
    if site == WINDOWS_SITE:
        raw = raw.replace("\\", "/")
    if not raw.startswith("../"):
        return safe_path(site + "/" + raw)
    # Only the exact install-scheme escape to independently enumerated roots.
    prefix = "../" * len(site.split("/"))
    require(raw.startswith(prefix), "record_escape")
    path = safe_path(raw[len(prefix):])
    scripts = "Scripts" if site == WINDOWS_SITE else "bin"
    root, sep, tail = path.partition("/")
    require(sep and ((root == scripts and "/" not in tail) or root in {"include", "share", "etc", "man"}),
            "unmapped_destination")
    return path


def record_hash(value):
    if not value:
        return "sha256", None
    kind, _, payload = value.partition("=")
    require(kind in {"sha256", "sha384", "sha512"} and re.fullmatch(r"[a-zA-Z0-9_-]{43,86}", payload),
            "invalid_record_hash")
    raw = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
    require(len(raw) == hashlib.new(kind).digest_size
            and base64.urlsafe_b64encode(raw).rstrip(b"=").decode() == payload, "invalid_record_hash")
    return kind, raw.hex()


def rows(raw):
    for i, row in enumerate(csv.reader(io.StringIO(raw.decode("utf-8"), newline=""), strict=True)):
        require(i < MAX_ENTRIES and len(row) == 3, "invalid_record")
        path, value, size = row
        require(not size or re.fullmatch("[0-9]{1,12}", size), "invalid_record_size")
        yield path, *record_hash(value), int(size) if size else None


def identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode, info.st_nlink


def changed_fields(before, after):
    names = ("device", "inode", "size", "mtime_ns", "ctime_ns", "mode", "links")
    return {name for name, a, b in zip(names, before, after, strict=True) if a != b}


def check_directory(before, after, unstable=None):
    if before != after:
        fields = changed_fields(before, after)
        if not fields <= {"size", "mtime_ns", "ctime_ns"}:
            raise InventoryError("directory_identity_changed", fields=fields)
        if unstable is None:
            raise InventoryError("directory_changed", fields=fields)
        # A caller collecting a complete diagnostic still has to reject this pass.
        unstable.update(fields)


def plain(path, directory=False):
    info = os.lstat(path)
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    require(kind(info.st_mode) and info.st_ino and (directory or info.st_nlink == 1)
            and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT, "unsafe_entry")
    return identity(info)


def boundary(path):
    require(path.is_absolute() and ".." not in path.parts, "invalid_root")
    ancestors = (*reversed(path.parents), path)
    ids = [plain(parent, True)[:2] for parent in ancestors]
    require(path.resolve(strict=True) == path, "aliased_root")
    return ids


def read_stable(path, limit, tick, *, expected=None, algorithm="sha256", capture=False):
    before = plain(path)
    require(expected is None or expected == before, "entry_changed")
    require(before[2] <= limit, "byte_limit")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        opened = identity(os.fstat(fd))
        # Windows file-handle timestamps can differ from lstat timestamps.
        require(opened[:3] == before[:3] and stat.S_ISREG(opened[5]) and opened[6] == 1, "changed_on_open")
        sha = hashlib.sha256()
        check = sha if algorithm == "sha256" else hashlib.new(algorithm)
        captured = bytearray()
        left = opened[2]
        while left:
            tick()
            chunk = os.read(fd, min(1 << 20, left))
            require(chunk, "short_read")
            left -= len(chunk)
            sha.update(chunk)
            if check is not sha:
                check.update(chunk)
            if capture:
                captured.extend(chunk)
        require(not os.read(fd, 1) and identity(os.fstat(fd)) == opened and plain(path) == before,
                "changed_during_read")
        return sha.hexdigest(), check.hexdigest(), bytes(captured)
    finally:
        os.close(fd)


def snapshot(root, tick, *, unstable=None):
    """One bounded pass. Never use a RECORD spelling to discover files."""
    dirs, files, keys = {"": plain(root, True)}, {}, set()
    pending = [""]
    total = 0
    while pending:
        parent = pending.pop()
        directory = root / parent
        check_directory(dirs[parent], plain(directory, True), unstable)
        with os.scandir(directory) as entries:
            for entry in entries:
                tick()
                path = safe_path(parent + "/" + entry.name if parent else entry.name)
                key = folded(path)
                require(key not in keys and len(keys) < MAX_ENTRIES, "collision_or_entry_limit")
                keys.add(key)
                if entry.is_dir(follow_symlinks=False):
                    dirs[path] = plain(entry.path, True)
                    pending.append(path)
                else:
                    files[path] = plain(entry.path)
                    total += files[path][2]
                    require(total <= MAX_BYTES, "byte_limit")
        check_directory(dirs[parent], plain(directory, True), unstable)
    return dirs, files


def metadata_fields(raw, info):
    headers = BytesParser(policy=policy.default).parsebytes(raw, headersonly=True)
    require(not headers.defects, "invalid_metadata")

    def field(key, required=False):
        values = headers.get_all(key, [])
        require(len(values) <= 1 and (values or not required), "invalid_metadata_field")
        return str(values[0]).strip() if values else None

    name = normalized(field("Name", True))
    v = version(field("Version", True))
    stem = info.removesuffix(".dist-info")
    directory_name, _, directory_version = stem.rpartition("-")
    require(normalized(directory_name) == name and directory_version.lower() == v.lower(), "metadata_identity")
    legacy = field("License")
    expression = field("License-Expression")
    classifiers = [str(x) for x in headers.get_all("Classifier", []) if str(x).startswith("License :: ")]
    requires = []
    for item in headers.get_all("Requires-Dist", []):
        match = re.match(r"([A-Za-z0-9_.-]+)(?=\s|\[|[<>=!~(@;]|$)", str(item).strip())
        require(match, "invalid_requirement")
        requires.append((normalized(match[1]), ";" in item))
    return {
        "name": name, "version": v, "purl": f"pkg:pypi/{name}@{quote(v, safe='')}",
        "metadata_sha256": digest(raw), "license_expression": expression,
        "license_classifiers": sorted(classifiers), "license_files": [],
        "license": legacy if legacy and len(legacy) <= 160 else None,
        "license_text_sha256": digest(legacy.encode()) if legacy else None,
        "license_concluded": None, "advisory_status": "unassessed",
        "requires": sorted({n for n, conditional in requires if not conditional}),
        "conditional_requires": sorted({n for n, conditional in requires if conditional}),
    }


def wheel_files(raw, name, v):
    """These two wheels are purelib-only. Compare their own RECORD and every member."""
    prefix = name.replace("-", "_") + "-" + v + ".dist-info/"
    record = prefix + "RECORD"
    files = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = archive.infolist()
        require(len(members) <= 8192 and sum(m.file_size for m in members) <= MAX_WHEEL, "wheel_limit")
        seen = set()
        for member in members:
            path = safe_path(member.filename)
            require(member.orig_filename == path and folded(path) not in seen
                    and stat.S_IFMT(member.external_attr >> 16) in {0, stat.S_IFREG}, "unsafe_wheel")
            seen.add(folded(path))
            data = archive.read(member)
            files[path] = (len(data), digest(data))
        require(record in files and prefix + "METADATA" in files and prefix + "WHEEL" in files, "wrong_wheel")
        declared = set()
        for path, algorithm, sha, size in rows(archive.read(record)):
            require(path not in declared and path in files and algorithm == "sha256"
                    and ((path == record and size is sha is None) or (size, sha) == files[path]),
                    "wheel_record_difference")
            declared.add(path)
        require(declared == set(files), "incomplete_wheel")
    del files[record]
    return files


WINDOWS_SETUPTOOLS_PTH = "2638ce9e2500e572a5e0de7faed6661eb569d1b696fcba07b0dd223da5f5d224"
WINDOWS_SETUPTOOLS_HOOK = "ced72e54431ecf2d8d7dbd8a1e27724f1b171af3ca1503c304bf11c59a7fe861"


def validate_pth(data, owner, site, owners, dirs):
    # The locked Windows .pth registers win32/lib before loading the hook.
    # Pythonwin is spelled pythonwin in the archive. Match the exact file,
    # module and target directories on a Windows layout only.
    if owner == "pywin32" and site == "Lib/site-packages":
        return (digest(data) == "d902584a2a0a5216ce12c712d1378fe07541d32c383d0cc5abcd68412144fe4d"
                and owners.get(site + "/win32/lib/pywin32_bootstrap.py") == owner
                and site + "/pywin32_bootstrap.py" not in owners
                and site + "/win32/pywin32_bootstrap.py" not in owners
                and all(site + "/" + d in dirs for d in ("win32", "win32/lib", "pythonwin")))
    # The Windows setuptools 84.2.1 wheel includes one trailing space.
    # Recognize only those exact bytes. Other .pth content keeps its normal checks.
    if owner == "setuptools" and site == "Lib/site-packages" and digest(data) == WINDOWS_SETUPTOOLS_PTH:
        return owners.get(site + "/_distutils_hack/__init__.py") == owner
    hooks = {
        ("setuptools", SHIM): "_distutils_hack/__init__.py",
        ("pywin32", "import pywin32_bootstrap"): "pywin32_bootstrap.py",
    }
    if owner == "venv":
        return data.strip() == b"import _virtualenv" and owners.get(site + "/_virtualenv.py") == "venv"
    for line in data.decode("utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        if line.startswith(("import ", "import\t")):
            module = hooks.get((owner, line))
            if not module or owners.get(site + "/" + module) != owner:
                return False
        else:
            subdir = safe_path(site + "/" + line.replace("\\", "/"))
            if subdir not in dirs or not any(p.startswith(subdir + "/") and n == owner for p, n in owners.items()):
                return False
    return True


def kind_of(path, site, scripts):
    if path.startswith(scripts + "/"):
        return "script"
    if path.endswith(".pyc"):
        return "bytecode"
    if path.lower().endswith((".pyd", ".dll", ".dylib")) or re.search(r"\.so(?:\.[0-9]+)*$", path):
        return "native"
    if path.startswith(site + "/") and path.lower().endswith(".pth"):
        return "startup"
    if ".dist-info/" in path:
        return "metadata"
    return "payload"


def generated_kind(path, site, scripts, owners):
    if path in {"pyvenv.cfg", ".gitignore", "CACHEDIR.TAG", ".lock"}:
        return "configuration"
    if path in {site + "/_virtualenv.pth", site + "/_virtualenv.py"}:
        return "bootstrap"
    if path.startswith(scripts + "/"):
        name = path[len(scripts) + 1:]
        if name in {"activate", "activate.bat", "activate.csh", "activate.fish", "activate.nu",
                    "activate.ps1", "Activate.ps1", "activate_this.py", "deactivate.bat", "pydoc.bat"}:
            return "activation"
        if ((scripts == "Scripts" and name in {"python.exe", "pythonw.exe"})
                or (scripts == "bin" and re.fullmatch(r"python(?:3(?:\.\d+)?)?", name))):
            return "interpreter"
    match = re.fullmatch(r"(.+)/__pycache__/(.+)\.cpython-[0-9]+(?:\.opt-[12])?\.pyc", path)
    if match and f"{match[1]}/{match[2]}.py" in owners:
        return "bytecode"
    return None


class Inventory:
    def __init__(self, args):
        self.args = args
        self.root = args.venv.absolute()
        self.start = self.since = time.monotonic()
        require(math.isfinite(args.timeout) and 0 < args.timeout <= 86400, "invalid_timeout")
        self.deadline = self.start + args.timeout
        self.issues = []
        self.components = {}
        self.owners = {}
        self.declarations = {}
        self.files = {}
        self.modifications = []
        self.inputs = {}
        self.wheels = {}
        self.total = 0

    def tick(self):
        require(time.monotonic() < self.deadline, "timeout")

    def progress(self, phase):
        now = time.monotonic()
        print(json.dumps(dict(phase=phase, seconds=round(now - self.since, 3),
                              files=len(self.files), bytes=self.total)), file=sys.stderr, flush=True)
        self.since = now
        self.tick()

    def issue(self, code, item):
        self.issues.append({"code": code, "item": item})
        require(len(self.issues) <= MAX_ENTRIES, "issue_limit")

    def external(self, path, limit=MAX_WHEEL):
        path = path.absolute()
        safe_path(path.name)
        boundary(path.parent)
        require(not path.is_relative_to(self.root), "input_inside_venv")
        identity_before = plain(path)
        raw = read_stable(path, limit, self.tick, capture=True, expected=identity_before)[2]
        self.inputs[path] = identity_before
        return raw

    def load_inputs(self):
        lock = self.external(self.args.lock)
        self.lock_sha = digest(lock)
        doc = tomllib.loads(lock.decode())
        require(doc.get("version") == 1 and 0 < len(doc["package"]) <= 8192, "invalid_lock")
        self.lock = {}
        for package in doc["package"]:
            pair = normalized(package["name"]), version(package["version"])
            require(pair not in self.lock, "ambiguous_lock")
            self.lock[pair] = package
        self.expected = self.generated = None
        if self.args.expected:
            self.expected = unique_object(self.external(self.args.expected))
            require(self.expected and all(normalized(n) == n and version(v) for n, v in self.expected.items()),
                    "invalid_selection")
        if self.args.generated:
            self.generated = unique_object(self.external(self.args.generated))
            for path, sha in self.generated.items():
                require(safe_path(path) and re.fullmatch(r"[a-f0-9]{64}", sha), "invalid_generated_pin")
        for name, v, wheel in ((OASIS, "0.2.5", self.args.oasis_wheel),
                               (KNOWLEDGE, "0.1.0", self.args.overlay_wheel)):
            if wheel:
                raw = self.external(wheel)
                sha = digest(raw)
                if name == OASIS:
                    locked = self.lock[(name, v)].get("wheels", [])
                    require(any(x["hash"] == "sha256:" + sha and x.get("size") == len(raw) for x in locked),
                            "unlocked_oasis_wheel")
                self.wheels[name] = (sha, wheel_files(raw, name, v))

    def read(self, path, limit, algorithm="sha256", capture=True):
        require(path in self.entries, "missing_input")
        parent = path.rpartition("/")[0]
        check_directory(self.dirs[parent], plain(self.root / parent, True))
        return read_stable(self.root / path, limit, self.tick, expected=self.entries[path],
                           algorithm=algorithm, capture=capture)

    def layout(self):
        config = self.read("pyvenv.cfg", 65536)[2].decode()
        flags = [v.strip().lower() for line in config.splitlines() for k, _, v in [line.partition("=")]
                 if k.strip().lower() == "include-system-site-packages"]
        require(flags == ["false"], "nonisolated_venv")
        sites = [p for p in self.dirs if p == WINDOWS_SITE or re.fullmatch(r"lib/python3\.[0-9]+/site-packages", p)]
        require(len(sites) == 1, "ambiguous_layout")
        self.site = sites[0]
        self.scripts = "Scripts" if self.site == WINDOWS_SITE else "bin"
        require(self.scripts in self.dirs, "missing_scripts")

    def register(self, info, seen):
        metadata = self.read(info + "/METADATA", MAX_METADATA)[2]
        component = metadata_fields(metadata, info.split("/")[-1])
        name, v = component["name"], component["version"]
        require(name != "venv" and name not in self.components, "duplicate_component")
        package = self.lock.get((name, v))
        if not package and not (name == KNOWLEDGE and v == "0.1.0" and name in self.wheels):
            self.issue("not_in_lock", name)
        if package:
            component["source"] = "registry" if "registry" in package.get("source", {}) else "project"
        else:
            component["source"] = "overlay" if name in self.wheels else "unknown"
        component["dist_info"] = info
        component["wheel_sha256"] = self.wheels[name][0] if name in self.wheels else None
        record = info + "/RECORD"
        raw = self.read(record, MAX_RECORD)[2]
        component["record_sha256"] = digest(raw)
        self.components[name] = component
        for spelling, algorithm, expected, size in rows(raw):
            self.tick()
            path = record_path(spelling, self.site)
            key = folded(path)
            require(key not in seen and len(seen) < MAX_ENTRIES, "duplicate_owner")
            seen.add(key)
            if path.startswith(self.site + "/"):
                top = path[len(self.site) + 1:].partition("/")[0]
                require(not top.lower().endswith(".dist-info") or path.startswith(info + "/"), "foreign_metadata")
            if generated_kind(path, self.site, self.scripts, {}) is not None:
                self.issue("reserved_venv_file", path)
            self.owners[path] = name
            self.declarations[path] = (spelling, algorithm, expected, size)
            if (path not in self.entries and package and name == "numpy" and v == "2.3.5"
                    and path == "Lib/site-packages/numpy/distutils/__pycache__/conv_template.cpython-311.pyc"
                    and size == 14237 and expected == "cb88c1e61c838636a3df614e419b59965fcb49657edfc38a2fa9b76d63ee75d3"
                    and any(w["hash"] == "sha256:a414504bef8945eae5f2d7cb7be2d4af77c5d1cb5e20b296c2c25b61dff2900c"
                            for w in package.get("wheels", []))):
                # uv omits this embedded cache file. Preserve the declaration
                # and require the independently pinned source at reconciliation.
                component["omitted_bytecode"] = {"path": path, "bytes": size, "sha256": expected}
            elif path not in self.entries:
                self.issue("record_missing", path)
            if path == record:
                require(expected is size is None, "record_self_hash")
            elif expected is None and not path.endswith(".pyc") and path not in {
                    info + "/" + f for f in INSTALLER_FILES}:
                self.issue("missing_record_hash", path)
            if re.match(r"(?i)(licen[sc]e|notice|copying|copyright)(\..*)?$", path.split("/")[-1]):
                component["license_files"].append(path)
        component["license_files"].sort()
        for key in (record, info + "/METADATA"):
            require(self.owners.get(key) == name, "incomplete_metadata")

    def register_all(self):
        prefix = self.site + "/"
        infos = sorted(p for p in self.dirs if p.rpartition("/")[0] == self.site and p.lower().endswith(".dist-info"))
        require(0 < len(infos) <= 4096, "distribution_count")
        seen = set()
        for info in infos:
            self.register(info, seen)
        if self.expected is not None:
            for name in sorted(self.expected.keys() | self.components.keys()):
                if name not in self.expected:
                    self.issue("unexpected_package", name)
                elif self.components.get(name, {}).get("version") != self.expected[name]:
                    self.issue("missing_selected_version", name)
        for name, component in self.components.items():
            missing = sorted(set(component["requires"]) - self.components.keys())
            component["missing_requires"] = missing
            for dep in missing:
                self.issue("missing_dependency", name + "/" + dep)
        for special in ("_virtualenv.py", "_virtualenv.pth"):
            if prefix + special in self.entries:
                self.owners.setdefault(prefix + special, "venv")
                if not all(prefix + filename in self.entries for filename in ("_virtualenv.py", "_virtualenv.pth")):
                    self.issue("incomplete_bootstrap", prefix + special)

    def measure(self, path):
        owner = self.owners.get(path)
        row = self.declarations.get(path)
        generated = None if row else generated_kind(path, self.site, self.scripts, self.owners)
        if generated:
            owner = "venv"
        if owner is None:
            self.issue("unowned", path)
        kind = generated or kind_of(path, self.site, self.scripts)
        top = path.rpartition("/")[0] == self.site
        startup = top and path.lower().endswith(".pth")
        origin = path.endswith(".dist-info/direct_url.json")
        if top and (path.split("/")[-1].startswith("__editable__") or path.endswith((".egg-link", ".egg"))):
            self.issue("editable_or_legacy", path)
        capture = startup or origin
        algorithm = row[1] if row else "sha256"
        sha, actual, raw = self.read(path, 65536 if capture else MAX_BYTES, algorithm, capture)
        size = self.entries[path][2]
        self.total += size
        result = dict(path=path, bytes=size, sha256=sha, owner=owner, kind=kind)
        self.files[path] = result
        if startup and not validate_pth(raw, owner, self.site, self.owners, self.dirs):
            self.issue("unsafe_startup", path)
        if startup and sha == WINDOWS_SETUPTOOLS_PTH and path != "Lib/site-packages/distutils-precedence.pth":
            self.issue("unsafe_startup", path)
        if origin:
            direct = unique_object(raw)
            if "dir_info" in direct or "vcs_info" in direct:
                self.issue("source_reference", path)
            if owner in self.wheels:
                hashes = direct.get("archive_info", {}).get("hashes", {})
                if hashes.get("sha256", self.wheels[owner][0]) != self.wheels[owner][0]:
                    self.issue("origin_difference", path)
        if row:
            spelling, _, expected, expected_size = row
            result.update(record_path=spelling, record_hash=algorithm + ":" + expected if expected else None,
                          record_bytes=expected_size)
            if path == self.site + "/" + TARGET:
                if (owner != OASIS or self.components[owner]["version"] != "0.2.5" or algorithm != "sha256"
                        or (expected_size, expected) != BEFORE or (size, sha) not in (BEFORE, AFTER)):
                    self.issue("oasis_pin_difference", path)
                elif (size, sha) == AFTER:
                    if OASIS not in self.wheels:
                        self.issue("original_wheel_required", path)
                    else:
                        self.modifications.append(dict(
                            name=OASIS, version="0.2.5", path=path, transformation="tools/apply_native_import_patch.py",
                            before_sha256=expected, before_bytes=expected_size, after_sha256=sha, after_bytes=size,
                            wheel_sha256=self.wheels[OASIS][0], record_sha256=self.components[owner]["record_sha256"]))
            elif ((expected is not None and actual != expected) or (expected_size is not None and expected_size != size)):
                self.issue("record_difference", path)
            if kind == "bytecode" and not expected and not generated_kind(path, self.site, self.scripts, self.owners):
                self.issue("unknown_bytecode", path)

    def reconcile(self):
        if "omitted_bytecode" in self.components.get("numpy", {}):
            source = self.files.get(self.site + "/numpy/distutils/conv_template.py", {})
            if (source.get("owner") != "numpy" or source.get("sha256") !=
                    "84bd030f2eed309fb923eeb70669169282cd5f67391a241d4218fe5cd1b74e6f"):
                self.issue("bytecode_source_difference", "numpy")
        if self.site == "Lib/site-packages" and "setuptools" in self.components:
            pth = self.files.get(self.site + "/distutils-precedence.pth", {})
            pinned = self.components["setuptools"].get("version") == "84.2.1"
            if pinned or pth.get("sha256") == WINDOWS_SETUPTOOLS_PTH:
                hook = self.files.get(self.site + "/_distutils_hack/__init__.py", {})
                if (not pinned or pth.get("owner") != "setuptools" or hook.get("owner") != "setuptools"
                        or pth.get("sha256") != WINDOWS_SETUPTOOLS_PTH or hook.get("sha256") != WINDOWS_SETUPTOOLS_HOOK):
                    self.issue("unsafe_startup", "setuptools")
        if "pywin32" in self.components:
            hook = self.files.get(self.site + "/win32/lib/pywin32_bootstrap.py", {})
            if hook.get("sha256") != "fd31f27bc85a6b9c974670838b6eefafb32991be4a9f840f96a4f5524df3b3c3":
                self.issue("unsafe_startup", "pywin32")
        if OASIS in self.components and self.owners.get(self.site + "/" + TARGET) != OASIS:
            self.issue("missing_oasis_target", OASIS)
        for name, (_, members) in self.wheels.items():
            require(name in self.components, "wheel_not_installed")
            require(self.components[name]["version"] == ("0.2.5" if name == OASIS else "0.1.0"), "wheel_version")
            if name == OASIS:
                require(members.get(TARGET) == BEFORE, "invalid_original")
            for member, expected in sorted(members.items()):
                path = self.site + "/" + member
                file = self.files.get(path)
                if not file or file["owner"] != name:
                    self.issue("wheel_missing", path)
                elif expected != (file["bytes"], file["sha256"]):
                    if not (name == OASIS and member == TARGET and self.modifications):
                        self.issue("wheel_difference", path)
            info = self.components[name]["dist_info"]
            extras = {info + "/" + f for f in INSTALLER_FILES | {"RECORD"}}
            for path, owner in self.owners.items():
                if owner == name and path not in extras and path.removeprefix(self.site + "/") not in members:
                    self.issue("wheel_extra", path)
        generated = {p: f["sha256"] for p, f in self.files.items() if f["owner"] == "venv" or f["kind"] == "bytecode"}
        if self.generated is not None:
            for path in sorted(self.generated.keys() | generated.keys()):
                if self.generated.get(path) != generated.get(path):
                    self.issue("generated_difference", path)
        return len(generated)

    def build(self):
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", self.args.profile), "invalid_profile")
        roots = boundary(self.root)
        self.load_inputs()
        self.progress("inputs")
        self.dirs, self.entries = snapshot(self.root, self.tick)
        self.progress("traversal")
        self.layout()
        self.register_all()
        self.progress("declarations")
        for path in sorted(self.entries):
            self.tick()
            self.measure(path)
            if len(self.files) % 10000 == 0:
                self.progress("hashing")
        self.progress("hashing")
        generated = self.reconcile()
        require(boundary(self.root) == roots and snapshot(self.root, self.tick) == (self.dirs, self.entries)
                and boundary(self.root) == roots, "unstable_tree")
        for path, original in self.inputs.items():
            boundary(path.parent)
            require(plain(path) == original, "changed_input")
        for component in self.components.values():
            for key in ("METADATA", "RECORD"):
                path = component["dist_info"] + "/" + key
                require(self.files[path]["sha256"] == component[key.lower() + "_sha256"], "changed_declarations")
        self.progress("recheck")
        return {
            "schema": SCHEMA, "profile": self.args.profile, "status": "blocked" if self.issues else "complete",
            "lock_sha256": self.lock_sha, "site": self.site,
            "selection": "compared" if self.expected is not None else "unverified",
            "generated_pins": "compared" if self.generated is not None else "unverified",
            "components": [self.components[n] for n in sorted(self.components)],
            "files": list(self.files.values()), "modifications": self.modifications, "issues": self.issues,
            "counts": dict(files=len(self.files), bytes=self.total, components=len(self.components),
                           generated=generated, unowned=sum(f["owner"] is None for f in self.files.values()),
                           issues=len(self.issues), by_kind=dict(Counter(f["kind"] for f in self.files.values()))),
        }


def publish(path, data, parents, tick):
    """Publish exclusively, including on Windows volumes without hard links."""
    require(boundary(path.parent) == parents, "output_changed")
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".inventory-")
    try:
        with os.fdopen(fd, "wb") as stream:
            require(stream.write(data) == len(data), "short_write")
            stream.flush()
            os.fsync(stream.fileno())
            file_id = identity(os.fstat(stream.fileno()))[:2]
        require(boundary(path.parent) == parents and plain(temp)[:2] == file_id, "output_changed")
        tick()
        if os.name == "nt":
            os.rename(temp, path)  # Windows rename fails if the destination exists.
            temp = None
        else:
            os.link(temp, path)
    finally:
        if temp is not None:
            os.unlink(temp)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--venv", type=Path, required=True)
    parser.add_argument("--lock", type=Path, required=True, help="Trusted uv.lock")
    parser.add_argument("--expected", type=Path, help="Independent JSON object of canonical names to versions")
    parser.add_argument("--generated", type=Path, help="Independent JSON object of generated paths to SHA-256")
    parser.add_argument("--overlay-wheel", type=Path, help="Trusted noneditable nexaweave-knowledge wheel")
    parser.add_argument("--oasis-wheel", type=Path, help="Original locked camel-oasis wheel, required after patching")
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    output = args.output.absolute()
    parents = inventory = None
    try:
        safe_path(output.name)
        require(not output.is_relative_to(args.venv.absolute()) and not os.path.lexists(output), "unsafe_output")
        parents = boundary(output.parent)
        inventory = Inventory(args)
        receipt = inventory.build()
        publish(output, canonical(receipt), parents, inventory.tick)
    except (Exception, KeyboardInterrupt) as error:
        code = str(error) if isinstance(error, InventoryError) else type(error).__name__
        failure = dict(schema=SCHEMA, status="incomplete", reason=code,
                       counts={"files": len(inventory.files) if inventory else 0,
                               "bytes": inventory.total if inventory else 0})
        print(json.dumps(failure), file=sys.stderr)
        if parents is not None and not os.path.lexists(output):
            try:
                publish(output, canonical(failure), parents, lambda: None)
            except (OSError, ValueError):
                pass  # The same failure receipt was emitted on stderr.
        return 2
    print(json.dumps(dict(phase="output", seconds=round(time.monotonic() - inventory.since, 3),
                          status=receipt["status"], counts=receipt["counts"])), file=sys.stderr)
    return 1 if receipt["issues"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
