"""Early import policy for the managed backend and its disposable scripts.

This file must work before importing app or authenticating the execution
overlay. The isolated parser can also be installed without that overlay.
Keep the exclusions in sync with nexaweave_execution.native_isolation.
"""
import sys


_ROOTS = frozenset({
    "nltk", "sentence_transformers", "transformers", "torchvision",
    "unstructured", "unstructured_client", "test_unstructured",
    "pytest", "_pytest", "pytest_asyncio", "pipreqs",
})


def _excluded(name):
    return (name.partition(".")[0] in _ROOTS
            or name.startswith("PIL.") and name.endswith("ImagePlugin"))


class _ManagedImports:
    def find_spec(self, fullname, path=None, target=None):
        if _excluded(fullname):
            raise ModuleNotFoundError("Outside managed execution profile", name=fullname)
        return None


def install():
    # Python returns cached imports without consulting meta_path.
    if any(module is not None and _excluded(name)
           for name, module in tuple(sys.modules.items())):
        raise RuntimeError("Incompatible preloaded managed dependencies")
    sys.dont_write_bytecode = True
    if not any(type(finder) is _ManagedImports for finder in sys.meta_path):
        sys.meta_path.insert(0, _ManagedImports())
