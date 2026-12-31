"""PostgreSQL actor intent, one-shot delivery claims and immutable outcomes."""
from contextlib import contextmanager
from datetime import UTC
import hashlib
from importlib.resources import files
from uuid import UUID, uuid5

import psycopg
from psycopg.types.json import Jsonb
from nexaweave_storage.transaction_settings import apply_runtime_settings

from .actor_contracts import (
    ACTIVE, TERMINAL, SPEAKER, STAGES, ActorError, checksum, digest, gap, owner, require,
    text, uuid_string, validate_outcome, validate_plan,
)
from .native_run_store import _catalog_v3_receipt


def _definitions(conn):
    queries = (
        """SELECT c.relname,a.attnum,a.attname,format_type(a.atttypid,a.atttypmod),
                  a.attnotnull,pg_get_expr(d.adbin,d.adrelid)
           FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
           LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
           WHERE c.relnamespace='mf_actor'::regnamespace AND c.relkind='r'
             AND a.attnum>0 AND NOT a.attisdropped ORDER BY c.relname,a.attnum""",
        """SELECT conrelid::regclass::text,conname,contype,pg_get_constraintdef(oid,true),
                  condeferrable,condeferred FROM pg_constraint
           WHERE connamespace='mf_actor'::regnamespace ORDER BY 1,2""",
        """SELECT i.indexrelid::regclass::text,pg_get_indexdef(i.indexrelid)
           FROM pg_index i JOIN pg_class c ON i.indrelid=c.oid
           WHERE c.relnamespace='mf_actor'::regnamespace ORDER BY 1""",
    )
    return digest([conn.execute(query).fetchall() for query in queries])


def migrate(connection):
    """Install in one transaction. Never adopt private v6 or repair a drifted schema."""
    try:
        sql = files('nexaweave_execution').joinpath('migrations/actor_0001.sql').read_text('utf-8')
        checksum_sql = hashlib.sha256(sql.encode()).hexdigest()
        with connection.transaction():
            connection.execute("SET LOCAL statement_timeout='10s'")
            connection.execute("SET LOCAL lock_timeout='5s'")
            connection.execute('SET LOCAL search_path=pg_catalog')
            connection.execute('SELECT pg_advisory_xact_lock(720105,8)')
            connection.execute('SELECT pg_advisory_xact_lock(720105,11)')
            if connection.execute("SELECT to_regnamespace('mf_native_launch') IS NOT NULL").fetchone()[0]:
                versions = connection.execute(
                    'SELECT version FROM mf_native_launch.schema_migrations ORDER BY version').fetchall()
                require(versions == [(1,), (2,), (3,), (4,), (5,), (6,)], 'actor_launch_schema_mismatch')
            exists = connection.execute("SELECT to_regnamespace('mf_actor') IS NOT NULL").fetchone()[0]
            if not exists:
                connection.execute(sql)
            catalog = _catalog_v3_receipt(connection, 'mf_actor', [], _definitions)
            if exists:
                rows = connection.execute(
                    'SELECT version,checksum,schema_checksum FROM mf_actor.schema_migrations').fetchall()
                require(rows == [(1, checksum_sql, catalog)], 'actor_unavailable')
            else:
                connection.execute('INSERT INTO mf_actor.schema_migrations VALUES(1,%s,%s)',
                                   (checksum_sql, catalog))
    except (OSError, psycopg.Error):
        raise ActorError('actor_unavailable') from None


@contextmanager
def transaction(factory):
    try:
        with factory() as conn, conn.transaction():
            apply_runtime_settings(conn, (
                "SET LOCAL statement_timeout='5s'",
                "SET LOCAL lock_timeout='2s'",
                "SET LOCAL idle_in_transaction_session_timeout='10s'",
                "SET LOCAL search_path=pg_catalog",
            ))
            yield conn
    except psycopg.IntegrityError:
        raise ActorError('conflict') from None
    except psycopg.Error:
        raise ActorError('actor_unavailable') from None


# One statement returns a consistent snapshot for cold reads and history. Writers
# first lock the operation in a separate statement, then read the winning version.
_SELECT = """
    SELECT o.operation_id,o.plan,o.plan_sha256,o.state,o.cancel_requested,
           o.attempt_id,o.artifact_sha256,o.created_at,
           (SELECT jsonb_agg(jsonb_build_array(s.ordinal,s.platform,s.agent_id,s.entity_id,
                       s.command_id,s.outcome,s.outcome_sha256) ORDER BY s.ordinal)
            FROM mf_actor.slots s WHERE s.operation_id=o.operation_id)
    FROM mf_actor.operations o WHERE o.principal=%s AND o.scope_sha256=%s
"""


def _proof(record, index, command, outcome):
    return digest([record['plan_sha256'], record['attempt_id'], index, command, outcome])


def _record(raw):
    if raw is None:
        raise ActorError('not_found')
    op, plan, fingerprint, state, cancelled, attempt, artifact, created, rows = raw
    try:
        validate_plan(plan)
        require(str(op) == plan['operation_id'] and fingerprint == digest(plan))
        require(type(rows) is list and len(rows) == len(plan['recipients']))
        record = dict(operation_id=str(op), plan=plan, plan_sha256=fingerprint, state=state,
                      cancel_requested=cancelled, attempt_id=str(attempt) if attempt else None,
                      artifact_sha256=artifact, created_at=created.astimezone(UTC).isoformat(),
                      slots=[], command_ids=[], progress=[])
        for index, row in enumerate(rows):
            ordinal, platform, agent, entity, command, outcome, proof = row
            recipient = plan['recipients'][index]
            require(ordinal == index and (platform, agent, entity) == (
                recipient['platform'], recipient['agent_id'], recipient['entity_id']))
            if command is not None:
                require(attempt is not None and state != 'queued')
            if outcome is not None:
                require(state != 'planned' and proof == _proof(record, index, command, outcome))
                validate_outcome(plan, index, command, outcome)
            else:
                require(state not in TERMINAL and proof is None)
            record['progress'].append(outcome.get('progress', []) if outcome else [])
            if outcome and outcome.get('provisional'):
                require(state == 'running')
                outcome = None
            record['slots'].append(outcome)
            record['command_ids'].append(command)
        return record
    except (ActorError, ValueError, KeyError, TypeError):
        raise ActorError('actor_uncertain') from None


def _get(conn, binding, op, lock=False, fingerprint=None):
    args = (*binding, uuid_string(op))
    if lock:
        conn.execute('SELECT operation_id FROM mf_actor.operations '
                     'WHERE principal=%s AND scope_sha256=%s AND operation_id=%s FOR UPDATE', args)
    record = _record(conn.execute(_SELECT + ' AND o.operation_id=%s', args).fetchone())
    if fingerprint is not None:
        require(checksum(fingerprint) == record['plan_sha256'])
    return record


_NO_INDEX = object()


def _attempt(conn, binding, operation_id, attempt_id, index=_NO_INDEX):
    row = _get(conn, binding, operation_id, lock=True)
    uuid_string(attempt_id)
    require(row['attempt_id'] == attempt_id)
    if index is not _NO_INDEX:
        require(type(index) is int and 0 <= index < len(row['slots']))
    return row


def _save(conn, row, index, outcome):
    command = row['command_ids'][index]
    progress = row['progress'][index]
    if progress and not outcome.get('provisional'):
        outcome = dict(outcome, progress=progress)
    validate_outcome(row['plan'], index, command, outcome)
    proof = _proof(row, index, command, outcome)
    saved = conn.execute(
        """UPDATE mf_actor.slots SET outcome=%s,outcome_sha256=%s
           WHERE operation_id=%s AND ordinal=%s AND
               (outcome IS NULL OR outcome->>'provisional'='true')""",
        (Jsonb(outcome), proof, row['operation_id'], index))
    require(saved.rowcount == 1)


def _undispatched(conn, row, index):
    # _attempt holds the operation lock. A surviving sender cannot advance
    # request_admitted after this slot is closed, and cannot send without it.
    # Keep legacy commands and any ambiguous metering evidence uncertain.
    progress = row['progress'][index]
    if not progress or progress[-1]['stage'] not in ('claimed', 'context_verified'):
        return False
    command = row['command_ids'][index]
    reference = uuid5(UUID(row['attempt_id']), f'request-v1:actor:{command}:1')
    receipt = conn.execute(
        'SELECT state,possible_at FROM mf_spending.calls WHERE account_id=%s AND operation_id=%s AND call_id=%s',
        (row['plan']['account_id'], row['operation_id'], reference)).fetchone()
    return receipt is None or receipt == ('released', None)


def _gaps(conn, row, reason):
    for index, slot in enumerate(row['slots']):
        if slot is None:
            command = row['command_ids'][index]
            unsent = command is not None and _undispatched(conn, row, index)
            outcome = gap(row['plan']['recipients'][index], None if unsent else command,
                          row['cancel_requested'], 'not_dispatched' if unsent else reason)
            if unsent:
                outcome['predispatch'] = True
            _save(conn, row, index, outcome)


def _stage(conn, row, index, stage):
    # A crash leaves a conservative, hashed uncertain outcome. Only the holder
    # of the original open command may advance it, before gap closure.
    progress = row['progress'][index]
    require(len(progress) < len(STAGES) and STAGES[len(progress)] == stage)
    now = conn.execute('SELECT clock_timestamp()').fetchone()[0].astimezone(UTC).isoformat()
    outcome = gap(row['plan']['recipients'][index], row['command_ids'][index], False, None)
    outcome.update(provisional=True, progress=[*progress, dict(stage=stage, at=now)])
    _save(conn, row, index, outcome)


def _questions(plan):
    questions = plan['questions']
    if plan['kind'] == 'batch' and all(q == questions[0] for q in questions):
        return questions[:1]
    return questions


def _intent(plan):
    # A new interview's conversation key is derived from its randomly chosen ID.
    # A follow-up is already bound to the exact preceding artifact.
    intent = {k: v for k, v in plan.items() if k not in ('operation_id', 'conversation_key', 'repeat_of')}
    intent['questions'] = _questions(plan)
    return intent


def _matching(conn, binding, plan):
    intent = _intent(plan)
    key = bytes.fromhex(digest(['actor_intent', *binding, intent]))
    conn.execute('SELECT pg_advisory_xact_lock(%s)', (int.from_bytes(key[:8], 'big', signed=True),))
    # Keep the stored review verbatim, including older per-account arrays.
    alternate = intent
    if intent['kind'] == 'batch' and len(intent['questions']) == 1:
        alternate = dict(intent, questions=intent['questions'] * len(intent['recipients']))
    raw = conn.execute(_SELECT + """
        AND (o.plan - 'operation_id' - 'conversation_key' - 'repeat_of') IN (%s, %s)
        ORDER BY (o.state IN ('queued','running')) DESC,o.created_at DESC,o.operation_id DESC LIMIT 1""",
        (*binding, Jsonb(intent), Jsonb(alternate))).fetchone()
    return _record(raw) if raw else None


def _reserve_head(conn, binding, plan):
    key = plan.get('conversation_key')
    if key is None:
        return
    args = (*binding, key)
    conn.execute("""INSERT INTO mf_actor.conversations(principal,scope_sha256,conversation_key)
                    VALUES(%s,%s,%s) ON CONFLICT DO NOTHING""", args)
    active, head = conn.execute(
        """SELECT active_operation,head_sha256 FROM mf_actor.conversations
           WHERE principal=%s AND scope_sha256=%s AND conversation_key=%s FOR UPDATE""", args).fetchone()
    require(active is None, 'busy')
    require(head == plan.get('predecessor_sha256'))
    if head is not None:
        parent = _record(conn.execute(_SELECT + ' AND o.artifact_sha256=%s', (*binding, head)).fetchone())
        previous = parent['plan']
        require(parent['state'] == 'completed' and previous.get('conversation_key') == key)
        require(previous['source'] == plan['source'] and previous['mode'] == plan['mode'])
        require(all(previous['recipients'][0][k] == plan['recipients'][0][k] for k in SPEAKER))
    conn.execute("""UPDATE mf_actor.conversations SET active_operation=%s
                    WHERE principal=%s AND scope_sha256=%s AND conversation_key=%s""",
                 (plan['operation_id'], *args))


class ActorStore:
    def __init__(self, connection_factory):
        require(callable(connection_factory), 'actor_unavailable')
        self.connect = connection_factory

    @contextmanager
    def guard(self, principal, scope, operation_id):
        """Nonblocking sender/recovery mutex. Session lock, no long transaction.

        The caller must still fence any external owner before filling gaps. Loss
        of this database session alone does not prove a command was never sent.
        """
        uuid_string(operation_id)
        key = bytes.fromhex(digest(['actor_guard', *owner(principal, scope), operation_id]))
        args = (int.from_bytes(key[:8], 'big', signed=True),)
        try:
            with self.connect() as conn:
                original = conn.autocommit
                conn.autocommit = True
                try:
                    won = conn.execute('SELECT pg_catalog.pg_try_advisory_lock(%s)', args).fetchone()[0]
                    try:
                        yield won
                    finally:
                        if won:
                            require(conn.execute('SELECT pg_catalog.pg_advisory_unlock(%s)', args)
                                    .fetchone()[0], 'actor_uncertain')
                finally:
                    conn.autocommit = original
        except psycopg.Error:
            raise ActorError('actor_unavailable') from None

    def put(self, principal, scope, plan):
        binding = owner(principal, scope)
        validate_plan(plan)
        op = plan['operation_id']
        fingerprint = digest(plan)
        with transaction(self.connect) as conn:
            if 'bindings' in plan:
                match = _matching(conn, binding, plan)
                existing = conn.execute(_SELECT + ' AND o.operation_id=%s', (*binding, op)).fetchone()
                if existing:
                    record = _record(existing)
                    require(record['plan_sha256'] == fingerprint)
                    return record
                if match:
                    reference = dict(operation_id=match['operation_id'], plan_sha256=match['plan_sha256'])
                    if match['state'] not in TERMINAL or plan.get('repeat_of') != reference:
                        return match
                else:
                    require('repeat_of' not in plan)
            inserted = conn.execute(
                """INSERT INTO mf_actor.operations(operation_id,principal,scope_sha256,plan,plan_sha256)
                   VALUES(%s,%s,%s,%s,%s) ON CONFLICT(operation_id) DO NOTHING RETURNING operation_id""",
                (op, *binding, Jsonb(plan), fingerprint)).fetchone()
            if inserted:
                conn.execute(
                    """INSERT INTO mf_actor.slots(operation_id,ordinal,platform,agent_id,entity_id)
                       SELECT operation_id, n-1, r->>'platform', (r->>'agent_id')::int,
                              (r->>'entity_id')::uuid
                       FROM mf_actor.operations,
                         jsonb_array_elements(plan->'recipients') WITH ORDINALITY AS recipients(r,n)
                       WHERE operation_id=%s""", (op,))
            return _get(conn, binding, op, fingerprint=fingerprint)

    def get(self, principal, scope, operation_id, plan_sha256=None):
        with transaction(self.connect) as conn:
            return _get(conn, owner(principal, scope), operation_id, fingerprint=plan_sha256)

    def inflight(self, principal, scope, draft, revision, account):
        """Find a matching sender even while it owns the live actor pipe."""
        fields = {k: v for k, v in draft.items() if k not in ('operation_id', 'repeat_of', 'recipients', 'questions')}
        fields.update(project_revision=revision, account_id=str(account))
        with transaction(self.connect) as conn:
            rows = conn.execute(_SELECT + " AND o.state IN ('queued','running') AND o.plan @> %s",
                                (*owner(principal, scope), Jsonb(fields)))
            for raw in rows:
                row = _record(raw)
                plan = row['plan']
                if (all(plan[k] == v for k, v in fields.items()) and _questions(plan) == _questions(draft)
                        and draft['recipients'] ==
                        [{k: slot[k] for k in SPEAKER if k != 'name'} for slot in plan['recipients']]):
                    return row

    def get_by_artifact(self, principal, scope, artifact_sha256):
        with transaction(self.connect) as conn:
            return _record(conn.execute(_SELECT + ' AND o.artifact_sha256=%s',
                                        (*owner(principal, scope), checksum(artifact_sha256))).fetchone())

    def history(self, principal, scope, offset, limit):
        require(type(offset) is int and 0 <= offset <= 2**31 - 1)
        require(type(limit) is int and 1 <= limit <= 101)
        with transaction(self.connect) as conn:
            rows = conn.execute(_SELECT + ' ORDER BY o.created_at DESC,o.operation_id DESC LIMIT %s OFFSET %s',
                                (*owner(principal, scope), limit, offset))
            return [_record(row) for row in rows]

    def pending(self, principal, scope):
        with transaction(self.connect) as conn:
            rows = conn.execute(_SELECT + " AND o.state IN ('queued','running') ORDER BY o.created_at,o.operation_id",
                                owner(principal, scope))
            return [_record(row) for row in rows]

    def claim(self, principal, scope, operation_id, plan_sha256, attempt_id):
        binding = owner(principal, scope)
        uuid_string(attempt_id)
        with transaction(self.connect) as conn:
            row = _get(conn, binding, operation_id, True, checksum(plan_sha256))
            if row['state'] != 'planned':
                return row, False
            if 'bindings' in row['plan']:
                require(_matching(conn, binding, row['plan'])['operation_id'] == operation_id)
            _reserve_head(conn, binding, row['plan'])
            conn.execute("UPDATE mf_actor.operations SET state='queued',attempt_id=%s WHERE operation_id=%s",
                         (attempt_id, operation_id))
            return _get(conn, binding, operation_id), True

    def begin_slot(self, principal, scope, operation_id, attempt_id, index, command_id, *, track=False):
        uuid_string(command_id)
        with transaction(self.connect) as conn:
            row = _attempt(conn, owner(principal, scope), operation_id, attempt_id, index)
            if (row['state'] not in ACTIVE or row['cancel_requested']
                    or row['command_ids'][index] is not None or row['slots'][index] is not None):
                return False
            conn.execute('UPDATE mf_actor.slots SET command_id=%s WHERE operation_id=%s AND ordinal=%s',
                         (command_id, operation_id, index))
            conn.execute("UPDATE mf_actor.operations SET state='running' WHERE operation_id=%s",
                         (operation_id,))
            if track:
                row['command_ids'][index] = command_id
                _stage(conn, row, index, 'claimed')
            return True

    def stage(self, principal, scope, operation_id, attempt_id, index, command_id, stage):
        with transaction(self.connect) as conn:
            row = _attempt(conn, owner(principal, scope), operation_id, attempt_id, index)
            require(row['state'] == 'running' and row['slots'][index] is None
                    and row['command_ids'][index] == str(uuid_string(command_id)))
            _stage(conn, row, index, stage)

    def finish_slot(self, principal, scope, operation_id, attempt_id, index, command_id, outcome):
        uuid_string(command_id)
        binding = owner(principal, scope)
        with transaction(self.connect) as conn:
            row = _attempt(conn, binding, operation_id, attempt_id, index)
            require(row['command_ids'][index] == command_id)
            require('provisional' not in outcome and 'progress' not in outcome)
            if row['progress'][index]:
                progress = row['progress'][index]
                require(progress[-1]['stage'] == ('trace_verified' if outcome['state'] in ('answered', 'declined')
                                                 else 'reply_received'))
                outcome = dict(outcome, progress=progress)
            validate_outcome(row['plan'], index, command_id, outcome)
            if row['slots'][index] is not None:
                require(digest(row['slots'][index]) == digest(outcome))
                return row
            require(row['state'] == 'running' and not row['cancel_requested'])
            _save(conn, row, index, outcome)
            return _get(conn, binding, operation_id)

    def cancel(self, principal, scope, operation_id, plan_sha256):
        binding = owner(principal, scope)
        with transaction(self.connect) as conn:
            row = _get(conn, binding, operation_id, True, checksum(plan_sha256))
            if row['state'] in TERMINAL or row['cancel_requested']:
                return row
            if row['state'] == 'planned':
                row['cancel_requested'] = True
                _gaps(conn, row, 'cancelled_before_send')
            conn.execute("""UPDATE mf_actor.operations SET cancel_requested=true,
                            state=CASE WHEN state='planned' THEN 'cancelled' ELSE state END
                            WHERE operation_id=%s""", (operation_id,))
            return _get(conn, binding, operation_id)

    def fill_gaps(self, principal, scope, operation_id, attempt_id, reason='not_dispatched'):
        """After sender drain, preserve every outcome and close remaining slots once."""
        text(reason, 512)
        binding = owner(principal, scope)
        with transaction(self.connect) as conn:
            row = _attempt(conn, binding, operation_id, attempt_id)
            if row['state'] in ACTIVE:
                _gaps(conn, row, reason)
            return _get(conn, binding, operation_id)

    def seal(self, principal, scope, operation_id, attempt_id, state, artifact_sha256):
        binding = owner(principal, scope)
        require(state in TERMINAL)
        if artifact_sha256 is not None:
            checksum(artifact_sha256)
        with transaction(self.connect) as conn:
            row = _attempt(conn, binding, operation_id, attempt_id)
            if row['cancel_requested'] and state != 'failed':
                state = 'cancelled'
            if row['state'] in TERMINAL:
                require((row['state'], row['artifact_sha256']) == (state, artifact_sha256))
                return row
            require(all(row['slots']))
            if state == 'completed':
                require(all(slot['state'] in ('answered', 'declined') for slot in row['slots']))
            if state == 'cancelled':
                require(row['cancel_requested'])
            conn.execute('UPDATE mf_actor.operations SET state=%s,artifact_sha256=%s WHERE operation_id=%s',
                         (state, artifact_sha256, operation_id))
            key = row['plan'].get('conversation_key')
            if key is not None:
                advance = state == 'completed' and row['slots'][0]['state'] == 'answered'
                changed = conn.execute(
                    """UPDATE mf_actor.conversations SET active_operation=NULL,
                       head_sha256=COALESCE(%s,head_sha256) WHERE principal=%s AND scope_sha256=%s
                       AND conversation_key=%s AND active_operation=%s""",
                    (artifact_sha256 if advance else None, *binding, key, operation_id))
                require(changed.rowcount == 1)
            return _get(conn, binding, operation_id)
