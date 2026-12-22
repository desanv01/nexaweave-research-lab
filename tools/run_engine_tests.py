"""Main-owned native OASIS primitive tests, offline in disposable storage.

Requires the full locked backend runtime. This does not qualify autonomous
decisions, Twitter embedding recommendations, agent memory or restored runs.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.run_unit_tests import LoopbackOnlySockets, _unit_environment

ENGINE_TESTS = ROOT / "backend" / "engine_tests"
OWNED_PROCESS_TEST = ENGINE_TESTS / "test_owned_native_process.py"
PAIRED_CHECKPOINT_TEST = ENGINE_TESTS / "test_native_paired_checkpoint.py"
# Each paired reference, capture and continuation launches three real native
# processes. Keep the same per-child deadline and prove that partition separately.
PARTITION_FILES = {"paired-checkpoint": PAIRED_CHECKPOINT_TEST, "owned-process": OWNED_PROCESS_TEST}
HOSTED_PARTITIONS = ("complement", *PARTITION_FILES)


def partition_for(path):
    return next((name for name, target in PARTITION_FILES.items() if path == target), "complement")


def engine_selection(partition):
    if partition is None:
        return [str(ENGINE_TESTS)]
    if partition == "complement":
        excluded = [arg for path in PARTITION_FILES.values() for arg in ("--ignore", str(path))]
        return [*excluded, str(ENGINE_TESTS)]
    return [str(PARTITION_FILES[partition])]


class PartitionEvidence:
    """Record actual per-node coverage and bounded timing for a hosted partition."""

    def __init__(self, partition):
        self.partition = partition
        self.collected = set()
        self.passed = set()
        self.valid_collection = False
        self.skipped = False
        self.records = 0
        self.started = time.monotonic()
        self.capture = None

    def pytest_configure(self, config):
        self.capture = config.pluginmanager.getplugin("capturemanager")

    def diagnostic(self, event, **data):
        if self.records >= 512:
            return
        self.records += 1
        try:
            record = dict(schema_version=1, suite="native-engine", partition=self.partition,
                          event=event, elapsed_seconds=time.monotonic() - self.started, **data)
            line = "NEXAWEAVE_TEST_PHASE " + json.dumps(record, allow_nan=False)
            if self.capture is None:
                print(line, flush=True)
            else:
                with self.capture.global_and_fixture_disabled():
                    print(line, flush=True)
        except Exception:
            # A diagnostic sink failure never changes the owned process cleanup.
            pass

    def pytest_collection_finish(self, session):
        nodeids = [item.nodeid for item in session.items]
        self.collected = set(nodeids)
        self.valid_collection = (bool(nodeids) and len(nodeids) == len(self.collected)
                                 and all(partition_for(item.path) == self.partition for item in session.items))
        digest = hashlib.sha256("\n".join(sorted(self.collected)).encode()).hexdigest()
        self.diagnostic("collected", nodes=len(nodeids), inventory_sha256=digest)

    def pytest_collectreport(self, report):
        if report.skipped:
            self.skipped = True

    def pytest_runtest_logstart(self, nodeid, location):
        self.diagnostic("start", nodeid=nodeid)

    def pytest_runtest_logreport(self, report):
        if report.skipped:
            self.skipped = True
        if report.when == "call" and report.passed:
            self.passed.add(report.nodeid)
        self.diagnostic("end", nodeid=report.nodeid, when=report.when,
                        outcome=report.outcome, duration_seconds=report.duration)

    def complete(self):
        return self.valid_collection and not self.skipped and self.passed == self.collected


def child(partition=None) -> int:
    guard = LoopbackOnlySockets()
    guard.install()
    try:
        import pytest
        # Connected preparation/launch requires job-local PostgreSQL and Temporal.
        # Connected fixtures are mandatory in run_native_launch_tests.py --engine
        # and run_native_observations_tests.py --engine after those services start;
        # Report child fixtures also have their own mandatory report --engine
        # step and explicit helper path; this step qualifies SQLite primitives.
        args = [
            "-q", "-p", "pytest_asyncio.plugin",
            "--ignore", str(ROOT / "backend" / "engine_tests" / "test_connected_preparation_native_launch.py"),
            "--ignore", str(ROOT / "backend" / "engine_tests" / "test_native_seed_ensemble.py"),
            "--ignore", str(ROOT / "backend" / "engine_tests" / "test_protected_reddit_checkpoint.py"),
            "--ignore", str(ROOT / "backend" / "engine_tests" / "test_protected_paired_checkpoint.py"),
            # These suites require Neo4j in addition to PostgreSQL and Temporal.
            # Run via run_native_launch_tests.py --controlled or --siblings.
            "--ignore", str(ROOT / "backend" / "engine_tests" / "test_controlled_experiments12.py"),
            "--ignore", str(ROOT / "backend" / "engine_tests" / "test_experiment_siblings11.py"),
            "--ignore", str(ROOT / "backend" / "engine_tests" / "test_connected_native_observations.py"),
            "--ignore", str(ROOT / "backend" / "engine_tests" / "test_connected_report_process.py"),
        ]
        evidence = PartitionEvidence(partition) if partition else None
        args.extend(engine_selection(partition))
        result = int(pytest.main(args, plugins=[evidence] if evidence else []))
    finally:
        guard.restore()
    if guard.blocked_attempts:
        print(f"Native engine tests blocked {guard.blocked_attempts} external attempt(s)", file=sys.stderr)
        return 1
    if evidence and not evidence.complete():
        print(f"native_engine_partition_incomplete:{partition}", file=sys.stderr, flush=True)
        return 1
    return result


def run_owned(partition=None) -> int:
    spec = importlib.util.spec_from_file_location(
        "_native_engine_owned", ROOT / "backend/app/utils/owned_process.py",
    )
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    owner = helper.OwnedProcess()
    directory = tempfile.TemporaryDirectory(prefix="nexaweave-native-engine-")
    owner.bind_private_directory(directory)
    try:
        env = _unit_environment(Path(directory.name))
        env["PYTHONPATH"] += os.pathsep + str(ROOT / "backend" / "tests")
        env["PYTHONPATH"] += os.pathsep + str(ROOT / "services" / "knowledge" / "src")
        env["NEXAWEAVE_NATIVE_TEST_OFFLINE"] = "1"
        env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", DO_NOT_TRACK="1")
        # Native OASIS creates ./log during imports. Keep it out of the repo.
        command = [sys.executable, str(Path(__file__).resolve()), "--child"]
        if partition:
            command.append(partition)
        process = owner.start(
            subprocess.Popen, command,
            cwd=directory.name, env=env, stdin=subprocess.DEVNULL, shell=False, close_fds=True,
        )
        try:
            return process.wait(timeout=300)
        except subprocess.TimeoutExpired:
            suffix = f":{partition}" if partition else ""
            print(f"native_engine_qualification_timeout{suffix}", file=sys.stderr, flush=True)
            return 1
    finally:
        try:
            owner.stop([])
            if not owner.closed or (
                os.name == "nt" and not owner.tree_empty and (owner.process is not None or owner.started)
            ):
                raise RuntimeError("Native engine test process closure unverified")
        except BaseException:
            # Preserve the directory if process closure cannot be proved.
            directory._finalizer.detach()
            print("native_engine_owned_tree_closure_failed", file=sys.stderr, flush=True)
            raise
        owner.cleanup_private_directory(directory)
        print("native_engine_owned_tree_private_cwd_closed", flush=True)


def main() -> int:
    args = sys.argv[1:]
    if not args:
        return run_owned()
    if args == ["--child"]:
        return child()
    if os.name == "nt":
        if args == ["--hosted-windows-partitions"]:
            for partition in HOSTED_PARTITIONS:
                status = run_owned(partition)
                if status:
                    return status
            return 0
        if len(args) == 2 and args[0] == "--child" and args[1] in HOSTED_PARTITIONS:
            return child(args[1])
    raise SystemExit("Invalid native engine qualification arguments")


if __name__ == "__main__":
    raise SystemExit(main())
