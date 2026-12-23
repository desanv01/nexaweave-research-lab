"""Exercise irreversible script startup guards in fresh interpreters only."""
from pathlib import Path
import subprocess
import sys

import pytest


BACKEND = Path(__file__).resolve().parents[1]


def _isolated(body, *args):
    script = """
import importlib, os, runpy, sys, types
from pathlib import Path
backend = Path(sys.argv[1])
policy = backend / 'app/services/managed_imports.py'
os.environ.update(PYTHON_DOTENV_DISABLED='1', FLASK_SKIP_DOTENV='1')

def assert_restricted():
    for name in ('nltk', 'transformers', 'unstructured', 'pytest', 'pipreqs'):
        try:
            importlib.import_module(name)
        except ModuleNotFoundError as error:
            assert error.name == name and 'Outside managed execution profile' in str(error)
        else:
            raise AssertionError(name)
""" + body
    subprocess.run([sys.executable, "-IB", "-c", script, str(BACKEND), *args],
                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, check=True, timeout=20)


@pytest.mark.parametrize("entry", ["__main__", "__mp_main__"])
def test_managed_script_guards_before_application_or_overlay(entry):
    _isolated("""
entry = sys.argv[2]
sys.argv = [str(backend / 'run.py'), '--managed-research-local']
class ReachedApp(Exception):
    pass
class StopAtApp:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'app':
            assert_restricted()
            raise ReachedApp
        if fullname == 'nexaweave_execution':
            raise AssertionError('unverified overlay imported')
sys.meta_path.insert(0, StopAtApp())
try:
    runpy.run_path(sys.argv[0], run_name=entry)
except ReachedApp:
    pass
else:
    raise AssertionError('unexpected launcher path')
""", entry)


def test_parser_restricts_imports_without_flask_or_installed_overlay(tmp_path):
    source = tmp_path / "source.txt"
    source.write_text("Research notes", encoding="utf-8")
    _isolated("""
worker = runpy.run_path(str(backend / 'app/utils/parser_worker.py'))
parser = worker['_load_file_parser']()
assert_restricted()
assert parser.FileParser.extract_text(sys.argv[2]) == 'Research notes'
assert not {'app', 'dotenv', 'flask', 'nexaweave_execution'} & sys.modules.keys()
""", str(source))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows binary protocol")
def test_report_refuses_contamination_before_loading_application():
    _isolated("""
sys.argv = [str(backend / 'app/services/report_windows_child.py')]
sys.modules['nltk.tokenize'] = types.ModuleType('nltk.tokenize')
try:
    runpy.run_path(sys.argv[0], run_name='__main__')
except RuntimeError as error:
    assert 'Incompatible preloaded managed dependencies' in str(error)
    assert 'app' not in sys.modules
else:
    raise AssertionError('contaminated report process admitted')
""")


def test_bootstrap_and_verified_overlay_agree():
    _isolated("""
guard = runpy.run_path(str(policy))
guard['install']()
size = len(sys.meta_path)
guard['install']()
assert len(sys.meta_path) == size
sys.path.insert(0, str(backend.parent / 'services/knowledge/src'))
from nexaweave_execution import native_isolation as native
assert guard['_ROOTS'] == native._UNUSED | native._TOOLING
for name in ('PIL.Image', 'PIL.ImageFile', 'oasis', 'camel', 'torch',
             'fitz', 'pymupdf', 'charset_normalizer'):
    assert sys.meta_path[0].find_spec(name) is None
for name in ('PIL.PngImagePlugin', 'unstructured.partition', 'transformers.models'):
    try:
        sys.meta_path[0].find_spec(name)
    except ModuleNotFoundError as error:
        assert error.name == name
    else:
        raise AssertionError(name)
""")
