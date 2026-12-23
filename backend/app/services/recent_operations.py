"""Authorized recovery index over existing ledgers. Never claim or submit work here."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from datetime import datetime, timezone
from uuid import UUID

from .knowledge_ingestion_client import identities

_FILTERS = {"all", "attention", "running", "completed", "cancelled"}
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_TABLES = {
    "source": "mf_app.source_revisions",
    "ingestion": "mf_knowledge.operations",
    "preparation": "mf_preparation.plans",
    "native": "mf_native_launch.plans",
    "report": "mf_report.plans",
    "followup": "mf_followup.turns",
}
_ACTIVE = {"running", "starting", "queued", "cancel_requested"}


class RecoveryError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _identifier(value):
    if type(value) is not str or len(value) != 36:
        raise ValueError
    result = UUID(value)
    if result.int == 0 or str(result) != value:
        raise ValueError
    return result


def _sign(settings, token, view, operation):
    attributes = [settings.principal, settings.display_graph_id, settings.scope,
                  view, str(operation), token]
    payload = json.dumps(attributes, sort_keys=True, separators=(",", ":")).encode()
    return hmac.digest(settings.token.encode(), b"recent-operations-v1\0" + payload, "sha256").hex()


def _cursor(settings, row, view, operation):
    raw = json.dumps([row["updated_at"], row["kind"], row["operation_id"]]).encode()
    token = base64.urlsafe_b64encode(raw).decode()
    return token + "." + _sign(settings, token, view, operation)


def _decode(settings, value, view, operation):
    if type(value) is not str or not 1 <= len(value) <= 320:
        raise ValueError
    token, signature = value.split(".")
    if not hmac.compare_digest(_sign(settings, token, view, operation), signature):
        raise ValueError
    stamp, kind, key = json.loads(base64.urlsafe_b64decode(token))
    stamp = datetime.fromisoformat(stamp)
    if stamp.tzinfo is None or kind not in _TABLES:
        raise ValueError
    return stamp, kind, _identifier(key)


def options(settings, body, *, cleanup=False):
    try:
        if type(body) is not dict:
            raise ValueError
        if cleanup:
            if (set(body) != {"operation_id", "fingerprint"} or type(body["fingerprint"]) is not str
                    or not _HASH.fullmatch(body["fingerprint"])):
                raise ValueError
        elif body.keys() - {"filter", "operation_id", "limit", "cursor"}:
            raise ValueError
        view, limit = body.get("filter", "all"), body.get("limit", 20)
        if type(view) is not str or view not in _FILTERS or type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError
        operation = _identifier(body["operation_id"]) if "operation_id" in body else None
        if operation and ("filter" in body or "cursor" in body):
            raise ValueError
        cursor = _decode(settings, body["cursor"], view, operation) if "cursor" in body else None
        return view, limit, operation, cursor
    except (ValueError, TypeError, OverflowError, UnicodeError):
        raise RecoveryError("invalid_request") from None


def _connect(settings):
    # Import lazily. The read-only application must not acquire a write host.
    if getattr(settings, "managed_connect", None) is not None:
        return settings.managed_connect()
    import psycopg

    pg = settings.child_environment
    host = pg["KNOWLEDGE_PG_HOST"]
    if host not in ("127.0.0.1", "::1", "localhost"):
        raise RecoveryError("unavailable")
    return psycopg.connect(host=host, hostaddr="127.0.0.1" if host == "localhost" else host,
                           port=int(pg["KNOWLEDGE_PG_PORT"]), dbname=pg["KNOWLEDGE_PG_DATABASE"],
                           user=pg["KNOWLEDGE_PG_USER"], password=pg["KNOWLEDGE_PG_PASSWORD"],
                           connect_timeout=3, options="-c statement_timeout=5000 -c lock_timeout=1500")


def _authority(conn, settings):
    scope = settings.scope
    if scope["layer"] != "source" or scope["run_id"] is not None or scope["branch_id"] is not None:
        raise RecoveryError("unauthorized")
    group, _ = identities(scope, "00000000-0000-4000-8000-000000000001")
    params = dict(principal=settings.principal, display=settings.display_graph_id,
                  project=_identifier(scope["project_id"]), workspace=_identifier(scope["workspace_id"]),
                  scope=json.dumps(scope), group=group)
    # Take a single snapshot for the binding, current project and every ledger.
    target = conn.execute("""
        SELECT p.current_revision, s.tombstoned
        FROM mf_knowledge.scope_bindings b
        JOIN mf_knowledge.scopes s USING(group_id)
        JOIN mf_app.projects p ON p.principal=b.principal
        WHERE b.principal=%(principal)s AND b.display_graph_id=%(display)s
          AND p.workspace_id=%(workspace)s AND p.project_id=%(project)s
          AND s.group_id=%(group)s AND s.canonical_scope=%(scope)s::jsonb
    """, params).fetchall()
    if len(target) != 1:
        raise RecoveryError("not_found")
    if target[0][1] is not False:
        raise RecoveryError("tombstoned")
    params["revision"] = target[0][0]
    return params


# Only fixed expressions below are interpolated. Never select the source text,
# frozen inputs, raw receipts, provider output, answer or process paths.
_SOURCE = """
    SELECT 'source'::text, source_revision, text_sha256::text, recorded_at,
           'completed'::text, true, false, false, NULL::jsonb, NULL::uuid,
           NULL::uuid, 1, true, NULL::text
    FROM mf_app.source_revisions WHERE project_id=%(project)s
"""
_INGESTION = """
    SELECT 'ingestion'::text, operation_id, fingerprint, updated_at, state,
           receipt IS NOT NULL, false, false, NULL::jsonb, NULL::uuid,
           NULL::uuid, 1, true, NULL::text
    FROM mf_knowledge.operations WHERE group_id=%(group)s
"""
_PREPARATION = """
    SELECT 'preparation'::text, operation_id, plan_sha256, updated_at, state,
           receipt IS NOT NULL, false, false, NULL::jsonb, budget_attempt_id,
           attempt_id, (frozen#>>'{public,schema_version}')::int,
           project_revision=%(revision)s, NULL::text
    FROM mf_preparation.plans
    WHERE principal=%(principal)s AND project_id=%(project)s AND display_graph_id=%(display)s
      AND frozen#>'{public,scope}'=%(scope)s::jsonb
      AND frozen#>>'{public,display_graph_id}'=%(display)s
      AND frozen#>>'{public,operation_id}'=operation_id::text
      AND frozen#>>'{public,plan_sha256}'=plan_sha256
"""
_NATIVE = """
    SELECT 'native'::text, run_id, launch_sha256, updated_at, state, receipt IS NOT NULL,
           cancel_requested, dispatch_claimed AND workflow IS NULL, NULL::jsonb,
           budget_attempt_id, NULL::uuid, (frozen#>>'{identity,schema_version}')::int,
           project_revision=%(revision)s, frozen#>>'{configuration,account_id}'
    FROM mf_native_launch.plans
    WHERE principal=%(principal)s AND project_id=%(project)s
      AND frozen#>'{identity,scope}'=%(scope)s::jsonb
      AND frozen#>>'{identity,display_graph_id}'=%(display)s
      AND frozen#>>'{identity,request,run_id}'=run_id::text
      AND frozen#>>'{identity,request,principal}'=principal
"""
_PUBLISHED = """
    SELECT '{kind}'::text, {key}, plan_sha256, updated_at, state, receipt IS NOT NULL AND manifest IS NOT NULL,
           cancel_requested, dispatch_claimed AND workflow IS NULL, cleanup,
           attempt_id, NULL::uuid, 1, frozen#>>'{{identity,binding,{parent}project_revision}}'=%(revision)s::text,
           frozen#>>'{{configuration,account_id}}'
    FROM {table}
    WHERE principal=%(principal)s
      AND frozen#>'{{identity,binding,scope}}'=%(scope)s::jsonb
      AND frozen#>>'{{identity,binding,display_graph_id}}'=%(display)s
      AND frozen#>>'{{identity,binding,principal}}'=principal
      AND frozen#>>'{{identity,{key}}}'={key}::text
"""
_QUERIES = dict(source=_SOURCE, ingestion=_INGESTION, preparation=_PREPARATION, native=_NATIVE,
                report=_PUBLISHED.format(kind="report", key="report_id", table=_TABLES["report"], parent=""),
                followup=_PUBLISHED.format(kind="followup", key="turn_id", table=_TABLES["followup"],
                                           parent="native_binding,"))


def _records(conn, params, *, operation, cursor, maximum):
    available = {name for name, exists in conn.execute(
        "SELECT t, pg_catalog.to_regclass(t) IS NOT NULL FROM unnest(%s::text[]) AS t",
        (list(_TABLES.values()) + ["mf_execution.reservations", "mf_execution.accounts"],)) if exists}
    selects = [sql for kind, sql in _QUERIES.items() if _TABLES[kind] in available]
    if not selects:
        raise RecoveryError("unavailable")
    conditions = []
    if operation is not None:
        params["op"] = operation
        conditions.append("op=%(op)s")
    if cursor is not None:
        params["stamp"], params["kind"], params["last"] = cursor
        conditions.append("(stamp,kind,op)<(%(stamp)s,%(kind)s,%(last)s)")
    params["maximum"] = maximum
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    rows = conn.execute(f"""
        WITH history(kind,op,digest,stamp,state,proved,cancelled,missing,cleanup,
                     budget_attempt,attempt,version,is_current,account) AS (
          {" UNION ALL ".join(selects)}
        )
        SELECT * FROM history {where} ORDER BY stamp DESC, kind DESC, op DESC LIMIT %(maximum)s
    """, params).fetchall()
    charges = {}
    if rows and {"mf_execution.reservations", "mf_execution.accounts"} <= available:
        params["ids"] = [r[1] for r in rows]
        for op, account, attempt, digest, state in conn.execute("""
            SELECT r.operation_id,r.account_id,r.attempt_id,r.fingerprint,r.state
            FROM mf_execution.reservations r JOIN mf_execution.accounts a USING(account_id)
            WHERE a.principal=%(principal)s AND a.project_id=%(project)s
              AND r.scope_group_id=%(group)s AND r.operation_id=ANY(%(ids)s)
        """, params):
            charges.setdefault(op, []).append((account, attempt, digest, state))
    return rows, charges


def _charge(kind, digest, expected, owner, candidates):
    if kind == "source":
        return "unreserved"
    if not candidates:
        return "unknown" if expected is not None else "unreserved"
    if kind == "native":
        raw = json.dumps({"kind": "native_run_budget_v1", "launch_sha256": digest}, separators=(",", ":"))
        fingerprint = hashlib.sha256(raw.encode()).hexdigest()
    elif kind == "ingestion":
        fingerprint = digest
    else:
        prefix = {"preparation": "prepared", "report": "connected_report", "followup": "connected_followup"}[kind]
        fingerprint = hashlib.sha256(f"{prefix}_budget_v1:{digest}".encode()).hexdigest()
    matches = [state for account, attempt, key, state in candidates if key == fingerprint
               and (expected is None or attempt == expected) and (owner is None or str(account) == owner)]
    if len(matches) != 1:
        return "unknown"
    return {"started": "held", "uncertain": "held", "reserved": "reserved",
            "settled": "settled", "released": "released"}.get(matches[0], "unknown")


def _cleanup(value):
    if type(value) is not dict or value.get("known") is not True:
        return "unknown"
    if value.get("pending") is True:
        return "pending"
    if value.get("owner_thread_alive") is True:
        return "active"
    if value.get("pending") is False and value.get("owner_thread_alive") is False:
        return "closed"
    return "unknown"


def _matches(row, view):
    if view == "attention":
        return (row["work"] in {"unknown", "failed"} or row["delivery"] == "reply_missing"
                or row["charge"] in {"held", "unknown"} or row["cleanup"] == "pending")
    if view == "running":
        return row["work"] in _ACTIVE
    return view == "all" or row["work"] == view


def _row(record, charges, hosts):
    (kind, op, digest, stamp, state, proved, cancel_requested, missing, resource,
     budget_attempt, attempt, version, current, account) = record
    if (type(op) is not UUID or op.int == 0 or type(digest) is not str or not _HASH.fullmatch(digest)
            or type(stamp) is not datetime or stamp.tzinfo is None or type(version) is not int
            or not 1 <= version <= {"native": 5, "preparation": 2}.get(kind, 1)):
        raise RecoveryError("conflict")

    work = {"planned": "ready", "pending": "queued", "preparing": "running", "generating": "running",
            "failed_no_effect": "failed", "ready": "completed", "uncertain": "unknown"}.get(state, state)
    if work not in _ACTIVE | {"ready", "completed", "failed", "cancelled", "unknown"}:
        raise RecoveryError("conflict")
    if work == "completed" and (not proved or missing and kind == "native"):
        work = "unknown"
    if cancel_requested and work in _ACTIVE:
        work = "cancel_requested"
    delivery = "unknown"
    if missing or state == "uncertain":
        delivery = "reply_missing"
    elif proved:
        delivery = "verified"
    elif state in {"planned", "failed_no_effect"}:
        delivery = "unsent"
    elif state in {"generating", "preparing", "running"}:
        delivery = "sent"

    charge = _charge(kind, digest, budget_attempt, account, charges.get(op, ()))
    cleanup = _cleanup(resource)
    actions = ["check"]
    host = hosts.get(kind)
    if kind == "preparation" and host is not None and attempt is not None:
        cleanup = host.cleanup_state(attempt)
        if cleanup == "pending":
            actions.append("retry_cleanup")
    if kind == "native" and state == "queued" and cancel_requested and missing and charge == "released":
        # Only the native launch store can confirm a pre-handoff release. It
        # also verifies the exact reservation and absence of a child.
        if host is not None:
            try:
                saved = host.store.get(host.principal, op, digest)
                if (saved.state == "cancelled" and saved.budget_attempt_id == budget_attempt
                        and saved.frozen["identity"]["scope"] == host.scope_dto
                        and saved.frozen["identity"]["display_graph_id"] == host.display_graph_id):
                    work, delivery, cleanup = "cancelled", "unsent", "closed"
            except Exception:
                charge = "unknown"
    elif kind == "native" and host is not None and state != "planned":
        cleanup = _native_cleanup(host, op)
    if kind == "source" or (work == "completed" and kind == "ingestion"):
        actions.append("open")
    if kind == "ingestion" and work in {"unknown", "running"}:
        actions.append("verify_graph")
    if current and host is not None:
        if work == "completed":
            actions.append("open")
        elif kind == "native" and work in {"failed", "cancelled"}:
            # Re-read partial observations only. No Start or report capability.
            actions.append("reconcile")
        elif work in _ACTIVE or work == "unknown":
            actions.append("reconcile")
            if kind in {"native", "report", "followup"} and work in _ACTIVE and not cancel_requested:
                actions.append("cancel")
    return dict(kind=kind, operation_id=str(op), fingerprint=digest, schema_version=version,
                updated_at=stamp.astimezone(timezone.utc).isoformat(), work=work,
                delivery=delivery, charge=charge, cleanup=cleanup, actions=actions)


def _native_cleanup(host, op):
    # A receipt alone says nothing about the child still owning a port or pipe.
    # Only inspect the in-process registry. Never invoke a workflow from history.
    check = getattr(host, "local_cleanup_state", None)
    if callable(check):
        value = check(op)
        if value in {"closed", "active", "pending"}:
            return value
    return "unknown"


def _hosts(settings, facades):
    result = {}
    for kind, facade in facades.items():
        host = getattr(facade, "host", None)
        if (host is not None and getattr(host, "principal", None) == settings.principal
                and getattr(host, "scope_dto", None) == settings.scope
                and getattr(host, "display_graph_id", None) == settings.display_graph_id):
            result[kind] = host
    return result


def recent(settings, facades, payload, *, cleanup=False, connect=None):
    """Scan a bounded window. A filtered page may be empty with a continuation."""
    view, limit, operation, cursor = options(settings, payload, cleanup=cleanup)
    hosts = _hosts(settings, facades)
    maximum = 200 if view != "all" else limit
    with (connect() if connect else _connect(settings)) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        params = _authority(conn, settings)
        records, charges = _records(conn, params, operation=operation, cursor=cursor, maximum=maximum + 1)
    items, last, more, retry = [], None, False, None
    for index, record in enumerate(records):
        if index == maximum or len(items) == limit:
            more = True
            break
        last = _row(record, charges, hosts)
        if _matches(last, view):
            items.append(last)
        if (cleanup and last["kind"] == "preparation" and last["fingerprint"] == payload["fingerprint"]
                and "retry_cleanup" in last["actions"]):
            retry = record[10]
    if cleanup:
        if retry is None:
            raise RecoveryError("conflict")
        # The authorized attempt and exact retained transport are the only targets.
        # Re-read after the close. Never declare the database operation successful here.
        if not hosts["preparation"].retry_cleanup(retry):
            raise RecoveryError("unavailable")
        return recent(settings, facades, {"operation_id": str(operation)}, connect=connect)
    return dict(items=items, next_cursor=_cursor(settings, last, view, operation) if more else None)


def spending_summary(settings, facades, body, *, connect=None):
    """Read one bound project. A graph ID alone never authorizes an account."""
    from contextlib import nullcontext
    from nexaweave_execution.budget import BudgetDenied, BudgetError, BudgetUncertain
    from nexaweave_execution.spending import SpendingLedger

    if type(body) is not dict or set(body) - {"operation_id"}:
        raise RecoveryError("invalid_request")
    try:
        operation = _identifier(body["operation_id"]) if body else None
    except (ValueError, TypeError):
        raise RecoveryError("invalid_request") from None

    try:
        with (connect() if connect else _connect(settings)) as conn:
            # Same snapshot for access and monetary evidence. The ledger takes
            # a shared account lock, so this transaction cannot be READ ONLY.
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            params = _authority(conn, settings)
            summary = SpendingLedger(lambda: nullcontext(conn)).summary(
                params["principal"], params["project"], operation_id=operation)
    except BudgetDenied:
        raise RecoveryError("not_found" if operation else "unavailable") from None
    except BudgetUncertain:
        raise RecoveryError("conflict") from None
    except BudgetError:
        raise RecoveryError("unavailable") from None
    # Only expose a reviewed route for an installed, bound model factory.
    routes = set()
    for host in _hosts(settings, facades).values():
        model = getattr(host, "model_factory", None)
        transport = getattr(model, "transport_factory", None)
        if transport is None:
            continue
        from .report_gateway import HostedReportTransportFactory
        from .managed_research_startup import _LocalReportTransportFactory
        if type(transport) is HostedReportTransportFactory:
            routes.add(("hosted", model.model_name))
        elif type(transport) is _LocalReportTransportFactory:
            routes.add(("loopback", model.model_name))
    route, model = next(iter(routes)) if len(routes) == 1 else ("mixed" if routes else "unknown", None)
    summary["routing"] = dict(destination=route, model=model)
    return summary
