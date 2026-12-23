"""Import boundaries for trusted Python code in the managed backend and its owned workers.

The knowledge interpreter has its own dependencies. Never install this policy there.
The child is disposable. No in-process teardown or profile switching is supported.
"""
from __future__ import annotations

import os
import sys

_UNUSED = frozenset({
    "nltk", "sentence_transformers", "transformers", "torchvision",
    "unstructured", "unstructured_client", "test_unstructured",
})
_TOOLING = frozenset({"pytest", "_pytest", "pytest_asyncio", "pipreqs"})


class _ImportBoundary:
    def __init__(self, roots):
        self.roots = roots

    def excluded(self, name):
        return (name.partition(".")[0] in self.roots
                or name.startswith("PIL.") and name.endswith("ImagePlugin"))

    def find_spec(self, fullname, path=None, target=None):
        if self.excluded(fullname):
            raise ModuleNotFoundError("Outside native execution profile", name=fullname)
        return None


def restrict_imports(*, managed_host: bool) -> None:
    """Keep the pinned Torch and Pillow types, exclude optional parsers and models.

    The verified managed host additionally excludes test tooling before it
    accepts work. A standalone test harness
    can already own pytest when exercising the same native worker.
    """
    boundary = _ImportBoundary(_UNUSED | _TOOLING if managed_host else _UNUSED)
    if any(boundary.excluded(name) and module is not None
           for name, module in tuple(sys.modules.items())):
        raise RuntimeError("Incompatible preloaded native dependencies")
    sys.dont_write_bytecode = True
    if not any(type(finder) is _ImportBoundary and finder.roots >= boundary.roots
               for finder in sys.meta_path):
        sys.meta_path.insert(0, boundary)


def restrict_worker() -> None:
    """Recheck spawned children before work, including alternate host launchers.

    Spawn restores the parent's argv. A standalone test harness may have
    imported its own tooling before the worker target runs.
    """
    restrict_imports(managed_host=sys.argv[1:] == ["--managed-research-local"])


def restrict_engine() -> None:
    """Apply the worker policy before validation or any engine imports."""
    restrict_worker()
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                      HF_DATASETS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
                      DO_NOT_TRACK="1", PYTHON_DOTENV_DISABLED="1")
