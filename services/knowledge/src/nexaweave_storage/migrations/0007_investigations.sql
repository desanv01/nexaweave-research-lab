-- A closed investigation is immutable. Restore requires live authority and evidence.
CREATE TABLE mf_app.investigations (
    project_id uuid NOT NULL,
    project_revision integer NOT NULL,
    operation_id uuid NOT NULL,
    principal text NOT NULL,
    display_id text NOT NULL,
    request_sha256 char(64) NOT NULL CHECK (request_sha256 ~ '^[0-9a-f]{64}$'),
    dependencies char(64) NOT NULL CHECK (dependencies ~ '^[0-9a-f]{64}$'),
    result jsonb NOT NULL CHECK (jsonb_typeof(result)='object'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(project_id, operation_id),
    FOREIGN KEY(project_id,project_revision) REFERENCES mf_app.project_revisions(project_id,revision)
);
CREATE INDEX investigation_history ON mf_app.investigations
    (project_id, principal, display_id, project_revision, created_at DESC, operation_id);

-- Never rewrite an earlier observation when an edge is later invalidated.
CREATE TABLE mf_app.investigation_claims (
    project_id uuid NOT NULL,
    operation_id uuid NOT NULL,
    display_id text NOT NULL,
    edge_id text NOT NULL,
    version_sha256 char(64) NOT NULL CHECK (version_sha256 ~ '^[0-9a-f]{64}$'),
    observed jsonb NOT NULL CHECK (jsonb_typeof(observed)='object'),
    PRIMARY KEY(project_id, operation_id, display_id, edge_id),
    FOREIGN KEY(project_id,operation_id) REFERENCES mf_app.investigations(project_id,operation_id)
);

CREATE TABLE mf_app.investigation_turns (
    operation_id uuid PRIMARY KEY,
    investigation_id uuid NOT NULL,
    principal text NOT NULL,
    display_graph_id text NOT NULL,
    request_sha256 text NOT NULL CHECK (length(request_sha256)=64),
    result jsonb,
    result_sha256 text,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((result IS NULL) = (result_sha256 IS NULL))
);
CREATE INDEX investigation_turn_history ON mf_app.investigation_turns
    (investigation_id, principal, display_graph_id, created_at);
