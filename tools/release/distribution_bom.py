"""Build a private CycloneDX 1.6 distribution index from offline receipts.

Use a trusted interpreter with -I -S. Supply two --python receipts (one per
uv lock), --web, --source (source_bundle ZIP), --revision, --external,
--output and --evidence. Pass --source-sha256 from an independent record.
A git archive ZIP with commit comment is accepted for diagnostics only.
--external is repeatable and takes {"schema":1,"components":[{"name":"...",
"kind":"service","version":"...","sha256":"...","files":{"NOTICE":"..."},
"license":"...","source":"https://...","supplier":"...","dependsOn":[]}]}.
Kinds are service, tool, native, asset and file. Use unique public names as
dependency targets. Missing detail is reported, never inferred. Keep the
inputs and evidence together privately. A digest binds bytes, not authority.

--artifacts writes the linked sub-BOMs in an existing empty directory.
--compare checks the canonical index only. Compare the instance manifests
and generated files separately. Exit 0 means written, never release approval.
Invalid inputs or a comparison failure return 2 and publish no index.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import io
import os
from pathlib import Path
import re
import stat
import sys
import tomllib
from urllib.parse import quote
import zipfile
import zlib

if __package__:
    from . import python_inventory as py, source_bundle as bundle, web_inventory as npm
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import python_inventory as py
    import source_bundle as bundle
    import web_inventory as npm

require, digest, encode = npm.require, npm.digest, npm.encode
PY_LOCKS = {"backend": "backend/uv.lock", "knowledge": "services/knowledge/uv.lock"}
KINDS = {"service": "application", "tool": "application", "native": "library",
         "asset": "data", "file": "file"}
ROOT = "distribution"
SOURCE = "source:zip"
RIGHTS = re.compile(r"(?i)(?:^|[._ -])(licen[cs]es?|copying|notice[s]?|copyright|authors)(?:$|[._ -])")


def fingerprint(value):
    return digest(encode(value))


def sha(value):
    require(bundle.HEX64.fullmatch(value), "invalid_hash")
    return value


def public(value):
    require(re.fullmatch(r"[a-zA-Z0-9][A-Za-z0-9_., +()~-]{0,200}", value), "invalid_identifier")
    return value


def properties(**values):
    return [{"name": "nexaweave:" + key, "value": str(value)}
            for key, value in sorted(values.items()) if value is not None]


def hashes(value):
    return [{"alg": "SHA-256", "content": sha(value)}]


def source_files(path, raw, revision):
    """Read only, no extraction. Never fall back after a bundle verification error."""
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if bundle.MANIFEST_PATH in archive.namelist():
            files, generated, manifest = bundle._verified_members(path, digest(raw), revision)
            require(npm.parse(generated[bundle.INVENTORY_PATH])["schema_version"] == 2, "four_locks_required")
            return {k: data for k, (_, data) in files.items()}, manifest["git_tree_id"]
        require(archive.comment == revision.encode() and len(archive.infolist()) <= bundle.MAX_FILES * 2,
                "invalid_git_archive")
        files = {}
        total = 0
        for entry in archive.infolist():
            if entry.is_dir():
                continue
            name = bundle.safe_name(entry.filename)
            total += entry.file_size
            require(name == entry.orig_filename and name not in files and entry.file_size <= bundle.MAX_FILE_BYTES
                    and total <= bundle.MAX_SOURCE_BYTES and stat.S_IFMT(entry.external_attr >> 16)
                    in (0, stat.S_IFREG), "invalid_git_member")
            files[name] = archive.read(entry)
        bundle._unique_names(list(files))
        return files, None


class Distribution:
    def __init__(self, revision, files, archive_hash, tree):
        self.revision = revision
        self.source = files
        self.items = {}
        self.links = {}
        self.groups = defaultdict(set)
        self.rights = {}
        self.instances = {}
        self.gaps = {"advisory_review", "rights_review", "external_coverage"}
        self.locks = {path: digest(files[path]) for path in bundle.LOCKS}
        self.platform = {}
        if not tree:
            self.gaps.add("diagnostic_git_archive")
        self.add("source", {"bom-ref": SOURCE, "type": "file", "name": "NexaWeave-source.zip",
                            "version": revision, "hashes": hashes(archive_hash),
                            "properties": properties(tree=tree, locks=fingerprint(self.locks))})
        self.record(SOURCE, {path: digest(data) for path, data in files.items()}, source=archive_hash,
                    supplier="NexaWeave")
        for path in ("LICENSE", *bundle.RETAINED_NOTICE_PATHS):
            if path not in files:
                self.gaps.add("missing_retained_notices")

    def add(self, group, item, deps=()):
        ref = item["bom-ref"]
        require(ref != ROOT and ref not in self.items and not ref.startswith("artifact:"), "duplicate_reference")
        self.items[ref] = item
        self.groups[group].add(ref)
        self.links[ref] = set(deps)

    def record(self, ref, files, *, declared=None, source=None, supplier=None, **detail):
        """Restrict public license names. Never copy arbitrary license prose into the BOM."""
        texts = {path: sha(value) for path, value in files.items()
                 if RIGHTS.search(path.rsplit("/", 1)[-1]) or "/licenses/" in path.lower()}
        if declared and re.fullmatch(r"[A-Za-z0-9 .()+_-]{1,160}", declared):
            self.items[ref]["licenses"] = [{"license": {"name": declared}}]
        if supplier:
            self.items[ref]["supplier"] = {"name": public(supplier)}
        evidence = {"declared": declared, "texts": texts, "supplier": supplier, "source": source,
                    "concluded": None, "copyright": None, "attribution": None,
                    "corresponding_source": None, **detail}
        evidence["missing"] = sorted(k for k in ("declared", "texts", "source", "supplier", "copyright",
                                                   "concluded", "attribution", "corresponding_source")
                                     if not evidence[k])
        self.rights[ref] = evidence
        self.instances[ref] = {"count": len(files), "manifest_sha256": fingerprint(files)}
        self.items[ref].setdefault("properties", []).extend(properties(
            rights_evidence_sha256=fingerprint(evidence), missing=",".join(evidence["missing"])))

    def python(self, receipt, raw_hash):
        require(receipt["schema"] == py.SCHEMA and receipt["status"] in ("complete", "blocked"),
                "invalid_python_receipt")
        matches = [g for g, path in PY_LOCKS.items() if self.locks[path] == receipt["lock_sha256"]]
        require(len(matches) == 1 and matches[0] not in self.groups, "wrong_python_lock")
        group = matches[0]
        root = group + ":environment"
        counts = receipt["counts"]
        entries = receipt["files"]
        packages = receipt["components"]
        require(packages and entries and counts["files"] == len(entries)
                and counts["components"] == len(packages) and counts["issues"] == len(receipt["issues"])
                and counts["bytes"] == sum(row["bytes"] for row in entries)
                and (receipt["status"] == "blocked") == bool(receipt["issues"]), "inconsistent_python_receipt")
        blocked = receipt["status"] == "blocked"
        if blocked:
            self.gaps.add(group + ":blocked")
        for field in ("selection", "generated_pins"):
            if receipt[field] != "compared":
                self.gaps.add(group + ":" + field)
        lock = tomllib.loads(self.source[PY_LOCKS[group]].decode())
        locked = {(py.normalized(p["name"]), p["version"]) for p in lock["package"]}
        names = {p["name"] for p in packages}
        owners = defaultdict(dict)
        generated = {}
        paths = {}
        native = {}
        for row in entries:
            path = py.safe_path(row["path"])
            key = py.folded(path)
            owner = row["owner"]
            require(key not in paths and (owner in names or owner == "venv" or (owner is None and blocked)),
                    "invalid_python_owner")
            paths[key] = sha(row["sha256"])
            owners[owner][path] = paths[key]
            if row["kind"] in ("native", "interpreter"):
                native[path] = paths[key]
            # RECORD includes hashes of wrappers, uv metadata and direct URLs.
            if (owner in (None, "venv") or path.startswith(("Scripts/", "bin/")) or path.endswith(".pyc")
                    or (".dist-info/" in path and path.rsplit("/", 1)[1] in py.INSTALLER_FILES | {"RECORD"})):
                generated[path] = paths[key]
        self.add(group, {"bom-ref": root, "type": "application", "name": group + " environment",
                         "version": self.revision, "properties": properties(
                             lock_sha256=receipt["lock_sha256"], native_manifest_sha256=fingerprint(native),
                             status=receipt["status"], membership="installed")},
                 [group + ":" + n for n in names])
        self.instances[root] = dict(receipt_sha256=raw_hash, profile=receipt["profile"], counts=counts,
                                    issues=receipt["issues"], instance_files=generated, native=native,
                                    modifications=receipt["modifications"])
        require(len(receipt["modifications"]) <= 1, "duplicate_patch")
        for modification in receipt["modifications"]:
            require(modification["name"] == py.OASIS and modification["version"] == "0.2.5"
                    and modification["path"] == receipt["site"] + "/" + py.TARGET
                    and modification["before_bytes"] == py.BEFORE[0] and modification["after_bytes"] == py.AFTER[0]
                    and modification["before_sha256"] == py.BEFORE[1]
                    and modification["after_sha256"] == owners[py.OASIS][modification["path"]] == py.AFTER[1]
                    and modification["transformation"] == "tools/apply_native_import_patch.py", "invalid_patch")
        for p in packages:
            name, version = p["name"], py.version(p["version"])
            ref = group + ":" + name
            files = owners[name]
            info = p["dist_info"]
            require(py.normalized(name) == name and files[info + "/METADATA"] == sha(p["metadata_sha256"])
                    and files[info + "/RECORD"] == sha(p["record_sha256"])
                    and p["purl"] == f"pkg:pypi/{name}@{quote(version, safe='')}", "invalid_python_identity")
            require((name, version) in locked or blocked or (name == py.KNOWLEDGE and p["wheel_sha256"]),
                    "unknown_python_package")
            payload = {path: value for path, value in files.items() if path not in generated}
            missing = sorted(set(p["requires"]) - names)
            require(not missing or blocked, "missing_python_dependency")
            if p["conditional_requires"]:
                self.gaps.add(group + ":conditional_dependencies")
            patch = next((m for m in receipt["modifications"] if m["name"] == name), {})
            if name == py.OASIS and not blocked:
                require(files[receipt["site"] + "/" + py.TARGET] == (py.AFTER[1] if patch else py.BEFORE[1])
                        and (not patch or (patch["wheel_sha256"] == p["wheel_sha256"]
                                           and patch["record_sha256"] == p["record_sha256"]
                                           and version == patch["version"])), "inconsistent_patch")
            props = properties(payload_manifest_sha256=fingerprint(payload), metadata_sha256=p["metadata_sha256"],
                               before_sha256=patch.get("before_sha256"), after_sha256=patch.get("after_sha256"),
                               transformation=patch.get("transformation"), missing_dependencies=len(missing),
                               conditional_requires_sha256=fingerprint(p["conditional_requires"]))
            item = {"type": "library", "bom-ref": ref, "name": name, "version": version,
                    "purl": p["purl"], "properties": props}
            if p["wheel_sha256"]:
                sha(p["wheel_sha256"])
                if name != py.KNOWLEDGE:
                    props.extend(properties(original_wheel_sha256=p["wheel_sha256"]))
            else:
                self.gaps.add(group + ":wheel_origin")
            self.add(group, item, [group + ":" + dep for dep in set(p["requires"]) & names])
            self.record(ref, files, declared=p["license_expression"] or p["license"],
                        classifiers=p["license_classifiers"], license_text_sha256=p["license_text_sha256"],
                        source=SOURCE if name == py.KNOWLEDGE else None, origin=p["source"])
            self.instances[ref].update(record_sha256=p["record_sha256"], wheel_sha256=p["wheel_sha256"],
                                       missing_requires=missing, conditional_requires=p["conditional_requires"])

    def install(self, report, label):
        prefix = "frontend/" if label == "frontend" else ""
        data = report["installs"][label]
        details = report["evidence"][label]
        lock = prefix + "package-lock.json"
        entries = npm.parse(self.source[lock])["packages"]
        packages = details["packages"]
        archives = details["verifiedArchives"]
        verified = report["archiveVerification"] == "verified"
        root = label + ":application"
        require(data["metadata"]["properties"] == [npm.prop("source-revision", self.revision),
                                                    npm.prop("package-lock-sha256", self.locks[lock])]
                and len(data["components"]) == len(packages) == details["installed"]
                and details["declared"] == len(entries) - 1
                and set(details["omitted"]) == set(entries) - packages.keys() - {""}
                and set(archives) == (set(packages) if verified else set()), "inconsistent_npm_receipt")
        for loc, skip in details["omitted"].items():
            row = entries[loc]
            require((row.get("optional") or npm.parent(loc) in details["omitted"])
                    and skip["version"] == row["version"] and skip["integrity"] == row["integrity"],
                    "bad_omission")
        raw = self.source[prefix + "package.json"]
        deps, edges = npm.graph(entries, packages, lambda loc: label + ":" + (loc or "application"),
                                npm.parse(raw).get("overrides", {}))
        require(deps == data["dependencies"] and edges == details["edges"], "npm_graph_mismatch")
        graph = {d["ref"]: d["dependsOn"] for d in deps}
        app = npm.component(root, npm.parse(raw), digest(raw))
        require(app == data["metadata"]["component"], "npm_root_mismatch")
        app["properties"].extend(properties(lock_sha256=self.locks[lock], role="build",
                                             omissions_sha256=fingerprint(details["omitted"])))
        self.add(label, app, graph[root])
        self.record(root, {"package.json": digest(raw)}, source=SOURCE, supplier="NexaWeave")
        self.instances[root].update(omitted=details["omitted"], generated=details["generated"])
        seen = set()
        for item in data["components"]:
            ref = item["bom-ref"]
            loc = ref.removeprefix(label + ":")
            match = npm.LOCATION.fullmatch(loc)
            require(match and ref == label + ":" + loc and loc in packages, "invalid_npm_location")
            entry = entries[loc]
            pin = npm.locked(entry, match[1]).hex()
            files = packages[loc]
            for path, value in files.items():
                npm.safe(path)
                sha(value)
            declared = item.get("licenses", [{"license": {}}])[0]["license"].get("name")
            expected = npm.component(ref, {"name": entry.get("name", match[1]), "version": entry["version"],
                                           "license": declared}, files["package.json"], entry)
            expected["properties"].append(npm.prop("payload-manifest-sha256", fingerprint(files)))
            require(item == expected and (not verified or archives[loc] == pin), "npm_payload_mismatch")
            expected["properties"].extend(properties(role="embedded" if ref in self.embedded else "build",
                                                    archive_verified=str(verified).lower()))
            self.add(label, expected, graph[ref])
            self.record(ref, files, declared=declared, origin=entry["resolved"])
            seen.add(loc)
        require(seen == packages.keys(), "missing_npm_component")

    def web(self, report, raw_hash):
        require(report["schema"] == 1 and report["revision"] == self.revision
                and report["archiveVerification"] in ("verified", "not_requested")
                and set(report["installs"]) == set(report["evidence"]) == {"root", "frontend"}, "wrong_web")
        if report["archiveVerification"] != "verified":
            self.gaps.add("npm_archives")
        self.platform = {key: public(value) for key, value in report["platform"].items()
                         if key in ("os", "cpu", "libc") and value}
        web = report["web"]
        self.embedded = web["embedded"] if web else {}
        for label in ("root", "frontend"):
            self.install(report, label)
        self.instances["npm"] = {"receipt_sha256": raw_hash}
        if not web:
            self.gaps.add("web_build")
            return
        files = web["files"]
        require("index.html" in files and "icon.png" in files and web["modules"], "incomplete_build")
        links = defaultdict(set)
        embedded = defaultdict(set)

        def check_input(item):
            path = npm.safe(item["source"])
            if path.startswith("frontend/node_modules/"):
                loc, member = npm.package_path(path.removeprefix("frontend/"))
                require(report["evidence"]["frontend"]["packages"][loc][member] == item["sha256"],
                        "web_package_mismatch")
                return "frontend:" + loc
            require(digest(self.source[path]) == item["sha256"], "web_source_mismatch")
            return None

        for item in web["inputs"]:
            check_input(item)
        for key, module in web["modules"].items():
            npm.module_origin(key, module)
            ref = check_input(module)
            for chunk, length in module["chunks"].items():
                require(files[chunk]["kind"] == "chunk" and key in files[chunk]["modules"]
                        and type(length) is int and length >= 0, "invalid_embedded_chunk")
                if ref and length:
                    links[chunk].add(ref)
                    embedded[ref].add(chunk)
        require({k: sorted(v) for k, v in embedded.items()} == self.embedded, "embedded_mismatch")
        for name, row in files.items():
            ref = "web:" + npm.safe(name)
            for item in row.get("inputs", []):
                package = check_input(item)
                if package:
                    links[name].add(package)
            if row["kind"] == "chunk":
                require(row["modules"] and all(name in web["modules"][k]["chunks"] for k in row["modules"]),
                        "unmapped_chunk")
            for key in ("imports", "lazy", "css", "assets"):
                links[name].update("web:" + npm.safe(target) for target in row.get(key, []))
            self.add("web", {"type": "file", "bom-ref": ref, "name": name, "hashes": hashes(row["sha256"]),
                             "properties": properties(kind=public(row["kind"]))}, links[name])
            self.record(ref, {name: row["sha256"]}, source=SOURCE, supplier="NexaWeave",
                        embedded_packages=sorted(dep for dep in links[name] if dep.startswith("frontend:")))
        self.instances["web"] = {"provenance_sha256": fingerprint(web), "embedded": self.embedded}

    def external(self, report, raw_hash):
        require(report["schema"] == 1 and isinstance(report["components"], list), "wrong_external")
        self.instances.setdefault("external", []).append(raw_hash)
        for row in report["components"]:
            require(set(row) <= {"name", "version", "kind", "license", "supplier", "sha256", "files", "source",
                                 "dependsOn"}, "unknown_external_field")
            name, kind = public(row["name"]), row["kind"]
            ref = "external:" + name
            files = {npm.safe(k): sha(v) for k, v in row.get("files", {}).items()}
            props = properties(kind=kind, manifest_sha256=fingerprint(files), role="separately-provisioned")
            item = {"type": KINDS[kind], "name": name, "bom-ref": ref, "properties": props}
            if row.get("version"):
                item["version"] = public(row["version"])
            else:
                self.gaps.add(ref + ":version")
            if row.get("sha256"):
                item["hashes"] = hashes(row["sha256"])
            else:
                self.gaps.add(ref + ":hash")
            if "dependsOn" not in row:
                self.gaps.add(ref + ":dependencies")
            deps = row.get("dependsOn", [])
            require(isinstance(deps, list) and len(deps) == len(set(deps)) and name not in deps,
                    "invalid_external_dependencies")
            self.add("external", item, ["external:" + public(d) for d in deps])
            self.record(ref, files, declared=row.get("license"), source=row.get("source"), supplier=row.get("supplier"))
            self.instances[ref]["files"] = files

    def document(self, group, roots, extra):
        """A sub-BOM includes the complete reachable portion of the recorded graph."""
        root = "artifact:" + group if group else ROOT
        refs = set(roots)
        pending = list(refs)
        while pending:
            for child in self.links[pending.pop()]:
                if child not in refs:
                    refs.add(child)
                    pending.append(child)
        props = properties(generator="distribution_bom/1", status="incomplete", gaps=",".join(sorted(self.gaps)),
                           **self.platform, **extra)
        return encode({
            "bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1,
            "metadata": {"component": {"type": "application", "bom-ref": root, "name": "NexaWeave " + (group or ROOT),
                                       "version": self.revision, "supplier": {"name": "NexaWeave"}},
                         "properties": props},
            "components": [self.items[k] for k in sorted(refs)],
            "dependencies": [{"ref": root, "dependsOn": sorted(roots)}] +
                            [{"ref": k, "dependsOn": sorted(self.links[k])} for k in sorted(refs)],
            "compositions": [{"aggregate": "incomplete", "assemblies": [root]}],
        })

    def render(self):
        require(all(children <= self.items.keys() for children in self.links.values()), "dangling_dependency")
        require(set(PY_LOCKS) <= self.groups.keys(), "missing_python_receipt")
        if "external" not in self.groups:
            self.gaps.add("external_inventory_missing")
        self.instances.setdefault("external", []).sort()
        roots = {"root": {"root:application"}, "frontend": {"frontend:application"},
                 **{g: {g + ":environment"} for g in PY_LOCKS}}
        documents = {g + ".cdx.json": self.document(g, roots.get(g, members), {})
                     for g, members in self.groups.items()}
        artifacts = {name: digest(data) for name, data in documents.items()}
        all_roots = set().union(*(roots.get(g, members) for g, members in self.groups.items()))
        index = self.document(None, all_roots, {"sha256:" + k: v for k, v in artifacts.items()})
        require(len(npm.parse(index)["components"]) == len(self.items), "unreachable_component")
        evidence = encode(dict(schema=1, revision=self.revision, status="incomplete", qualified_release=False,
                               gaps=sorted(self.gaps), locks=self.locks, artifacts=artifacts, index_sha256=digest(index),
                               instances=self.instances, rights=self.rights))
        return index, evidence, documents


def bind_runtime(index, payload, pin, proof, web, source_hash):
    """Cross-check a separately verified portable ZIP with both installations."""
    require(digest(payload) == sha(pin), "runtime_hash_difference")
    require(npm.parse(proof) == {k: v for k, v in web.items() if k != "embedded"},
            "runtime_provenance_difference")
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        members = archive.infolist()
        require(len(members) <= bundle.MAX_FILES + 2 and all(
            m.compress_type == zipfile.ZIP_STORED and m.file_size <= bundle.MAX_FILE_BYTES
            and not m.flag_bits & 1 for m in members), "runtime_bounds")
        names = {m.filename for m in members}
        require(len(names) == len(members), "runtime_collision")
        meta = npm.parse(archive.read(bundle.MANIFEST_PATH))
        require(meta["artifact_kind"] == "portable-application"
                and meta["source_sha256"] == source_hash and meta["source_revision"] == index.revision
                and meta["proof_sha256"] == digest(proof)
                and meta["inventory_sha256"] == digest(archive.read(bundle.INVENTORY_PATH)),
                "runtime_source_difference")
        def payload_name(path):
            # Only these two generated locations may contain a dist directory.
            py.safe_path(path)
            for prefix in ("frontend/dist/", "services/knowledge/dist/"):
                if path.startswith(prefix):
                    return prefix + bundle.safe_name(path[len(prefix):])
            return bundle.safe_name(path)

        files = {payload_name(row["path"]): sha(row["sha256"]) for row in meta["files"]}
        require(len(files) == len(meta["files"]) == meta["payload_file_count"]
                and set(files) | {bundle.MANIFEST_PATH, bundle.INVENTORY_PATH} == names
                and all(digest(archive.read(path)) == value for path, value in files.items()),
                "runtime_content_difference")
        wheel = sha(meta["wheel_sha256"])
        require(files[meta["wheel_path"]] == wheel and all(
            index.instances.get(group + ":" + py.KNOWLEDGE, {}).get("wheel_sha256") == wheel
            for group in PY_LOCKS), "runtime_install_difference")
        prefix = "frontend/dist/"
        require({name[len(prefix):]: value for name, value in files.items() if name.startswith(prefix)}
                == {name: row["sha256"] for name, row in web["files"].items()}, "runtime_ui_difference")
    for label, value in (("application.zip", pin), ("knowledge.whl", wheel)):
        ref = "runtime:" + label
        index.add("runtime", {"type": "file", "name": label, "bom-ref": ref,
                              "hashes": hashes(value), "version": index.revision})
        index.record(ref, files if label.endswith(".zip") else {meta["wheel_path"]: wheel},
                     source=source_hash, supplier="NexaWeave")
    index.links["runtime:application.zip"].update({"runtime:knowledge.whl", *index.groups["web"]})
    index.links["runtime:knowledge.whl"].update(group + ":" + py.KNOWLEDGE for group in PY_LOCKS)
    for ref in ("runtime:application.zip", "runtime:knowledge.whl",
                *[group + ":" + py.KNOWLEDGE for group in PY_LOCKS]):
        index.items[ref].setdefault("externalReferences", []).append({
            "type": "source-distribution",
            "url": "https://github.com/desanv01/nexaweave-research-lab/tree/" + index.revision,
        })
        evidence = index.rights[ref]
        evidence["project_license_sha256"] = digest(index.source["LICENSE"])
        evidence["matching_source_zip_sha256"] = source_hash
        pin = next(p for p in index.items[ref]["properties"]
                   if p["name"] == "nexaweave:rights_evidence_sha256")
        pin["value"] = fingerprint(evidence)


def build(args):
    require(bundle.HEX40.fullmatch(args.revision) and len(args.python) == 2, "invalid_request")
    reader = npm.Reader()

    def read(path, limit=py.MAX_JSON):
        path = path.absolute()
        npm.directory(path.parent)
        npm.safe(path.name)
        return reader.read(path, limit)

    def receipt(path):
        raw = read(path)
        return npm.parse(raw), digest(raw)

    raw = read(args.source, bundle.MAX_ARTIFACT_BYTES)
    archive_hash = digest(raw)
    require(args.source_sha256 is None or archive_hash == args.source_sha256, "source_hash_difference")
    files, tree = source_files(args.source.absolute(), raw, args.revision)
    index = Distribution(args.revision, files, archive_hash, tree)
    if args.source_sha256 is None:
        index.gaps.add("source_digest_unpinned")
    for path in args.python:
        index.python(*receipt(path))
    web, web_hash = receipt(args.web)
    index.web(web, web_hash)
    if args.runtime or args.runtime_sha256 or args.proof:
        require(args.runtime and args.runtime_sha256 and args.proof and tree and web.get("web"),
                "runtime_inputs_required")
        bind_runtime(index, read(args.runtime, bundle.MAX_ARTIFACT_BYTES), args.runtime_sha256,
                     read(args.proof, 32 << 20), web["web"], archive_hash)
    else:
        index.gaps.add("runtime_not_bound")
    for path in args.external:
        index.external(*receipt(path))
    bom, evidence, artifacts = index.render()
    if args.compare:
        require(read(args.compare) == bom, "index_difference")
    outputs = []
    if args.artifacts:
        directory = npm.directory(args.artifacts)
        require(not any(directory.iterdir()), "nonempty_artifacts")
        outputs.extend((directory / key, value) for key, value in sorted(artifacts.items()))
    outputs.extend([(args.evidence.absolute(), evidence), (args.output.absolute(), bom)])
    require(len({p for p, _ in outputs}) == len(outputs), "output_collision")
    for path, payload in outputs:
        npm.directory(path.parent)
        npm.safe(path.name)
        require(not os.path.lexists(path) and len(payload) <= py.MAX_JSON, "invalid_output")
    reader.finish()
    for path, payload in outputs:
        npm.save(path, payload)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--source-sha256")
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--runtime-sha256")
    parser.add_argument("--proof", type=Path)
    for key in ("source", "web", "evidence", "output", "compare", "artifacts"):
        parser.add_argument("--" + key, type=Path, required=key not in {"compare", "artifacts"})
    for key in ("python", "external"):
        parser.add_argument("--" + key, required=True, type=Path, action="append")
    args = parser.parse_args(argv)
    try:
        build(args)
    except (npm.InventoryError, py.InventoryError, bundle.BundleError) as exc:
        print("distribution_bom_refused", str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RuntimeError, EOFError,
            OverflowError, zipfile.BadZipFile, zlib.error):
        print("distribution_bom_refused invalid_input_or_output", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
