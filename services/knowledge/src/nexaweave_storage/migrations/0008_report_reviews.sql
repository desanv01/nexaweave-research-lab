-- The head is the last append for an exact scoped claim. Only one root
-- and one successor per predecessor can commit, even on a lost reply.
CREATE TABLE mf_app.report_assessments (
    intent_id uuid PRIMARY KEY,
    principal text COLLATE "C" NOT NULL,
    workspace_id uuid NOT NULL,
    project_id uuid NOT NULL,
    project_revision integer NOT NULL,
    graph_id uuid NOT NULL,
    display_graph_id text COLLATE "C" NOT NULL,
    target_key text NOT NULL CHECK (target_key ~ '^[0-9a-f]{64}$'),
    claim_id text NOT NULL CHECK (claim_id ~ '^[0-9a-f]{64}$'),
    ordinal bigint GENERATED ALWAYS AS IDENTITY,
    expected uuid UNIQUE REFERENCES mf_app.report_assessments(intent_id),
    binding json NOT NULL CHECK (json_typeof(binding) = 'object'),
    verdict text NOT NULL CHECK (verdict IN ('supported','contradicted','insufficient')),
    reason text NOT NULL CHECK (char_length(reason) BETWEEN 1 AND 8192),
    request_sha256 text NOT NULL CHECK (request_sha256 ~ '^[0-9a-f]{64}$'),
    recorded_at timestamptz NOT NULL,
    receipt_sha256 text NOT NULL CHECK (receipt_sha256 ~ '^[0-9a-f]{64}$'),
    FOREIGN KEY (project_id,project_revision) REFERENCES mf_app.project_revisions(project_id,revision),
    CHECK (expected IS DISTINCT FROM intent_id)
);
CREATE UNIQUE INDEX report_assessment_root ON mf_app.report_assessments
    (project_id,project_revision,graph_id,principal,target_key,claim_id) WHERE expected IS NULL;
CREATE INDEX report_assessment_history ON mf_app.report_assessments
    (project_id,project_revision,graph_id,principal,target_key,ordinal);

-- Absence of a terminal row means reserved. A retry never acquires authority
-- to dispatch an existing operation, including one with an uncertain outcome.
CREATE TABLE mf_app.report_review_intents (
    operation_id uuid PRIMARY KEY,
    principal text COLLATE "C" NOT NULL,
    workspace_id uuid NOT NULL,
    project_id uuid NOT NULL,
    project_revision integer NOT NULL,
    graph_id uuid NOT NULL,
    display_graph_id text COLLATE "C" NOT NULL,
    parent_id uuid REFERENCES mf_app.report_review_intents(operation_id),
    kind text NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_]{0,63}$'),
    request json NOT NULL CHECK (json_typeof(request) = 'object'
        AND (request->>'kind' = kind) IS TRUE
        AND (request->>'plan_sha256' ~ '^[0-9a-f]{64}$') IS TRUE),
    request_sha256 text NOT NULL CHECK (request_sha256 ~ '^[0-9a-f]{64}$'),
    recorded_at timestamptz NOT NULL,
    receipt_sha256 text NOT NULL CHECK (receipt_sha256 ~ '^[0-9a-f]{64}$'),
    FOREIGN KEY (project_id,project_revision) REFERENCES mf_app.project_revisions(project_id,revision),
    CHECK (parent_id IS DISTINCT FROM operation_id),
    CHECK (kind <> 'revision' OR parent_id IS NOT NULL)
);
CREATE UNIQUE INDEX report_review_successor ON mf_app.report_review_intents(parent_id)
    WHERE kind='revision';
CREATE INDEX report_review_recent ON mf_app.report_review_intents
    (project_id,project_revision,graph_id,principal,recorded_at DESC,operation_id);

CREATE TABLE mf_app.report_review_results (
    operation_id uuid PRIMARY KEY REFERENCES mf_app.report_review_intents(operation_id),
    status text NOT NULL CHECK (status IN ('completed','refused','uncertain')),
    result json NOT NULL CHECK (json_typeof(result) = 'object'),
    receipt_sha256 text NOT NULL CHECK (receipt_sha256 ~ '^[0-9a-f]{64}$')
);

CREATE FUNCTION mf_app.guard_report_review() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE check_violation USING MESSAGE = 'report_review_immutable';
END;
$$;
CREATE TRIGGER immutable_assessment BEFORE UPDATE OR DELETE ON mf_app.report_assessments
FOR EACH ROW EXECUTE FUNCTION mf_app.guard_report_review();
CREATE TRIGGER immutable_review_intent BEFORE UPDATE OR DELETE ON mf_app.report_review_intents
FOR EACH ROW EXECUTE FUNCTION mf_app.guard_report_review();
CREATE TRIGGER immutable_review_result BEFORE UPDATE OR DELETE ON mf_app.report_review_results
FOR EACH ROW EXECUTE FUNCTION mf_app.guard_report_review();
