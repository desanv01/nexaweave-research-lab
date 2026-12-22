"""Read a bounded, explicitly projected snapshot. Never serialize an entire SQL row.

Only the immutable business record is exported. Workflow handles, process custody,
deadlines, worker/lease identities, scheduler configuration and cleanup flags have
no representation in this schema. Child selectors use already-owned parent keys.
"""
from datetime import datetime, timezone
from uuid import UUID

PREP = 'mf_preparation.plans'
LAUNCH = 'mf_native_launch.plans'
RUN = 'mf_native_execution.runs'
EVENT = 'mf_activity.events'
SEAL = 'mf_activity.recordings'
PAIR = 'mf_activity.comparisons'
ACTOR = 'mf_actor.operations'
SLOT = 'mf_actor.slots'
CONVERSATION = 'mf_actor.conversations'
REPORT = 'mf_report.plans'
HEAD = 'mf_followup.histories'
TURN = 'mf_followup.turns'
EXPERIMENT = 'mf_experiment.plans'
SNAPSHOT = 'mf_experiment.reports'
ACCOUNT = 'mf_execution.accounts'
RESERVE = 'mf_execution.reservations'
SPEND = 'mf_spending.operations'
CALL = 'mf_spending.calls'
CHARGE = 'mf_spending.events'
INVESTIGATION = 'mf_app.investigations'
CLAIM = 'mf_app.investigation_claims'
QUESTION = 'mf_app.investigation_turns'
ASSESSMENT = 'mf_app.report_assessments'
INTENT = 'mf_app.report_review_intents'
RESULT = 'mf_app.report_review_results'

# Table, natural key, additional columns and, for children, the authorizing
# parent table/column and local column (a fixed json path on older plans).
_SCOPE = 'principal workspace_id project_id project_revision graph_id display_graph_id '
_PLAN = 'principal project_id project_revision '
_TIMES = 'created_at updated_at'
_TABLES = (
    (ACCOUNT, 'account_id', 'principal project_id cap_microusd currency created_at'),
    (RESERVE, 'operation_id', 'account_id fingerprint ceiling_microusd state attempt_id scope_group_id '
     'episode_id evidence_ids receipt error_code ' + _TIMES, ACCOUNT, 'account_id', 'account_id'),
    ('mf_spending.cap_increases', 'approval_sha256', 'account_id principal old_cap new_cap approved_at',
     ACCOUNT, 'account_id', 'account_id'),
    (SPEND, 'operation_id', 'account_id attempt_id fingerprint ceiling closure_sha256 closure_count closed_at',
     ACCOUNT, 'account_id', 'account_id'),
    (CALL, 'call_id', 'account_id operation_id logical_id number input_sha256 policy input_tokens output_tokens '
     'items maximum state created_at possible_at failed_at response_at response calculated confirmed provider_id_sha256',
     ACCOUNT, 'account_id', 'account_id'),
    (CHARGE, 'event_id', 'account_id call_id kind provider_id_sha256 evidence_sha256 amount recorded_at',
     ACCOUNT, 'account_id', 'account_id'),
    (PREP, 'operation_id', _PLAN + 'display_graph_id request_sha256 plan_sha256 frozen state stage completed '
     'attempt_id budget_attempt_id model_calls_started receipt error_code seed_ensemble_id restored_ready_id '
     'controlled_id ' + _TIMES),
    ('mf_preparation.restored_ready', 'operation_id',
     'project_id transfer_sha256 retained_artifact_sha256 artifact_sha256 provenance_sha256 provenance'),
    ('mf_preparation.restored_ready_reconstruction_claims', 'operation_id',
     _PLAN + 'graph_id retained_sha256 material_sha256 reconstruction_sha256 identity_sha256'),
    ('mf_spending.preparation_terms', 'operation_id', 'principal plan_sha256 terms_sha256',
     PREP, 'operation_id', 'operation_id'),
    ('mf_preparation.seed_pairs', 'donor_operation_id', 'principal idempotency_key alternate_operation_id '
     'request_sha256 alternate_frozen receipt', PREP, 'operation_id', 'donor_operation_id'),
    ('mf_preparation.seed_ensembles', 'ensemble_id', 'principal idempotency_key account_id donor_operation_id '
     'request_sha256 receipt', PREP, 'operation_id', 'donor_operation_id'),
    ('mf_preparation.seed_ensemble_members', 'ensemble_id ordinal', 'operation_id launch_id seed',
     'mf_preparation.seed_ensembles', 'ensemble_id', 'ensemble_id'),
    ('mf_preparation.controlled_variants', 'experiment_id', 'principal account_id donor_operation_id '
     'donor_plan_sha256 donor_artifact_sha256 request_sha256', PREP, 'operation_id', 'donor_operation_id'),
    ('mf_preparation.controlled_members', 'experiment_id ordinal', 'operation_id launch_id seed model_label',
     'mf_preparation.controlled_variants', 'experiment_id', 'experiment_id'),
    (LAUNCH, 'run_id', _PLAN + 'preparation_id simulation_id request_sha256 launch_sha256 frozen state '
     'budget_attempt_id receipt cancel_requested error_code updated_at source_run_id intervention'),
    (RUN, 'run_id', _PLAN + 'simulation_id artifact_sha256 runtime_sha256 platforms seed max_rounds '
     'request_fingerprint state cancel_requested attempt_id child_instance_id receipt source_run_id '
     'checkpoint_sha256 intervention ' + _TIMES),
    (EVENT, 'run_id seq', 'event_id group_id attempt_id instance_id platform platform_index native_id payload '
     'sha256 recorded_at fingerprint graph_state graph_attempt completed_at graph_sha256', RUN, 'run_id', 'run_id'),
    (SEAL, 'run_id', 'revision manifest sealed_at', RUN, 'run_id', 'run_id'),
    (PAIR, 'digest', 'control_revision fork_revision result', SEAL, 'revision', 'control_revision'),
    (ACTOR, 'operation_id', 'principal scope_sha256 plan plan_sha256 state cancel_requested attempt_id '
     'artifact_sha256 created_at', LAUNCH, 'run_id', "plan #>> '{source,launch_id}'"),
    (SLOT, 'operation_id ordinal', 'platform agent_id entity_id command_id outcome outcome_sha256',
     ACTOR, 'operation_id', 'operation_id'),
    (CONVERSATION, 'scope_sha256 conversation_key', 'principal active_operation head_sha256',
     ACTOR, 'scope_sha256', 'scope_sha256'),
    (REPORT, 'report_id', 'principal plan_sha256 declaration_sha256 frozen state attempt_id receipt manifest '
     'progress cancel_requested first_possible_request error_code ' + _TIMES),
    (HEAD, 'report_id', 'principal report_plan_sha256 head_sha256 total_completed active_turn_id updated_at',
     REPORT, 'report_id', 'report_id'),
    (TURN, 'turn_id', 'principal report_id plan_sha256 frozen state attempt_id receipt manifest answer_sha256 '
     'answer_prefix answer_characters published_head_sha256 progress cancel_requested first_possible_request '
     'error_code ' + _TIMES, HEAD, 'report_id', 'report_id'),
    (EXPERIMENT, 'experiment_id', _PLAN + 'scope_sha256 revision body created_at'),
    (SNAPSHOT, 'experiment_id digest', 'snapshot created_at', EXPERIMENT, 'experiment_id', 'experiment_id'),
    (INVESTIGATION, 'operation_id', _PLAN + 'display_id request_sha256 dependencies result created_at'),
    (CLAIM, 'operation_id display_id edge_id', 'project_id version_sha256 observed',
     INVESTIGATION, 'operation_id', 'operation_id'),
    (QUESTION, 'operation_id', 'investigation_id principal display_graph_id request_sha256 result result_sha256 '
     'created_at', INVESTIGATION, 'operation_id', 'investigation_id'),
    (ASSESSMENT, 'intent_id', _SCOPE + 'target_key claim_id ordinal expected binding verdict reason request_sha256 '
     'recorded_at receipt_sha256'),
    (INTENT, 'operation_id', _SCOPE + 'parent_id kind request request_sha256 recorded_at receipt_sha256'),
    (RESULT, 'operation_id', 'status result receipt_sha256', INTENT, 'operation_id', 'operation_id'),
)
TABLES = {t: (keys.split(), (keys + ' ' + rest).split(), parent) for t, keys, rest, *parent in _TABLES}


def _wire(value):
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    return value


def collect(conn, project_id, principal):
    """The caller controls the snapshot transaction and rechecks permissions at publication."""
    owner = conn.execute('SELECT workspace_id,current_revision FROM mf_app.projects '
                         'WHERE project_id=%s AND principal=%s', (project_id, principal)).fetchone()
    if not owner:
        raise ValueError('history unavailable')
    history = {'origin': [dict(project_id=str(project_id), principal=principal,
                               workspace_id=str(owner[0]), project_revision=owner[1], version=1)]}
    reports = {}
    for table, (keys, fields, parent) in TABLES.items():
        bucket = history[table] = []
        # Installations without a particular optional subsystem have no rows for it.
        if conn.execute('SELECT to_regclass(%s)', (table,)).fetchone()[0] is None:
            continue
        conditions, params = [], []
        if 'principal' in fields:
            conditions.append('principal=%s')
            params.append(principal)
        if 'project_id' in fields:
            conditions.append('project_id=%s')
            params.append(project_id)
        if table == REPORT:
            conditions.append("frozen #>> '{identity,binding,scope,project_id}'=%s")
            params.append(str(project_id))
        if parent:
            target, column, local = parent
            values = sorted({row[column] for row in history[target]})
            if not values:
                continue
            conditions.append(f'({local})::text=ANY(%s::text[])')
            params.append(values)
        expressions = list(fields)
        if table == PREP:
            # Older supported preparation catalogs predate one or more
            # explicitly opt-in authority extensions. Never infer membership.
            available = {r[0] for r in conn.execute(
                "SELECT attname FROM pg_attribute WHERE attrelid='mf_preparation.plans'::regclass "
                "AND attnum>0 AND NOT attisdropped")}
            if available:
                for field, sibling in (('seed_ensemble_id','seed_ensembles'),
                                       ('restored_ready_id','restored_ready'),
                                       ('controlled_id','controlled_variants')):
                    if field not in available:
                        if conn.execute('SELECT to_regclass(%s)', ('mf_preparation.'+sibling,)).fetchone()[0]:
                            raise ValueError('inconsistent preparation catalog')
                        expressions[fields.index(field)] = 'NULL::uuid AS ' + field
        projection = ','.join(expressions) + (',report' if table == SNAPSHOT else '')
        query = (f"SELECT {projection} FROM {table} WHERE {' AND '.join(conditions)} "
                 f"ORDER BY {','.join(keys)} LIMIT 100001")
        for record in conn.execute(query, params):
            if len(bucket) >= 100000:
                raise ValueError('history exceeds limit')
            if table == SNAPSHOT:
                reports[record[1]] = bytes(record[-1])
                record = record[:-1]
            bucket.append(dict(zip(fields, map(_wire, record), strict=True)))
    return history, reports
