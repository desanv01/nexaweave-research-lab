"""Collect offline evidence for the two clean npm ci --ignore-scripts trees.

--cache checks npm's content-addressed tarballs and their extracted payloads.
--provenance binds release-build.mjs output to source, installed packages and
dist. --compare requires an identical independently captured inventory. Keep
the results private. Identity of the input revision is supplied by the caller.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import stat
import sys
import tarfile
import tempfile
from urllib.parse import quote
import zlib

MIB = 1024 * 1024
MAX_FILE = 128 * MIB
MAX_ENTRIES = 100_000
VERSION = re.compile(r"\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?(?:\+[A-Za-z0-9.-]+)?", re.ASCII)
PART = r"[A-Za-z0-9][A-Za-z0-9_.~-]*"
PACKAGE = re.compile(rf"(?:@{PART}/)?{PART}")
LOCATION = re.compile(rf"(?:node_modules/({PACKAGE.pattern})(?:/|$))+")
DEPS = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies")
RESERVED = re.compile(r"CON|AUX|PRN|NUL|COM[1-9]|LPT[1-9]", re.I)


class InventoryError(ValueError):
    """Only fixed diagnostic codes cross the CLI boundary."""


def require(condition, reason):
    if not condition:
        raise InventoryError(reason)


def safe(name):
    require(isinstance(name, str) and 0 < len(name) <= 2048
            and not re.search(r'[\\:*?"<>|\x00-\x1f\x7f]', name), "unsafe_path")
    parts = name.split("/")
    require(len(parts) <= 64 and all(p and not p.endswith((" ", "."))
            and not RESERVED.fullmatch(p.partition(".")[0]) for p in parts), "unsafe_path")
    return name


def plain(info, kind):
    return kind(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400


def directory(path):
    path = path.absolute()
    require(".." not in path.parts and not path.drive.startswith("\\\\")
            and all(plain(p.lstat(), stat.S_ISDIR) for p in (*reversed(path.parents), path))
            and path.resolve(strict=True) == path, "unsafe_directory")
    return path


def stamp(info):
    # On Windows lstat infers execute bits from .cmd/.exe while fstat of
    # the same open file cannot see the filename. Keep type and write bits.
    mode = info.st_mode & ~0o111 if os.name == "nt" else info.st_mode
    return (info.st_dev, info.st_ino, mode, info.st_nlink, info.st_size,
            info.st_mtime_ns, getattr(info, "st_birthtime_ns", None))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def pairs(items):
    result = {}
    for key, value in items:
        require(key not in result, "duplicate_json_key")
        result[key] = value
    return result


def parse(raw):
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs,
                      parse_constant=lambda _: require(False, "invalid_constant"))
    require(isinstance(data, dict), "invalid_json_object")
    return data


def encode(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


class Reader:
    """Stable pass on a quiescent local copy. Never import an installed module."""

    def __init__(self):
        self.seen = {}
        self.bytes = 0

    def observe(self, path):
        info = path.lstat()
        identity = (stamp(info), info.st_ctime_ns)
        require(self.seen.setdefault(path, identity) == identity, "changed_input")
        require(len(self.seen) <= MAX_ENTRIES, "entry_limit")
        return info

    def read(self, path, limit=MAX_FILE):
        before = self.observe(path)
        require(plain(before, stat.S_ISREG) and before.st_nlink == 1
                and before.st_size <= limit, "invalid_file")
        self.bytes += before.st_size
        require(self.bytes <= 4096 * MIB, "byte_limit")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags | getattr(os, "O_NONBLOCK", 0)), "rb") as stream:
            require(stamp(os.fstat(stream.fileno())) == stamp(before), "changed_open")
            data = stream.read(before.st_size + 1)
            require(len(data) == before.st_size and stamp(os.fstat(stream.fileno())) == stamp(before),
                    "changed_read")
        self.observe(path)
        return data

    def tree(self, root, npm=False):
        pending = [root]
        while pending:
            folder = pending.pop()
            require(plain(self.observe(folder), stat.S_ISDIR), "linked_directory")
            names = set()
            for path in folder.iterdir():
                name = safe(path.relative_to(root.parent if npm else root).as_posix())
                require(path.name.casefold() not in names, "path_collision")
                names.add(path.name.casefold())
                info = self.observe(path)
                if plain(info, stat.S_ISDIR):
                    pending.append(path)
                    yield name, "directory"
                elif npm and os.name != "nt" and stat.S_ISLNK(info.st_mode) and folder.name == ".bin":
                    yield name, "shim"
                else:
                    require(plain(info, stat.S_ISREG), "unexpected_link")
                    yield name, "file"

    def finish(self):
        for path in self.seen:
            self.observe(path)


def target():
    arch = platform.machine().lower()
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "i686": "ia32",
            "i386": "ia32", "armv7l": "arm", "x86": "ia32"}.get(arch, arch)
    libc = platform.libc_ver()[0] if sys.platform == "linux" else None
    return {"os": sys.platform, "cpu": arch, "libc": libc or None}


def incompatible(entry, host):
    mismatches = {}
    for field, actual in host.items():
        if field not in entry:
            continue
        values = entry[field]
        require(isinstance(values, list) and 0 < len(values) <= 64 and all(
            isinstance(v, str) and re.fullmatch(r"!?[a-z0-9_-]+", v) for v in values), "bad_selector")
        positive = {v for v in values if not v.startswith("!")}
        if actual and ("!" + actual in values or "!any" in values or
                       (positive and "any" not in positive and actual not in positive)):
            mismatches[field] = values
    return mismatches


def identity(entry, fallback=None):
    name = entry.get("name", fallback)
    version = entry.get("version")
    require(isinstance(name, str) and PACKAGE.fullmatch(name) and len(name) <= 214
            and isinstance(version, str) and len(version) <= 128 and VERSION.fullmatch(version),
            "invalid_package")
    return safe(name), version


def locked(entry, name):
    require(isinstance(entry, dict) and not entry.get("link") and not entry.get("inBundle")
            and type(entry.get("optional", False)) is bool, "unsupported_package")
    package, version = identity(entry, name)
    tarball = f"{package}/-/{package.rsplit('/', 1)[-1]}-{version}.tgz"
    require(entry.get("resolved") == "https://registry.npmjs.org/" + tarball, "unknown_registry_source")
    sri = entry.get("integrity")
    require(isinstance(sri, str) and re.fullmatch(r"sha512-[a-zA-Z0-9+/]{86}==", sri), "invalid_integrity")
    pin = base64.b64decode(sri[7:], validate=True)
    require(base64.b64encode(pin).decode() == sri[7:], "invalid_integrity")
    return pin


def archive(reader, cache, pin, installed):
    key = pin.hex()
    path = cache / "_cacache" / "content-v2" / "sha512" / key[:2] / key[2:4] / key[4:]
    directory(path.parent)
    data = reader.read(path)
    require(hashlib.sha512(data).digest() == pin, "cache_integrity")
    remaining = set(installed)
    size = 0
    prefix = None
    # Never extract archive paths to disk. Compare the exact full file set.
    with tarfile.open(fileobj=io.BytesIO(data), mode="r|gz") as package:
        for count, member in enumerate(package, 1):
            require(count <= MAX_ENTRIES, "archive_entry_limit")
            first, _, name = safe(member.name.rstrip("/")).partition("/")
            prefix = prefix or first
            require(prefix == first, "archive_prefix")
            if member.isdir():
                continue
            size += member.size
            require(member.isreg() and not member.issparse() and 0 <= member.size <= MAX_FILE
                    and size <= 512 * MIB and name in remaining, "unexpected_archive_member")
            with package.extractfile(member) as stream:
                require(digest(stream.read()) == installed[name], "changed_package_payload")
            remaining.remove(name)
    require(not remaining, "extra_installed_file")


def prop(key, value):
    return {"name": "nexaweave:npm:" + key, "value": value}


def component(ref, manifest, sha256, entry=None):
    name, version = identity(manifest)
    item = {
        "type": "library" if entry else "application", "bom-ref": ref,
        "name": name.rsplit("/", 1)[-1], "version": version,
        "purl": f"pkg:npm/{quote(name, safe='/')}@{quote(version, safe='')}",
        "properties": [prop("package-json-sha256", sha256)],
    }
    if name.startswith("@"):
        item["group"] = name.split("/")[0]
    license_name = manifest.get("license")
    if isinstance(license_name, dict):
        license_name = license_name.get("type")
    if isinstance(license_name, str) and re.fullmatch(r"[a-zA-Z0-9 .()+-]{1,128}", license_name):
        item["licenses"] = [{"license": {"name": license_name}}]
    if entry:
        item["properties"].extend([prop("expected-tarball-integrity", entry["integrity"]),
                                   prop("origin", entry["resolved"]),
                                   prop("dev", str(bool(entry.get("dev"))).lower()),
                                   prop("install-script", str(bool(entry.get("hasInstallScript"))).lower())])
    return item


def parent(location):
    return location.rpartition("node_modules/")[0].rstrip("/")


def graph(entries, installed, ref, overrides):
    require(isinstance(overrides, dict) and all(
        PACKAGE.fullmatch(key) and isinstance(value, str) and VERSION.fullmatch(value)
        for key, value in overrides.items()), "unsupported_override")
    dependencies = []
    edges = []
    for location in ["", *sorted(installed)]:
        entry = entries[location]
        targets = set()
        for group in DEPS:
            if location and group == "devDependencies":
                continue
            for name, request in sorted(entry.get(group, {}).items()):
                require(PACKAGE.fullmatch(name) and isinstance(request, str), "invalid_dependency")
                peer = group == "peerDependencies"
                optional = (group == "optionalDependencies"
                            or name in entry.get("optionalDependencies", {})
                            or (peer and entry.get("peerDependenciesMeta", {}).get(name, {}).get("optional") is True))
                scope = parent(location) if peer else location
                while True:
                    path = (scope + "/" if scope else "") + "node_modules/" + name
                    if path in installed or not scope:
                        break
                    scope = parent(scope)
                resolved = path in installed
                require(resolved or optional, "missing_dependency")
                if resolved:
                    targets.add(ref(path))
                    effective = overrides.get(name, request) if location else request
                    if VERSION.fullmatch(effective):
                        require(entries[path]["version"] == effective, "wrong_dependency_version")
                edges.append({"from": ref(location), "type": group, "name": name, "optional": optional,
                              "to": ref(path) if resolved else None})
        dependencies.append({"ref": ref(location), "dependsOn": sorted(targets)})
    reachable = {ref("")}
    links = {row["ref"]: row["dependsOn"] for row in dependencies}
    todo = list(reachable)
    while todo:
        for child in links[todo.pop()]:
            if child not in reachable:
                reachable.add(child)
                todo.append(child)
    require(reachable == links.keys(), "orphan_package")
    return dependencies, edges


def package_path(name):
    prefix, _, tail = name.rpartition("node_modules/")
    parts = tail.split("/")
    length = 2 if tail.startswith("@") else 1
    return prefix + "node_modules/" + "/".join(parts[:length]), "/".join(parts[length:])


def installed_tree(reader, root, entries):
    packages, generated, shims = {}, {}, {}
    for name, kind in reader.tree(root / "node_modules", npm=True):
        if name == "node_modules" or name.endswith("/node_modules"):
            require(kind == "directory" and name.removesuffix("/node_modules") in entries, "unowned_modules")
            continue
        if name in ("node_modules/.package-lock.json", "node_modules/.vite-temp"):
            if name.endswith("temp"):
                require(kind == "directory" and not any((root / name).iterdir()), "unexpected_vite_files")
            else:
                generated[name] = digest(reader.read(root / name, 8 * MIB))
            continue
        location, relative = package_path(name)
        if location.endswith("/.bin"):
            if kind != "directory":
                shims[name] = kind
            else:
                require(not relative, "invalid_shim_directory")
            continue
        if kind == "directory" and re.fullmatch(rf"(?:.*/)?node_modules/@{PART}", name):
            require(any(key.startswith(name + "/") for key in entries), "unknown_scope")
            continue
        require(location in entries, "unlocked_package")
        if kind == "directory":
            if not relative:
                packages[location] = {}
        else:
            require(kind == "file" and relative and location in packages, "invalid_package_file")
            packages[location][relative] = digest(reader.read(root / name))
    return packages, generated, shims


def bin_targets(location, manifest):
    commands = manifest.get("bin", {})
    if isinstance(commands, str):
        commands = {manifest["name"].rsplit("/", 1)[-1]: commands}
    for command, filename in commands.items():
        require(re.fullmatch(PART, command), "invalid_command")
        path = location.rpartition("node_modules/")[0] + "node_modules/.bin/" + safe(command)
        yield path, safe(filename.removeprefix("./"))


def inventory(reader, root, label, revision, cache, host):
    directory(root)
    raw = reader.read(root / "package.json", MIB)
    manifest = parse(raw)
    lock = reader.read(root / "package-lock.json", 8 * MIB)
    data = parse(lock)
    entries = data.get("packages")
    require(type(data.get("lockfileVersion")) is int and data.get("lockfileVersion") == 3
            and isinstance(entries, dict) and "" in entries
            and 1 <= len(entries) <= 8193, "invalid_lock")
    require(identity(data) == identity(entries[""]) == identity(manifest)
            and all(manifest.get(k, {}) == entries[""].get(k, {}) for k in DEPS), "root_lock_mismatch")
    require(len(set(k.casefold() for k in entries)) == len(entries), "lock_collision")
    locations = sorted(set(entries) - {""})
    pins = {}
    for location in locations:
        match = LOCATION.fullmatch(safe(location))
        require(match and parent(location) in entries, "invalid_lock_location")
        pins[location] = locked(entries[location], match[1])
    packages, generated, shims = installed_tree(reader, root, entries)
    components, omitted, archives = [], {}, {}
    expected_shims = {}

    def ref(location):
        return label + ":" + (location or "application")

    for location in locations:
        entry = entries[location]
        mismatch = incompatible(entry, host)
        if location not in packages:
            if parent(location) in omitted:
                reason = "omitted-parent"
            elif entry.get("optional"):
                reason = "platform" if mismatch else "optional"
            else:
                raise InventoryError("missing_required_package")
            omitted[location] = {"reason": reason, "mismatch": mismatch, "version": entry["version"],
                                 "integrity": entry["integrity"]}
            continue
        require(not mismatch, "incompatible_package")
        files = packages[location]
        require("package.json" in files, "missing_manifest")
        package = parse(reader.read(root / location / "package.json", MIB))
        require(identity(package) == identity(entry, LOCATION.fullmatch(location)[1]), "package_identity")
        item = component(ref(location), package, files["package.json"], entry)
        item["properties"].append(prop("payload-manifest-sha256", digest(encode(files))))
        components.append(item)
        if cache:
            archive(reader, cache, pins[location], files)
            archives[location] = pins[location].hex()
        for shim, filename in bin_targets(location, package):
            require(filename in files and shim not in expected_shims, "invalid_bin_target")
            expected_shims[shim] = location + "/" + filename
    # Windows npm writes launcher triplets. POSIX creates relative links.
    # Record generated bytes separately, never as registry-delivered code.
    for shim, dest in expected_shims.items():
        if os.name == "nt":
            for ext in ("", ".cmd", ".ps1"):
                name = shim + ext
                require(shims.pop(name, None) == "file", "missing_generated_launcher")
                content = reader.read(root / name, MIB)
                relative = slash_relative(dest, shim)
                require(relative.encode() in content.replace(b"\\", b"/"), "wrong_launcher_target")
                generated[name] = digest(content)
        else:
            require(shims.pop(shim, None) == "shim" and os.readlink(root / shim) == slash_relative(dest, shim),
                    "invalid_bin_link")
            generated[shim] = {"symlink": dest}
    require(not shims, "unknown_launcher")
    dependencies, edges = graph(entries, packages, ref, manifest.get("overrides", {}))
    bom = {
        "bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1,
        "metadata": {"component": component(ref(""), manifest, digest(raw)),
                     "properties": [prop("source-revision", revision), prop("package-lock-sha256", digest(lock))]},
        "components": components, "dependencies": dependencies,
    }
    details = {"declared": len(locations), "installed": len(packages), "omitted": omitted, "edges": edges,
               "packages": packages, "generated": generated, "verifiedArchives": archives}
    return bom, details


def slash_relative(target_file, launcher):
    return os.path.relpath(target_file, start=os.path.dirname(launcher)).replace("\\", "/")


NOTICES = "THIRD-PARTY-NOTICES.txt"
HELPERS = {
    "virtual:vite/modulepreload-polyfill.js": "vite",
    "virtual:vite/preload-helper.js": "vite",
    "virtual:plugin-vue%3Aexport-helper": "@vitejs/plugin-vue",
}


def module_origin(key, module):
    name = module.get("source")
    if key.startswith("virtual:"):
        require(key in HELPERS and name == f"frontend/node_modules/{HELPERS[key]}/package.json",
                "invalid_virtual_module")
    else:
        require(name and key.removeprefix("proxy:").partition("?")[0] == name, "invalid_module_id")
    return name


def verify_notices(reader, root, packages, embedded, files):
    row = files.get(NOTICES)
    require(row and row["kind"] == "asset", "missing_notices")
    inputs, output = [], bytearray()
    for ref in sorted(embedded):
        loc = ref.removeprefix("frontend:")
        folder = root / "frontend" / loc
        manifest = parse(reader.read(folder / "package.json", MIB))
        members = sorted(p for p in packages[loc] if (
            "/" not in p and re.fullmatch(r"(?:licen[sc]e|notice|copying|copyright)(?:[._ -].*)?", p, re.I)
            or p == "src/license_header" and manifest["name"] == "dompurify"))
        require(members, "missing_package_notice")
        for path in members:
            inputs.append({"source": "frontend/" + loc + "/" + path, "sha256": packages[loc][path]})
            content = reader.read(folder / path)
            require(content.strip() and len(output) + len(content) <= MAX_FILE, "invalid_package_notice")
            output.extend(f"=== {manifest['name']}@{manifest['version']} / {path} ===\n".encode())
            output.extend(content + b"\n\n")
    require(output and row["inputs"] == inputs and digest(output) == row["sha256"], "notice_difference")


def web_inventory(reader, root, provenance, frontend):
    web = parse(reader.read(provenance, 32 * MIB))
    require(set(web) == {"schema", "node", "vite", "inputs", "files", "modules"} and web["schema"] == 1
            and VERSION.fullmatch(web["node"]) and VERSION.fullmatch(web["vite"]), "invalid_provenance")
    files, modules = web["files"], web["modules"]
    require(isinstance(files, dict) and isinstance(modules, dict) and modules
            and "index.html" in files and "icon.png" in files, "incomplete_provenance")
    dist = directory(root / "frontend" / "dist")
    actual = {path for path, kind in reader.tree(dist) if kind == "file"}
    require(actual == files.keys(), "distribution_file_set")
    public = directory(root / "frontend" / "public")
    require({path for path, kind in reader.tree(public) if kind == "file"} ==
            {name for name, item in files.items() if item["kind"] == "public"}, "public_file_set")
    if "node_modules/vite" in frontend["packages"]:
        vite = parse(reader.read(root / "frontend/node_modules/vite/package.json", MIB))
        require(web["vite"] == vite["version"], "build_tool_version")
    embedded = {}
    sources = {}

    def check_input(item):
        name = safe(item["source"])
        require(name.startswith(("frontend/src/", "frontend/public/", "frontend/node_modules/", "locales/"))
            or name in {"LICENSE", "THIRD_PARTY_NOTICES.md",
                        "frontend/index.html", "frontend/vite.config.js", "frontend/release-build.mjs",
                            "frontend/package.json", "frontend/package-lock.json"}, "unexpected_input")
        if name not in sources:
            if name.startswith("frontend/node_modules/"):
                location, relative = package_path(name.removeprefix("frontend/"))
                sources[name] = frontend["packages"][location][relative]
            else:
                directory((root / name).parent)
                sources[name] = digest(reader.read(root / name))
        require(item["sha256"] == sources[name], "changed_build_input")
        return name

    require({check_input(i) for i in web["inputs"]} == {
        "frontend/" + f for f in ("vite.config.js", "release-build.mjs", "package.json", "package-lock.json")
    }, "missing_build_input")
    referenced = set()
    chunks = set()
    entry = False
    for name, item in files.items():
        raw = reader.read(dist / safe(name))
        require(not name.lower().endswith(".map") and len(raw) == item["size"]
                and digest(raw) == item["sha256"], "changed_distribution")
        if item["kind"] == "chunk":
            chunks.add(name)
            require(name.endswith(".js") and type(item["entry"]) is bool and item["modules"], "invalid_chunk")
            entry |= item["entry"]
            for key in ("imports", "lazy", "css", "assets"):
                for dest in item[key]:
                    require(dest in files and files[dest]["kind"] == (
                        "chunk" if key in ("imports", "lazy") else "asset"), "dangling_chunk")
                    referenced.add(dest)
            for module in item["modules"]:
                require(module in modules and name in modules[module]["chunks"], "missing_module")
        else:
            inputs = {check_input(source) for source in item["inputs"]}
            if item["kind"] == "public":
                require(inputs == {"frontend/public/" + name} and item["sha256"] == sources["frontend/public/" + name],
                        "changed_public_asset")
            else:
                require(item["kind"] == "asset", "unknown_asset")
                if name == "index.html":
                    require("frontend/index.html" in inputs, "missing_html_origin")
    require(entry and files["index.html"]["kind"] == "asset" and files["icon.png"]["kind"] == "public",
            "missing_entry")
    for name, item in files.items():
        if item["kind"] == "asset":
            require(item["inputs"] or name in referenced, "unmapped_asset")
    for key, module in modules.items():
        require(module["chunks"], "unassigned_module")
        package = None
        module_origin(key, module)
        name = check_input(module)
        if name.startswith("frontend/node_modules/"):
            package = package_path(name.removeprefix("frontend/"))[0]
        if "?" in key:
            require(re.fullmatch("[0-9a-f]{64}", key.partition("?")[2]), "invalid_module_query")
        for chunk, length in module["chunks"].items():
            require(chunk in chunks and key in files[chunk]["modules"]
                    and type(length) is int and length >= 0, "invalid_module_chunk")
            if package and length:
                embedded.setdefault("frontend:" + package, set()).add(chunk)
    verify_notices(reader, root, frontend["packages"], embedded, files)
    web["embedded"] = {ref: sorted(names) for ref, names in embedded.items()}
    return web


def collect(root, revision, *, cache=None, provenance=None):
    require(re.fullmatch("[a-f0-9]{40}", revision), "invalid_revision")
    root = directory(root)
    if cache:
        cache = directory(cache)
    reader = Reader()
    host = target()
    report = {"schema": 1, "revision": revision, "platform": host, "installs": {}, "evidence": {},
              "archiveVerification": "verified" if cache else "not_requested", "web": None}
    for label, path in (("root", root), ("frontend", root / "frontend")):
        bom, details = inventory(reader, path, label, revision, cache, host)
        report["installs"][label] = bom
        report["evidence"][label] = details
    if provenance:
        directory(provenance.absolute().parent)
        report["web"] = web_inventory(reader, root, provenance, report["evidence"]["frontend"])
    reader.finish()
    return report


def save(path, data):
    path = path.absolute()
    safe(path.name)
    directory(path.parent)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            if os.name == "nt":
                os.rename(temporary, path)
                temporary = None
            else:
                os.link(temporary, path)
        finally:
            stream.close()
            if temporary is not None:
                temporary.unlink()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "output", "cache", "provenance", "compare"):
        parser.add_argument("--" + key, type=Path, required=key in ("root", "output"))
    parser.add_argument("--revision", required=True)
    args = parser.parse_args(argv)
    try:
        root = directory(args.root)
        require(not args.output.absolute().is_relative_to(root), "output_inside_candidate")
        raw = encode(collect(root, args.revision, cache=args.cache, provenance=args.provenance))
        require(len(raw) <= MAX_FILE, "inventory_limit")
        if args.compare:
            directory(args.compare.absolute().parent)
            require(Reader().read(args.compare) == raw, "inventory_difference")
        save(args.output, raw)
    except InventoryError as exc:
        print("web_inventory_refused", str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, EOFError,
            tarfile.TarError, zlib.error):
        print("web_inventory_refused invalid_or_unavailable_input_or_output", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
