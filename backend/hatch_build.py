"""Package the shared locale catalog with release artifacts."""
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class CustomBuildHook(BuildHookInterface):
    def initialize(self, version, build_data):
        if self.target_name not in {"wheel", "sdist"} or version == "editable":
            return

        root = Path(self.root)
        embedded = root / "app" / "locales"
        catalog = embedded if embedded.is_dir() else root.parent / "locales"
        files = sorted(path for path in catalog.glob("*.json") if path.is_file())
        if not {"languages.json", "en.json", "zh.json", "ms.json"}.issubset(path.name for path in files):
            raise ValueError("Incomplete shared locale catalog")

        # An extracted sdist already has these files under the package or source tree.
        if catalog != embedded:
            build_data["force_include"].update(
                {str(path): f"app/locales/{path.name}" for path in files}
            )
