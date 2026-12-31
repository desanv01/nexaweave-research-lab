"""Quiescent backups. The recovery fingerprint is retained separately by the owner."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timezone


def require(ok, code):
    if not ok:
        raise ValueError(code)


def clean(path):
    """Require a local absolute path with no reparse points in any existing component."""
    path = Path(path)
    require(path.is_absolute() and not str(path).startswith(("\\\\", "//"))
            and ".." not in path.parts and path != path.parent, "unsafe_path")
    for part in [*reversed(path.parents), path]:
        try:
            props = part.lstat()
        except FileNotFoundError:
            continue
        require(not stat.S_ISLNK(props.st_mode) and not getattr(props, "st_file_attributes", 0) & 1024,
                "unsafe_path")
    return path


def private(path):
    clean(path)
    path.mkdir(mode=0o700, exist_ok=False)
    if os.name == "nt":
        import csv
        system = Path(os.environ["SystemRoot"]) / "System32"
        result = subprocess.check_output([system / "whoami.exe", "/user", "/fo", "csv", "/nh"])
        sid = next(csv.reader(result.decode("ascii", errors="replace").splitlines()))[-1]
        require(re.fullmatch(r"S-1-[0-9-]+", sid), "owner")
        subprocess.run([system / "icacls.exe", path, "/inheritance:r", "/grant:r",
                        f"*{sid}:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F"],
                       check=True, capture_output=True, timeout=20)


@contextmanager
def exclusive(root):
    with clean(root / ".maintenance").open("a+b") as stream:
        require(os.fstat(stream.fileno()).st_nlink == 1, "unsafe_path")
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError("already_running") from None
        yield


def record(path, value):
    clean(path)
    temp = path.with_name("." + secrets.token_hex(16))
    with temp.open("xb") as stream:
        stream.write(json.dumps(value, sort_keys=True, allow_nan=False).encode("utf-8"))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def files(root, *, sqlite=False):
    root = clean(root)
    require(root.is_dir(), "missing_data")
    result = {}
    paths = [root]
    while paths:
        for path in paths.pop().iterdir():
            info = path.lstat()
            require(not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 1024,
                    "unsafe_path")
            require(not path.name.endswith((" ", ".")) and ":" not in path.name, "unsafe_path")
            if path.is_dir():
                paths.append(path)
                continue
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "unsafe_path")
            name = path.relative_to(root).as_posix()
            require(not path.name.lower().startswith(".env") and path.suffix.lower() not in {".key", ".pem"},
                    "private_material")
            if sqlite:
                with path.open("rb") as stream:
                    magic = stream.read(16)
                if path.suffix.casefold() in (".db", ".sqlite", ".sqlite3"):
                    require(magic == b"SQLite format 3\0", "sqlite_invalid")
                if magic == b"SQLite format 3\0":
                    require(not any(Path(str(path) + ending).exists() and Path(str(path) + ending).stat().st_size
                                    for ending in ("-wal", "-journal")), "sqlite_busy")
                    db = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
                    try:
                        require(db.execute("PRAGMA quick_check").fetchall() == [("ok",)], "sqlite_invalid")
                    finally:
                        db.close()
            result[name] = [info.st_size, sha(path)]
    require(len(result) == len({k.casefold() for k in result}), "duplicate_file")
    return result


class OperationsPending(ValueError):
    """The full inventory succeeded but the stores are not quiescent."""

    def __init__(self):
        super().__init__("operations_pending")


def inventory(app, settings):
    child = app / "env/knowledge/Scripts/python.exe"
    process = subprocess.run([child, "-IB", Path(__file__).with_name("inventory.py")],
                             input=json.dumps(settings).encode(), capture_output=True, timeout=300,
                             env={k: os.environ[k] for k in ("SystemRoot", "TEMP", "TMP", "PATH") if k in os.environ})
    if process.returncode == 3 and process.stdout.strip() == b"operations_pending":
        raise OperationsPending()
    require(process.returncode == 0, "inventory_failed")
    receipt = json.loads(process.stdout)
    require(isinstance(receipt, dict) and isinstance(receipt.get("tables"), dict) and receipt["tables"]
            and isinstance(receipt.get("graph"), dict) and set(receipt["graph"]) == {"nodes", "edges"},
            "inventory_failed")
    return receipt


def verify(folder, fingerprint):
    folder = clean(folder)
    manifest = clean(folder / "backup.json")
    require(manifest.stat().st_size < 128 * 1024 * 1024 and manifest.stat().st_nlink == 1 and
            re.fullmatch("[a-f0-9]{64}", fingerprint) and sha(manifest) == fingerprint, "backup_identity")
    body = json.loads(manifest.read_bytes())
    require(body["format"] == 1 and body["sealed"] is True and
            {f.name for f in folder.iterdir()} == {"data", "stores", "backup.json"}, "incomplete_backup")
    require(body["stores"] == files(folder / "stores") and
            body["data"] == files(folder / "data", sqlite=True), "backup_changed")
    return body


_DIST = "nexaweave_knowledge-0.1.0.dist-info"
_RECORD = Path("env/backend/Lib/site-packages") / _DIST / "RECORD"
_LOCATION = re.compile(re.escape(_DIST) + r"/(direct_url|uv_cache)\.json,sha256=[A-Za-z0-9_-]{43},[0-9]+")


def _portable_rows(text):
    require(type(text) is str and 0 < len(text) <= 4 << 20, "runtime_record")
    rows = []
    locations = set()
    for line in text.splitlines(keepends=True):
        match = _LOCATION.fullmatch(line.rstrip("\r\n"))
        if match:
            require(match[1] not in locations, "runtime_record")
            locations.add(match[1])
        else:
            rows.append(line)
    require(locations == {"direct_url", "uv_cache"} and rows, "runtime_record")
    return rows


_PR317_RECORD = "0b959e114888db9067e13e0cd4148fbfc01519ee899aee7484f89e43cfc8e6a2"
_PRELAUNCH_RECORD = "808a8f5a85592b976de6e7d0328e8952eb4da2bbd38cb64bba9b824236f2dc09"
_UPDATED_RECORD = "2e601adaa4d71dcc934798add7d559d92f7a5fae915f5fb390a250f1fe439a00"
_HISTORY = ("mf_native_launch.plans", "mf_native_execution.runs", "mf_actor.operations",
            "mf_actor.conversations", "mf_actor.slots", "mf_report.plans", "mf_followup.turns")

# Only a document project may cross this wheel change. Credentials, payment
# receipts and prior decisions never acquire the identity of a new runtime.
_DOCUMENT_ONLY = (*_HISTORY, "mf_preparation.plans", "mf_execution.reservations",
                  "mf_spending.operations", "mf_spending.calls", "mf_spending.events",
                  "mf_spending.preparation_terms", "mf_spending.cap_increases")
_DOCUMENT_TRANSITION = (
    "4343f4b113f41eaf0272cc339ab0e77b75aeac5b",
    "99aae9c80217f602be05ddb0e1852ff5b2e458e6a80a2b37b71b712cfd2f1e45",
    "f21dc4f70817638b6309c8dbca248da55c6d4d81ce18cbe69484d6d0aa6033a4",
)


def _prelaunch_transition(body, before, after):
    """Only accept the reviewed wheel transition before any native history exists."""
    from .control import PR317, PRELAUNCH
    source = body.get("revision")
    expected = _PR317_RECORD if source in PR317 else _PRELAUNCH_RECORD if source == PRELAUNCH else None
    tables = body.get("inventory", {}).get("tables", {})
    empty = hashlib.sha256(b"").hexdigest()
    if (source, before, after) == _DOCUMENT_TRANSITION:
        return all(tables.get(name) == [0, empty] and type(tables[name][0]) is int
                   for name in _DOCUMENT_ONLY)
    if (source == "f11978c2924116983d6523c7b9305040fc83fd94" and before == _UPDATED_RECORD
            and after == "0d06086b86f53257a9de0353c6a0b52eab7ccb1d62a905e142c5ed4681f701ab"):
        # Only this exact verified distribution pair before any paid or native work.
        return all(tables.get(name) == [0, empty] and type(tables[name][0]) is int
                   for name in (*_HISTORY, "mf_execution.reservations", "mf_spending.operations",
                                "mf_spending.calls"))
    return (expected is not None and before == expected and after == _UPDATED_RECORD
            and all(tables.get(name) == [0, empty] and type(tables[name][0]) is int
                    for name in _HISTORY))


class ReaderMismatch(ValueError):
    """Only the normalized reader digests may cross the desktop boundary."""

    def __init__(self, source, target):
        super().__init__("runtime_changed")
        self.source, self.target = source, target


def reader_preflight(original, current, backup=None):
    """Pure compatibility check. Return the permitted launch identity, without writing."""
    previous, installed = _portable_rows(original), _portable_rows(current)
    if previous == installed:
        return original
    before, after = (hashlib.sha256("".join(rows).encode()).hexdigest()
                     for rows in (previous, installed))
    if backup is None or not _prelaunch_transition(backup, before, after):
        raise ReaderMismatch(before, after)
    # Only an explicitly reviewed prelaunch pair may adopt a different identity.
    return current


def runtime_record(generation, app, *, restored=None, backup=None):
    """Keep a launch identity across a relocation of the same verified overlay.

    Verify the current installation separately, including its new RECORD.
    Only uv's location and cache metadata can differ from the sealed original.
    """
    current = clean(app / _RECORD).read_bytes().decode("utf-8")
    path = clean(generation / "launch-record.json")
    original = restored
    if original is None:
        if not path.exists():
            return current
        require(path.stat().st_size <= 8 << 20, "runtime_record")
        original = json.loads(path.read_bytes())
    return reader_preflight(original, current, backup if restored is not None else None)


def snapshot(generation, app, revision, stores, folder):
    """Caller holds the installation lock. No workers or running application may exist."""
    private(folder)
    credentials = stores.up()
    try:
        before = inventory(app, credentials)
        source = generation / "data"
        catalog = files(source, sqlite=True)
        require("binding.json" in catalog, "missing_binding")
        size = sum(row[0] for row in catalog.values())
        require(shutil.disk_usage(folder).free > size + 128 * 1024**2, "backup_space")
        shutil.copytree(source, folder / "data", symlinks=True)
        require(catalog == files(folder / "data", sqlite=True), "source_changed")
        (folder / "stores").mkdir()
        stores.dump(folder / "stores")
        # Check the closing boundary independently after the database dump.
        after = inventory(app, stores.up())
        require(before == after and files(source) == catalog, "source_changed")
        document = dict(format=1, sealed=True, revision=revision, id=secrets.token_hex(16),
                        created=datetime.now(timezone.utc).isoformat(), data=catalog,
                        launch_record=runtime_record(generation, app),
                        stores=files(folder / "stores"), inventory=before)
    finally:
        stores.down()
    manifest = folder / "backup.json"
    record(manifest, document)
    pin = sha(manifest)
    verify(folder, pin)
    return pin


def recover(generation, app, stores, folder, fingerprint):
    body = verify(folder, fingerprint)
    target = generation / "data"
    require(not target.exists(), "occupied_target")
    if "launch_record" in body:
        require(type(body["launch_record"]) is str, "runtime_record")
        original = runtime_record(generation, app, restored=body["launch_record"], backup=body)
        record(generation / "launch-record.json", original)
    else:
        # Older seals without a reader cannot prove native lineage. Preserve
        # document recovery only when the full history exclusion is provable.
        tables = body["inventory"]["tables"]
        empty = hashlib.sha256(b"").hexdigest()
        require(all(tables.get(name) == [0, empty] and type(tables[name][0]) is int
                    for name in _DOCUMENT_ONLY), "runtime_record")
    require(shutil.disk_usage(generation).free > sum(v[0] for v in body["data"].values())
            + sum(v[0] for v in body["stores"].values()) + 128 * 1024**2, "restore_space")
    shutil.copytree(folder / "data", target, symlinks=True)
    require(files(target, sqlite=True) == body["data"], "restore_changed")
    try:
        credentials = stores.restore(folder / "stores")
        require(inventory(app, credentials) == body["inventory"], "restore_mismatch")
        return body
    finally:
        stores.down()
