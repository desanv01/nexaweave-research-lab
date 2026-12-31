"""Local desktop commands. A browser session owns the installation lease until shutdown."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sys
import time
import webbrowser

from . import package, progress
from .browser import Browser
from .control import installation, revision
from .recovery import clean, record, require, sha, verify
from .stores import IMAGES, _image

ASSETS = {
    "temporal": "c1ee96e228f0f742ecb98b02739037294bf83ad0e92062ea8ed990eed4a2f012",
    "embedding": "dfd23267c514f055ec7a0357175d47d79af79bfced21be0e969e08e8de24d1f6",
    "weights": "06507c7b42688469c4e7298b0a1e16deff06caf291cf0a5b278c308249c3e439",
}
# Conservative peak rates, integer micro-USD per million tokens. Fail closed
# after the reviewed window. Never infer authority merely from a saved key.
FLASH = dict(expires_utc=int(datetime(2027, 1, 23, tzinfo=timezone.utc).timestamp()),
             ceiling_microusd=100000,
             price=dict(provider="deepseek", model="deepseek-flash", revision="flash-20261223-peak",
                        input_per_million=300000, output_per_million=1200000, cached_per_million=6000))


def settings(fields, saved=None):
    result = {}
    for key, digest in ASSETS.items():
        path = clean(Path(fields.get(key) or (saved or {}).get(key, "")))
        require(path.is_file() and sha(path) == digest, key + "_mismatch")
        result[key] = str(path)
    return result


@contextmanager
def ocr(folder, source):
    previous = os.environ.get("NEXAWEAVE_OCR_DIR")
    try:
        os.environ["NEXAWEAVE_OCR_DIR"] = str(clean(Path(folder or source / package.OCR_DIRECTORY)))
        package._ocr(source)
        yield
    finally:
        if previous is None:
            os.environ.pop("NEXAWEAVE_OCR_DIR", None)
        else:
            os.environ["NEXAWEAVE_OCR_DIR"] = previous


def _check(source, root, fields):
    require(sys.version_info[:2] == (3, 12) and os.name == "nt", "windows_x64_python312_required")
    for tool in ("node", "git", "uv"):
        require(shutil.which(tool), tool + "_required")
    require(shutil.disk_usage(root if root.exists() else root.parent).free > 6 * 1024**3, "disk_space")
    for service in IMAGES:
        _image(service)
    with ocr(fields.get("tessdata"), source):
        return settings(fields)


def _show_reader(manager, notify):
    """Display only the native slot that passed verification for this operation."""
    folder = manager.active()
    pin = json.loads(clean(folder / "installed.json").read_bytes())
    notify("revision", pin["revision"])
    notify("native_slot", folder.name)
    if pin.get("manifest_sha256"):
        notify("reader_digest", pin["manifest_sha256"])


def _open(manager, fields, notify, stop):
    saved = json.loads(clean(manager.active() / "settings.json").read_bytes())
    with progress.stage("assets"):
        assets = dict(settings(fields, saved), profile="confined")
    recovering = manager.state.get("recovery_only") is not None
    if not recovering and fields.get("hosted") is True and fields.get("flash_file"):
        policy = FLASH
        if fields.get("flash_policy"):
            path = clean(Path(fields["flash_policy"]))
            require(path.stat().st_size < 4096, "flash_policy")
            policy = json.loads(path.read_bytes())
        assets.update(profile="hosted", platforms=fields.get("platforms", "twitter,reddit"),
                      flash_policy=policy, flash_file=fields["flash_file"])
    notify("starting")
    with Browser() as server:
        assets["origin"] = server.origin
        with manager.running(assets, browser=server) as (app, session):
            _show_reader(manager, notify)
            if recovering:
                notify("recovery_only")
            if not session["allowance_ready"]:
                notify("reading_only")
            elif not session["generation_enabled"]:
                notify("local_only")
            if stop.is_set():
                return {}
            with progress.stage("browser"):
                server.verify_pair = manager.runtime.verify_pair
                url = server.launch(app / "frontend/dist", session, notify)
            notify("ready", url)
            try:
                webbrowser.open(url)
                while not stop.wait(5):
                    manager.runtime.check()
            finally:
                notify("closing")
    return {}


def perform(action, fields, notify, stop):
    if action in ("open", "reconcile"):
        with progress.tracing(notify):
            return _perform(action, fields, notify, stop)
    return _perform(action, fields, notify, stop)


def _perform(action, fields, notify, stop):
    source = clean(Path(fields["source"]))
    if action == "verify":
        pin = fields["fingerprint"].strip().lower()
        return {"revision": verify(clean(Path(fields["backup"])), pin)["revision"], "fingerprint": pin}
    root = clean(Path(fields["root"]))
    if action == "check":
        _check(source, root, fields)
        return {"revision": revision(source)}
    with installation(root, create=action in ("install", "restore")) as manager:
        if manager.state["live"] and action in {"open", "reconcile", "resume"}:
            notify("native_slot", manager.active().name)
            marker = manager.state.get("session")
            if isinstance(marker, dict):
                notify("interrupted_phase", marker.get("phase"))
            # Refuse before reading tools, Flash policy or opening a listener.
            require(action != "open", "shutdown_unconfirmed")
        if action in ("reconcile", "open", "resume"):
            if action == "reconcile":
                manager.reconcile_shutdown()
            elif action == "resume":
                manager.activate()
                _show_reader(manager, notify)
            else:
                _open(manager, fields, notify, stop)
            return {"recovery_only": True} if manager.state.get("recovery_only") is not None else {}
        if action == "backup":
            notify("backup")
            fingerprint = manager.backup(Path(fields["backup"]))
            _show_reader(manager, notify)
            return {"fingerprint": fingerprint}
        if action == "abandon":
            manager.abandon_stage()
            return {}
        if action == "rollback":
            manager.rollback()
            _show_reader(manager, notify)
            return {}
        require(action in ("install", "restore", "upgrade"), "unknown_action")
        require(bool(manager.state["active"]) == (action == "upgrade"), "occupied_target")
        assets = _check(source, root, fields)
        assets['tessdata'] = fields.get('tessdata', '')
        expected = revision(source)
        notify("revision", expected)
        backup = clean(Path(fields["backup"])) if action != "install" else None
        pin = fields["fingerprint"].strip().lower() if action == "restore" else None
        require(action != "restore" or bool(pin), "backup_identity")
        def progress(phase):
            if phase == "install" and action == "upgrade":
                notify("backup_pin", manager.state["last_backup"]["pin"])
            notify(phase)
        with ocr(fields.get("tessdata"), source):
            manager.stage(source, expected, assets, offline=fields.get("offline") is True, backup=backup,
                          fingerprint=pin, restore_authorized=fields.get("restore_authorized") is True,
                          progress=progress, verified_origin=lambda rev: notify("backup_origin", rev))
        _show_reader(manager, notify)
        record(root / "settings.json", dict(assets, tessdata=fields.get("tessdata", "")))
        return {"revision": expected}
