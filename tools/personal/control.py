"""Single-writer personal installation state. All commands run inside one exclusive lease."""
from contextlib import contextmanager, ExitStack
import json
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import time

from . import package, authority, progress
from .recovery import OperationsPending, clean, exclusive, files, inventory, private, record, recover, require, snapshot, verify
from .stores import Stores

BASE = "f0d9abf0d49d6e9094a3e55bc02b58ccf70d049e"
# First personal preview. Includes the same data schema and native overlay.
PREVIEW = "02cc2388df70889726595a08fc339b522a3b4b26"
REPORT_PREVIEWS = ("4b6d439ab905af40667de8545d8ff933b31c4e67",
                   "9b35fe9bdbfd3014ced6a37b3229f2f156d26d4c")
# The tested #317 head and its merge share one tree. Format 1 backups
# identify their origin by commit alone, so list both revisions explicitly.
PR317 = ("e48b01081e125cc699428391cf622fb0511727a8",
         "99914a8ef1057bb578155a8d03870a69b3b2f973")
PR317_TREE = "24cdaa50853c6e87d3a98486729b323f7390d334"
PRELAUNCH = "d05a427b0543c8aa0e8b77abacd685aef5715597"
PRELAUNCH_TREE = "eb380cbfb7a01831de139003abe9c9fe9b968e36"
PAIRED_PREVIEW = "0d40f89b0a7328122ca08d0304f0e824484863e7"
PAIRED_TREE = "451b91cc2a54b176948fac0c77dcd6a69d149677"
CONTEXT_PREVIEW = "21507a9aa3a37d4a57879eb437cdcc03a2739700"
CONTEXT_TREE = "24939e0c93e949652ff82102cb1680e7bbae660f"
PLAYBACK_PREVIEW = "e1f1dabca48bdf87bced1bd69d4ae8651e8c2c4e"
PLAYBACK_TREE = "88bce749f1a13bc80d6cf4859e4e584d369e429f"
ATTRIBUTION_PREVIEW = "548e4ec5b027a421df57232d967f584408e7f62d"
ATTRIBUTION_TREE = "e17d4b36cd19ef51176469829785293c8bccb68c"
FIELD_PREVIEW = "5edbd674d1aea94ba2f8f000367bd5229ea493d5"
FIELD_TREE = "7a462d25f77949c0a7dd35ad4f851f7d2f931399"
OUTLINE_PREVIEW = "d17b0b24589000965884808c604969fa8e2d6265"
OUTLINE_TREE = "e6206cc7ddd7ea88a2159a1966a10bfc493465f1"
RECOVERY_PREVIEW = "a37e6c993e51bf03b85128aee9ec108b9745a199"
RECOVERY_TREE = "aedcd3063c527529ad3e36732311eda07bbd55dc"
READER_PREVIEW = "9411a3f5e6db7f733dd7c472d596115e6e29f340"
READER_TREE = "0dda4d59a44f7cbb84957b63cd787e009724ed60"
BRIEF_PREVIEW = "78566935edfbf6a5f844ccd792a5f70971f5d769"
BRIEF_TREE = "2e31dea4991d3b64f2695cbab070028157aee88e"
RETEST_READERS = {
    "f11978c2924116983d6523c7b9305040fc83fd94": "756cc4e8128f6e746e3e2848a033e1d52870dac4",
    "f893777a017710d422a49bb076beb79d7b3fadf7": "08f837d36866a25dac7988b01cd54b72cbe13a26",
    "c2a977e74ea2e7f49b4a0db8f5f8150fc725b651": "fccca28a949588c145bcb81290b1af98e66dcee6",
}
# Personal Windows format 1. Match the actual installed origin, including
# the native slot used beneath the earlier private Workbench launcher.
PERSONAL_READERS = {
    "62edd17bf2696b11667e8e4b86a60f9b94329776": "afbbc32f41b2c94320aea0184d5c3027e8187775",
    "1ebe073f02d8f8a972a9b04eda3dc75a6e0a3951": "0d1ca8d4a5edeb7b10d03f7498ecdf0a8b15e3be",
    "4343f4b113f41eaf0272cc339ab0e77b75aeac5b": "b35df20be9375539315c5af1c487960090bf2f3b",
}
COMPATIBLE_ORIGINS = (*PERSONAL_READERS, BASE, PREVIEW, *REPORT_PREVIEWS, *PR317, PRELAUNCH, PAIRED_PREVIEW,
                      CONTEXT_PREVIEW, PLAYBACK_PREVIEW, ATTRIBUTION_PREVIEW, FIELD_PREVIEW,
                      OUTLINE_PREVIEW, RECOVERY_PREVIEW, READER_PREVIEW, BRIEF_PREVIEW,
                      *RETEST_READERS)


def revision(source):
    value = subprocess.check_output(["git", "-C", source, "rev-parse", "--verify", "HEAD"],
                                    timeout=20, stderr=subprocess.DEVNULL).decode().strip()
    require(re.fullmatch("[0-9a-f]{40}", value), "revision")
    return value


def generation(root, key):
    require(isinstance(key, str) and re.fullmatch("[0-9a-f]{16}", key), "generation")
    return clean(root / key)


def _launch_pin(folder):
    from .recovery import sha
    path = clean(folder / "launch-record.json")
    return sha(path) if path.exists() else None


def application(folder):
    path = folder / "app"
    pin = json.loads(clean(folder / "installed.json").read_bytes())
    require(package.verify(path) == pin, "damaged_installation")
    if pin["revision"] in RETEST_READERS:
        require(pin.get("tree") == RETEST_READERS[pin["revision"]], "damaged_installation")
    if pin["revision"] in PERSONAL_READERS:
        require(pin.get("tree") == PERSONAL_READERS[pin["revision"]], "damaged_installation")
    if pin["revision"] in PR317:
        require(pin.get("tree") == PR317_TREE, "damaged_installation")
    if pin["revision"] == PRELAUNCH:
        require(pin.get("tree") == PRELAUNCH_TREE, "damaged_installation")
    if pin["revision"] == PAIRED_PREVIEW:
        require(pin.get("tree") == PAIRED_TREE, "damaged_installation")
    if pin["revision"] == CONTEXT_PREVIEW:
        require(pin.get("tree") == CONTEXT_TREE, "damaged_installation")
    if pin["revision"] == PLAYBACK_PREVIEW:
        require(pin.get("tree") == PLAYBACK_TREE, "damaged_installation")
    if pin["revision"] == ATTRIBUTION_PREVIEW:
        require(pin.get("tree") == ATTRIBUTION_TREE, "damaged_installation")
    if pin["revision"] == FIELD_PREVIEW:
        require(pin.get("tree") == FIELD_TREE, "damaged_installation")
    if pin["revision"] == OUTLINE_PREVIEW:
        require(pin.get("tree") == OUTLINE_TREE, "damaged_installation")
    if pin["revision"] == RECOVERY_PREVIEW:
        require(pin.get("tree") == RECOVERY_TREE, "damaged_installation")
    if pin["revision"] == READER_PREVIEW:
        require(pin.get("tree") == READER_TREE, "damaged_installation")
    if pin["revision"] == BRIEF_PREVIEW:
        require(pin.get("tree") == BRIEF_TREE, "damaged_installation")
    evidence = json.loads(clean(folder / "evidence.json").read_bytes())
    require(evidence.get("launch_pin") == _launch_pin(folder), "runtime_changed")
    if evidence.get("launch_pin") is not None:
        from .recovery import runtime_record
        runtime_record(folder, path)
    return path, pin["revision"]


@contextmanager
def installation(folder, create=False):
    root = clean(folder)
    if create and not root.exists():
        private(root)
    require(root.is_dir(), "installation_missing")
    with ExitStack() as stack:
        with progress.stage("lock"):
            stack.enter_context(exclusive(root))
        pointer = clean(root / "active.json")
        if not pointer.exists():
            require(create and {f.name for f in root.iterdir()} == {".maintenance"}, "unknown_installation")
            record(pointer, {"format": 1, "active": None, "previous": None, "pending": None, "live": False})
        state = json.loads(pointer.read_bytes())
        require(state["format"] == 1, "installation_version")
        manager = Controller(root, state)
        manager._locked = True
        try:
            yield manager
        finally:
            manager._locked = False


class Controller:
    def __init__(self, root, state):
        self.root, self.state = root, state
        self._locked = False

    def _save(self, **changes):
        updated = {**self.state, **changes}
        record(self.root / "active.json", updated)
        self.state = updated

    def active(self):
        require(self.state["active"], "installation_missing")
        return generation(self.root, self.state["active"])

    def _idle(self, *, opening=False):
        require(not self.state["live"], "shutdown_unconfirmed")
        require(opening or self.state.get("recovery_only") is None, "recovery_required")

    def _session_identity(self, current):
        pin = json.loads(clean(current / "installed.json").read_bytes())["manifest_sha256"]
        identity = dict(slot=current.name, manifest=pin, project=authority.binding(current))
        fence = self.state.get("recovery_only")
        require(fence is None or fence == identity, "shutdown_unconfirmed")
        return identity

    @staticmethod
    def _shutdown_fence(app, settings, identity):
        # Only a complete read of both stores can distinguish stranded work
        # from damage. Never replay or settle a saved operation in the launcher.
        try:
            inventory(app, settings)
        except OperationsPending:
            progress.event("reconcile", "pending", reason="operations_pending")
            return identity
        return None

    def _outside(self, folder):
        folder = clean(folder)
        require(not (folder.is_relative_to(self.root) or self.root.is_relative_to(folder)), "backup_location")
        return folder

    def backup(self, folder):
        self._idle()
        require(not self.state["pending"], "unfinished_stage")
        folder = self._outside(folder)
        current = self.active()
        app, rev = application(current)
        with authority.writer(self.root, current) as permit:
            pin = snapshot(current, app, rev, Stores(current), folder)
            permit["latest"] = pin
        self._save(last_backup={"pin": pin, "path": str(folder)})
        return pin

    def stage(self, source, expected, assets, *, offline=False, backup=None, fingerprint=None,
              restore_authorized=False, progress=lambda phase: None, verified_origin=None):
        from .runtime import Runtime
        self._idle()
        require(not self.state["pending"], "unfinished_stage")
        source = clean(source)
        require(revision(source) == expected, "revision_changed")
        require(not self.root.is_relative_to(source) and not source.is_relative_to(self.root), "install_location")
        origins = (*COMPATIBLE_ORIGINS, expected)
        old = self.state["active"]
        if old:
            require(backup and not fingerprint, "upgrade_backup_required")
            origin = application(self.active())[1]
            require(origin in origins, "unsupported_upgrade")
            progress("backup")
            fingerprint = self.backup(backup)
        if backup:
            backup = self._outside(backup)
            body = verify(backup, fingerprint)
            require(body["revision"] in origins, "unsupported_upgrade")
            require(old or restore_authorized, "confirm_current_authority")
            if verified_origin is not None:
                verified_origin(body["revision"])
        key = secrets.token_hex(8)
        dest = generation(self.root, key)
        private(dest)
        task = dict(key=key, phase="install", revision=expected, fingerprint=fingerprint,
                    backup=str(backup) if backup else None)
        self._save(pending=task)

        def step(phase):
            task["phase"] = phase
            self._save(pending=task.copy())
            progress(phase)

        progress("install")
        record(dest / 'settings.json', {k: assets[k] for k in ('temporal', 'embedding', 'weights', 'tessdata')})
        app = dest / "app"
        info = package.install(source, app, expected, offline=offline)
        record(dest / "installed.json", info)
        stores = Stores(dest)
        if backup:
            step("restore")
            recover(dest, app, stores, backup, fingerprint)
        step("provision")
        try:
            credentials = stores.up()
            runtime = Runtime(dest, app, {**assets, "profile": "confined"}, credentials)
            runtime.provision()
            step("verify")
            if not backup:
                # The empty project has no effects to replay. Prove a full
                # confined boot and orderly drain before publishing the slot.
                from .browser import Browser
                with Browser() as site:
                    runtime.assets["origin"] = site.origin
                    try:
                        runtime.start()
                        runtime.check()
                    finally:
                        runtime.stop()
            actual = inventory(app, credentials)
            if backup:
                # A no-schema-change transition must preserve all business records.
                for table, receipt in body["inventory"]["tables"].items():
                    require(receipt == actual["tables"].get(table), "migration_changed_history")
                require(body["inventory"]["graph"] == actual["graph"], "migration_changed_graph")
            record(dest / 'evidence.json', {
                'inventory': actual, 'data': files(dest / 'data', sqlite=True), 'launch_pin': _launch_pin(dest),
            })
        finally:
            stores.down()
        # The active pointer is untouched until the complete installed copy passes.
        task["manifest"] = info["manifest_sha256"]
        from .recovery import sha
        task["evidence"] = sha(dest / "evidence.json")
        step("ready")
        self.activate(verified=True)
        return info

    def activate(self, *, verified=False):
        if self.state["live"]:
            return self.reconcile_shutdown()
        self._idle()
        pending = self.state["pending"]
        require(pending and pending["phase"] == "ready", "not_verified")
        folder = generation(self.root, pending["key"])
        require((folder / "evidence.json").is_file() and (folder / "data/binding.json").is_file(),
                "not_verified")
        from .recovery import sha
        require(sha(folder / "evidence.json") == pending["evidence"], "stage_modified")
        evidence = json.loads((folder / "evidence.json").read_bytes())
        require(evidence.get("launch_pin") == _launch_pin(folder), "runtime_changed")
        saved = json.loads(clean(folder / "settings.json").read_bytes())
        if not verified:
            app, rev = application(folder)
            require(rev == pending["revision"] and sha(app / package.MANIFEST) == pending["manifest"],
                    "stage_modified")
            self._compare(folder, app, evidence)
            if pending["backup"]:
                source = verify(Path(pending["backup"]), pending["fingerprint"])
                if self.state["active"]:
                    previous = self.active()
                    self._compare(previous, application(previous)[0], source)
        with authority.writer(self.root, folder, activate=True, recovery_pin=pending["fingerprint"]):
            self._save(active=pending["key"], previous=self.state["active"], pending=None,
                       exposed=False, latest_transition=pending)
        record(self.root / "settings.json", saved)

    @staticmethod
    def _compare(folder, app, evidence):
        stores = Stores(folder)
        try:
            require(inventory(app, stores.up()) == evidence["inventory"], "newer_research")
            require(files(folder / "data", sqlite=True) == evidence["data"], "newer_research")
        finally:
            stores.down()

    def reconcile_shutdown(self):
        # Only accessible under the exclusive installation and project leases.
        # Windows job objects kill children when their owning launcher dies.
        from .runtime import _checkpoint, confirm_children, confirm_released
        require(self._locked and self.state["live"] is True and not self.state["pending"], "shutdown_unconfirmed")
        current = self.active()
        with ExitStack() as stack:
            with progress.stage("writer"):
                stack.enter_context(authority.writer(self.root, current))
            with progress.stage("inventory"):
                app, _ = application(current)
            identity = self._session_identity(current)
            if "session" not in self.state:
                # Legacy format 1 had only a live bit. Both locks, writer
                # authority and the full installed manifest were checked above.
                progress.event("listeners", "legacy_unknown")
                self._save(session=dict(identity, ports=[], store_ports=[]))
            marker = self.state["session"]
            require(isinstance(marker, dict) and all(marker.get(k) == v for k, v in identity.items())
                    and all(type(marker.get(key)) is list and len(marker[key]) <= 32
                            and all(type(port) is int and 0 < port < 65536 for port in marker[key])
                            for key in ("ports", "store_ports")), "shutdown_unconfirmed")
            # A durable acknowledgement is diagnostic only. Recheck every
            # boundary, even after losing just the final pointer replacement.
            with progress.recording(self._shutdown_phase):
                with progress.stage("children"):
                    confirm_children(marker.get("children", []))
                services = Stores(current)
                services.reserve_ports = self._reserve_store_ports
                with progress.stage("listeners"):
                    confirm_released(marker["ports"])
                services.down()
                with progress.stage("listeners"):
                    confirm_released(self.state["session"]["store_ports"])
                self._save(session={**self.state["session"], "store_ports": []})
                scheduler = current / "data/temporal.db"
                with progress.stage("checkpoint"):
                    if scheduler.exists():
                        _checkpoint(scheduler)
                    files(current / "data", sqlite=True)
                try:
                    with progress.stage("reconcile"):
                        fence = self._shutdown_fence(app, services.up(), identity)
                finally:
                    services.down()
                with progress.stage("listeners"):
                    confirm_released(marker["ports"] + self.state["session"]["store_ports"])
            self._closed(fence)

    def _track_children(self, job, pids):
        from .runtime import _process_birth
        require(job is not None and job.handle, "process_inventory")
        marker = self.state["session"]
        children = marker["children"].copy()
        for pid in pids:
            birth = _process_birth(pid, job=job)
            if birth is not None and [pid, birth] not in children:
                children.append([pid, birth])
        require(len(children) <= 256, "process_inventory")
        if children != marker["children"]:
            self._save(session={**marker, "children": children})

    def _shutdown_phase(self, name, state):
        marker = self.state["session"]
        phases = marker.get("phases", {}).copy()
        row = {"state": state, "updated_ns": time.time_ns()}
        if state != "begin":
            row["started_ns"] = phases[name]["updated_ns"]
        phases[name] = row
        self._save(session={**marker, "phase": name, "phases": phases})

    def _closed(self, fence):
        marker = self.state["session"]
        receipt = dict(slot=marker["slot"], phases=marker.get("phases", {}), closed_ns=time.time_ns())
        self._save(live=False, session=None, recovery_only=fence, last_shutdown=receipt)

    def _reserve_store_ports(self, ports):
        self._reserve_ports(ports, "store_ports")

    def _reserve_ports(self, ports, key="ports"):
        session = self.state["session"]
        reserved = sorted(set(session[key]).union(ports))
        require(len(reserved) <= 32, "shutdown_unconfirmed")
        if reserved != session[key]:
            self._save(session={**session, key: reserved})

    def abandon_stage(self):
        """Keep failed files isolated for diagnosis, never erase a user's destination."""
        self._idle()
        pending = self.state["pending"]
        require(pending is not None, "no_stage")
        folder = generation(self.root, pending["key"])
        if (folder / "private/stores/state.json").exists():
            Stores(folder).down()
        self._save(pending=None, interrupted=pending)

    def rollback(self):
        from .recovery import runtime_record, sha
        self._idle()
        require(not self.state["pending"] and self.state["previous"], "no_previous_version")
        current = self.active()
        previous = generation(self.root, self.state["previous"])
        entry = self.state["latest_transition"]
        require(entry["key"] == current.name and current != previous, "stage_modified")
        # A restored root may have fenced us since the upgrade. Acquire the
        # project before even opening the stores and retain it through cutover.
        with authority.writer(self.root, current) as lease:
            require(authority.binding(current) == authority.binding(previous), "stale_project")
            baseline = verify(self._outside(Path(entry["backup"])), entry["fingerprint"])
            oldapp, origin = application(previous)
            app, revision = application(current)
            require(origin == baseline["revision"] and revision == entry["revision"]
                    and sha(clean(current / "evidence.json")) == entry["evidence"]
                    and sha(clean(app / package.MANIFEST)) == entry["manifest"], "stage_modified")
            require(runtime_record(previous, oldapp) == baseline.get("launch_record"), "runtime_changed")
            permitted = runtime_record(current, app, restored=baseline["launch_record"], backup=baseline)
            require(runtime_record(current, app) == permitted, "runtime_changed")
            self._compare(current, app, baseline)
            self._compare(previous, oldapp, baseline)
            authority.invalidate(current)
            lease["latest"] = None
            self._save(active=previous.name, previous=None, exposed=False, rolled_back=entry)
        record(self.root / "settings.json", json.loads((previous / "settings.json").read_bytes()))

    @contextmanager
    def running(self, assets, *, browser=None):
        require(self._locked, "already_running")
        self._idle(opening=True)
        require(not self.state["pending"], "unfinished_stage")
        with ExitStack() as stack:
            with progress.stage("writer"):
                lease = stack.enter_context(authority.writer(self.root, self.active()))
            authority.invalidate(self.active())
            lease["latest"] = None
            with self._running(assets, browser) as result:
                yield result

    @contextmanager
    def _running(self, assets, browser=None):
        from .runtime import Runtime, confirm_children, confirm_released
        self._idle(opening=True)
        require(not self.state["pending"], "unfinished_stage")
        target = self.active()
        with progress.stage("inventory"):
            app, unused = application(target)
            identity = self._session_identity(target)
        fence = self.state.get("recovery_only")
        if fence is not None:
            assets = {k: assets[k] for k in ("temporal", "embedding", "weights", "origin") if k in assets}
            assets["profile"] = "confined"
        stores = Stores(target)
        stores.reserve_ports = self._reserve_store_ports
        self._save(live=True, exposed=True, session={
            **identity,
            "ports": [browser.server_port] if browser else [], "store_ports": [], "children": []})
        runtime = None
        opened = False
        try:
            with progress.stage("stores"):
                config = stores.up()
            runtime = Runtime(target, app, assets, config)
            runtime.reserve_ports = self._reserve_ports
            runtime.track_children = self._track_children
            self.runtime = runtime
            connection = runtime.start()
            if fence is not None:
                require(connection["generation_enabled"] is False, "shutdown_unconfirmed")
            if not connection["allowance_ready"] and connection["generation_enabled"]:
                # Never give the browser a token for a paid route without a ledger.
                # Retire the entire hosted tree before creating confined services.
                with progress.stage("confine"):
                    runtime.stop()
                    runtime = Runtime(target, app, {**assets, "profile": "confined"}, config)
                    runtime.reserve_ports = self._reserve_ports
                    runtime.track_children = self._track_children
                    self.runtime = runtime
                    connection = runtime.start()
                    require(not connection["generation_enabled"], "shutdown_unconfirmed")
            progress.event("local_ready" if connection["allowance_ready"] else "reading_only", "ok")
            opened = True
            yield app, connection
        finally:
            failures = []

            def recheck():
                nonlocal fence
                fence = self._shutdown_fence(app, config, identity)

            steps = (("stop_admissions", runtime.close_admissions if runtime else None),
                     ("stop_browser", browser.close if browser else None),
                     ("stop_services", runtime.stop if runtime else None),
                     ("children", lambda: confirm_children(self.state["session"]["children"])),
                     ("reconcile", recheck if opened and fence is not None else None),
                     ("stop_stores", stores.down),
                     ("listeners", lambda: confirm_released(self.state["session"]["ports"]
                                                           + self.state["session"]["store_ports"])))
            with progress.recording(self._shutdown_phase):
                for name, stop in steps:
                    if name == "reconcile" and failures:
                        continue
                    if stop:
                        try:
                            with progress.stage(name):
                                stop()
                        except Exception:
                            failures.append(name)
            if failures:
                raise RuntimeError("cleanup_unconfirmed_" + "_".join(failures)) from None
            self._closed(fence)
            progress.event("closed", "ok")
