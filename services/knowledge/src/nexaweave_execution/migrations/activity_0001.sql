CREATE SCHEMA mf_activity;

CREATE TABLE mf_activity.schema_migrations (
    version integer PRIMARY KEY CHECK (version = 1),
    checksum text NOT NULL CHECK (checksum ~ '^[0-9a-f]{64}$'),
    schema_checksum text NOT NULL CHECK (schema_checksum ~ '^[0-9a-f]{64}$')
);

-- One immutable row is both the observation and the durable dispatch request.
-- Keep the ledger's operation identity in the same commit as its source bytes.
CREATE TABLE mf_activity.events (
    run_id uuid NOT NULL REFERENCES mf_native_execution.runs(run_id),
    seq integer NOT NULL CHECK (seq > 0),
    event_id uuid NOT NULL UNIQUE,
    group_id text NOT NULL,
    attempt_id uuid NOT NULL,
    instance_id uuid NOT NULL,
    platform text NOT NULL CHECK (platform IN ('twitter','reddit')),
    platform_index integer NOT NULL CHECK (platform_index >= 0),
    native_id bigint CHECK (native_id BETWEEN 0 AND 9007199254740991),
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'
        AND payload ?& ARRAY['platform','native_id','outcome','round','kind']
        AND payload->>'platform' = platform
        AND (payload->>'native_id')::bigint IS NOT DISTINCT FROM native_id),
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    fingerprint text NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    graph_state text NOT NULL DEFAULT 'pending' CHECK (graph_state IN ('pending','blocked','verified')),
    graph_attempt uuid,
    completed_at timestamptz,
    graph_sha256 text CHECK (graph_sha256 ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (run_id, seq),
    UNIQUE (run_id, platform, platform_index),
    UNIQUE (run_id, platform, native_id),
    FOREIGN KEY (group_id, event_id) REFERENCES mf_knowledge.operations(group_id, operation_id),
    FOREIGN KEY (group_id, event_id, graph_attempt)
        REFERENCES mf_knowledge.attempts(group_id, operation_id, attempt_id),
    CHECK ((graph_state = 'verified') = (completed_at IS NOT NULL)),
    CHECK ((graph_state = 'verified') = (graph_sha256 IS NOT NULL)),
    CHECK (graph_state = 'pending' OR graph_attempt IS NOT NULL)
);

CREATE INDEX events_pending ON mf_activity.events(run_id,seq) WHERE graph_state='pending';

CREATE FUNCTION mf_activity.guard_identity() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' OR OLD.graph_state <> 'pending'
       OR (OLD.graph_attempt IS NOT NULL AND NEW.graph_attempt IS DISTINCT FROM OLD.graph_attempt)
       OR (to_jsonb(OLD) - ARRAY['graph_state','graph_attempt','completed_at','graph_sha256'])
          IS DISTINCT FROM
          (to_jsonb(NEW) - ARRAY['graph_state','graph_attempt','completed_at','graph_sha256']) THEN
        RAISE check_violation USING MESSAGE = 'activity_identity_immutable';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER activity_identity_guard BEFORE UPDATE OR DELETE ON mf_activity.events
FOR EACH ROW EXECUTE FUNCTION mf_activity.guard_identity();
