"""Append-only judgments and research attempts for an authorized source graph.

The caller reconstructs evidence and rechecks access to every dependency. This
store binds each effect to that snapshot and locks the graph and current project
revision for the duration of each transaction, never during provider work.
"""
from contextlib import contextmanager
from datetime import UTC
from hashlib import sha256
from uuid import UUID
import json
import re

from psycopg.types.json import Json

from nexaweave_knowledge.bindings import ScopeBindingStore
from nexaweave_knowledge.contracts import KnowledgeScope, Layer
from nexaweave_knowledge.operations import LedgerError

from .store import StorageError, _transaction
from .validation import HEX, InvalidProject, display_id, principal_id, uuid_value


class ReviewConflict(RuntimeError):
    def __init__(self):
        super().__init__("review_conflict")


class ReviewUnavailable(RuntimeError):
    def __init__(self):
        super().__init__("review_unavailable")


_FIELDS = ("principal", "workspace_id", "project_id", "project_revision", "graph_id", "display_graph_id")
_COLUMNS = ",".join(_FIELDS)
_WHERE = " AND ".join(f"{field}=%s" for field in _FIELDS)
_VERDICTS = {"supported", "contradicted", "insufficient"}
_TERMINAL = {"completed", "refused", "uncertain"}
_ASSESSMENTS = (
    "SELECT intent_id,target_key,claim_id,binding,verdict,reason,expected,recorded_at,"
    "request_sha256,receipt_sha256 FROM mf_app.report_assessments WHERE " + _WHERE
)
_RESEARCH = (
    " FROM mf_app.report_review_intents i LEFT JOIN mf_app.report_review_results r "
    "USING (operation_id) WHERE " + _WHERE
)


def _uuid(value):
    if type(value) is str:
        try:
            return uuid_value(value)
        except InvalidProject:
            pass
    raise ReviewUnavailable()


def _hex(value):
    if type(value) is not str or not HEX.fullmatch(value):
        raise ReviewUnavailable()
    return value


def _canonical(value):
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                          allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, RecursionError):
        raise ReviewUnavailable() from None


def _digest(value):
    return sha256(_canonical(value)).hexdigest()


def _object(value, *, empty=False):
    if type(value) is not dict or (not empty and not value):
        raise ReviewUnavailable()
    encoded = _canonical(value)
    if len(encoded) > 16 * 1024 * 1024:
        raise ReviewUnavailable()
    # Preserve the exact JSON number types through PostgreSQL's json type.
    # Refuse non-string keys rather than collapsing distinct caller keys.
    try:
        copied = json.loads(encoded)
        if copied != value:
            raise ReviewUnavailable()
    except (ValueError, RecursionError):
        raise ReviewUnavailable() from None
    return copied


def _scope(value):
    if type(value) is not dict or set(value) != set(_FIELDS):
        raise ReviewUnavailable()
    scope = dict(value)
    revision = scope["project_revision"]
    if type(revision) is not int or not 1 <= revision <= 2_147_483_647:
        raise ReviewUnavailable()
    try:
        principal_id(scope["principal"])
        display_id(scope["display_graph_id"])
        graph = KnowledgeScope(layer=Layer.source, workspace_id=_uuid(scope["workspace_id"]),
                               project_id=_uuid(scope["project_id"]), graph_id=_uuid(scope["graph_id"]))
    except ValueError:
        raise ReviewUnavailable() from None
    return scope, graph


def _now(conn):
    return conn.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(UTC).isoformat()


def _pin(scope, row):
    return _digest({"version": 1, "scope": scope, "record": row})


def _lock(conn, *key):
    # This also serializes the first save, when there is no row to lock.
    lock_id = int.from_bytes(sha256(_canonical([str(i) if isinstance(i, UUID) else i for i in key])).digest()[:8], "big", signed=True)
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (lock_id,))


def _judgment(scope, intent_id, target_key, claim_id, binding, verdict, reason, expected):
    return dict(principal=scope["principal"], assessor=scope["principal"], intent_id=str(intent_id),
                target_key=target_key, claim_id=claim_id, binding=binding, verdict=verdict,
                reason=reason, expected=str(expected) if expected else None)


def _assessment(scope, record):
    intent, target, claim, binding, verdict, reason, expected, recorded, request, receipt = record
    row = _judgment(scope, intent, target, claim, binding, verdict, reason, expected)
    if _pin(scope, row) != request:
        raise ReviewUnavailable()
    row["recorded_at"] = recorded.astimezone(UTC).isoformat()
    if _pin(scope, row) != receipt:
        raise ReviewUnavailable()
    return dict(row, receipt_sha256=receipt)


def _intent(operation_id, parent_id, request):
    return dict(operation_id=str(operation_id), parent_id=str(parent_id) if parent_id else None,
                request=request)


def _research(conn, scope, params, operation_id):
    record = conn.execute(
        "SELECT parent_id,kind,request,request_sha256,recorded_at,i.receipt_sha256,"
        "r.status,r.result,r.receipt_sha256" + _RESEARCH + " AND operation_id=%s",
        (*params, operation_id)).fetchone()
    if record is None:
        return None
    parent, kind, request, fingerprint, recorded, reserved, status, result, receipt = record
    row = _intent(operation_id, parent, request)
    if request.get("kind") != kind or _pin(scope, row) != fingerprint:
        raise ReviewUnavailable()
    row.update(status="reserved", result=None, recorded_at=recorded.astimezone(UTC).isoformat())
    if _pin(scope, row) != reserved:
        raise ReviewUnavailable()
    if status is None:
        return dict(row, receipt_sha256=reserved)
    row.update(status=status, result=result)
    if _pin(scope, row) != receipt:
        raise ReviewUnavailable()
    return dict(row, receipt_sha256=receipt)


class ReviewStore:
    def __init__(self, connection_factory):
        self._factory = connection_factory
        self._bindings = ScopeBindingStore(connection_factory)

    @contextmanager
    def _authorized(self, value):
        scope, graph = _scope(value)
        try:
            with _transaction(self._factory) as conn:
                self._bindings.resolve_for_write(conn, scope["principal"], scope["display_graph_id"], graph)
                if conn.execute(
                    "SELECT 1 FROM mf_app.projects WHERE principal=%s AND workspace_id=%s "
                    "AND project_id=%s AND current_revision=%s FOR SHARE",
                    (scope["principal"], graph.workspace_id, graph.project_id, scope["project_revision"]),
                ).fetchone() is None:
                    raise ReviewUnavailable()
                params = (scope["principal"], graph.workspace_id, graph.project_id,
                          scope["project_revision"], graph.graph_id, scope["display_graph_id"])
                yield conn, scope, params
        except (StorageError, LedgerError):
            raise ReviewUnavailable() from None

    def save(self, scope, intent_id, target_key, claim_id, binding, verdict, reason, expected):
        intent_id = _uuid(intent_id)
        expected = _uuid(expected) if expected is not None else None
        target_key, claim_id, binding = _hex(target_key), _hex(claim_id), _object(binding)
        if (type(verdict) is not str or verdict not in _VERDICTS or type(reason) is not str
                or not reason.strip() or len(reason) > 8192 or "\x00" in reason):
            raise ReviewUnavailable()
        with self._authorized(scope) as (conn, scope, params):
            row = _judgment(scope, intent_id, target_key, claim_id, binding, verdict, reason, expected)
            request = _pin(scope, row)
            _lock(conn, "assessment", scope, target_key, claim_id)
            # Check a retry before the head. A lost reply remains recoverable
            # even when another session has already appended a successor.
            prior = conn.execute(_ASSESSMENTS + " AND intent_id=%s", (*params, intent_id)).fetchone()
            if prior:
                saved = _assessment(scope, prior)
                if prior[-2] != request:
                    raise ReviewConflict()
                return saved
            head = conn.execute(
                _ASSESSMENTS + " AND target_key=%s AND claim_id=%s ORDER BY ordinal DESC LIMIT 1",
                (*params, target_key, claim_id)).fetchone()
            if (_assessment(scope, head)["intent_id"] if head else None) != row["expected"]:
                raise ReviewConflict()
            row["recorded_at"] = _now(conn)
            receipt = _pin(scope, row)
            inserted = conn.execute(
                f"INSERT INTO mf_app.report_assessments ({_COLUMNS},intent_id,target_key,claim_id,"
                "binding,verdict,reason,expected,recorded_at,request_sha256,receipt_sha256) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT DO NOTHING RETURNING intent_id",
                (*params, intent_id, target_key, claim_id, Json(binding), verdict, reason, expected,
                 row["recorded_at"], request, receipt)).fetchone()
            if inserted is None:
                raise ReviewConflict()
            return dict(row, receipt_sha256=receipt)

    def history(self, scope, target_key):
        target_key = _hex(target_key)
        with self._authorized(scope) as (conn, scope, params):
            heads, rows = {}, []
            for record in conn.execute(_ASSESSMENTS + " AND target_key=%s ORDER BY ordinal",
                                       (*params, target_key)):
                row = _assessment(scope, record)
                if row["expected"] != heads.get(row["claim_id"]):
                    raise ReviewUnavailable()
                heads[row["claim_id"]] = row["intent_id"]
                rows.append(row)
            return rows

    def reserve(self, scope, operation_id, request, parent_id):
        """Only a new reservation grants one dispatch. A retry returns its current state."""
        operation_id = _uuid(operation_id)
        parent_id = _uuid(parent_id) if parent_id is not None else None
        request = _object(request)
        kind = request.get("kind")
        if type(kind) is not str or not re.fullmatch("[a-z][a-z0-9_]{0,63}", kind):
            raise ReviewUnavailable()
        _hex(request.get("plan_sha256"))
        if operation_id == parent_id or (kind == "revision" and parent_id is None):
            raise ReviewConflict()
        with self._authorized(scope) as (conn, scope, params):
            row = _intent(operation_id, parent_id, request)
            fingerprint = _pin(scope, row)
            _lock(conn, "report_review", operation_id)
            prior = _research(conn, scope, params, operation_id)
            if prior is not None:
                if _pin(scope, _intent(operation_id, prior["parent_id"], prior["request"])) != fingerprint:
                    raise ReviewConflict()
                return False, prior
            if parent_id is not None:
                parent = _research(conn, scope, params, parent_id)
                if parent is None:
                    raise ReviewUnavailable()
                if parent["status"] != "completed":
                    raise ReviewConflict()
            row.update(status="reserved", result=None, recorded_at=_now(conn))
            receipt = _pin(scope, row)
            inserted = conn.execute(
                f"INSERT INTO mf_app.report_review_intents ({_COLUMNS},operation_id,parent_id,kind,"
                "request,request_sha256,recorded_at,receipt_sha256) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT DO NOTHING RETURNING operation_id",
                (*params, operation_id, parent_id, kind, Json(request), fingerprint,
                 row["recorded_at"], receipt)).fetchone()
            if inserted is None:
                raise ReviewConflict()
            return True, dict(row, receipt_sha256=receipt)

    def finish(self, scope, operation_id, status, result):
        operation_id = _uuid(operation_id)
        if type(status) is not str or status not in _TERMINAL:
            raise ReviewUnavailable()
        result = _object(result, empty=True)
        with self._authorized(scope) as (conn, scope, params):
            _lock(conn, "report_review", operation_id)
            row = _research(conn, scope, params, operation_id)
            if row is None:
                raise ReviewUnavailable()
            if row["status"] != "reserved":
                if row["status"] != status or _digest(row["result"]) != _digest(result):
                    raise ReviewConflict()
                return row
            del row["receipt_sha256"]
            row.update(status=status, result=result)
            receipt = _pin(scope, row)
            conn.execute(
                "INSERT INTO mf_app.report_review_results (operation_id,status,result,receipt_sha256) "
                "VALUES (%s,%s,%s,%s)", (operation_id, status, Json(result), receipt))
            return dict(row, receipt_sha256=receipt)

    def get(self, scope, operation_id):
        operation_id = _uuid(operation_id)
        with self._authorized(scope) as (conn, scope, params):
            return _research(conn, scope, params, operation_id)

    def recent(self, scope):
        with self._authorized(scope) as (conn, _, params):
            records = conn.execute(
                "SELECT operation_id,parent_id,coalesce(r.status,'reserved'),kind,recorded_at"
                + _RESEARCH + " ORDER BY recorded_at DESC,operation_id LIMIT 50", params)
            return [dict(operation_id=str(key), parent_id=str(parent) if parent else None,
                         status=status, kind=kind, recorded_at=recorded.astimezone(UTC).isoformat())
                    for key, parent, status, kind, recorded in records]
