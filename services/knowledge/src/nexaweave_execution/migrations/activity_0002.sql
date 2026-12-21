-- Version 1 is evidence already accepted on main. Keep the original row.
ALTER TABLE mf_activity.schema_migrations DROP CONSTRAINT schema_migrations_version_check;
ALTER TABLE mf_activity.schema_migrations ADD CHECK (version IN (1,2));

CREATE TABLE mf_activity.recordings (
    run_id uuid PRIMARY KEY REFERENCES mf_native_execution.runs(run_id),
    revision text UNIQUE NOT NULL CHECK (revision ~ '^[a-f0-9]{64}$'),
    manifest jsonb NOT NULL CHECK (jsonb_typeof(manifest) = 'object'),
    sealed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (manifest->>'launch_id' IS NOT DISTINCT FROM run_id::text)
);
CREATE TABLE mf_activity.comparisons (
    digest text PRIMARY KEY CHECK (digest ~ '^[a-f0-9]{64}$'),
    control_revision text NOT NULL REFERENCES mf_activity.recordings(revision),
    fork_revision text NOT NULL REFERENCES mf_activity.recordings(revision),
    result jsonb NOT NULL CHECK (jsonb_typeof(result) = 'object'),
    CHECK (control_revision <> fork_revision)
);
CREATE FUNCTION mf_activity.keep_evidence() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'sealed experiment evidence is immutable';
END
$$;
CREATE TRIGGER keep_recording BEFORE UPDATE OR DELETE ON mf_activity.recordings
FOR EACH ROW EXECUTE FUNCTION mf_activity.keep_evidence();
CREATE TRIGGER keep_comparison BEFORE UPDATE OR DELETE ON mf_activity.comparisons
FOR EACH ROW EXECUTE FUNCTION mf_activity.keep_evidence();
