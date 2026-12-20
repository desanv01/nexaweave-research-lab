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
MANAGED_REPORT_CONTRACT_PIN = (29633, "425fa87dbcaffe82e68996c06f3cad136ebc79587c1b4f67fea2bca08a0887ea")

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
        "0001_budget_admission.sql", "0002_spending.sql", "preparations_0001.sql", "preparations_0002.sql",
        "native_runs_0001.sql", "native_runs_0002.sql", "native_runs_0003.sql",
        "native_launch_0001.sql", "native_launch_0002.sql", "native_launch_0003.sql",
        "native_launch_0004.sql", "native_launch_0005.sql", "actor_0001.sql", "activity_0001.sql",
        "report_0001.sql", "followup_0001.sql",
    ),
}
MIGRATION_PINS = {
    ("nexaweave_execution", "migrations/activity_0001.sql"): (2960, "8a0caa138d7552ab4ce171283f77c11ee4847f3e3fcf228ad9ee37777fac2593"),
    ("nexaweave_execution", "migrations/actor_0001.sql"): (3545, "9a0ce1f9ace4825e03f5f3dcb45d55061aad086cd3223a87451e261c69affd07"),
    ("nexaweave_execution", "migrations/0002_spending.sql"): (4448, "d55f85d5d0312f312bdf2afbbfb19c892054d04659a8d5d34ed21f1fb963010d"),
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
        ("provider.py", 29997, "7b12a3b328f26376941e9a77bb8d6a90d90064cae28bb99ff948ec4390157aae"),
        ("provider_metering.py", 10840, "c209d0028090376d82aecf6bc9460361ea28e4caa773f8b56abcffc0b29ac441"),
        ("source_ingestion_host.py", 26806, "6842478a96176ed132c224ab861fa559c7fd1bf13f9ddc3ebcebb9cd03d0e3a5"),
        ("activity_graph.py", 12593, "80c5199526632d30e912f020a45fc90b50b2490c1576cd8f3e6c32e60993e0f6"),
        ("source_ingestion_bootstrap.py", 2856, "97ecf0e0872564428a3345739b457bf0d8b1549b284e46a1cd4c2dd72871f4f3"),
        ("bindings.py", 6586, "ec2a023aa08815eec80e23f756e5436d7fa16f5debc03e481f5644f3629c90f1"),
    ),
    "nexaweave_execution": (
        ("spending.py", 27514, "445429cd91cded6d3b0b25e3c36cb44fa5a0c1202c63fe96d860061c4a91ee2f"),
        ("metering.py", 6309, "865425ab89f0c019152d37000d8280a09dd4e06db14d07e3b6dd41c15090bdb6"),
        ("spending_admin.py", 8928, "30936f698e7b5b6acd97dbf92ec476c91afc0b81d35ee74c59af4863b2602605"),
        ("budgeted_ingestion.py", 15346, "0996c40530be2b678f55d7aba321e31050018ccedb52e6dfe3e3e5a2527e975e"),
        ("budgeted_native_supervisor.py", 2704, "34a42a89e5fc017d15979a7ea58be670a960fddf3ea864972d298ba8c8066474"),
        ("budget.py", 28810, "b614028849ea7959d7f68afba8dbcb4a579143665401b0faa558dd4525af612d"),
        ("preparation_store.py", 65701, "aafda9a0aea252574d26c88e648647cc8e3782a6f30702e3ebb7be31e3423008"),
        ("native_run_store.py", 31736, "9be5d179d1e859250e9e1d4e8ce99675172b8e218d7a3bfbb8450bee2ed59898"),
        ("actor_store.py", 18127, "6c5f905cd43f9d55eaef7914f73a575dddf6752d1db4de1da8226218f693a92b"),
        ("actor_contracts.py", 6617, "5c9999fcf46f9bc2e2f6413020603101e6079fe74743bcc8f93f5acdfdd0f234"),
        ("native_launch_contracts.py", 13403, "72ae1f8637e532219a600658a561d99d393858762b0dcabc929d8ff46728f770"),
        ("native_process_driver.py", 23157, "07310c17d6ffba38ccd9c36028ebfa88c1f7292d30bf322b75176ce08ddaaa70"),
        ("native_process_worker.py", 9473, "827519c0210528f7e77a08af9f84b1ceb7903935ee1470c24cf5dbfca0a3ec47"),
        ("activity_journal.py", 53348, "21646ccab53d99fa76c53691280b24b704536103d8677f639010629cc7c9679d"),
        ("report_contracts.py", 29633, "425fa87dbcaffe82e68996c06f3cad136ebc79587c1b4f67fea2bca08a0887ea"),
        ("followup_contracts.py", 29828, "287285e76cef3928b3aea8977692366166a2d702b0aa76e84db15cbdc1ba59fd"),
        ("native_launch_store.py", 56878, "0c383ed882f248fb1bf4c2f731a6317081377ca068e80d813b77a2092d129989"),
        ("report_store.py", 29029, "35816bb7aa9793de724d24f9474192bd9bf0a469cf81a0021c90c65e027481a3"),
        ("followup_store.py", 38468, "ec6a9bd67cea0dd3f786eaeaff3a80723309369a5cc38adee2c330a115bf5c0a"),
    ),
}
STARTUP = (
    ("backend/app/services/report_gateway.py", 10386, "3009157f6f513e90d7f6a34ac973268ec5fd4bf8221549feca2e67fb9ec24b32"),
    ("backend/app/services/research_transport.py", 8544, "ac1869e6f82ad38b9a8e86566b60e7afb2697cfc0e040470fd809b16118cd644"),
    ("backend/app/services/native_metering.py", 16099, "9602fb97783b7d1349f7005e00d8e84ab4c506a89d805ac753d2d79b842c9396"),
    ("backend/app/services/durable_followup_host.py", 24260, "26450d368aedfd762af35d620e80947598d1ada4a352f2966ef0968e052f48f2"),
    ("backend/app/services/durable_report_host.py", 20469, "d11f90feb1c9733b9c7351c965b5fa029788560ca8224fdadab0dcd74baf22b6"),
    ("backend/app/services/durable_native_launch_host.py", 55878, "f2fe96033a58e6dd6141280fbb7f160878859d84fd9a9cdbc03677800ad39fa1"),
    ("backend/app/services/durable_preparation_host.py", 62648, "89afd91d939785d4c58c930036ea521f65a310eac4f0fd552c2e3ee1d38e67a1"),
    ("backend/app/services/evidence_challenge.py", 13919, "f73b91876ef355d6e7db7caf4c5802b7c4aea2509ff0983e7e635ab99c841dca"),
    ("backend/app/native_launch_api.py", 6413, "443fc5ca4f1abda9812eb1118434cb806fa6f75bc2c24afbc21245b14bfbf914"),
    ("backend/app/services/actor_operations.py", 18368, "b02a85ed40774d45be1470a39d0a511d61d986e18a6745db2591d2ff65820e83"),
    ("backend/app/services/actor_allowance.py", 8426, "be486cb409ab9b13674cf04919cf35d6448f4ef7075913088535b50b5a1b889a"),
    ("backend/app/services/actor_owner.py", 9057, "9469795af348fe9ec0f28b35b50afe17dbfdd720744ded578724fde5dc738fb7"),
    ("backend/app/services/actor_protocol.py", 5493, "cd74800886fe9ad4db964d2131205759f77ce3f1673d38ffafe4aa7395305852"),
    ("backend/app/services/actor_artifact.py", 4316, "e6fb34d75e76dc4d3fea944b530a47fd16ce8edf4d773253b2dcbe481ca06d0d"),
    ("backend/app/services/native_actor_boundary.py", 8600, "767468ed36253e8fb6981e37ba1eadf4eeb601da85a758c1be589d12ea0e70f6"),
    ("backend/app/services/native_actor_trace.py", 2482, "4c77b01370ebc29307f8a9323b0d83981b08c661e1387c8630e2231c3b4c526b"),
    ("backend/app/services/native_actor_restore.py", 12362, "5d7f025f94a8d966c9e3095c55a6baeb7ce1456c020129102280fc0c6d142974"),
    ("backend/app/services/native_actor_context.py", 7286, "39f3b34e72644d9cda36222f20539c95f14e4664c225293653fd0d3d1410852a"),
    ("backend/app/services/native_launch_facade.py", 2490, "b7a134b7fdb5116d371b34caadd9f3f9c544d04fa2340696d80b0c2709743aaf"),
    ("backend/app/services/native_launch_client.py", 13822, "543313066de37c7f9b93268a2d041f4f5416e2579f90717cd1c895f8e5ab39cc"),
    ("backend/app/services/native_simulation.py", 52369, "88fa09292cf30a97b2e58af443faf88958e776fecd7f681526243732dd92a71a"),
    ("backend/app/services/activity_channel.py", 4331, "b5e5bfe562bc8fd6b4c88cdf4c686c41ecf73161a9a63202dcf5f9fca5c01b9f"),
    ("backend/app/services/activity_report.py", 5492, "f1b255a7d00861a6b28e7287048d558d039528b8ae0bee4d7bbcff4f52d52a3e"),
    ("backend/app/services/run_activity.py", 8434, "fbdbb13e0db194bde4817c2f26fb59e98bcc8d06cb46b18c4664beee21824377"),
    ("backend/app/services/feed_policy.py", 4380, "05e78b760f14fdb34ebb50cecff889b20c3408ed58c1da35d12d342924c41e9c"),
    ("backend/app/services/connected_report_context.py", 25355, "a753643735f25cb8cfb1387b951972bed0b43c7b839d3846eda18f776d41ee2d"),
    ("backend/app/services/connected_report_tools.py", 7588, "9b3db64948d123e10d412613039caf6bff1317d04b6e7cb2713aaa665e01d005"),
    ("backend/app/services/followup_process.py", 28152, "369a4f6f599dba909c6c25fa2bcac6b714b2b3e7ba8bdad52a01abd8024079e5"),
    ("backend/app/services/native_observations_host.py", 26184, "0306988cb88fff680d44f50be7ffdca5d09b6cd49c2ad1a0a6a8a83463ddfe03"),
    ("backend/app/services/native_observations_facade.py", 3514, "149dc8d33b4340ab88a6d7b08387043e4100165f1abd27e8f8a355922eeb7837"),
    ("backend/app/services/native_reddit_checkpoint.py", 18900, "41d761553ada64f592bc05b526807960391c9139af537b0e3bff075dd604f4bd"),
    ("backend/app/services/native_twitter_restore.py", 50840, "93fc3f4a8b8b77d4e3b1020d151a2b6c378f5eb92d0af112a147d83a58577fa2"),
    ("backend/app/services/preparation_client.py", 19572, "5e88b0cd41d5d1562487c3a81102e0c8e7cd4f13c26d80b72807b2d041b901e9"),
    ("backend/app/native_observations_api.py", 5060, "969b0e2e1f0dbd62a312b3b8d9f16caf5051bb8bddfea7035d44d590df824432"),
    ("backend/scripts/native_activity.py", 30577, "f0945180a36a7a9a8ec3f1971a088aae60a0d948bf64aa8aa246dcd0277ff2c8"),
    ("backend/scripts/run_parallel_simulation.py", 54273, "0cd0e959b9f539726371aaddabb6c7bc5e8240a14bd1187ae709325ebe984eb5"),
    ("backend/scripts/simulation_action_trace.py", 16118, "62ddc35a2f4f315a1bf94b66496a92d170bef0404a66eb8254b96b2ab84242c7"),
    ("backend/app/operations_api.py", 2883, "1cc49aa0e2309835ec9426b358d09f7ad563c3a1e3ca2489c7aa24d15330f2ef"),
    ("backend/app/services/recent_operations.py", 20352, "6424b986bcd00af33e35366b421de9fd37233de73ecf063f3b789a3ba79251e4"),
    ("backend/app/services/managed_recovery.py", 5122, "bf8873adb98e10d9665e5605c8f8149ae378077f844c4e6358b65d0b3d58f0dd"),
    ("backend/run.py", 2562, "07e6dd51ac86f117ab9f84e8468c1c7b2ac694ea1cd9041a405f829753f6833c"),
    ("backend/app/services/managed_research_startup.py", 35476, "9b09b9a994198584dfbcc71ba2622a5a07414aceb96ec2f1d796ffd6b4f135f1"),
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
