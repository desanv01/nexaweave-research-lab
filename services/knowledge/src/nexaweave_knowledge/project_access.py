"""Read an operator-provisioned slot. The browser cannot supply a principal or scope."""

from __future__ import annotations

import hashlib
import json
from contextlib import nullcontext
from datetime import timezone

from nexaweave_knowledge.bindings import ScopeBindingStore
from nexaweave_knowledge.operations import NotFound, Conflict, Tombstoned
from nexaweave_knowledge.read_runtime import ReadSettings


def _snapshot(display, graph, created):
    stamp = created.astimezone(timezone.utc).isoformat()
    return dict(project_id=display, name=graph, status="created", created_at=stamp,
                updated_at=stamp, files=[], total_text_length=0, ontology=None,
                analysis_summary=None, graph_id=graph, graph_build_task_id=None,
                zep_batch_id=None, zep_batch_operation_id=None, simulation_requirement=None,
                chunk_size=500, chunk_overlap=50, error=None)


def resolve(settings, mode, initialize=None):
    """Recheck the immutable grant, including its incarnation, under a short lock."""
    owner, graph, scope = settings.principal, settings.display_graph_id, settings.scope
    research = mode == "research_local"
    if not research and (mode != "graphiti_readonly" or initialize is not None):
        return "source_denied"
    try:
        with settings.connection() as conn:
            conn.execute("SET LOCAL statement_timeout = '5s'")
            conn.execute("SET LOCAL lock_timeout = '2s'")
            binding = ScopeBindingStore(settings.connection).resolve_for_write(conn, owner, graph, scope)
            identity = [mode, owner, graph, scope.group_id, binding.created_at.astimezone(timezone.utc).isoformat()]
            revision = hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
            empty = False
            if research:
                # A binding may predate the project. Never repair a missing binding
                # from a project row, or create one from an untrusted request.
                row = conn.execute(
                    "SELECT principal, workspace_id FROM mf_app.projects WHERE project_id=%s FOR SHARE",
                    (scope.project_id,)).fetchone()
                if row is not None and row != (owner, scope.workspace_id):
                    return "source_denied"
                empty = row is None
                if empty and (scope.layer.value != "source" or scope.branch_id or scope.run_id):
                    return "source_denied"
                if initialize is not None:
                    if initialize != revision:
                        return "conflict"
                    from nexaweave_storage import ProjectStore
                    from nexaweave_storage.store import Conflict as ProjectConflict
                    display = "proj_" + scope.project_id.hex
                    try:
                        # Same transaction, including the grant lock. A duplicate
                        # has to match the exact immutable revision-one receipt.
                        ProjectStore(lambda: nullcontext(conn)).create(
                            owner, scope.workspace_id, scope.project_id, display,
                            _snapshot(display, graph, binding.created_at))
                    except ProjectConflict:
                        return "conflict"
                    empty = False
            return dict(graph_id=graph, project_id=str(scope.project_id), mode=mode,
                        revision=revision, can_initialize=empty)
    except (NotFound, Conflict, Tombstoned):
        return "source_denied"


def main():
    """Private pipe fallback for the split-interpreter installation."""
    import sys
    from types import SimpleNamespace
    from nexaweave_knowledge.source_library import SourceSettings
    from nexaweave_knowledge.stdio import _read_exact
    stream = sys.stdin.buffer
    size = int.from_bytes(_read_exact(stream, 4), "big")
    if not 0 < size <= 256:
        raise ValueError
    request = json.loads(_read_exact(stream, size))
    if stream.read(1) or set(request) != {"mode", "initialize"}:
        raise ValueError
    source = SourceSettings.from_environment()
    settings = SimpleNamespace(principal=source.principal, display_graph_id=source.display_graph_id,
                               scope=source.scope, connection=source.connect)
    result = resolve(settings, **request)
    raw = json.dumps(dict(result=result), allow_nan=False).encode()
    sys.stdout.buffer.write(len(raw).to_bytes(4, "big") + raw)
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
