"""Main-owned, installed-only W8.1 check against a fresh disposable PostgreSQL fixture."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
import os
from contextlib import contextmanager
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
TEST = ROOT / "services/knowledge/tests/test_installed_readiness_http_integration.py"
CASE = "test_clean_installed_migrations_and_owned_metadata_restart"
RETAINED_OCR_CASE = "test_installed_research_local_ocr_upload_and_restart"
RETAINED_OCR_SELECTION = "NEXAWEAVE_TEST_SCANNED_OCR"
OCR_SOURCE_VALIDATION_PIN = (2655, "2c934cd4e6abce5f6cd4225be7ed42e4afba0d73ab719a32a0df02f7100ab234")
MANAGED_SELECTION = "NEXAWEAVE_W81_MANAGED_READINESS"
MANAGED_ADDRESS = "NEXAWEAVE_W81_MANAGED_TEMPORAL_ADDRESS"
MANAGED_FIXTURE = "127.0.0.1:17233"
MANAGED_WITNESS = "installed_managed_readiness_passed"
MANAGED_RETAINED_NATIVE_CASE = "test_installed_managed_retained_native_shutdown"
MANAGED_RETAINED_NATIVE_SELECTION = "NEXAWEAVE_W55_MANAGED_RETAINED_NATIVE_SHUTDOWN"
MANAGED_RETAINED_NATIVE_WITNESS = "installed_managed_retained_native_shutdown_passed"
MANAGED_PROTECTED_NATIVE_CASE = "test_installed_managed_protected_native_start"
MANAGED_PROTECTED_NATIVE_SELECTION = "NEXAWEAVE_W55_MANAGED_PROTECTED_NATIVE_START"
MANAGED_PROTECTED_NATIVE_WITNESS = "installed_managed_protected_native_start_passed"
MANAGED_REPORT_CASE = "test_installed_managed_selected_event_report"
MANAGED_REPORT_WITNESS = "installed_managed_selected_event_report_passed"
MANAGED_REPORT_SELECTION = "NEXAWEAVE_W21_MANAGED_SELECTED_EVENT_REPORT"
MANAGED_REPORT_CONTRACT_PIN = (27615, "d0e7959bb7e2c3eb63dbce9f0c85839253c356531663d43588419148d35c26db")

MIGRATIONS = {
    "nexaweave_storage": (
        "0001_project_revisions.sql",
        "0002_source_evidence.sql",
        "0003_research_imports.sql",
        "0004_source_binaries.sql",
        "0005_legacy_reports.sql",
    ),
    "nexaweave_knowledge": ("0001_knowledge_operations.sql", "0002_scope_bindings.sql"),
    "nexaweave_execution": (
        "0001_budget_admission.sql", "preparations_0001.sql", "preparations_0002.sql",
        "native_runs_0001.sql", "native_runs_0002.sql", "native_runs_0003.sql",
        "native_launch_0001.sql", "native_launch_0002.sql", "native_launch_0003.sql",
        "native_launch_0004.sql", "native_launch_0005.sql",
        "report_0001.sql", "followup_0001.sql",
    ),
}
MIGRATION_PINS = {
    ("nexaweave_storage", "migrations/0005_legacy_reports.sql"): (
        625, "da7d403a9bfa907a08e951b4b15a3cb24864db4656e69292855552b5cd057b28",
    ),
    ("nexaweave_execution", "migrations/preparations_0002.sql"): (
        492, "2e8da8a6f5d82519da3cdb245bdfa453140614a87311b3b19c406c99c7e6d24f",
    ),
    ("nexaweave_execution", "migrations/native_runs_0003.sql"): (
        1608, "e68d365e7398ba1d520906af69961c6b14bddee35ba5e5ebebb7f9a550701015",
    ),
    ("nexaweave_execution", "migrations/native_launch_0003.sql"): (
        4641, "0ab6321d7e3fed751cdaec95b8afd48b7e4f26a1237cb699deef04df07fa1a95",
    ),
    ("nexaweave_execution", "migrations/native_launch_0004.sql"): (
        5888, "894c71fd96c46afe00882c6ddbc0d276ae1e8c88f9b14053b6a402bfb061881b",
    ),
    ("nexaweave_execution", "migrations/native_launch_0005.sql"): (
        7593, "cc28af24d05cc16f013fdc33bba83d47f11ba601006b96f9bdbf0bafa6fbc167",
    ),
}
DRIVERS = {
    "nexaweave_storage": (
        ("store.py", 13449, "64274e975932072686d39d9fbc2568cc50fabb0e079617cbbe16133063548d2e"),
        ("__main__.py", 11634, "401c434163982ebee95aa7c81f761297109cc33c3e339b0c5fc7e20dadb60588"),
    ),
    "nexaweave_knowledge": (
        ("operations.py", 35987, "58a5d0285deac764e6abfb4f2e3baaca6387b93c73897d7422d9ecb4ece9867d"),
        ("bindings.py", 6586, "ec2a023aa08815eec80e23f756e5436d7fa16f5debc03e481f5644f3629c90f1"),
    ),
    "nexaweave_execution": (
        ("budget.py", 27827, "6d613d17b5cfce7323e3d015b2b82550273addc008884ceb9b3d611178d0ed7e"),
        ("preparation_store.py", 64524, "2530b140acc0b855f8516bbf9721af091fa0b227e07e4182d2a18b5e01c0b111"),
        ("native_run_store.py", 31736, "9be5d179d1e859250e9e1d4e8ce99675172b8e218d7a3bfbb8450bee2ed59898"),
        ("native_launch_store.py", 56797, "f64c4c4f7ef5a7dcda8436e9ed0350237b8d4fc78ac2b9ea3b6673a486f79656"),
        ("report_store.py", 28261, "474c9090b986c0e83d0f7772dcc654614f6a564d333ce50f8748698d425c3301"),
        ("followup_store.py", 37809, "28e2d8308143cb9434eb7e050eae51ca3598de51b3f19d79b80811ec680b2cc3"),
    ),
}
STARTUP = (
    ("backend/app/operations_api.py", 2512, "5c0def45c97f26e00414abc1431c90e14f09cbe77371350e5787eec130b8b3f8"),
    ("backend/app/services/recent_operations.py", 17907, "a3310b0d67c985855ed442b88a14bf3c0c52f458d28a21e515725455a79a505b"),
    ("backend/app/services/managed_recovery.py", 5122, "bf8873adb98e10d9665e5605c8f8149ae378077f844c4e6358b65d0b3d58f0dd"),
    ("backend/run.py", 2562, "07e6dd51ac86f117ab9f84e8468c1c7b2ac694ea1cd9041a405f829753f6833c"),
    ("backend/app/services/managed_research_startup.py", 30302, "d4843d13a6eb7f40546af7199a268908c52c4c64f4a396ebb58e7bd087040f0e"),
    ("backend/app/config.py", 4021, "af4cc31f93e9ba5a3c2a195d7e443d36df9fcb821228067260c8737420d723e6"),
    ("backend/app/services/knowledge_read_facade.py", 8858,
     "259a6169b16a13182931776971766bde546eda3c04ab1f11d05bef9a22739039"),
)
PG_HOST, PG_PORT = "127.0.0.1", 15432
PG_DATABASE, PG_USER = "mirofish_operations_test", "mirofish_fixture"


def _sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _verify_pin(path, size, digest):
    if path.stat().st_size != size or _sha256(path) != digest:
        print(f"installed_readiness_pin_mismatch {path.name}", file=sys.stderr)
        raise ValueError("W8.1 source pin mismatch")


def _installed_bootstrap(*, retained_ocr=False, managed_report=False):
    """Confirm the isolated interpreter uses the reviewed wheel inputs."""
    distribution = importlib.metadata.distribution("nexaweave-knowledge")
    locator = json.loads(distribution.read_text("direct_url.json") or "{}")
    if locator.get("dir_info", {}).get("editable"):
        raise ValueError("editable knowledge installation")
    files = {path.as_posix() for path in distribution.files or ()}
    prefix = Path(sys.prefix).resolve()
    roots = {}
    for package, drivers in DRIVERS.items():
        spec = importlib.util.find_spec(package)
        if spec is None or spec.origin is None:
            raise ValueError("knowledge package not installed")
        origin = Path(spec.origin).resolve(strict=True)
        recorded = Path(distribution.locate_file(f"{package}/__init__.py")).resolve(strict=True)
        if (origin != recorded or not origin.is_relative_to(prefix)
                or "site-packages" not in origin.relative_to(prefix).parts
                or origin.parent.name != package
                or f"{package}/__init__.py" not in files):
            raise ValueError("unexpected knowledge installation")
        roots[package] = origin.parent
        source = ROOT / "services/knowledge/src" / package
        names = [f"migrations/{name}" for name in MIGRATIONS[package]]
        for driver, size, digest in drivers:
            _verify_pin(source / driver, size, digest)
            _verify_pin(origin.parent / driver, size, digest)
            names.append(driver)
        if package == "nexaweave_storage":
            names.append("legacy_report.py")
        if package == "nexaweave_knowledge":
            names.extend(("read_bootstrap.py", "source_bootstrap.py", "source_library.py"))
            if managed_report:
                names.append("native_observation_event_bootstrap.py")
            if retained_ocr:
                name = "source_validation.py"
                _verify_pin(source / name, *OCR_SOURCE_VALIDATION_PIN)
                names.append(name)
        if package == "nexaweave_execution":
            names.append("operator_bootstrap.py")
            if managed_report:
                _verify_pin(source / "report_contracts.py", *MANAGED_REPORT_CONTRACT_PIN)
                names.append("report_contracts.py")
        for name in names:
            pin = MIGRATION_PINS.get((package, name))
            if pin is not None:
                _verify_pin(source / name, *pin)
            relative = f"{package}/{name}"
            installed = origin.parent / name
            if (relative not in files or installed.resolve(strict=True) != installed
                    or _sha256(installed) != _sha256(source / name)):
                raise ValueError("installed knowledge input differs from candidate")
    for name, size, digest in STARTUP:
        _verify_pin(ROOT / name, size, digest)
    return roots["nexaweave_knowledge"] / "read_bootstrap.py"


@contextmanager
def owned_process(command, **kwargs):
    # Load the existing generic owner in either locked interpreter without
    # importing Flask or the application on the knowledge side.
    spec = importlib.util.spec_from_file_location(
        "_installed_readiness_owner", ROOT / "backend/app/utils/owned_process.py",
    )
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    owner = helper.OwnedProcess()
    try:
        process = owner.start(subprocess.Popen, command, shell=False, close_fds=True, **kwargs)
        yield process
    finally:
        owner.stop([])
        if not owner.closed or (os.name == "nt" and not owner.tree_empty):
            raise RuntimeError("W8.1 process owner did not close")


def _managed_requested():
    selection = os.environ.get(MANAGED_SELECTION, "0")
    if selection == "0":
        return False
    if selection != "1" or os.name != "nt" or os.environ.get(MANAGED_ADDRESS) != MANAGED_FIXTURE:
        raise ValueError("managed readiness requires the approved Windows Temporal fixture")
    return True


def _child(*, managed_requested, retained_ocr=False, managed_report=False, managed_retained_native=False,
           managed_protected_native=False):
    if not sys.flags.isolated:
        return 1
    from tools.run_unit_tests import LoopbackOnlySockets

    guard = LoopbackOnlySockets()
    guard.install()
    try:
        if _managed_requested() != managed_requested:
            raise ValueError("managed readiness selection did not reach the child")
        if os.environ.get(RETAINED_OCR_SELECTION, "0") != ("1" if retained_ocr else "0"):
            raise ValueError("retained OCR selection did not reach the child")
        if retained_ocr and (os.name != "nt" or managed_requested):
            raise ValueError("retained OCR requires the ordinary Windows launcher")
        if (os.environ.get(MANAGED_REPORT_SELECTION, "0") != ("1" if managed_report else "0")
                or managed_report and (not managed_requested or retained_ocr
                                        or not os.environ.get("KNOWLEDGE_TEST_PASSWORD"))):
            raise ValueError("managed selected event report requires owned Windows Temporal and Neo4j")
        if (os.environ.get(MANAGED_RETAINED_NATIVE_SELECTION, "0") != ("1" if managed_retained_native else "0")
                or managed_retained_native and (not managed_requested or retained_ocr or managed_report)):
            raise ValueError("managed retained native shutdown selection did not reach the owned Windows child")
        if (os.environ.get(MANAGED_PROTECTED_NATIVE_SELECTION, "0") != ("1" if managed_protected_native else "0")
                or managed_protected_native and (not managed_requested or retained_ocr or managed_report
                                                 or managed_retained_native)):
            raise ValueError("managed protected native Start selection did not reach the owned Windows child")
        ready = _installed_bootstrap(retained_ocr=retained_ocr, managed_report=managed_report)
        from psycopg.conninfo import make_conninfo
        import pytest

        os.environ.update(
            KNOWLEDGE_PYTHON=str(Path(sys.executable).absolute()),
            KNOWLEDGE_BOOTSTRAP_SCRIPT=str(ready),
            PROJECT_STORE_POSTGRES_TEST_DSN=make_conninfo(
                host=PG_HOST, port=PG_PORT, dbname=PG_DATABASE, user=PG_USER,
                password=os.environ.pop("PROJECT_STORE_TEST_PASSWORD"), connect_timeout=3,
            ),
        )

        if managed_protected_native:
            case, witness = MANAGED_PROTECTED_NATIVE_CASE, MANAGED_PROTECTED_NATIVE_WITNESS
        elif managed_retained_native:
            case, witness = MANAGED_RETAINED_NATIVE_CASE, MANAGED_RETAINED_NATIVE_WITNESS
        elif managed_report:
            case, witness = MANAGED_REPORT_CASE, MANAGED_REPORT_WITNESS
        else:
            case, witness = (RETAINED_OCR_CASE if retained_ocr else CASE), MANAGED_WITNESS

        class Results:
            collected = 0
            passed = 0
            skipped = 0
            managed_passed = 0

            def pytest_collection_finish(self, session):
                self.collected = len(session.items)

            def pytest_runtest_logreport(self, report):
                if report.when == "call" and report.passed:
                    self.passed += 1
                    self.managed_passed += report.user_properties.count((witness, "passed"))
                self.skipped += int(report.skipped)

        results = Results()
        # Pytest owns the new leaf. Its parent is exclusive even for direct
        # isolated child invocation from a directory with existing fixtures.
        case_root = Path(tempfile.mkdtemp(prefix="nexaweave-readiness-cases-"))
        status = int(pytest.main([
            "-q", "-o", "markers=postgres: approved disposable PostgreSQL",
            "--basetemp", str(case_root / "cases"), f"{TEST}::{case}",
        ], plugins=[results]))
    except (OSError, ValueError, KeyError, importlib.metadata.PackageNotFoundError):
        print("installed_readiness_preflight_refused", file=sys.stderr)
        return 1
    finally:
        guard.restore()

    if (status or guard.blocked_attempts or results.skipped or results.collected != 1 or results.passed != 1
            or results.managed_passed != int(managed_requested)):
        print("installed_readiness_qualification_incomplete", file=sys.stderr)
        print(f"Installed readiness case evidence retained in {case_root}", file=sys.stderr)
        return 1
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--managed-child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--retained-ocr", action="store_true", help="qualify the ordinary Windows OCR launcher")
    parser.add_argument("--managed-selected-event-report", action="store_true",
                        help="qualify the enabled managed report for one restored event")
    parser.add_argument("--managed-retained-native-shutdown", action="store_true",
                        help="qualify managed shutdown with one running owned native child")
    parser.add_argument("--managed-protected-native-start", action="store_true",
                        help="qualify protected Start and cancellation through the installed managed launcher")
    args = parser.parse_args()
    if args.managed_retained_native_shutdown and (args.retained_ocr or args.managed_selected_event_report):
        parser.error("--managed-retained-native-shutdown requires its own case")
    if args.managed_protected_native_start and (
            args.retained_ocr or args.managed_selected_event_report or args.managed_retained_native_shutdown):
        parser.error("--managed-protected-native-start requires its own case")
    if args.child:
        return _child(managed_requested=args.managed_child, retained_ocr=args.retained_ocr,
                      managed_report=args.managed_selected_event_report,
                      managed_retained_native=args.managed_retained_native_shutdown,
                      managed_protected_native=args.managed_protected_native_start)
    if args.managed_child:
        parser.error("managed child flag requires isolated child mode")
    try:
        managed = _managed_requested()
    except ValueError as error:
        parser.error(str(error))
    if args.retained_ocr and (os.name != "nt" or managed):
        parser.error("--retained-ocr requires the ordinary Windows launcher")
    if args.managed_retained_native_shutdown and (
            not managed or os.environ.get(MANAGED_RETAINED_NATIVE_SELECTION) != "1"):
        parser.error("--managed-retained-native-shutdown requires owned Windows Temporal and explicit fixture selection")
    if args.managed_protected_native_start and (
            not managed or os.environ.get(MANAGED_PROTECTED_NATIVE_SELECTION) != "1"):
        parser.error("--managed-protected-native-start requires owned Windows Temporal and explicit fixture selection")

    neo4j_password = None
    if args.managed_selected_event_report:
        neo4j_password = os.environ.get("KNOWLEDGE_TEST_PASSWORD")
        if not managed or args.retained_ocr or not neo4j_password:
            parser.error("--managed-selected-event-report requires owned Windows Temporal and Neo4j")

    from tools.run_unit_tests import _unit_environment

    password = os.environ.get("PROJECT_STORE_TEST_PASSWORD")
    backend = Path(os.environ.get("NEXAWEAVE_WORKBENCH_BACKEND_PYTHON", ""))
    if not password or not backend.is_absolute() or not backend.is_file():
        parser.error("fresh owned fixture password and locked backend interpreter required")

    directory = Path(tempfile.mkdtemp(prefix="nexaweave-installed-readiness-"))
    env = _unit_environment(directory)
    for key in list(env):
        upper = key.upper()
        if (upper in {MANAGED_SELECTION, MANAGED_ADDRESS, RETAINED_OCR_SELECTION, MANAGED_REPORT_SELECTION,
                      MANAGED_RETAINED_NATIVE_SELECTION, MANAGED_PROTECTED_NATIVE_SELECTION}
                or upper.startswith(("PG", "KNOWLEDGE_", "LLM_", "OPENAI_", "DEEPSEEK_", "ZEP_", "TEMPORAL_"))):
            env.pop(key)
    if managed:
        env.update({MANAGED_SELECTION: "1", MANAGED_ADDRESS: MANAGED_FIXTURE})
    if args.retained_ocr:
        env[RETAINED_OCR_SELECTION] = "1"
    if args.managed_selected_event_report:
        env.update({MANAGED_REPORT_SELECTION: "1", "KNOWLEDGE_TEST_PASSWORD": neo4j_password})
    if args.managed_retained_native_shutdown:
        env[MANAGED_RETAINED_NATIVE_SELECTION] = "1"
    if args.managed_protected_native_start:
        env[MANAGED_PROTECTED_NATIVE_SELECTION] = "1"
    env.update(
        PROJECT_STORE_TEST_PASSWORD=password,
        NEXAWEAVE_WORKBENCH_BACKEND_PYTHON=str(backend),
        NEXAWEAVE_W81_INSTALLED_READINESS="1",
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
        GRAPHITI_TELEMETRY_ENABLED="false",
    )
    try:
        command = [sys.executable, "-I", "-u", str(Path(__file__).resolve()), "--child"]
        if managed:
            command.append("--managed-child")
        if args.retained_ocr:
            command.append("--retained-ocr")
        if args.managed_selected_event_report:
            command.append("--managed-selected-event-report")
        if args.managed_retained_native_shutdown:
            command.append("--managed-retained-native-shutdown")
        if args.managed_protected_native_start:
            command.append("--managed-protected-native-start")
        with owned_process(command, cwd=directory, env=env, stdin=subprocess.DEVNULL) as process:
            result = process.wait(timeout=360)
    except subprocess.TimeoutExpired:
        print("installed_readiness_timeout", file=sys.stderr)
        result = 1
    if result:
        print(f"Installed readiness private diagnostics retained in {directory}", file=sys.stderr)
    elif args.managed_protected_native_start:
        print(MANAGED_PROTECTED_NATIVE_WITNESS, flush=True)
    elif args.managed_retained_native_shutdown:
        print(MANAGED_RETAINED_NATIVE_WITNESS, flush=True)
    elif managed:
        print(MANAGED_REPORT_WITNESS if args.managed_selected_event_report else MANAGED_WITNESS, flush=True)
    return result


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    raise SystemExit(main())
