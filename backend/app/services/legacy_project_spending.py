"""Opt-in bridge from one legacy journal owner to an existing project account.

NEXAWEAVE_LEGACY_PROJECT_ID selects one local project. The operator supplies
NEXAWEAVE_LEGACY_APPROVAL_JSON for one exact UUID operation and journal input
fingerprint. The caller proves possession of a separate random, operation-only
bearer. Only its SHA-256 is configured. Neither the token nor request context
enters the worker. No migration, account creation or graph receipt is implied.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import hmac
import json
import logging
import os
import re
import time
from uuid import UUID

from .legacy_allowance import bind_legacy_allowance
from .legacy_report_recovery import LegacyReports, ReportConflict, TurnRefused, digest
from ..utils.legacy_allowance import LegacyAllowanceError


_PROJECT = 'NEXAWEAVE_LEGACY_PROJECT_ID'
_APPROVAL = 'NEXAWEAVE_LEGACY_APPROVAL_JSON'
_FIELDS = set(('kind operation_id fingerprint legacy_project_id graph_id graph_sha256 '
               'principal project_id project_revision account_id role terms_sha256 '
               'policy_sha256 ceiling_microusd max_requests max_output_tokens '
               'expires_utc token_sha256').split())
_REPLAY = object()


class _ReserveDenied(Exception):
    """The reserve transaction itself conclusively refused this operation."""


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError
    return result


def prepare(request, store, *, kind, project_id, graph_id, operation_id, fingerprint):
    """Validate paid intent before consuming a journal slot. Replays stay cold."""
    if _PROJECT not in os.environ and _APPROVAL not in os.environ:
        return None  # Unbound LegacyChat already refuses all non-loopback calls.
    try:
        if type(operation_id) is not str:
            raise ValueError
        with store.transaction() as db:
            table = 'requests' if kind == 'report' else 'turns'
            if db.execute(f'SELECT 1 FROM {table} WHERE operation_id=?', (operation_id,)).fetchone():
                return _REPLAY  # The original store still verifies the entire fingerprint.
            if kind == 'chat' and db.execute(
                    'SELECT 1 FROM turn_admissions WHERE operation_id=?', (operation_id,)).fetchone():
                return _REPLAY
        from flask import current_app
        bearer = request.headers.get('Authorization', '')
        if (current_app.debug or request.remote_addr not in ('127.0.0.1', '::1')
                or any(k in request.headers for k in ('Origin', 'Sec-Fetch-Site', 'Forwarded', 'X-Forwarded-For'))
                or not re.fullmatch(r'Bearer [A-Za-z0-9_-]{43,128}', bearer)):
            raise ValueError
        raw = os.environ[_APPROVAL]
        if not 1 <= len(raw) <= 8192:
            raise ValueError
        grant = json.loads(raw, object_pairs_hook=_unique)
        if (type(grant) is not dict or set(grant) != _FIELDS
                or grant['kind'] != kind or kind not in ('report', 'chat')
                or grant['operation_id'] != operation_id or str(UUID(operation_id)) != operation_id
                or UUID(operation_id).int == 0 or grant['fingerprint'] != fingerprint
                or grant['graph_id'] != graph_id or grant['role'] != 'generation'
                or not project_id or grant['legacy_project_id'] != project_id
                or os.environ[_PROJECT] != project_id or grant['expires_utc'] <= time.time()
                or not hmac.compare_digest(grant['token_sha256'],
                                           hashlib.sha256(bearer[7:].encode('ascii')).hexdigest())):
            raise ValueError
        for name in ('fingerprint', 'terms_sha256', 'policy_sha256', 'graph_sha256'):
            if not re.fullmatch('[0-9a-f]{64}', grant[name]):
                raise ValueError
        for name, high in [('project_revision', 2**63-1), ('ceiling_microusd', 2**63-1),
                           ('expires_utc', 9999999999), ('max_requests', 128),
                           ('max_output_tokens', 8192)]:
            if type(grant[name]) is not int or not 1 <= grant[name] <= high:
                raise ValueError
        # A stale project link or revoked policy must not strand the next
        # conversation position. Repeat in the actual owner and on each send.
        _authority(grant)
        return grant
    except Exception:
        raise ReportConflict('A current owner approval is required for this operation.') from None


def _authority(grant):
    """Resolve existing managed scope, project revision, account and hosted terms."""
    from nexaweave_execution.metering import configured_policy
    from .knowledge_read_facade import ReadHostSettings
    from .managed_research_startup import _operator_store
    from .research_transport import FLASH, hosted_terms
    from ..config import Config
    settings = ReadHostSettings.from_config(Config)
    kind = 'REPORT' if grant['kind'] == 'report' else 'FOLLOWUP'
    if (Config.DEBUG or os.environ.get(_PROJECT) != grant['legacy_project_id']
            or digest(json.loads(os.environ[_APPROVAL], object_pairs_hook=_unique)) != digest(grant)
            or settings.principal != grant['principal'] or settings.display_graph_id != grant['graph_id']
            or settings.scope['project_id'] != grant['project_id']
            or grant['expires_utc'] <= time.time()
            or os.environ.get('NEXAWEAVE_MANAGED_PROJECT_REVISION') != str(grant['project_revision'])
            or hosted_terms(kind, FLASH) != grant['terms_sha256']
            or configured_policy('generation', FLASH).fingerprint != grant['policy_sha256']):
        raise LegacyAllowanceError()
    connect, account_id = _operator_store(settings)
    if str(account_id) != grant['account_id'] or time.time() >= grant['expires_utc']:
        raise LegacyAllowanceError()
    return settings, connect, account_id


def _journal(store, grant, report_id, owner, *, completed=False):
    """Read the exact SQLite attempt. Never hold this lock across another store."""
    with store.transaction() as db:
        if grant['kind'] == 'report':
            row = db.execute(
                'SELECT r.* FROM reports r JOIN requests q USING(report_id) '
                'WHERE q.operation_id=? AND q.fingerprint=? AND r.report_id=? '
                'AND r.task_id=? AND r.graph_id=?',
                (grant['operation_id'], grant['fingerprint'], report_id, owner, grant['graph_id'])
            ).fetchone()
            if not completed:
                return bool(row and row['state'] == 'generating')
            if (not row or row['state'] != 'completed'
                    or digest(json.loads(row['bundle'])) != row['checksum']):
                return None
        else:
            row = db.execute(
                'SELECT * FROM turns WHERE operation_id=? AND fingerprint=? AND report_id=? AND attempt=?',
                (grant['operation_id'], grant['fingerprint'], report_id, owner)).fetchone()
            if not completed:
                return bool(row and row['answer'] is None)
            if not row or not row['answer']:
                return None
            LegacyReports._answer(row)
        return row['checksum']


def _projection(settings, grant):
    from .durable_preparation_host import validate_graph
    from .knowledge_read_facade import KnowledgeReadFacade
    graph_id = grant['graph_id']
    graph = validate_graph(KnowledgeReadFacade(settings).graph_data(graph_id), graph_id)
    if digest(graph) != grant['graph_sha256']:
        raise LegacyAllowanceError()
    return graph


def _agent_options(settings, graph, simulation_id):
    """Limit the reviewed route to local graph reads and metered generation."""
    from .connected_report_tools import lexical_selector
    from .knowledge_report_tools import KnowledgeReportTools
    from .research_transport import FLASH, _key
    from ..utils.llm_client import LLMClient
    model = LLMClient(api_key=_key(), base_url='https://api.deepseek.com', model=FLASH)
    bound = dict(display_graph_id=settings.display_graph_id, scope=settings.scope)
    tools = KnowledgeReportTools(graph_id=settings.display_graph_id, simulation_id=simulation_id,
        graph=graph, scope=settings.scope, llm_client=model, interview_capability=None,
        search_selector=lexical_selector(dict(binding=bound, graph=graph)))
    return dict(llm_client=model, zep_tools=tools)


def _reservation(connect, settings, grant, account_id, report_id, owner):
    from nexaweave_execution.budget import BudgetDenied, BudgetLedger
    from nexaweave_knowledge.contracts import KnowledgeScope
    scope = KnowledgeScope.model_validate_json(json.dumps(settings.scope))
    ledger = BudgetLedger(connect)
    operation_id = UUID(grant['operation_id'])
    fp = digest(['legacy_generation_v1', grant, report_id, owner])
    try:
        reservation = ledger.reserve(settings.principal, account_id, scope, operation_id, fp,
                                     grant['ceiling_microusd'], ())
    except BudgetDenied:
        # Do not include start in this handler. The reservation may already
        # exist even if start raises the same error or loses its reply.
        raise _ReserveDenied() from None
    # start is an exclusive reserved -> started transition. A repeated process
    # cannot resume an earlier sender or release its money.
    identity = settings.principal, account_id, operation_id, reservation.attempt_id
    ledger.start(*identity)
    return ledger, identity, fp


@contextmanager
def owned_agent(grant, store, *, report_id, owner, local_authorized, agent_type,
                graph_id, simulation_id, simulation_requirement):
    """Enter inside the worker only after exclusive journal admission."""
    kwargs = dict(graph_id=graph_id, simulation_id=simulation_id,
                  simulation_requirement=simulation_requirement)
    if grant is None:
        yield agent_type(**kwargs), lambda: None
        return
    if grant is _REPLAY or grant['graph_id'] != graph_id:
        raise LegacyAllowanceError()
    meter = ledger = None
    chat = grant['kind'] == 'chat'
    turn = grant['operation_id'], report_id, owner, grant['fingerprint']
    preflight = True
    try:
        from .research_transport import FLASH
        settings, connect, account_id = _authority(grant)

        def allowed():
            try:
                current, _, current_account = _authority(grant)
                return (current == settings and account_id == current_account
                        and local_authorized() is True and _journal(store, grant, report_id, owner)
                        and time.time() < grant['expires_utc'])
            except Exception:
                return False

        def check():
            if not allowed():
                raise LegacyAllowanceError()

        check()
        graph = _projection(settings, grant)
        options = _agent_options(settings, graph, simulation_id)
        check()
        preflight = False
        if chat:
            store.record_turn_admission(*turn, 'admission_attempted')
        try:
            ledger, identity, fingerprint = _reservation(connect, settings, grant, account_id, report_id, owner)
        except _ReserveDenied:
            if chat:
                store.record_turn_admission(*turn, 'budget_denied')
                raise TurnRefused('budget_denied') from None
            raise
        with bind_legacy_allowance(connect=connect, principal=settings.principal,
                project_id=UUID(grant['project_id']), account_id=account_id,
                operation_id=identity[2], attempt_id=identity[3], fingerprint=fingerprint,
                allowed=allowed, base_url='https://api.deepseek.com', model=FLASH,
                policy_sha256=grant['policy_sha256'], max_output_tokens=grant['max_output_tokens'],
                max_requests=grant['max_requests']) as meter:
            agent = agent_type(**kwargs, **options)
            agent.tools.pop('interview_agents', None)
            agent.VALID_TOOL_NAMES = set(agent.VALID_TOOL_NAMES) - {'interview_agents'}
            yield agent, check
    except TurnRefused:
        raise
    except Exception:
        if chat and preflight:
            try:
                store.record_turn_admission(*turn, 'preflight_refused')
            except Exception:
                raise LegacyAllowanceError() from None
            raise TurnRefused('preflight_refused') from None
        raise LegacyAllowanceError() from None
    finally:
        if ledger is not None:
            try:
                # Exiting the binding fences every nested sender under its
                # dispatch lock. The journal proves product publication only.
                ledger.mark_uncertain(*identity, 'dispatch_uncertain')
                checksum = _journal(store, grant, report_id, owner, completed=True)
                if checksum and meter is not None:
                    meter.close_after_drain(digest(['legacy_drain_v1', fingerprint, checksum]))
            except Exception:
                # A started or uncertain reservation is still held. A lost
                # billing acknowledgement cannot invalidate a durable result.
                logging.getLogger(__name__).warning('Legacy billing reconciliation pending')
