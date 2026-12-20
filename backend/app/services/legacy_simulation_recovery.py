"""Durable admission for the inherited local simulation API.

The ledger belongs to a single simulation directory. SQLite serializes claims
across HTTP processes. Reserve *before* any dispatch, never time out a claim,
and recover only against an exact run/task or retained IPC response.
"""

from contextlib import contextmanager, closing
from datetime import datetime, timezone
import hashlib
import json
import os
import shutil
import sqlite3
import uuid

from ..utils.safe_paths import safe_path, validate_resource_id, validate_tree


class Conflict(Exception):
    """The request would bypass a previous owner, generation or identity."""


def digest(value):
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()


def _now():
    return datetime.now(timezone.utc).isoformat()


def identity(kind, data):
    fingerprint = digest([kind, {k: v for k, v in data.items()
                                 if k not in {"timeout", "operation_id"}}])
    key = validate_resource_id(data["operation_id"]) if "operation_id" in data else "legacy_" + fingerprint
    return key, fingerprint


def _load(path):
    try:
        with open(path, encoding="utf-8") as stream:
            return json.load(stream)
    except FileNotFoundError:
        return {}


def _entry(row):
    return json.loads(row[0]) if row else None


def _latest(db, kind=None):
    if kind:
        return _entry(db.execute(
            "SELECT receipt FROM operations WHERE kind=? ORDER BY rowid DESC LIMIT 1", (kind,)
        ).fetchone())
    return _entry(db.execute("SELECT receipt FROM operations ORDER BY rowid DESC LIMIT 1").fetchone())


def _by_id(db, key):
    return _entry(db.execute("SELECT receipt FROM operations WHERE id=?", (key,)).fetchone())


def _store(db, receipt):
    receipt["updated_at"] = _now()
    db.execute(
        "INSERT INTO operations(id,kind,receipt) VALUES(?,?,?) "
        "ON CONFLICT(id) DO UPDATE SET receipt=excluded.receipt",
        (receipt["operation_id"], receipt["kind"], json.dumps(receipt, ensure_ascii=False)),
    )


def _observed(receipt, state, run):
    """Project verified evidence without mutating the ledger during lookup."""
    kind = receipt["kind"]
    if kind == "stop" and receipt.get("result"):
        return receipt
    if kind == "prepare" and state.get("preparation_id") == receipt["operation_id"]:
        if state.get("config_generated") and state.get("status") != "preparing":
            receipt.update(work="completed", cleanup="closed")
        elif state.get("status") == "failed":
            receipt.update(work="failed", cleanup="closed")
    if kind in {"start", "stop", "close"} and run and (
        run.get("simulation_id") == receipt["simulation_id"]
        and run.get("run_instance") == receipt["run_instance"]
        and run.get("generation", 0) == receipt["generation"]
    ):
        status = run.get("runner_status")
        if kind == "stop" and status == "stopping":
            receipt.update(delivery="reply_missing", cleanup="stopping")
        if kind == "start" or status in {"stopped", "completed", "failed"}:
            receipt["work"] = status
            receipt["process_pid"] = run.get("process_pid")
        if run.get("owner_released"):
            receipt["cleanup"] = "closed"
        if (kind == "stop" and status in {"stopped", "completed", "failed"}
                and (run.get("owner_released") is True or (
                    not receipt["run_instance"] and status != "failed"))):
            # Persist precisely the public run projection. Never turn a failed
            # updater drain into a terminal result while cleanup is outstanding.
            result = {k: v for k, v in run.items() if k not in {"recent_actions", "rounds_count"}}
            result["operation_id"] = receipt["operation_id"]
            receipt.update(delivery="verified", result=result)
        if kind == "start":
            receipt["result"] = {
                **(receipt.get("result") or {}), "simulation_id": receipt["simulation_id"],
                "operation_id": receipt["operation_id"], "run_instance": receipt["run_instance"],
                "generation": receipt["generation"], "runner_status": status,
                "owner_released": receipt["cleanup"] == "closed",
            }
    return receipt


class SimulationLedger:
    def __init__(self, root, simulation_id):
        self.directory = safe_path(root, simulation_id)
        self.simulation_id = simulation_id
        self.path = safe_path(self.directory, "operations.sqlite3")

    @contextmanager
    def _db(self, *, write=False):
        for suffix in ("", "-journal", "-wal", "-shm"):
            safe_path(self.directory, "operations.sqlite3" + suffix)
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            if write:
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE IF NOT EXISTS operations("
                           "id TEXT PRIMARY KEY,kind TEXT NOT NULL,receipt TEXT NOT NULL)")
            else:
                db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN")
            yield db

    def _states(self):
        return (_load(safe_path(self.directory, "state.json")),
                _load(safe_path(self.directory, "run_state.json")))

    def lookup(self, key=None, *, kind=None):
        if not os.path.isfile(self.path):
            return None
        with self._db() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='operations'").fetchone():
                return None
            record = _by_id(db, validate_resource_id(key)) if key else _latest(db, kind)
            if not record:
                return None
            record = _observed(record, *self._states())
            if record.get("command_id"):
                from .simulation_ipc import retained_response
                response = retained_response(self.directory, record["command_id"])
                if response:
                    record.update(delivery="verified", response=response.to_dict())
                    if record["kind"] != "close":
                        record["work"] = response.status.value
                        record["cleanup"] = "closed"
                        if record["work"] == "completed":
                            record["recipients"] = outcomes(record, response.result or {})
            return record

    def generation(self):
        latest = self.lookup()
        return latest["generation"] if latest else 0

    def settle_stop(self, key):
        """Capture completion under the same transaction that fences replacement."""
        with self._db(write=True) as db:
            receipt = _by_id(db, key)
            if not receipt or receipt["kind"] != "stop":
                raise Conflict("Stop operation changed")
            if receipt.get("result"):
                return receipt
            state, run = self._states()
            receipt = _observed(receipt, state, run)
            if receipt.get("result"):
                _store(db, receipt)
            elif (_latest(db)["generation"] != receipt["generation"]
                  or _latest(db, "stop")["operation_id"] != key
                  or run.get("simulation_id") != self.simulation_id
                  or run.get("run_instance") != receipt["run_instance"]
                  or run.get("generation", 0) != receipt["generation"]):
                raise Conflict("Stop target changed")
            return receipt

    def pending_stop(self, generation, instance):
        """A read-only owner poll. Ignore archived, stale and mismatched targets."""
        if not instance or not os.path.isfile(self.path):
            return False
        with self._db() as db:
            stop = _latest(db, "stop")
            if not stop or stop.get("result"):
                return False
            _, run = self._states()
            return (_latest(db)["generation"] == generation == stop["generation"] == run.get("generation")
                    and self.simulation_id == stop["simulation_id"] == run.get("simulation_id")
                    and instance == stop["run_instance"] == run.get("run_instance")
                    and run.get("runner_status") in {"running", "paused"})

    def match(self, kind, data):
        key, fingerprint = identity(kind, data)
        previous = self.lookup(key)
        if previous and previous["fingerprint"] != fingerprint:
            raise Conflict("Operation ID already bound to different input")
        return previous

    def claim(self, kind, data, **binding):
        """Return (receipt, admitted). Replays never cross the dispatch boundary."""
        explicit = data.get("operation_id")
        if explicit is not None:
            validate_resource_id(explicit)
        expected = data.get("expected_generation")
        if expected is not None and (type(expected) is not int or expected < 0):
            raise Conflict("Invalid generation")
        replace = (kind == "start" and data.get("force")) or (
            kind == "prepare" and data.get("force_regenerate"))
        key, fingerprint = identity(kind, data)
        with self._db(write=True) as db:
            state, run = self._states()
            previous = _by_id(db, key)
            if previous:
                if previous["fingerprint"] != fingerprint:
                    raise Conflict("Operation ID already bound to different input")
                return _observed(previous, state, run), False
            last = _latest(db)
            generation = last["generation"] if last else 0
            if expected is not None and expected != generation:
                raise Conflict("Simulation generation changed")
            if (replace and (not explicit or expected is None)) or (
                generation > 1 and expected is None
            ):
                raise Conflict("Review the current generation before continuing")
            if state.get("simulation_id") != self.simulation_id:
                raise Conflict("Simulation identity changed")
            if run and run.get("simulation_id") != self.simulation_id:
                raise Conflict("Run identity changed")
            if kind in {"interview", "batch", "all"}:
                active = _latest(db, kind)
                if active and active["work"] == "reserved":
                    raise Conflict("Another command is being dispatched")
            for owner_kind in ("prepare", "start"):
                owner = _latest(db, owner_kind)
                if not owner:
                    continue
                owner = _observed(owner, state, run)
                if owner["kind"] == "prepare" and owner["work"] not in {"completed", "failed"}:
                    raise Conflict("Preparation owner has not finished")
                if owner["kind"] == "start" and owner["work"] in {"reserved", "starting"}:
                    raise Conflict("Start is still unconfirmed")
                if owner["kind"] == "start" and owner["generation"] == generation:
                    if (owner["run_instance"] != run.get("run_instance")
                            or generation != run.get("generation")):
                        raise Conflict("The previous run cannot be verified")
                if kind in {"start", "prepare"}:
                    _store(db, owner)
            if kind in {"start", "prepare"}:
                for pending_kind in ("stop", "close", "interview", "batch", "all"):
                    pending = _latest(db, pending_kind)
                    if pending_kind == "stop" and pending and not pending.get("result"):
                        # An owner may have finished between the last HTTP
                        # request and this archive. Freeze its exact answer.
                        pending = _observed(pending, state, run)
                        if pending.get("result"):
                            _store(db, pending)
                    if pending and pending["work"] == "reserved":
                        raise Conflict("Previous command is still being dispatched")
                if state.get("status") == "preparing":
                    raise Conflict("Preparation already in progress")
                if not run and (state.get("status") in {"starting", "running", "stopping", "paused"}
                                or _load(safe_path(self.directory, "env_status.json")).get("status") == "alive"):
                    raise Conflict("The existing environment has no terminal run receipt")
                if run:
                    if not replace:
                        raise Conflict("Existing run requires a reviewed replacement")
                    if run.get("runner_status") not in {"completed", "stopped", "failed"} or (
                        run.get("run_instance") and not run.get("owner_released")
                    ):
                        raise Conflict("Previous run has not released its resources")
                if kind == "start" or replace:
                    generation += 1
            elif kind == "stop" and not run:
                raise Conflict("No run to stop")
            elif run.get("generation", 0) != generation:
                raise Conflict("Unconfirmed generation")
            elif kind not in {"stop", "close"} and run.get("runner_status") in {
                "stopping", "stopped", "failed", "completed",
            }:
                raise Conflict("The prior environment is no longer accepting interviews")
            if kind in {"close", "interview", "batch", "all"}:
                env = _load(safe_path(self.directory, "env_status.json"))
                if run.get("run_instance") != env.get("run_instance"):
                    raise Conflict("The environment no longer matches this run")
            if kind in {"close", "stop"}:
                prior = _latest(db, kind)
                if prior and prior["generation"] == generation:
                    return _observed(prior, state, run), False
            record = dict(
                kind=kind, simulation_id=self.simulation_id, operation_id=key,
                replacement=bool(replace),
                fingerprint=fingerprint, generation=generation,
                project_id=state.get("project_id"), graph_id=state.get("graph_id"),
                run_instance=uuid.uuid4().hex if kind == "start" else run.get("run_instance"),
                previous_instance=run.get("run_instance"), previous_generation=run.get("generation", 0),
                work="stopping" if kind == "stop" else "reserved",
                delivery="unsent", cleanup="pending", charge="unknown",
                **binding,
            )
            _store(db, record)
            return record, True

    def bind_command(self, record, directory, command_type, args):
        if not os.path.samefile(self.directory, directory):
            raise Conflict("Command directory changed")
        instance = record["run_instance"] or "legacy"
        token = digest([record["operation_id"], record["fingerprint"], command_type.value, args])
        command_id = f"op_{instance}_{token}"
        rows = [] if record["kind"] == "close" else recipients(args, record["platforms"])
        self.update(record["operation_id"], command_id=command_id, recipients=rows,
                    interviews_count=len(args.get("interviews", [])),
                    delivery="reply_missing")
        return command_id

    def update(self, key, **fields):
        with self._db(write=True) as db:
            record = _by_id(db, key)
            if not record:
                raise Conflict("Missing operation")
            record.update(fields)
            _store(db, record)
            return record

    def retain(self, record):
        """Only after terminal owner acknowledgement. Never delete prior output."""
        folder = "history_" + digest(record["operation_id"])[:24]
        if record.get("history") and record["history"] != folder:
            raise Conflict("Replacement archive changed")
        if not record.get("history"):
            self.update(record["operation_id"], history=folder, retained=[], step="archiving")
        os.makedirs(safe_path(self.directory, folder), exist_ok=True)
        retained = []
        inputs = ("state.json", "simulation_config.json", "source_grounding.json",
                  "twitter_profiles.csv", "reddit_profiles.json")
        outputs = ("run_state.json", "env_status.json", "simulation.log", "stdout.log",
                   "stderr.log", "twitter", "reddit", "ipc_commands", "ipc_responses",
                   "ipc_claims")
        outputs += tuple(f"{platform}_simulation.db{suffix}"
                         for platform in ("twitter", "reddit")
                         for suffix in ("", "-wal", "-shm", "-journal"))
        for name in inputs + outputs:
            source = validate_tree(self.directory, name)
            target = safe_path(self.directory, folder, name)
            if not os.path.exists(source):
                if os.path.exists(target):
                    retained.append(name)
                continue
            if name in inputs:
                shutil.copyfile(source, target)
            else:
                if os.path.exists(target):
                    raise Conflict("Previous output conflicts with its archive")
                os.rename(source, target)
            retained.append(name)
            self.update(record["operation_id"], retained=retained)
        self.update(record["operation_id"], retained=retained, step="retained")
        return folder


def recipients(args, platforms):
    rows = []
    seen = set()
    for item in args.get("interviews", [args]):
        platform = item.get("platform", args.get("platform"))
        for name in [platform] if platform else platforms:
            agent = item["agent_id"]
            if name not in platforms or type(agent) is not int or agent < 0 or (name, agent) in seen:
                raise ValueError("Invalid or duplicate interview recipient")
            seen.add((name, agent))
            rows.append(dict(agent_id=agent, platform=name, question_hash=digest(item["prompt"]),
                             status="unknown"))
    if not rows:
        raise ValueError("No available recipients")
    return rows


def outcomes(record, result):
    rows = []
    for row in record["recipients"]:
        platform, agent = row["platform"], row["agent_id"]
        if isinstance(result.get("results"), dict):
            values = result["results"]
            reply = values.get(f"{platform}_{agent}")
            if reply is None and len(record["platforms"]) == 1:
                reply = values.get(str(agent))
        else:
            platforms = result.get("platforms")
            reply = platforms.get(platform) if isinstance(platforms, dict) else result
        status = "missing"
        if isinstance(reply, dict) and reply:
            if reply.get("agent_id") != agent or reply.get("platform", platform) != platform:
                status = "unknown"
            elif reply.get("status") in {"refused", "declined", "cancelled"}:
                status = reply["status"]
            elif reply.get("error"):
                status = "unknown"
            elif reply.get("response") not in (None, ""):
                status = "replied"
        rows.append({**row, "status": status})
    return rows
