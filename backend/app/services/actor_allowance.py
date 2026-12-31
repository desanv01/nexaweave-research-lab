"""An independently reviewed question reserves on the same project account."""
from uuid import UUID, uuid5
import json

from nexaweave_execution.metering import RequestMeter, free_policy, configured_policy
from nexaweave_execution.spending import SpendingLedger
from nexaweave_knowledge.contracts import KnowledgeScope
from nexaweave_knowledge.operations import CompletionReceipt

from .native_launch_client import NativeLaunchError
from .preparation_client import digest, encoded
from . import research_transport as transport


def terms(host):
    """Scripted mode needs an explicit trusted test responder. No model fallback."""
    from .native_launch_models import ManagedHostedNativeBackend
    model = host.model_label
    route = getattr(host, 'actor_responder', None)
    if type(route) is ManagedHostedNativeBackend:
        # An independently configured Flash route can question a controlled
        # synthetic simulation. A client request cannot choose this transport.
        model = route.model
        if not route.configured() or transport.hosted_terms('NATIVE', model) != route.terms_sha256:
            raise NativeLaunchError('model_calls_disabled')
        policy = configured_policy('generation', model)
    elif host.model_factory.mode == 'hosted':
        if transport.hosted_terms('NATIVE', model) != host.model_factory.backend_factory.terms_sha256:
            raise NativeLaunchError('model_calls_disabled')
        policy = configured_policy('generation', model)
    elif host.model_factory.mode == 'scripted' and callable(getattr(host, 'actor_responder', None)):
        # Human-readable launch labels may contain spaces. This responder is
        # a distinct trusted non-billing transport with its own model ID.
        model = 'scripted-actor-v1'
        policy = free_policy('generation', model)
    else:
        raise NativeLaunchError('model_calls_disabled')
    # One byte per token plus framing bounds. A smaller actual payload
    # releases only the unused part after the entire sender drains.
    limit = min(12288 if type(route) is ManagedHostedNativeBackend else 32768, host.limits['max_input_bytes'])
    output = min(512, host.limits['max_output_tokens'])
    return policy, dict(model=model, input_bytes=limit, output_tokens=output,
                        tariff_sha256=policy.fingerprint, hosted=not policy.free,
                        slot_ceiling_microusd=policy.maximum(limit + 1024, output))


def encode_request(plan, messages):
    data = dict(model=plan['model'], messages=messages, max_tokens=plan['output_tokens'],
                temperature=0, stream=False)
    if plan['hosted']:
        data['thinking'] = {'type': 'disabled'}
    raw = encoded(data)
    if len(raw) > plan['input_bytes'] or len(messages) > 48:
        raise NativeLaunchError('result_too_large')
    return raw


class Allowance:
    def __init__(self, host, record):
        self.host = host
        self.plan = record['plan']
        self.scope = KnowledgeScope.model_validate_json(json.dumps(host.scope_dto))
        self.account = UUID(self.plan['account_id'])
        self.operation = UUID(record['operation_id'])
        self.key = host.principal, self.account, self.operation
        self.fingerprint = digest(['actor-v1', record['plan_sha256']])
        self.evidence = (UUID(self.plan['source']['launch_id']),)

    def current(self):
        with self.host.connect() as conn:
            row = self.host.budget._row(conn, self.account, self.operation)
        if row and row.fingerprint != self.fingerprint:
            raise NativeLaunchError('conflict')
        return row

    def reserve(self, ledger):
        # BudgetLedger v1 requires a positive ceiling even for a zero-cost
        # scripted rehearsal. This temporary unit is released after drain.
        return ledger.reserve(*self.key[:2], self.scope, self.operation,
            self.fingerprint, max(1, self.plan['ceiling_microusd']), self.evidence)

    def release_unsent(self):
        row = self.current()
        if row and row.state.value == 'reserved':
            self.host.budget.release_undispatched(*self.key, row.attempt_id)

    def answer(self, attempt, command, raw, guard, stage):
        policy, limits = terms(self.host)
        if any(self.plan[k] != value for k, value in limits.items()):
            raise NativeLaunchError('conflict')
        meter = RequestMeter(self.host.connect, *self.key, attempt,
                             domain='actor:' + command, allowed=guard)
        key = None if policy.free else transport._key()
        admission = meter.begin(raw, policy=policy, output_tokens=limits['output_tokens'],
                                input_tokens=len(raw) + 1024)
        try:
            stage('request_admitted')
            if not guard():
                raise NativeLaunchError('conflict')
            if policy.free:
                answer = self.host.actor_responder(json.loads(raw))
                meter.success(admission, usage=dict(input_tokens=0, output_tokens=0))
            else:
                reply = transport._json(transport._send(transport.FLASH_URL, key, raw))
                if not reply.get('id') or not reply.get('model'):
                    raise NativeLaunchError('invalid_reply')
                meter.success(admission, reply)
                if len(reply['choices']) != 1 or reply['choices'][0]['finish_reason'] != 'stop':
                    raise NativeLaunchError('invalid_reply')
                answer = reply['choices'][0]['message']['content']
            stage('reply_received')
            return answer, str(admission.call_id)
        except BaseException:
            meter.failure(admission)
            raise
        finally:
            meter.fence()

    def settle(self, record, proof):
        """Under the same exclusive operation guard, after every sender stops."""
        row = self.current()
        attempt = UUID(record['attempt_id'])
        if row is None or attempt != row.attempt_id:
            raise NativeLaunchError('conflict')
        with self.host.connect() as conn:
            ids = conn.execute('SELECT call_id FROM mf_spending.calls WHERE account_id=%s AND operation_id=%s',
                               (self.account, self.operation)).fetchall()
        if not ids:
            # Same account lock as RequestMeter.reserve. A stale sender
            # cannot admit a first call once this transition commits.
            with self.host.connect() as conn, conn.transaction():
                self.host.budget._account(conn, self.host.principal, self.account, lock=True)
                fresh = self.host.budget._row(conn, self.account, self.operation)
                if (fresh != row or fresh.state.value not in {'reserved', 'started', 'released'}
                        or conn.execute('SELECT 1 FROM mf_spending.operations WHERE account_id=%s '
                                        'AND operation_id=%s', (self.account, self.operation)).fetchone()):
                    raise NativeLaunchError('conflict')
                conn.execute("UPDATE mf_execution.reservations SET state='released',updated_at=now() "
                             "WHERE account_id=%s AND operation_id=%s AND attempt_id=%s",
                             (self.account, self.operation, attempt))
            return
        if row.state.value == 'started':
            receipt = CompletionReceipt(self.scope.group_id, self.scope.episode_uuid(self.operation),
                                        self.fingerprint, self.evidence)
            self.host.budget.settle(*self.key[:2], self.scope, self.operation, attempt,
                                    self.fingerprint, self.evidence, receipt)
        if ids:
            SpendingLedger(self.host.connect).close(*self.key, attempt,
                call_ids=tuple(item[0] for item in ids), evidence_sha256=proof)

    def held(self):
        row = self.current()
        if not row or row.state.value == 'released':
            return 0
        with self.host.connect() as conn:
            closed, risk = conn.execute(
                'SELECT o.closed_at, sum(c.maximum) FILTER (WHERE c.state IN (\'possible\',\'sent\',\'uncertain\')) '
                'FROM mf_spending.operations o JOIN mf_spending.calls c USING(account_id,operation_id) '
                'WHERE o.account_id=%s AND o.operation_id=%s GROUP BY o.closed_at',
                (self.account, self.operation)).fetchone() or (None, 0)
        return int(risk or 0) if closed else row.ceiling_microusd

    def response_evidence(self, record):
        """Usage can arrive after closure. Never add it to a sealed recording."""
        attempt = UUID(record['attempt_id'])
        with self.host.connect() as conn:
            receipts = conn.execute(
                """SELECT c.call_id,c.input_sha256,c.response_at,o.closed_at
                   FROM mf_spending.calls c JOIN mf_spending.operations o USING(account_id,operation_id)
                   WHERE o.account_id=%s AND o.operation_id=%s AND o.attempt_id=%s
                     AND o.fingerprint=%s AND c.response_at IS NOT NULL""",
                (self.account, self.operation, attempt, self.fingerprint)).fetchall()
        by_id = {key: (inputs, stamp, closed) for key, inputs, stamp, closed in receipts}
        evidence = []
        for index, command in enumerate(record['command_ids']):
            call = uuid5(attempt, f'request-v1:actor:{command}:1') if command else None
            if call not in by_id:
                evidence.append(None)
                continue
            inputs, stamp, closed = by_id[call]
            if inputs != self.plan['bindings'][index][1]:
                raise NativeLaunchError('conflict')
            evidence.append(dict(request_reference=str(call), at=stamp.isoformat(),
                                 after_close=closed is not None and stamp > closed))
        return evidence
