"""Separate the isolated grant reads from domain workers in HTTP integration proofs."""

import os
from pathlib import Path
import subprocess


class GrantProcesses:
    def __init__(self):
        self.script = Path(os.environ["KNOWLEDGE_BOOTSTRAP_SCRIPT"]).with_name("project_access.py")
        self.python = Path(os.environ["KNOWLEDGE_PYTHON"])
        self.pending = set()
        self.failed = False
        self.completed = 0

    def observe(self, frame, event):
        if event != "return":
            return False
        name = frame.f_code.co_name
        module = frame.f_globals.get("__name__")
        local = frame.f_locals
        if module == "subprocess" and name == "__init__":
            child = local.get("self")
            args = local.get("args")
            if (not isinstance(child, subprocess.Popen) or not isinstance(args, list)
                    or len(args) != 5 or Path(args[4]) != self.script):
                return False
            env = local.get("env") or {}
            required = {"KNOWLEDGE_PRINCIPAL", "KNOWLEDGE_DISPLAY_GRAPH_ID", "KNOWLEDGE_BOUND_SCOPE_JSON",
                        "KNOWLEDGE_PG_HOST", "KNOWLEDGE_PG_PORT", "KNOWLEDGE_PG_DATABASE",
                        "KNOWLEDGE_PG_USER", "KNOWLEDGE_PG_PASSWORD"}
            allowed = required | {"HOME", "TMPDIR", "TMP", "TEMP", "GRAPHITI_TELEMETRY_ENABLED",
                                  "PYTHONNOUSERSITE", "PATH", "LANG", "SystemRoot", "WINDIR", "USERPROFILE"}
            if not (Path(args[0]) == self.python and args[1:4] == ["-I", "-u", "-B"]
                    and "site-packages" in self.script.parts and required <= env.keys() <= allowed
                    and local["stdin"] == local["stdout"] == subprocess.PIPE
                    and local["stderr"] == subprocess.DEVNULL and not local["shell"]):
                self.failed = True
            self.pending.add(child)
            return True
        if module == "app.services.knowledge_transport" and name == "_stop_owned":
            owner = local["owner"]
            child = owner.process
            if child not in self.pending:
                return False
            if not (owner.closed and (os.name != "nt" or (owner.tree_empty and owner.job is None))
                    and child.poll() == 0 and child.stdin.closed and child.stdout.closed
                    and all(not thread.is_alive() for thread in local["threads"])):
                self.failed = True
            self.pending.remove(child)
            self.completed += 1
            return True
        return False

    def verify(self):
        assert not self.pending and not self.failed, "invalid grant worker launch or cleanup"
