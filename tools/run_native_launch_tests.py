"""Main-owned installed-package connected native-launch qualification, offline only."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.run_unit_tests import LoopbackOnlySockets, _unit_environment

CONTROLLED_TARGET = ROOT / 'backend/engine_tests/test_controlled_experiments12.py'
SIBLING_TARGET = ROOT / 'backend/engine_tests/test_experiment_siblings11.py'
FORK_TARGET = ROOT / 'services/knowledge/tests/test_fork_plans11.py'
NEW_TARGETS = (
    ROOT / 'backend/tests/test_native_launch_api.py',
    ROOT / 'backend/tests/test_durable_native_launch.py',
    ROOT / 'services/knowledge/tests/test_native_launch_store.py',
    ROOT / 'services/knowledge/tests/test_native_launch_budget.py',
    ROOT / 'services/knowledge/tests/test_actor_store.py',
    ROOT / 'services/knowledge/tests/test_temporal_connected_launch.py',
)
ENGINE_TARGET = ROOT / 'backend/engine_tests/test_connected_preparation_native_launch.py'
ENSEMBLE_TARGET = ROOT / 'backend/engine_tests/test_native_seed_ensemble.py'
REDDIT_CHECKPOINT_TARGET = ROOT / 'backend/engine_tests/test_protected_reddit_checkpoint.py'
PAIRED_CHECKPOINT_TARGET = ROOT / 'backend/engine_tests/test_protected_paired_checkpoint.py'
ENGINE_TARGETS = (ENGINE_TARGET, ENSEMBLE_TARGET, REDDIT_CHECKPOINT_TARGET, PAIRED_CHECKPOINT_TARGET)
# Each Windows job owns independent PostgreSQL and Temporal services. Check
# the entire collection before dividing it, including the two variants of
# the Twitter checkpoint test. An unassigned or renamed case fails both jobs.
_TWITTER = 'test_generated_twitter_checkpoint_and_continuation_through_protected_http'
_INHERITED = 'test_new_inherited_ready_artifacts_run_actual_both_platforms_through_pg_temporal'
ENGINE_PARTS = {
    'engine-core': frozenset({
        *((ENGINE_TARGET, f'{_INHERITED}[{label}]') for label in
          ('paired', 'twitter-interview', 'actors', 'live-twitter', 'live-reddit')),
        (PAIRED_CHECKPOINT_TARGET, 'test_protected_paired_capture_and_continuation'),
    }),
    'engine-controls': frozenset({
        (ENGINE_TARGET, _TWITTER + '[cancelled]'),
        (ENSEMBLE_TARGET, 'test_protected_seed_ensemble_settles_in_order_and_replays'),
        (ENSEMBLE_TARGET, 'test_protected_round_limit_pair_preserves_missing_member_and_shared_cap'),
    }),
    'engine-restored': frozenset({
        (ENGINE_TARGET, _TWITTER + '[completed]'),
        (REDDIT_CHECKPOINT_TARGET, 'test_protected_reddit_capture_and_fresh_continuation'),
    }),
}


def engine_membership(mode, collected):
    expected = set().union(*ENGINE_PARTS.values())
    if (len(expected) != sum(map(len, ENGINE_PARTS.values()))
            or len(collected) != len(expected) or set(collected) != expected):
        raise ValueError('native launch engine inventory mismatch')
    return [key in ENGINE_PARTS[mode] for key in collected]


UNIT_REGRESSIONS = (ROOT / 'services/knowledge/tests/test_budget.py',)
PG_REGRESSIONS = (
    ROOT / 'services/knowledge/tests/test_budget_postgres.py',
    ROOT / 'services/knowledge/tests/test_preparation_store.py',
)
HOSTED_COUNTS = {
    'test_actor_store.py': 9,
    'test_native_launch_store.py': 9,
    'test_native_launch_budget.py': 2,
    'test_temporal_connected_launch.py': 2,
}
MARKERS = ('postgres: disposable PostgreSQL integration\n'
           'native_launch_temporal: actual connected Temporal native launch\n'
           'native_launch_engine: actual generated-preparation owned OASIS native launch\n'
           'preparation_temporal: actual Temporal preparation integration')


def child(mode: str) -> int:
    guard = LoopbackOnlySockets()
    guard.install()
    try:
        installed = Path(sys.prefix).resolve()
        for package in ('nexaweave_execution', 'nexaweave_storage', 'nexaweave_knowledge'):
            spec = importlib.util.find_spec(package)
            if (spec is None or spec.origin is None
                    or not Path(spec.origin).resolve().is_relative_to(installed)
                    or 'site-packages' not in Path(spec.origin).parts):
                print('native_launch_installed_package_required', file=sys.stderr)
                return 1
        import pytest

        class Qualification:
            collected = 0
            passed = 0
            skipped = 0
            node_paths = {}
            passed_nodes = set()
            verified_inventory = False

            @pytest.hookimpl(trylast=True)
            def pytest_collection_modifyitems(self, config, items):
                if mode not in ENGINE_PARTS:
                    return
                keys = [(Path(item.path).resolve(), item.name) for item in items]
                try:
                    membership = engine_membership(mode, keys)
                except ValueError as exc:
                    raise pytest.UsageError(str(exc)) from None
                selected, other = [], []
                for item, belongs in zip(items, membership, strict=True):
                    (selected if belongs else other).append(item)
                config.hook.pytest_deselected(items=other)
                items[:] = selected
                self.verified_inventory = True

            def pytest_collection_finish(self, session):
                self.collected = len(session.items)
                self.node_paths = {item.nodeid: Path(item.path).name for item in session.items}

            def pytest_runtest_logstart(self, nodeid, location):
                if mode in ENGINE_PARTS:
                    print('native_launch_start', mode, nodeid, flush=True)

            def pytest_runtest_logreport(self, report):
                if mode in ENGINE_PARTS and report.when == 'call':
                    print('native_launch_end', mode, report.nodeid, report.outcome,
                          round(report.duration, 3), flush=True)
                if report.skipped:
                    self.skipped += 1
                if report.when == 'call' and report.passed:
                    self.passed += 1
                    self.passed_nodes.add(report.nodeid)
                    name = self.node_paths.get(report.nodeid)
                    if name in self.targets:
                        self.targets[name] += 1

        if mode == 'fixture':
            targets = (NEW_TARGETS[1], NEW_TARGETS[3])
            selection = 'spawn_gate_module_import_is_lightweight or gate_failure_diagnostics_do_not_refresh_authority_or_leak_exception_text'
            required = ('test_durable_native_launch.py', 'test_native_launch_budget.py')
        elif mode == 'temporal':
            targets = (NEW_TARGETS[-1],)
            selection = 'native_launch_temporal'
            required = ('test_temporal_connected_launch.py',)
        elif mode in ('siblings', 'controlled'):
            target = SIBLING_TARGET if mode == 'siblings' else CONTROLLED_TARGET
            targets = (target,)
            selection = 'native_launch_engine'
            required = (target.name,)
        elif mode == 'paired-recovery':
            targets = (PAIRED_CHECKPOINT_TARGET,)
            selection = 'native_launch_engine'
            required = (PAIRED_CHECKPOINT_TARGET.name,)
        elif mode == 'engine' or mode in ENGINE_PARTS:
            targets = ENGINE_TARGETS
            selection = 'native_launch_engine'
            required = (tuple(path.name for path in targets) if mode == 'engine'
                        else {path.name for path, _ in ENGINE_PARTS[mode]})
        elif mode in ('integration', 'hosted-integration'):
            targets = NEW_TARGETS + (PG_REGRESSIONS if mode == 'integration' else ())
            selection = '(postgres or native_launch_temporal) and not native_launch_engine'
            required = ('test_actor_store.py', 'test_native_launch_store.py', 'test_native_launch_budget.py',
                        'test_temporal_connected_launch.py')
        else:
            targets = NEW_TARGETS + UNIT_REGRESSIONS + (FORK_TARGET,)
            selection = 'not postgres and not native_launch_temporal and not native_launch_engine'
            required = (FORK_TARGET.name, 'test_native_launch_api.py', 'test_durable_native_launch.py',
                        'test_native_launch_budget.py')
        if not all(path.is_file() for path in targets):
            print('native_launch_fixture_missing', file=sys.stderr)
            return 1
        # Count the selected files directly so a new mode cannot silently
        # omit its own target from the result ledger.
        proof = Qualification()
        proof.targets = {path.name: 0 for path in targets}
        if len(proof.targets) != len(targets) or not set(required) <= proof.targets.keys():
            print('native_launch_fixture_inventory_mismatch', file=sys.stderr)
            return 1
        result = int(pytest.main([
            '-q', '--rootdir', str(ROOT), '-p', 'pytest_asyncio.plugin',
            '-o', 'asyncio_default_fixture_loop_scope=function', '-o', 'markers=' + MARKERS,
            '-k' if mode == 'fixture' else '-m', selection, *map(str, targets),
        ], plugins=[proof]))
        complete = proof.collected > 0 and proof.skipped == 0 and all(proof.targets[n] > 0 for n in required)
        if mode in ('siblings', 'controlled'):
            complete = complete and result == 0 and proof.passed == proof.collected == 6
        if mode == 'paired-recovery':
            complete = complete and result == 0 and proof.passed == proof.collected == 1
        if mode in ENGINE_PARTS:
            expected = ENGINE_PARTS[mode]
            passed = {(proof.node_paths[node], node.rsplit('::', 1)[-1]) for node in proof.passed_nodes}
            complete = (complete and proof.verified_inventory and result == 0
                        and proof.collected == proof.passed == len(expected)
                        and proof.passed_nodes == proof.node_paths.keys()
                        and passed == {(path.name, name) for path, name in expected})
            print('native_launch_engine_members', mode, json.dumps(sorted(passed)))
        if mode == 'hosted-integration':
            complete = (complete and result == 0
                        and proof.collected == proof.passed == sum(HOSTED_COUNTS.values())
                        and proof.passed_nodes == proof.node_paths.keys()
                        and len(proof.passed_nodes) == proof.collected
                        and all(proof.targets[name] == count for name, count in HOSTED_COUNTS.items()))
        print(json.dumps(dict(native_launch_mode=mode, collected=proof.collected, passed=proof.passed,
                              skipped=proof.skipped, targets=proof.targets, complete=complete), sort_keys=True))
        if not complete:
            print('native_launch_qualification_incomplete', file=sys.stderr)
            result = 1
        if guard.blocked_attempts:
            print('native_launch_non_loopback_attempt_blocked', file=sys.stderr)
            result = 1
        return result
    finally:
        guard.restore()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    for mode in ('unit', 'fixture', 'integration', 'temporal', 'engine', 'paired-recovery', 'siblings', 'controlled', *ENGINE_PARTS):
        group.add_argument('--' + mode, dest='mode', action='store_const', const=mode)
    group.add_argument('--hosted-integration', dest='mode', action='store_const',
                       const='hosted-integration', help=argparse.SUPPRESS)
    parser.add_argument('--child', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    mode = args.mode
    if args.child:
        return child(mode)
    if mode == 'hosted-integration' and (os.name != 'nt' or os.environ.get('GITHUB_ACTIONS') != 'true'
            or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'
            or Path(sys.executable).absolute() != (ROOT / 'backend/.venv/Scripts/python.exe').absolute()):
        parser.error('locked hosted Windows CI required for launch-only qualification')
    if mode not in ('unit', 'fixture'):
        password = os.environ.get('PROJECT_STORE_TEST_PASSWORD')
        if not password or os.environ.get('TEMPORAL_TEST_ADDRESS') != '127.0.0.1:17233':
            parser.error('explicit approved disposable PostgreSQL/Temporal fixture required')
    spec = importlib.util.spec_from_file_location('_native_launch_owned', ROOT / 'backend/app/utils/owned_process.py')
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    directory = tempfile.TemporaryDirectory(prefix='nexaweave-native-launch-')
    owner = helper.OwnedProcess()
    owner.bind_private_directory(directory)
    try:
        env = _unit_environment(Path(directory.name))
        env['PYTHONPATH'] = os.pathsep.join((str(ROOT), str(ROOT / 'backend'),
            str(ROOT / 'backend/tests'), str(ROOT / 'backend/engine_tests'),
            str(ROOT / 'services/knowledge/tests')))
        env.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1',
                   DO_NOT_TRACK='1', NEXAWEAVE_NATIVE_TEST_OFFLINE='1')
        if mode in ('siblings', 'controlled'):
            if not os.environ.get('KNOWLEDGE_TEST_PASSWORD') or os.environ.get('KNOWLEDGE_INTEGRATION') != '1':
                parser.error('explicit disposable Neo4j fixture required')
            env.update(KNOWLEDGE_INTEGRATION='1', KNOWLEDGE_TEST_PASSWORD=os.environ['KNOWLEDGE_TEST_PASSWORD'],
                       KNOWLEDGE_NEO4J_URI='bolt://127.0.0.1:17687', KNOWLEDGE_NEO4J_USER='neo4j')
            if mode == 'controlled' and os.environ.get('NEXAWEAVE_CONTROLLED_BROWSER') == '1':
                build = ROOT / 'frontend' / 'dist'
                if not (build / 'index.html').is_file() or build.resolve() != build:
                    parser.error('build the local Workbench before the controlled browser case')
                env.update(NEXAWEAVE_CONTROLLED_BROWSER='1', NEXAWEAVE_EXPERIMENT_BUILD=str(build))
                browser = os.environ.get('NEXAWEAVE_EXPERIMENT_CHROMIUM')
                if browser:
                    if not Path(browser).is_absolute() or not Path(browser).is_file():
                        parser.error('expected the absolute path to Chromium')
                    env['NEXAWEAVE_EXPERIMENT_CHROMIUM'] = browser
        if mode not in ('unit', 'fixture'):
            from psycopg.conninfo import make_conninfo
            env.update(PROJECT_STORE_POSTGRES_INTEGRATION='1', KNOWLEDGE_POSTGRES_INTEGRATION='1',
                       TEMPORAL_EXECUTION_INTEGRATION='1', TEMPORAL_TEST_ADDRESS='127.0.0.1:17233')
            dsn = make_conninfo(host='127.0.0.1', port=15432, dbname='mirofish_operations_test',
                               user='mirofish_fixture', password=password, connect_timeout=5)
            env['PROJECT_STORE_POSTGRES_TEST_DSN'] = dsn
            env['KNOWLEDGE_POSTGRES_TEST_DSN'] = dsn
        process = owner.start(subprocess.Popen,
            [sys.executable, str(Path(__file__).resolve()), '--child', '--' + mode],
            cwd=directory.name, env=env, stdin=subprocess.DEVNULL, shell=False, close_fds=True,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            # The separate sibling target runs six complete capture/control/fork journeys.
            return process.wait(timeout=180 if mode in ('unit', 'fixture') else 6 * 600 if mode in ('siblings', 'controlled') else 600)
        except subprocess.TimeoutExpired:
            print('native_launch_qualification_timeout', file=sys.stderr)
            return 1
    finally:
        owner.stop([])
        assert owner.closed and (os.name != 'nt' or owner.tree_empty)
        owner.cleanup_private_directory(directory)
        print('native_launch_owned_tree_private_cwd_closed', flush=True)


if __name__ == '__main__':
    raise SystemExit(main())
