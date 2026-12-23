"""Loopback capability service. Trusted configuration belongs to the service identity."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import time
from uuid import UUID

from .graph_channel import endpoint_port, serve
from .native_observation_event_bootstrap import _object, _sha
from .project_access import resolve
from .read_runtime import ReadSettings, dispatcher

_ACTIVITY = {"activity", "activity_verify_complete", "activity_proof"}
_ALLOWED = {
    "read": {"page", "evidence"},
    "observe": {"observe", "verify_observation", "read_observation"} | _ACTIVITY,
    "verify": {"verify_graph"},
    "ingest": {"execute"},
}


def _require(valid):
    if not valid:
        raise ValueError("operation denied")


def _activity(settings, command, op):
    from nexaweave_execution.activity_journal import ActivityJournal
    from nexaweave_execution.native_launch_store import NativeLaunchStore
    from neo4j import GraphDatabase

    fields = {"run_id", "launch_sha256", "runtime_sha256"}
    if op == "activity_proof":
        fields.add("seq")
        _require(type(command.get("seq")) is int and 1 <= command["seq"] < 2**31)
    _require(op in _ACTIVITY and set(command) == fields)
    run = UUID(command["run_id"])
    _require(str(run) == command["run_id"])
    runtime = _sha(os.environ["NEXAWEAVE_OBSERVATION_RUNTIME_SHA256"])
    _require(runtime == command["runtime_sha256"])
    root = Path(os.environ["NEXAWEAVE_OBSERVATION_ARTIFACT_ROOT"])
    _require(root.is_absolute() and root.is_dir() and root.resolve(strict=True) == root)
    scope = settings.scope.model_dump(mode="json")
    row = NativeLaunchStore(settings.connection).get(
        settings.principal, run, _sha(command["launch_sha256"]))
    identity = row.frozen["identity"]
    _require(row.dispatch_claimed and row.request.runtime_sha256 == runtime
             and identity["scope"] == scope and identity["display_graph_id"] == settings.display_graph_id)
    journal = ActivityJournal(settings.connection, root=root)
    if op == "activity":
        _require(run in journal.pending_runs(settings.principal, scope=scope))
    else:
        _require(row.state == "completed" and row.receipt is not None and not row.cancel_requested
                 and row.budget_attempt_id is not None and row.workflow is not None)
    deadline = time.monotonic() + 12

    def active():
        # The journal rechecks the binding under locks in its own transaction.
        _require(time.monotonic() < deadline)

    with GraphDatabase.driver(settings.neo4j_uri, auth=(settings.neo4j_user, settings.neo4j_password),
                              connection_timeout=3, connection_acquisition_timeout=5,
                              max_transaction_retry_time=0) as driver:
        if op == "activity":
            count = journal.project(row.request, scope, driver, limit=16, authorize=active)
            _require(type(count) is int and 0 <= count <= 16)
            return str(count).encode("ascii")

        # A report read must never drain the outbox or repair a missing projection.
        if op == "activity_verify_complete":
            result = journal.verify_complete(row.request, scope, driver)
            _require(type(result) is int and 1 <= result <= 20000)
        else:
            proof = journal.proof(row.request, scope, driver, command["seq"])
            result = {key: proof[key] for key in (
                "event", "dependencies", "episode_id", "fingerprint", "graph_sha256")}
        reply = json.dumps(dict(command, result=result), ensure_ascii=False, allow_nan=False,
                           separators=(",", ":")).encode("utf-8")
        _require(len(reply) <= 262144)
        return reply


def _route(settings, role, op, raw):
    value = _object(raw)
    _require(type(value) is dict)
    if role == "observe":
        if op in _ACTIVITY:
            return _activity(settings, value, op)
        from .native_observation_event_bootstrap import _apply, WIRE_BYTES
        _require(len(raw) <= WIRE_BYTES)
        result = _apply(value, verify_uncertain=op == "verify_observation",
                        read_completed=op == "read_observation")
        return json.dumps(result, allow_nan=False, separators=(",", ":")).encode()
    if role == "ingest":
        _require(set(value) == {"request", "account", "ceiling"})
        request = value["request"]
        raw = json.dumps(request, allow_nan=False, separators=(",", ":")).encode()
    else:
        request = value
    _require(request["scope"] == settings.scope.model_dump(mode="json"))
    if role == "read":
        if op == "page":
            _require(request["method"] == "page")
            handler = dispatcher(settings)
        else:
            from .evidence_dispatcher import EvidenceCommandDispatcher, REQUEST_LIMITS
            _require(request["method"] in REQUEST_LIMITS)
            handler = EvidenceCommandDispatcher(settings)
        return asyncio.run(handler.dispatch(raw, principal=settings.principal))
    from .source_ingestion_host import IngestionSettings, SourceIngestionHost
    _require(request["method"] == op)
    ingestion = IngestionSettings.from_environment()
    if role == "ingest":
        ingestion.authorize_execution()
        _require(str(ingestion.account_id) == value["account"]
                 and type(value["ceiling"]) is int and ingestion.ceiling_microusd == value["ceiling"])
    return SourceIngestionHost(ingestion).dispatch(raw)


class GraphService:
    def __init__(self, settings, mode, revision):
        self.settings = settings
        self.mode = mode
        self.revision = _sha(revision)
        _require(mode in ("graphiti_readonly", "research_local")
                 and not settings.neo4j_user.startswith("nw_"))
        endpoint_port(settings.neo4j_uri)
        self.authorize()

    def authorize(self):
        binding = resolve(self.settings, self.mode)
        _require(isinstance(binding, dict) and binding["revision"] == self.revision)

    def __call__(self, role, op, raw):
        _require(op in _ALLOWED.get(role, ()) and (self.mode == "research_local" or role == "read"))
        _require(type(raw) is bytes and 0 < len(raw) <= 512 * 1024)
        self.authorize()
        response = _route(self.settings, role, op, raw)
        self.authorize()
        return response


def main():
    try:
        _, mode, port = sys.argv
        settings = ReadSettings.from_environment()
        service = GraphService(settings, mode, os.environ["NEXAWEAVE_GRAPH_REVISION"])
        keys = {}
        for role in _ALLOWED:
            key = os.environ.get(f"NEXAWEAVE_GRAPH_{role.upper()}_KEY")
            if key is not None:
                _require(key != settings.neo4j_password and key != settings.pg_password)
                keys[role] = key
        _require("read" in keys and (mode == "research_local" or set(keys) == {"read"}))
        _require(int(port) != endpoint_port(settings.neo4j_uri))
        serve(int(port), keys, service)
    except Exception:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
