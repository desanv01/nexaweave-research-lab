CREATE SCHEMA mf_actor;

CREATE TABLE mf_actor.schema_migrations (
    version integer PRIMARY KEY CHECK (version = 1),
    checksum text NOT NULL CHECK (checksum ~ '^[0-9a-f]{64}$'),
    schema_checksum text NOT NULL CHECK (schema_checksum ~ '^[0-9a-f]{64}$')
);

-- One frozen plan contains the ordered questions and assignments. The attempt
-- is the external reservation/dispatch reference. No second allowance lives here.
CREATE TABLE mf_actor.operations (
    operation_id uuid PRIMARY KEY,
    principal text NOT NULL CHECK (length(principal) BETWEEN 1 AND 128),
    scope_sha256 text NOT NULL CHECK (scope_sha256 ~ '^[0-9a-f]{64}$'),
    plan jsonb NOT NULL CHECK (jsonb_typeof(plan) = 'object' AND octet_length(plan::text) <= 1048576),
    plan_sha256 text NOT NULL CHECK (plan_sha256 ~ '^[0-9a-f]{64}$'),
    state text NOT NULL DEFAULT 'planned' CHECK (state IN
        ('planned','queued','running','completed','partial','cancelled','uncertain','failed')),
    cancel_requested boolean NOT NULL DEFAULT false,
    attempt_id uuid UNIQUE,
    artifact_sha256 text UNIQUE CHECK (artifact_sha256 ~ '^[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (plan->>'operation_id' = operation_id::text),
    CHECK (state IN ('planned','cancelled') OR attempt_id IS NOT NULL),
    CHECK (state <> 'planned' OR (attempt_id IS NULL AND NOT cancel_requested)),
    CHECK (state <> 'cancelled' OR cancel_requested),
    CHECK (state NOT IN ('planned','queued','running') OR artifact_sha256 IS NULL),
    CHECK (state NOT IN ('completed','partial') OR artifact_sha256 IS NOT NULL)
);
CREATE INDEX actor_history ON mf_actor.operations
    (principal, scope_sha256, created_at DESC, operation_id DESC);
CREATE INDEX actor_pending ON mf_actor.operations
    (principal, scope_sha256, created_at, operation_id) WHERE state IN ('queued','running');

-- A null command is positive evidence that the slot never started. A command
-- with no outcome is a possible send. It cannot be replaced or dispatched again.
CREATE TABLE mf_actor.slots (
    operation_id uuid NOT NULL REFERENCES mf_actor.operations,
    ordinal integer NOT NULL CHECK (ordinal >= 0),
    platform text NOT NULL CHECK (platform IN ('twitter','reddit')),
    agent_id integer NOT NULL CHECK (agent_id >= 0),
    entity_id uuid NOT NULL,
    command_id uuid UNIQUE,
    outcome jsonb CHECK (jsonb_typeof(outcome) = 'object' AND octet_length(outcome::text) <= 131072),
    outcome_sha256 text CHECK (outcome_sha256 ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (operation_id, ordinal),
    UNIQUE (operation_id, platform, agent_id),
    UNIQUE (operation_id, platform, entity_id),
    CHECK ((outcome IS NULL) = (outcome_sha256 IS NULL)),
    CHECK (command_id IS NOT NULL OR outcome IS NULL OR outcome->>'state' IN ('unavailable','cancelled'))
);
CREATE UNIQUE INDEX actor_call_once ON mf_actor.slots ((outcome->>'call_id'))
    WHERE outcome->>'call_id' IS NOT NULL;
CREATE UNIQUE INDEX actor_trace_once ON mf_actor.slots ((outcome->>'trace_sha256'))
    WHERE outcome->>'trace_sha256' IS NOT NULL;

-- A committed head changes only when a new interview answer is sealed.
CREATE TABLE mf_actor.conversations (
    principal text NOT NULL,
    scope_sha256 text NOT NULL,
    conversation_key text NOT NULL CHECK (conversation_key ~ '^[0-9a-f]{64}$'),
    active_operation uuid UNIQUE REFERENCES mf_actor.operations,
    head_sha256 text UNIQUE REFERENCES mf_actor.operations(artifact_sha256),
    PRIMARY KEY (principal, scope_sha256, conversation_key)
);
