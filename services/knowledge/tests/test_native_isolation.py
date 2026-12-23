"""Run irreversible worker restrictions in disposable interpreters only."""
import subprocess
import sys
from pathlib import Path

import pytest


def _isolated(body):
    src = Path(__file__).resolve().parents[1] / "src"
    script = (
        "import sys, os, types, socket, importlib\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "from nexaweave_execution.native_isolation import restrict_engine, restrict_imports, restrict_worker\n"
        + body
    )
    subprocess.run([sys.executable, "-IB", "-c", script, str(src)],
                   check=True, timeout=30)


def test_managed_execution_rejects_unused_packages_and_keeps_engine_types():
    _isolated("""
restrict_imports(managed_host=True)
size = len(sys.meta_path)
restrict_engine()
assert len(sys.meta_path) == size
assert os.environ['HF_HUB_OFFLINE'] == os.environ['TRANSFORMERS_OFFLINE'] == '1'
for name in ('oasis', 'camel', 'PIL.Image', 'torch'):
    assert sys.meta_path[0].find_spec(name) is None
for name in ('pytest', '_pytest', 'pytest_asyncio', 'sentence_transformers',
             'transformers', 'nltk', 'unstructured', 'unstructured_client',
             'PIL.PngImagePlugin', 'torchvision'):
    try:
        sys.meta_path[0].find_spec(name)
    except ModuleNotFoundError as error:
        assert error.name == name
    else:
        raise AssertionError(name)
""")


@pytest.mark.parametrize("target", ["restrict_worker", "restrict_engine"])
def test_spawned_managed_target_rechecks_tooling_before_work(target):
    _isolated(f"""
sys.argv = ['run.py', '--managed-research-local']
sys.modules['_pytest.config'] = types.ModuleType('_pytest.config')
try:
    {target}()
except RuntimeError:
    pass
else:
    raise AssertionError('spawn target admitted preloaded tooling')
""")


def test_standalone_spawn_accepts_its_harness_but_excludes_optional_models():
    _isolated("""
sys.argv = ['standalone_test.py']
sys.modules['pytest'] = types.ModuleType('pytest')
restrict_worker()
assert sys.meta_path[0].find_spec('pytest') is None
try:
    importlib.import_module('transformers')
except ModuleNotFoundError as error:
    assert error.name == 'transformers' and 'Outside native execution profile' in str(error)
else:
    raise AssertionError('optional model imported')
""")


@pytest.mark.parametrize("name", ["unstructured.partition", "PIL.JpegImagePlugin", "pytest"])
def test_preloaded_modules_cannot_bypass_managed_startup(name):
    _isolated(f"""
sys.modules[{name!r}] = types.ModuleType({name!r})
try:
    restrict_imports(managed_host=True)
except RuntimeError:
    pass
else:
    raise AssertionError("contaminated process admitted")
""")


def test_worker_denies_external_transport_before_resolution_or_connection():
    _isolated("""
from nexaweave_execution.native_process_worker import _deny_external_sockets
seen = []
socket.getaddrinfo = lambda *args, **kwargs: seen.append(args[0])
socket.socket.connect = lambda s, addr: seen.append(addr[0])
_deny_external_sockets()
with socket.socket() as s:
    s.connect(('127.0.0.1', 1))
    socket.getaddrinfo('::1', 1)
    for attempt in (lambda: s.connect(('192.0.2.1', 1)),
                    lambda: socket.getaddrinfo('example.invalid', 1)):
        try:
            attempt()
        except OSError:
            pass
        else:
            raise AssertionError("non-loopback transport permitted")
assert seen == ['127.0.0.1', '::1']
""")
