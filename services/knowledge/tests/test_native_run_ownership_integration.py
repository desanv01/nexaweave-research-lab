"""Opt-in, disposable PostgreSQL ownership and one-shot launch qualification."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from importlib.resources import files
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from nexaweave_execution.native_run_contracts import (InvalidNativeRun, NativeChildIdentity, NativeRunBusy,
    NativeRunConflict, NativeRunDenied, NativeRunReceipt, NativeRunRequest,
    NativeRunMigrationMismatch, NativeRunUnavailable, NativeRunUncertain, RunState)
from nexaweave_execution.native_run_coordinator import NativeObservation, NativeRunCoordinator
from nexaweave_execution.native_run_store import NativeRunStore, migrate_native_runs
from nexaweave_storage import ProjectStore
from test_project_store import snapshot
from test_project_store_postgres import factory  # guarded port 15432 fixture

pytestmark = pytest.mark.postgres


@pytest.fixture(autouse=True)
def native_schema(factory):
    with factory() as conn:
        migrate_native_runs(conn)
        migrate_native_runs(conn)


def owned(factory, *, simulation_id="sim_1"):
    project_id = uuid4()
    ProjectStore(factory).create("owner", uuid4(), project_id, "proj_1", snapshot())
    request = NativeRunRequest.from_wire(dict(schema_version=1, principal="owner",
        project_id=project_id, project_revision=1, simulation_id=simulation_id,
        run_id=uuid4(), artifact_sha256="a" * 64, runtime_sha256="b" * 64,
        platforms=("twitter",), seed=7, max_rounds=2))
    return request


def receipt(request, attempt_id, child, outcome="completed"):
    return NativeRunReceipt.from_wire(dict(run_id=request.run_id, attempt_id=attempt_id,
        instance_id=child.instance_id, request_fingerprint=request.fingerprint,
        outcome=outcome, evidence_sha256="e" * 64))


class FakeDriver:
    def __init__(self, store):
        self.store = store
        self.launches = 0
        self.cancels = 0
        self.children = {}
        self.fail_launch = False

    def launch(self, request, attempt_id):
        # This fails if the coordinator moves the durable transition after launch.
        prior = self.store.get(request.principal, request.run_id)
        assert prior.state == RunState.starting and prior.attempt_id == attempt_id
        self.launches += 1
        if self.fail_launch:
            raise RuntimeError("private launch detail")
        child = NativeChildIdentity(uuid4(), 12345, "c" * 64)
        self.children[request.run_id] = child
        return child

    def observe(self, request, attempt_id, child):
        return NativeObservation("completed", receipt(request, attempt_id, child))

    def cancel(self, request, attempt_id, child):
        self.cancels += 1
        return NativeObservation("cancelled", receipt(request, attempt_id, child, "cancelled"))


def coordinator(factory, driver, **kwargs):
    return NativeRunCoordinator("owner", NativeRunStore(factory), driver,
                                dispatch_allowed=lambda _request: True, **kwargs)


def _legacy_request_wire(source):
    return {
        "schema_version": 1, "principal": "owner", "project_id": str(source.project_id),
        "project_revision": 1, "simulation_id": "checkpoint_source", "run_id": str(source.run_id),
        "artifact_sha256": "a" * 64, "runtime_sha256": "b" * 64,
        "platforms": ["twitter"], "seed": 7, "max_rounds": 1,
    }


def _request_bytes(wire):
    return json.dumps(wire, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _assert_v1_catalog_upgrade(factory, source, legacy_wire, legacy_fingerprint):
    sql = files("nexaweave_execution").joinpath("migrations/native_runs_0001.sql").read_text("utf-8")
    v2_sql = files("nexaweave_execution").joinpath("migrations/native_runs_0002.sql").read_text("utf-8")
    checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()
    assert checksum == "85edf91461d79d0a577739bb68abcb36420068623a51661cb9f3b1e586f5ceb6"
    attempt_id, owner_id = uuid4(), uuid4()
    child = NativeChildIdentity(uuid4(), 12345, "c" * 64)
    original_receipt = receipt(source, attempt_id, child)
    migrations = ("SELECT version,sql_sha256,catalog_sha256 FROM "
                  "mf_native_execution.schema_migrations ORDER BY version")
    persisted = "SELECT * FROM mf_native_execution.runs WHERE run_id=%s"
    with factory() as conn:
        current_catalog = conn.execute(migrations).fetchall()
        conn.rollback()
        assert [row[0] for row in current_catalog] == [1, 2, 3, 4]
        original_catalog_receipt = current_catalog[0]
        assert original_catalog_receipt[1] == checksum
        with conn.transaction(force_rollback=True):
            conn.execute("SET LOCAL statement_timeout = '10s'")
            conn.execute("SET LOCAL lock_timeout = '3s'")
            conn.execute("SET LOCAL search_path = pg_catalog")
            conn.execute("ALTER SCHEMA mf_native_execution RENAME TO mf_native_execution_v2_fixture")
            conn.execute(sql)
            conn.execute("INSERT INTO mf_native_execution.schema_migrations VALUES (%s,%s,%s)",
                         original_catalog_receipt)
            conn.execute(
                "INSERT INTO mf_native_execution.runs (run_id,principal,project_id,project_revision,"
                "simulation_id,artifact_sha256,runtime_sha256,platforms,seed,max_rounds,"
                "request_fingerprint,state,attempt_id,owner_id,child_instance_id,process_id,"
                "process_fingerprint,receipt) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,"
                "'completed',%s,%s,%s,%s,%s,%s)",
                (source.run_id, source.principal, source.project_id, source.project_revision,
                 source.simulation_id, source.artifact_sha256, source.runtime_sha256,
                 legacy_wire["platforms"], source.seed, source.max_rounds, legacy_fingerprint,
                 attempt_id, owner_id, child.instance_id, child.process_id, child.process_fingerprint,
                 Jsonb(original_receipt.to_wire())),
            )
            original_row = conn.execute(persisted, (source.run_id,)).fetchone()
            assert original_row is not None
            assert conn.execute(migrations).fetchall() == [original_catalog_receipt]
            with conn.transaction(force_rollback=True):
                conn.execute("CREATE TABLE mf_native_execution.unexpected_v1_columnset(id integer)")
                with pytest.raises(NativeRunMigrationMismatch):
                    migrate_native_runs(conn)

            with conn.transaction(force_rollback=True):
                conn.execute(v2_sql)
                conn.execute("INSERT INTO mf_native_execution.schema_migrations VALUES (%s,%s,%s)",
                             current_catalog[1])
                assert conn.execute(persisted, (source.run_id,)).fetchone() == (*original_row, None, None)
                for drift in (
                    "ALTER TABLE mf_native_execution.runs ADD COLUMN unexpected_v2 integer",
                    "UPDATE mf_native_execution.schema_migrations SET sql_sha256=repeat('0',64) WHERE version=2",
                ):
                    with conn.transaction(force_rollback=True):
                        conn.execute(drift)
                        with pytest.raises(NativeRunMigrationMismatch):
                            migrate_native_runs(conn)
                        assert len(conn.execute(migrations).fetchall()) == 2
                migrate_native_runs(conn)
                assert conn.execute(migrations).fetchall() == current_catalog

            migrate_native_runs(conn)
            migrate_native_runs(conn)
            assert conn.execute(migrations).fetchall() == current_catalog
            with conn.transaction(force_rollback=True):
                replacement_digest = "0" * 64 if original_catalog_receipt[2] != "0" * 64 else "1" * 64
                conn.execute("UPDATE mf_native_execution.schema_migrations "
                             "SET catalog_sha256=%s WHERE version=1", (replacement_digest,))
                with pytest.raises(NativeRunMigrationMismatch):
                    migrate_native_runs(conn)
            assert conn.execute(migrations).fetchall() == current_catalog
            with conn.transaction(force_rollback=True):
                conn.execute("ALTER TABLE mf_native_execution.runs DISABLE TRIGGER runs_fork_intervention_guard")
                with pytest.raises(NativeRunMigrationMismatch):
                    migrate_native_runs(conn)
            assert conn.execute(persisted, (source.run_id,)).fetchone() == (*original_row, None, None, None)
            migrated = NativeRunStore(lambda: nullcontext(conn)).get("owner", source.run_id)
            assert migrated.request.to_wire() == legacy_wire
            assert migrated.fingerprint == migrated.request.fingerprint == legacy_fingerprint
            assert migrated.state == RunState.completed and migrated.receipt == original_receipt
            assert (migrated.attempt_id, migrated.owner_id, migrated.child) == (attempt_id, owner_id, child)
        assert conn.execute(migrations).fetchall() == current_catalog
        assert conn.execute(persisted, (source.run_id,)).fetchone() is None


def _assert_checkpoint_continuation(factory, source, legacy_wire):
    store = NativeRunStore(factory)
    producer_driver = FakeDriver(store)
    producer = coordinator(factory, producer_driver)
    producer_running = producer.start(source)
    assert producer_running.state == RunState.running and producer_driver.launches == 1
    wire = {**legacy_wire, "schema_version": 2, "run_id": str(uuid4()),
            "source_run_id": str(source.run_id), "checkpoint_sha256": "e" * 64}
    request = NativeRunRequest.from_wire(wire)
    assert request.to_wire() == wire
    assert request.fingerprint == hashlib.sha256(_request_bytes(wire)).hexdigest()
    with pytest.raises(InvalidNativeRun):
        NativeRunRequest.from_wire({**wire, "schema_version": 1})
    with pytest.raises(InvalidNativeRun):
        NativeRunRequest.from_wire({**wire, "source_run_id": wire["run_id"]})
    with pytest.raises(InvalidNativeRun):
        NativeRunRequest.from_wire({key: value for key, value in wire.items()
                                    if key != "checkpoint_sha256"})

    with pytest.raises(NativeRunDenied):
        store.register(request)
    with pytest.raises(NativeRunDenied):
        store.get("owner", request.run_id)
    completed = producer.observe(source.run_id)
    assert completed.state == RunState.completed and completed.receipt is not None
    assert completed.receipt.evidence_sha256 == request.checkpoint_sha256

    foreign_project = owned(factory, simulation_id=source.simulation_id).project_id
    wrong_bindings = (
        {"checkpoint_sha256": "d" * 64},
        {"source_run_id": uuid4()},
        {"project_id": foreign_project},
        {"simulation_id": "different_simulation"},
        {"runtime_sha256": "d" * 64},
    )
    for change in wrong_bindings:
        mismatched = replace(request, run_id=uuid4(), **change)
        with pytest.raises(NativeRunDenied):
            store.register(mismatched)
        with pytest.raises(NativeRunDenied):
            store.get("owner", mismatched.run_id)

    declared = store.register(request)
    assert declared.state == RunState.declared and declared.attempt_id is None
    assert declared.request == request and NativeRunStore(factory).register(request) == declared
    competing = replace(request, run_id=uuid4())
    with pytest.raises(NativeRunConflict):
        store.register(competing)
    with pytest.raises(NativeRunConflict):
        store.register(replace(source, run_id=uuid4()))

    driver = FakeDriver(store)
    active = coordinator(factory, driver)
    other = coordinator(factory, driver)
    running = active.start(request)
    assert running.state == RunState.running and running.attempt_id is not None
    assert running.child is not None and running.owner_id == active.owner_id
    assert NativeRunStore(factory).register(request) == running
    with pytest.raises(NativeRunBusy):
        other.start(request)
    pending = other.request_cancel(request.run_id)
    assert pending.state == RunState.running and pending.cancel_requested and driver.cancels == 0
    cancelled = active.observe(request.run_id)
    assert cancelled.state == RunState.cancelled and cancelled.attempt_id == running.attempt_id
    assert cancelled.child == running.child and cancelled.lease_until is None
    assert cancelled.receipt == receipt(request, running.attempt_id, running.child, "cancelled")
    assert other.start(request) == cancelled and NativeRunStore(factory).register(request) == cancelled
    with pytest.raises(NativeRunConflict):
        other.start(competing)
    assert (driver.launches, driver.cancels) == (1, 1)
    assert store.get("owner", source.run_id) == completed
    with factory() as conn:
        stored = conn.execute(
            "SELECT run_id,source_run_id,checkpoint_sha256,attempt_id FROM mf_native_execution.runs "
            "WHERE project_id=%s AND simulation_id=%s", (source.project_id, source.simulation_id),
        ).fetchall()
    assert set(stored) == {
        (source.run_id, None, None, completed.attempt_id),
        (request.run_id, source.run_id, request.checkpoint_sha256, running.attempt_id),
    }


def test_registration_pinned_revision_idempotence_and_isolation(factory):
    request = owned(factory)
    store = NativeRunStore(factory)
    first = store.register(request)
    assert first.state == RunState.declared
    assert NativeRunStore(factory).register(request) == first
    with pytest.raises(NativeRunConflict):
        store.register(replace(request, runtime_sha256="f" * 64))
    with pytest.raises(NativeRunConflict):
        store.register(replace(request, run_id=uuid4()))
    with pytest.raises(NativeRunDenied):
        store.register(replace(request, principal="other", run_id=uuid4()))
    with pytest.raises(NativeRunDenied):
        store.register(replace(request, project_revision=2, run_id=uuid4()))
    with pytest.raises(NativeRunDenied):
        store.get("other", request.run_id)


def test_pinned_old_revision_remains_eligible_after_project_update(factory):
    request = owned(factory)
    changed = snapshot()
    changed["name"] = "new revision"
    ProjectStore(factory).update("owner", request.project_id, 1, changed)
    assert ProjectStore(factory).get("owner", request.project_id).revision == 2
    assert NativeRunStore(factory).register(request).request.project_revision == 1

    source = replace(owned(factory, simulation_id="checkpoint_source"), max_rounds=1)
    legacy_wire = _legacy_request_wire(source)
    legacy_bytes = _request_bytes(legacy_wire)
    legacy_fingerprint = hashlib.sha256(legacy_bytes).hexdigest()
    assert _request_bytes(source.to_wire()) == legacy_bytes
    assert NativeRunRequest.from_wire(legacy_wire) == source and source.fingerprint == legacy_fingerprint
    _assert_v1_catalog_upgrade(factory, source, legacy_wire, legacy_fingerprint)
    _assert_checkpoint_continuation(factory, source, legacy_wire)


def test_dispatch_defaults_closed_and_catalog_drift_is_rejected(factory):
    request = owned(factory)
    store = NativeRunStore(factory)
    driver = FakeDriver(store)
    host = NativeRunCoordinator("owner", store, driver)
    with pytest.raises(NativeRunDenied):
        host.start(request)
    assert store.get("owner", request.run_id).state == RunState.declared
    assert driver.launches == 0
    with factory() as conn:
        with conn.transaction():
            conn.execute("CREATE TABLE mf_native_execution.unexpected(id integer)")
            with pytest.raises(NativeRunMigrationMismatch):
                migrate_native_runs(conn)
            conn.execute("DROP TABLE mf_native_execution.unexpected")


def test_concurrent_claim_is_one_launch_and_terminal_recovery(factory):
    request = owned(factory)
    store = NativeRunStore(factory)
    driver = FakeDriver(store)
    both_registered = Barrier(2)
    class RacingStore(NativeRunStore):
        def register(self, request):
            record = super().register(request)
            both_registered.wait(timeout=10)
            return record
    hosts = [NativeRunCoordinator("owner", RacingStore(factory), driver,
                                  dispatch_allowed=lambda _: True) for _ in range(2)]
    def start(host):
        try:
            return host, host.start(request)
        except NativeRunBusy:
            return host, None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(start, hosts))
    assert driver.launches == 1
    winner, running = next(pair for pair in results if pair[1] is not None)
    assert running.state == RunState.running
    with pytest.raises(NativeRunConflict):
        store.heartbeat("owner", request.run_id, uuid4(), winner.owner_id)
    with pytest.raises(NativeRunConflict):
        store.attach("owner", request.run_id, running.attempt_id, uuid4(), running.child)
    terminal = winner.observe(request.run_id)
    assert terminal.state == RunState.completed and terminal.receipt is not None
    assert NativeRunStore(factory).get("owner", request.run_id).receipt == terminal.receipt
    assert coordinator(factory, driver).start(request).receipt == terminal.receipt
    assert driver.launches == 1
    assert store.settle("owner", request.run_id, terminal.attempt_id,
                        winner.owner_id, terminal.receipt) == terminal
    with pytest.raises(NativeRunConflict):
        store.settle("owner", request.run_id, terminal.attempt_id, winner.owner_id,
                     replace(terminal.receipt, evidence_sha256="d" * 64))


def test_expiry_fences_forever_and_wrong_receipt_fails(factory):
    request = owned(factory)
    store = NativeRunStore(factory)
    driver = FakeDriver(store)
    host = coordinator(factory, driver)
    running = host.start(request)
    with pytest.raises(NativeRunConflict):
        store.settle("owner", request.run_id, running.attempt_id, host.owner_id,
                     replace(receipt(request, running.attempt_id, running.child),
                             instance_id=uuid4()))
    with factory() as conn:
        conn.execute("UPDATE mf_native_execution.runs SET lease_until=clock_timestamp()-interval '1 second' "
                     "WHERE run_id=%s", (request.run_id,))
    with pytest.raises(NativeRunUncertain):
        store.heartbeat("owner", request.run_id, running.attempt_id, host.owner_id)
    assert store.reconcile_expired("owner", request.run_id).state == RunState.uncertain
    with pytest.raises(NativeRunUncertain):
        store.settle("owner", request.run_id, running.attempt_id, host.owner_id,
                     receipt(request, running.attempt_id, running.child))
    with pytest.raises(NativeRunUncertain):
        host.start(request)
    assert driver.launches == 1


def test_cancel_during_launch_and_ambiguous_launch(factory):
    request = owned(factory)
    store = NativeRunStore(factory)
    class RacingDriver(FakeDriver):
        def launch(self, request, attempt_id):
            self.store.request_cancel("owner", request.run_id)
            return super().launch(request, attempt_id)
    driver = RacingDriver(store)
    host = coordinator(factory, driver)
    cancelled = host.start(request)
    assert cancelled.cancel_requested and cancelled.state == RunState.cancelled
    assert driver.cancels == 1 and cancelled.receipt.outcome == "cancelled"

    failed_request = owned(factory, simulation_id="sim_failed")
    failing = FakeDriver(store)
    failing.fail_launch = True
    failed_host = coordinator(factory, failing)
    with pytest.raises(NativeRunUncertain, match="^native_run_uncertain$"):
        failed_host.start(failed_request)
    assert store.get("owner", failed_request.run_id).state == RunState.uncertain
    with pytest.raises(NativeRunUncertain):
        failed_host.start(failed_request)
    assert failing.launches == 1


def test_lost_attach_ack_is_fenced(factory):
    request = owned(factory)
    class LostAckStore(NativeRunStore):
        def attach(self, *args, **kwargs):
            super().attach(*args, **kwargs)
            raise NativeRunUnavailable()
    store = LostAckStore(factory)
    driver = FakeDriver(store)
    host = NativeRunCoordinator("owner", store, driver, dispatch_allowed=lambda _: True)
    with pytest.raises(NativeRunUncertain):
        host.start(request)
    assert NativeRunStore(factory).get("owner", request.run_id).state == RunState.uncertain
    assert driver.launches == 1


def test_lost_claim_ack_spends_launch_permission(factory):
    request = owned(factory)
    class LostClaimStore(NativeRunStore):
        def claim_start(self, *args, **kwargs):
            super().claim_start(*args, **kwargs)
            raise NativeRunUnavailable()
    store = LostClaimStore(factory)
    driver = FakeDriver(store)
    host = NativeRunCoordinator("owner", store, driver, dispatch_allowed=lambda _: True)
    with pytest.raises(NativeRunUnavailable):
        host.start(request)
    assert store.get("owner", request.run_id).state == RunState.starting
    with pytest.raises(NativeRunBusy):
        host.start(request)
    assert driver.launches == 0


def test_starting_expiry_before_external_call_prevents_launch(factory):
    request = owned(factory)
    class ExpiredClaimStore(NativeRunStore):
        def claim_start(self, *args, **kwargs):
            record = super().claim_start(*args, **kwargs)
            with factory() as conn:
                conn.execute("UPDATE mf_native_execution.runs SET "
                             "lease_until=clock_timestamp()-interval '1 second' WHERE run_id=%s",
                             (record.request.run_id,))
            return record
    store = ExpiredClaimStore(factory)
    driver = FakeDriver(store)
    host = NativeRunCoordinator("owner", store, driver, dispatch_allowed=lambda _: True)
    with pytest.raises(NativeRunUncertain):
        host.start(request)
    assert store.get("owner", request.run_id).state == RunState.uncertain
    assert driver.launches == 0


def test_non_owner_cancellation_is_serviced_by_active_owner(factory):
    request = owned(factory)
    store = NativeRunStore(factory)
    class PendingCancelDriver(FakeDriver):
        def cancel(self, request, attempt_id, child):
            self.cancels += 1
            if self.cancels == 1:
                return NativeObservation("running")
            return NativeObservation("cancelled", receipt(request, attempt_id, child, "cancelled"))
    driver = PendingCancelDriver(store)
    owner = coordinator(factory, driver)
    running = owner.start(request)
    other = coordinator(factory, driver)
    pending = other.request_cancel(request.run_id)
    assert pending.state == RunState.running and pending.cancel_requested
    assert driver.cancels == 0
    still_running = owner.observe(request.run_id)
    assert still_running.state == RunState.running and still_running.cancel_requested
    assert still_running.attempt_id == running.attempt_id and driver.cancels == 1
    final = owner.observe(request.run_id)
    assert final.state == RunState.cancelled and driver.cancels == 2


def test_null_receipt_field_rejected_by_sql(factory):
    request = owned(factory)
    store = NativeRunStore(factory)
    driver = FakeDriver(store)
    host = coordinator(factory, driver)
    running = host.start(request)
    malformed = receipt(request, running.attempt_id, running.child).to_wire()
    malformed["evidence_sha256"] = None
    with factory() as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            with conn.transaction():
                conn.execute("UPDATE mf_native_execution.runs SET state='completed',"
                             "receipt=%s,lease_until=NULL WHERE run_id=%s",
                             (Jsonb(malformed), request.run_id))
    assert store.get("owner", request.run_id).state == RunState.running


@pytest.mark.parametrize("status", ["unknown", "absent"])
def test_unknown_child_observation_is_not_completion(factory, status):
    request = owned(factory)
    store = NativeRunStore(factory)
    class UnknownDriver(FakeDriver):
        def observe(self, request, attempt_id, child):
            return NativeObservation(status)
    driver = UnknownDriver(store)
    host = coordinator(factory, driver)
    host.start(request)
    with pytest.raises(NativeRunUncertain):
        host.observe(request.run_id)
    assert store.get("owner", request.run_id).state == RunState.uncertain
    assert driver.launches == 1


def test_launch_that_outlives_lease_cannot_attach_or_restart(factory):
    request = owned(factory)
    store = NativeRunStore(factory)
    class SlowDriver(FakeDriver):
        def launch(self, request, attempt_id):
            child = super().launch(request, attempt_id)
            with factory() as conn:
                conn.execute("UPDATE mf_native_execution.runs SET "
                             "lease_until=clock_timestamp()-interval '1 second' WHERE run_id=%s",
                             (request.run_id,))
            return child
    driver = SlowDriver(store)
    host = coordinator(factory, driver)
    with pytest.raises(NativeRunUncertain):
        host.start(request)
    saved = NativeRunStore(factory).get("owner", request.run_id)
    assert saved.state == RunState.uncertain and saved.child is None
    with pytest.raises(NativeRunUncertain):
        coordinator(factory, driver).start(request)
    assert driver.launches == 1  # External launch happened; no termination is claimed.


def test_late_settlement_itself_commits_expiry_fence(factory):
    request = owned(factory)
    store = NativeRunStore(factory)
    host = coordinator(factory, FakeDriver(store))
    running = host.start(request)
    with factory() as conn:
        conn.execute("UPDATE mf_native_execution.runs SET "
                     "lease_until=clock_timestamp()-interval '1 second' WHERE run_id=%s",
                     (request.run_id,))
    with pytest.raises(NativeRunUncertain):
        store.settle("owner", request.run_id, running.attempt_id, host.owner_id,
                     receipt(request, running.attempt_id, running.child))
    saved = NativeRunStore(factory).get("owner", request.run_id)
    assert saved.state == RunState.uncertain and saved.receipt is None


def test_owned_child_process_cancel(factory, tmp_path):
    request = owned(factory)
    store = NativeRunStore(factory)
    class OwnedChildDriver(FakeDriver):
        def __init__(self, store):
            super().__init__(store)
            self.process = None

        def launch(self, request, attempt_id):
            assert self.store.get("owner", request.run_id).state == RunState.starting
            self.launches += 1
            self.process = subprocess.Popen(
                [sys.executable, "-c", "import sys; sys.stdin.read()"],
                cwd=tmp_path, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            instance = uuid4()
            fingerprint = hashlib.sha256(f"{instance}:{self.process.pid}".encode()).hexdigest()
            return NativeChildIdentity(instance, self.process.pid, fingerprint)

        def cancel(self, request, attempt_id, child):
            assert self.process is not None and self.process.pid == child.process_id
            self.process.terminate()  # The handle was created by this test.
            self.process.communicate(timeout=5)
            return NativeObservation("cancelled", receipt(request, attempt_id, child, "cancelled"))

    driver = OwnedChildDriver(store)
    try:
        host = coordinator(factory, driver)
        running = host.start(request)
        assert running.state == RunState.running and driver.process.poll() is None
        final = host.request_cancel(request.run_id)
        assert final.state == RunState.cancelled and final.receipt is not None
    finally:
        if driver.process is not None and driver.process.poll() is None:
            driver.process.terminate()
            driver.process.communicate(timeout=5)
