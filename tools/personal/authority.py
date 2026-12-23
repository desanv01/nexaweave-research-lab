"""One currently writable personal installation per project and Windows user."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
from uuid import UUID

from .recovery import clean, exclusive, private, record, require


def binding(folder):
    raw = json.loads(clean(folder / "data/binding.json").read_bytes())
    return UUID(raw["project"]).hex


@contextmanager
def writer(root, folder, *, activate=False, recovery_pin=None):
    """Hold across worker lifetime or pointer change. A restored root fences its predecessor."""
    directory = clean(Path(os.environ["LOCALAPPDATA"]) / "NexaWeave-owners")
    if not directory.exists():
        private(directory)
    account = clean(directory / binding(folder))
    if not account.exists():
        private(account)
    with exclusive(account):
        path = clean(account / "writer.json")
        if path.exists():
            data = json.loads(path.read_bytes())
            require(data["root"] == str(root) or
                    (activate and recovery_pin and recovery_pin == data.get("latest")), "stale_project")
        else:
            # New project or a separately confirmed disaster restore on a fresh host.
            require(activate, "missing_authority")
            data = {"root": str(root), "latest": None}
        if activate:
            # Fence the former writer *before* the activation pointer becomes
            # visible. A power loss leaves the verified stage resumable by this
            # root, never two live authorities.
            data = {"root": str(root), "latest": None}
            record(path, data)
        yield data
        if not activate:
            record(path, data)


def invalidate(folder):
    # Called only by the lease holder. A crash after this write must not revive
    # a pre-launch allowance, even if the session never reported a new spend.
    path = clean(Path(os.environ["LOCALAPPDATA"]) / "NexaWeave-owners" / binding(folder) / "writer.json")
    data = json.loads(path.read_bytes())
    record(path, {**data, "latest": None})
