"""Protected actor plans. A durable slot is a one-shot send right, never a retry queue."""
from contextlib import contextmanager, nullcontext
import hashlib
from uuid import UUID, uuid5

from nexaweave_execution.actor_store import ActorStore
from nexaweave_execution.budget import BudgetLedger

from .actor_allowance import Allowance, encode_request, terms
from .actor_artifact import verify
from .actor_owner import restored_owner, session_clock
from .actor_protocol import coverage, render, verify_trace
from .native_launch_client import NativeLaunchError
from .preparation_client import digest, encoded, text

ACTIVE = ('queued', 'running')


class ShortWindow(Exception):
    """Roll back any uncommitted claim when funding consumed the send window."""


def live_clock(owner, plan, index=0):
    return session_clock(owner, plan['context_sha256'], len(plan['recipients']) - index)


def require(condition, code='conflict'):
    if not condition:
        raise NativeLaunchError(code)


def reference(row):
    return dict(schema_version=row.frozen['identity']['schema_version'], launch_id=str(row.run_id),
                launch_sha256=row.launch_sha256)


class ActorOperations:
    def __init__(self, host):
        from flask import g, has_request_context
        self.host = host
        self.store = ActorStore(host.connect)
        self.binding = host.principal, host.scope_dto
        self.root = host.preparation.root
        # The access middleware resolved the immutable grant for this HTTP
        # request. Re-pairing changes the bearer, not this grant incarnation.
        binding = getattr(g, 'project_binding', None) if has_request_context() else None
        self.grant_revision = binding['revision'] if binding else None

    def grant_current(self, plan, *, recheck=False):
        if 'grant_revision' not in plan:
            return True  # Existing recordings retain their original project checks.
        if plan['grant_revision'] != self.grant_revision:
            return False
        return not recheck or self.request_authorized()

    def request_authorized(self):
        from types import SimpleNamespace
        from nexaweave_knowledge.contracts import KnowledgeScope
        from nexaweave_knowledge.project_access import resolve
        scope = KnowledgeScope.model_validate_json(encoded(self.host.scope_dto))
        settings = SimpleNamespace(principal=self.host.principal, display_graph_id=self.host.display_graph_id,
                                   scope=scope, connection=self.host.connect)
        receipt = resolve(settings, 'research_local')
        return (isinstance(receipt, dict) and not receipt['can_initialize']
                and receipt['revision'] == self.grant_revision)

    def source(self, ref, *, generate=False):
        row = self.host._row(ref)
        self.host._current(row)
        if generate:
            require(not row.cancel_requested and self.host.authorization(row)['model_calls_enabled'],
                    'model_calls_disabled')
        return row

    def readable(self, ref):
        try:
            self.source(ref)
            return True
        except Exception as error:
            if getattr(error, 'code', None) in ('conflict', 'tombstoned', 'not_found', 'unauthorized'):
                return False
            raise

    def live(self, row, *, send=False):
        endpoint = self.host.actor_owners.get(row.run_id)
        require(row.frozen['identity'].get('retain_actors') and endpoint and endpoint.ready(),
                'native_launch_unavailable')
        from datetime import timedelta
        from nexaweave_execution.native_launch_store import transaction, _verify_current_preparation
        from nexaweave_execution.native_launch_contracts import native_budget_fingerprint, native_budget_episode
        from nexaweave_knowledge.contracts import KnowledgeScope
        group = KnowledgeScope.model_validate_json(encoded(self.host.scope_dto)).group_id
        with transaction(self.host.connect) as conn:
            current = self.host.store._get(conn, self.host.principal, row.run_id, True)
            require(current.launch_sha256 == row.launch_sha256 and current.request == row.request
                    and current.dispatch_claimed and not current.cancel_requested
                    and current.workflow and current.workflow == row.workflow
                    and current.state in {'queued', 'starting', 'running'})
            _verify_current_preparation(conn, current.request, current.frozen['identity'])
            native = self.host.native._owned(self.host.principal, row.run_id, lock=True, conn=conn)
            now = conn.execute('SELECT clock_timestamp()').fetchone()[0]
            require(native.request == row.request == endpoint.request and native.child and not native.cancel_requested
                    and native.state.value == 'running' and str(native.attempt_id) == endpoint.owner['attempt_id']
                    and native.owner_id == endpoint.owner_id and native.lease_until is not None
                    and native.lease_until > now + timedelta(seconds=15 if send else 0)
                    and str(native.child.instance_id) == endpoint.owner['instance_id'])
            budget = self.host.budget._row(conn, self.host.account_id, row.run_id)
            require(budget and budget.state.value == 'started' and budget.attempt_id == current.budget_attempt_id
                    and budget.fingerprint == native_budget_fingerprint(row.launch_sha256)
                    and budget.ceiling_microusd == self.host.ceiling and budget.scope_group_id == group
                    and budget.episode_id == native_budget_episode(group, row.run_id) and not budget.evidence_ids)
        return endpoint

    @contextmanager
    def boundary(self, payload, *, review=False):
        row = self.source(payload['source'], generate=True)
        if payload['mode'] == 'live':
            owner = self.live(row)
            require(owner.lock.acquire(blocking=False), 'busy')
            try:
                yield owner, row
            finally:
                owner.lock.release()
        else:
            recipients = tuple((item['platform'], item['agent_id'], item['entity_id'])
                               for item in payload.get('recipients', ())) if review else None
            with restored_owner(self.host, row, recipients=recipients) as owner:
                yield owner, row

    def roster(self, owner, row, mode):
        info = owner.info
        require(info and info['roster'])
        context = digest([mode, row.request.artifact_sha256, info, self.binding,
                          owner.owner if mode == 'live' else str(owner.request.source_run_id)])
        available = self.host.budget.status(self.host.principal, self.host.account_id)
        _, pricing = terms(self.host)
        return dict(source=reference(row), mode=mode, round=info['round'], roster=info['roster'],
                    available=True, reason=None, expires_at=owner.expires if mode == 'live' else None,
                    timing=session_clock(owner, context, 1) if mode == 'live' else None,
                    context_sha256=context, checkpoint_sha256=owner.request.checkpoint_sha256,
                    remaining_microusd=available.remaining_microusd, **pricing)

    def history_messages(self, plan):
        previous = plan['predecessor_sha256']
        turns, size = [], 0
        while previous:
            old = self.store.get_by_artifact(*self.binding, previous)
            require(self.grant_current(old['plan']), 'unauthorized')
            self.source(old['plan']['source'])
            require(old['plan']['conversation_key'] == plan['conversation_key']
                    and old['state'] == 'completed' and old['slots'][0]['state'] == 'answered')
            data, _ = verify(self.root, old)
            turn = [dict(role='user', content=data['questions'][0]),
                    dict(role='assistant', content=data['slots'][0]['answer'])]
            size += len(encoded(turn))
            if size > 8192 or len(turns) >= 40:
                break
            turns[:0] = turn
            previous = data['predecessor_sha256']
        return turns, previous

    def freeze(self, payload, owner, row):
        info = self.roster(owner, row, payload['mode'])
        require(payload['context_sha256'] == info['context_sha256'])
        roster = {(r['platform'], r['agent_id']): r for r in info['roster']}
        slots = []
        for slot in payload['recipients']:
            actual = roster.get((slot['platform'], slot['agent_id']))
            require(actual and all(actual[k] == v for k, v in slot.items()))
            slots.append({**slot, 'name': actual['name']})
        count = len(slots)
        require(count <= self.host.limits['max_calls'], 'budget_denied')
        fields = {k: info[k] for k in ('model', 'tariff_sha256', 'slot_ceiling_microusd',
                  'hosted', 'input_bytes', 'output_tokens', 'checkpoint_sha256', 'round')}
        plan = dict(payload, **fields, recipients=slots, project_revision=row.project_revision,
                    source_run_id=str(row.request.source_run_id or row.run_id),
                    account_id=str(self.host.account_id), conversation_key=None,
                    ceiling_microusd=info['slot_ceiling_microusd'] * count)
        if self.grant_revision:
            plan['grant_revision'] = self.grant_revision
        if payload['kind'] == 'interview':
            if payload['predecessor_sha256'] is None:
                plan['conversation_key'] = digest([payload['operation_id'], payload['context_sha256'], slots])
            else:
                previous = self.store.get_by_artifact(*self.binding, payload['predecessor_sha256'])['plan']
                require(previous['context_sha256'] == payload['context_sha256']
                        and previous['language'] == payload['language']
                        and previous['recipients'] == slots and previous['kind'] == 'interview')
                plan['conversation_key'] = previous['conversation_key']
        history, missing = self.history_messages(plan)
        plan.update(history_sha256=digest(history), omitted_history=missing)
        return plan, history

    def inputs(self, owner, plan, index, history, command=None):
        slot = plan['recipients'][index]
        if plan['mode'] == 'restored' and command is None:
            context = owner.contexts[index]
        else:
            context = owner.call('context', platform=slot['platform'], agent_id=slot['agent_id'], command_id=command)
        require(all(slot[k] == context[k] for k in ('platform', 'agent_id', 'entity_id', 'name'))
                and context['round'] == plan['round'])
        raw = encode_request(plan, render(plan, index, context, history))
        return raw, [digest(context), hashlib.sha256(raw).hexdigest()]

    def plan(self, payload):
        if payload['mode'] == 'live':
            source = self.source(payload['source'], generate=True)
            existing = self.store.inflight(*self.binding, payload, source.project_revision, self.host.account_id)
            if existing:
                require(self.grant_current(existing['plan']), 'unauthorized')
                return self.summary(existing)
        with self.boundary(payload, review=True) as (owner, row):
            plan, history = self.freeze(payload, owner, row)
            # Check all message sizes before funding any recipient.
            plan['bindings'] = [self.inputs(owner, plan, i, history)[1] for i in range(len(plan['recipients']))]
            if payload['mode'] == 'live':
                return self.summary(self.store.put(*self.binding, plan))
        # An interrupted scratch read must not leave a hidden saved plan.
        # Recheck the source after cleanup, before committing the review.
        require(self.source(payload['source'], generate=True) == row)
        return self.summary(self.store.put(*self.binding, plan))

    def summary(self, record):
        plan = record['plan']
        data = {k: plan[k] for k in ('operation_id', 'source', 'kind', 'mode', 'round', 'questions',
                'recipients', 'predecessor_sha256', 'language', 'context_sha256', 'model', 'ceiling_microusd',
                'hosted', 'slot_ceiling_microusd', 'omitted_history', 'checkpoint_sha256')}
        data.update({k: record[k] for k in ('plan_sha256', 'created_at', 'state', 'cancel_requested',
                                            'artifact_sha256')})
        data.update(requested=len(record['slots']),
                    answered=sum(bool(s and s['state'] == 'answered') for s in record['slots']),
                    held_microusd=Allowance(self.host, record).held() if record['attempt_id'] else 0)
        data.update(attempt_id=record['attempt_id'], timing=None,
                    outcomes=[s['state'] if s else None for s in record['slots']],
                    stages=[steps[-1] if steps else None for steps in record['progress']])
        if plan['mode'] == 'live':
            endpoint = self.host.actor_owners.get(UUID(plan['source']['launch_id']))
            if endpoint and endpoint.info:
                context = digest(['live', endpoint.request.artifact_sha256, endpoint.info,
                                  self.binding, endpoint.owner])
                if context != plan['context_sha256']:
                    endpoint = None
            data['timing'] = live_clock(endpoint, plan)
        return data

    def sources(self, offset, limit):
        items = []
        for endpoint in self.host.actor_owners.active():
            if endpoint.ready():
                row = self.host.store.get(self.host.principal, endpoint.request.run_id)
                if self.readable(reference(row)):
                    items.append(dict(source=reference(row), mode='live', round=endpoint.info['round'], available=True))
        cursor = 0
        while len(items) <= offset + limit:
            rows = self.host.store.list_checkpoint_plans(
                self.host.principal, self.host.scope_dto['project_id'], offset=cursor, limit=100)
            for row in rows:
                if ((row.request.source_run_id or row.state == 'completed') and not row.cancel_requested
                        and row.frozen['identity']['scope'] == self.host.scope_dto
                        and row.frozen['identity']['display_graph_id'] == self.host.display_graph_id):
                    if self.readable(reference(row)):
                        items.append(dict(source=reference(row), mode='restored', round=None, available=True))
            cursor += len(rows)
            if len(rows) < 100:
                break
        return dict(items=items[offset:offset + limit], more=len(items) > offset + limit)

    def dispatch(self, record, allowance, owner, history):
        plan = record['plan']
        op, attempt = record['operation_id'], record['attempt_id']
        key = (*self.binding, op, attempt)

        def guard(*, sending=False):
            latest = self.store.get(*self.binding, op, record['plan_sha256'])
            require(latest['attempt_id'] == attempt and latest['state'] in ACTIVE
                    and not latest['cancel_requested'] and latest['slots'][index] is None and owner.ready())
            require(self.grant_current(plan, recheck=True), 'unauthorized')
            row = self.source(plan['source'], generate=True)
            if plan['mode'] == 'live':
                require(owner is self.live(row, send=sending and plan['hosted']))
                if sending and not live_clock(owner, plan, index)['admissible']:
                    raise ShortWindow
            else:
                self.host._checkpoint_producer(owner.request, row.frozen['identity']['preparation'])
            return True

        for start in range(0, len(plan['recipients']), 10):
            for index, slot in enumerate(plan['recipients'][start:start + 10], start):
                guard(sending=True)
                cmd = str(uuid5(UUID(attempt), f'actor-slot:{index}'))
                if not self.store.begin_slot(*key, index, cmd, track=True):
                    return
                def stage(name):
                    self.store.stage(*key, index, cmd, name)

                actor = dict(platform=slot['platform'], agent_id=slot['agent_id'])
                raw, binding = self.inputs(owner, plan, index, history, cmd)
                require(binding == plan['bindings'][index])
                stage('context_verified')
                prompt = binding[1]
                answer, call = allowance.answer(attempt, cmd, raw, lambda: guard(sending=True), stage)
                guard()
                outcome = dict(slot, call_id=call, command_id=cmd, answer=None, at=None, coverage=None,
                               reason='missing_reply', state='missing', trace_sha256=None)
                if answer is not None and answer != '':
                    text(answer, 4096, 4096)
                    trace = owner.call('record', **actor, command_id=cmd, prompt_sha256=prompt, answer=answer)
                    verify_trace(trace, slot, cmd, prompt, answer)
                    require(trace['owner'] == owner.owner and trace['entity_id'] == slot['entity_id']
                            and trace['name'] == slot['name'] and trace['position'] == trace['before'] + 1
                            and trace['context_sha256'] == owner.info['context_sha256']
                            and trace['actor_context_sha256'] == binding[0] and trace['round'] == plan['round'])
                    stage('trace_verified')
                    declined = answer.strip() == '[DECLINED]'
                    outcome.update(state='declined' if declined else 'answered', answer=answer,
                                   reason='explicit_decline' if declined else None, at=trace['at'],
                                   coverage=coverage(plan, answer), trace=trace, trace_sha256=trace['trace_sha256'])
                guard()
                self.store.finish_slot(*key, index, cmd, outcome)

    def recover_revoked(self, record):
        """A replacement grant can trigger cleanup, never read the previous grant's work."""
        if (record['state'] not in ACTIVE or self.grant_current(record['plan']) or not self.grant_revision
                or record['plan']['account_id'] != str(self.host.account_id)):
            return
        op = record['operation_id']
        with self.store.guard(*self.binding, op) as acquired:
            if not acquired:
                return
            fresh = self.store.get(*self.binding, op, record['plan_sha256'])
            if (fresh['state'] in ACTIVE and fresh['attempt_id'] == record['attempt_id']
                    and not self.grant_current(fresh['plan']) and self.request_authorized()):
                self.complete(fresh, quarantine=True)

    def complete(self, record, reason='not_dispatched', *, quarantine=False):
        # No provider path here. The exclusive sender has drained or exited.
        key = (*self.binding, record['operation_id'], record['attempt_id'])
        record = self.store.fill_gaps(*key, reason)
        if quarantine or not self.grant_current(record['plan'], recheck=True) or not self.readable(record['plan']['source']):
            # Revoke content without losing the financial and speaker fences.
            proof = digest(['quarantined', record['plan_sha256'], record['command_ids'], record['slots']])
            allowance = Allowance(self.host, record)
            # A process may have closed spending before crashing just before
            # seal. Reuse only an independently reproduced closure proof.
            with self.host.connect() as conn:
                prior = conn.execute(
                    'SELECT closure_sha256 FROM mf_spending.operations WHERE account_id=%s AND operation_id=%s '
                    'AND attempt_id=%s AND fingerprint=%s AND closure_sha256 IS NOT NULL',
                    (allowance.account, allowance.operation, UUID(record['attempt_id']), allowance.fingerprint)
                ).fetchone()
            if prior and prior[0] != proof:
                from .actor_artifact import result
                require(prior[0] == digest(result(record)))
                proof = prior[0]
            allowance.settle(record, proof)
            self.store.seal(*key, 'failed', None)
            if quarantine:
                return
            raise NativeLaunchError('conflict')
        _, proof = verify(self.root, record, publish=True)
        Allowance(self.host, record).settle(record, proof)
        state = 'completed'
        if record['cancel_requested']:
            state = 'cancelled'
        elif any(s['state'] not in ('answered', 'declined') for s in record['slots']):
            state = 'partial'
        return self.store.seal(*key, state, proof)

    def start(self, record):
        plan = record['plan']
        op = record['operation_id']
        with self.store.guard(*self.binding, op) as acquired:
            fresh = self.store.get(*self.binding, op, record['plan_sha256'])
            if not acquired or fresh['state'] != 'planned':
                return self.summary(fresh)
            with self.boundary(plan) as (owner, row):
                frozen, history = self.freeze(plan, owner, row)
                require(frozen == plan)
                require(self.grant_current(plan, recheck=True), 'unauthorized')
                allowance = Allowance(self.host, record)
                # Nested store transactions become savepoints on the same
                # connection. Losing a conversation race rolls back the hold.
                try:
                    with self.host.connect() as conn, conn.transaction():
                        def shared():
                            return nullcontext(conn)
                        if plan['mode'] == 'live' and not live_clock(owner, plan)['admissible']:
                            raise ShortWindow
                        reservation = allowance.reserve(BudgetLedger(shared))
                        require(reservation.state.value == 'reserved')
                        active, won = ActorStore(shared).claim(*self.binding, op, record['plan_sha256'],
                                                               str(reservation.attempt_id))
                        require(won)
                        if plan['mode'] == 'live' and not live_clock(owner, plan)['admissible']:
                            raise ShortWindow
                except ShortWindow:
                    return self.summary(self.store.get(*self.binding, op, record['plan_sha256']))
                reason = 'not_dispatched'
                try:
                    self.host.budget.start(*allowance.key, reservation.attempt_id)
                    self.dispatch(active, allowance, owner, history)
                except ShortWindow:
                    reason = 'short_window'
                except Exception:
                    # Do not retry an ambiguous send. Pending slots stay in
                    # the denominator and the durable call inventory survives.
                    import logging
                    logging.getLogger(__name__).warning('Actor dispatch interrupted, reconciling durable slots')
            return self.summary(self.complete(active, reason))

    def execute(self, action, payload):
        if action == 'sources':
            return self.sources(**payload)
        if action == 'finish':
            endpoint = self.live(self.source(payload['source']))
            return endpoint.call('finish')
        if action == 'roster':
            with self.boundary(payload, review=True) as (owner, row):
                return self.roster(owner, row, payload['mode'])
        if action == 'plan':
            return self.plan(payload)
        if action == 'history':
            limit = payload['limit']
            if payload['offset'] == 0 and self.grant_revision:
                for pending in self.store.pending(*self.binding):
                    self.recover_revoked(pending)
            records = self.store.history(*self.binding, payload['offset'], limit + 1)
            items = []
            for entry in records[:limit]:
                if self.grant_current(entry['plan']) and self.readable(entry['plan']['source']):
                    items.append(self.summary(entry))
            return dict(items=items, more=len(records) > limit)
        op = payload['operation_id']
        key = (*self.binding, op, payload['plan_sha256'])
        record = self.store.get(*key)
        if action == 'status':
            self.recover_revoked(record)
        require(self.grant_current(record['plan']), 'unauthorized')
        self.source(record['plan']['source'])
        if action == 'cancel':
            record = self.store.cancel(*key)
        if record['state'] in ACTIVE:
            with self.store.guard(*self.binding, op) as acquired:
                record = self.store.get(*key)
                if acquired and record['state'] in ACTIVE:
                    record = self.complete(record)
        self.source(record['plan']['source'])
        if action == 'start' and record['state'] == 'planned':
            return self.start(record)
        if action in ('read', 'download'):
            require(record['artifact_sha256'])
            data = verify(self.root, record)[0]
            self.source(record['plan']['source'])
            return data
        data = self.summary(record)
        if action == 'status' and record['attempt_id'] and 'uncertain' in data['outcomes']:
            data['response_evidence'] = Allowance(self.host, record).response_evidence(record)
        return data
