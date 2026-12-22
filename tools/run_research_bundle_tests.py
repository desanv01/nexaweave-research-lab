"""Main-owned portable retained-source artifact qualification."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.run_unit_tests import LoopbackOnlySockets, _unit_environment


COLD_READY_FILE = 'test_portable_ready_publication_postgres.py'
COLD_READY_TEST = 'test_restored_ready_retains_cold_authority_and_fences_replay'


def child(integration, *, cold_ready=False):
    import pytest
    targets = ['test_research_bundle.py', 'test_portable_ready_bundle.py', 'test_portable_ready_material.py',
               'test_portable_ready_projection.py', 'test_portable_ready_graph_transfer.py']
    if cold_ready:
        targets = [COLD_READY_FILE]
    elif integration:
        targets.extend(['test_research_bundle_postgres.py', 'test_portable_documents.py',
                        'test_portable_legacy.py'])
    test_dir = ROOT / 'services/knowledge/tests'
    selection = [str(test_dir / name) for name in targets]
    if cold_ready:
        selection = [f'{selection[0]}::{COLD_READY_TEST}']
    guard = LoopbackOnlySockets()
    guard.install()
    class Results:
        passed = {name: 0 for name in targets}
        unexpected_skips = 0
        def pytest_runtest_logreport(self, report):
            if report.skipped and not (
                os.name == 'nt' and 'test_link_input_and_ancestor_denied' in report.nodeid
                and 'symlink creation unavailable' in str(report.longrepr)
            ):
                self.unexpected_skips += 1
            if report.when == 'call' and report.passed:
                for name in targets:
                    if name + '::' in report.nodeid:
                        self.passed[name] += 1
    results = Results()
    try:
        status = int(pytest.main(['-v' if cold_ready else '-q', '-p', 'pytest_asyncio.plugin',
            '-o', 'markers=postgres: guarded PostgreSQL integration', *selection], plugins=[results]))
    finally:
        guard.restore()
    if guard.blocked_attempts or results.unexpected_skips or not all(results.passed.values()):
        print('research_bundle_qualification_incomplete', file=sys.stderr)
        return 1
    if cold_ready and results.passed[COLD_READY_FILE] != 1:
        print('cold_ready_authority_qualification_incomplete', file=sys.stderr)
        return 1
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--integration', action='store_true')
    parser.add_argument('--child', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--cold-ready-child', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.cold_ready_child:
        if not args.integration or args.child or not sys.flags.isolated:
            parser.error('cold READY authority requires the isolated installed fixture')
        return child(True, cold_ready=True)
    if args.child:
        return child(args.integration)
    with tempfile.TemporaryDirectory(prefix='nexaweave-research-bundle-') as directory:
        env = _unit_environment(Path(directory))
        env['PYTHONPATH'] = os.pathsep.join([str(ROOT), str(ROOT / 'services/knowledge/src'),
                                           str(ROOT / 'services/knowledge/tests')])
        env['GRAPHITI_TELEMETRY_ENABLED'] = 'false'
        if args.integration:
            from psycopg.conninfo import make_conninfo
            password = os.environ.get('PROJECT_STORE_TEST_PASSWORD')
            if not password:
                parser.error('approved disposable fixture password required')
            installed = subprocess.run([sys.executable, '-I', '-c',
                "from pathlib import Path; import nexaweave_storage.research_bundle_cli as m; "
                "import nexaweave_execution.preparation_store as authority; "
                "assert all('site-packages' in Path(module.__file__).resolve().parts for module in (m, authority))"],
                env=env, cwd=directory, capture_output=True, timeout=30, check=False)
            if installed.returncode or installed.stderr:
                parser.error('non-editable installed candidate storage package required')
            env['PROJECT_STORE_POSTGRES_INTEGRATION'] = '1'
            env['PROJECT_STORE_POSTGRES_TEST_DSN'] = make_conninfo(host='127.0.0.1', port=15432,
                dbname='mirofish_operations_test', user='mirofish_fixture', password=password, connect_timeout=5)
        command = [sys.executable, str(Path(__file__).resolve()), '--child']
        if args.integration:
            command.append('--integration')
        try:
            status = subprocess.run(command, env=env, cwd=directory, timeout=300, check=False).returncode
            if status or not args.integration:
                return status
            ready_command = [sys.executable, '-I', str(Path(__file__).resolve()),
                             '--integration', '--cold-ready-child']
            return subprocess.run(ready_command, env=env, cwd=directory, timeout=90, check=False).returncode
        except subprocess.TimeoutExpired:
            print('research_bundle_qualification_timeout', file=sys.stderr)
            return 1


if __name__ == '__main__':
    raise SystemExit(main())
