-- Migration 4 used an automatically named check spanning several columns.
DO $migration$
DECLARE
    authority_check name;
BEGIN
    SELECT conname INTO STRICT authority_check
    FROM pg_catalog.pg_constraint
    WHERE conrelid = 'mf_preparation.restored_ready'::pg_catalog.regclass
      AND contype = 'c'
      AND pg_catalog.pg_get_constraintdef(oid) LIKE '%mirofish_restored_ready_authority%';
    EXECUTE pg_catalog.format(
        'ALTER TABLE mf_preparation.restored_ready DROP CONSTRAINT %I', authority_check
    );
END;
$migration$;

ALTER TABLE mf_preparation.restored_ready
    ADD CONSTRAINT restored_ready_exact_provenance CHECK ((
        jsonb_typeof(provenance) = 'object'
        AND octet_length(provenance::text) <= 2097152
        AND provenance ?& ARRAY[
            'schema_version', 'kind', 'projection', 'projection_sha256',
            'target_principal', 'target_plan_sha256', 'retained_import_provenance_sha256'
        ]
        AND provenance - ARRAY[
            'schema_version', 'kind', 'projection', 'projection_sha256',
            'target_principal', 'target_plan_sha256', 'retained_import_provenance_sha256',
            'reconstruction_sha256'
        ] = '{}'::jsonb
        AND jsonb_typeof(provenance->'schema_version') = 'number'
        AND CASE provenance->>'schema_version'
            WHEN '1' THEN NOT (provenance ? 'reconstruction_sha256')
            WHEN '2' THEN (
                jsonb_typeof(provenance->'reconstruction_sha256') = 'string'
                AND (provenance->>'reconstruction_sha256') COLLATE "C" ~ '^[0-9a-f]{64}$'
            )
            ELSE false
        END
        AND provenance->>'kind' = 'mirofish_restored_ready_authority'
        AND jsonb_typeof(provenance->'projection') = 'object'
        AND jsonb_typeof(provenance->'target_principal') = 'string'
        AND jsonb_typeof(provenance->'projection_sha256') = 'string'
        AND (provenance->>'projection_sha256') COLLATE "C" ~ '^[0-9a-f]{64}$'
        AND jsonb_typeof(provenance->'target_plan_sha256') = 'string'
        AND (provenance->>'target_plan_sha256') COLLATE "C" ~ '^[0-9a-f]{64}$'
        AND jsonb_typeof(provenance->'retained_import_provenance_sha256') = 'string'
        AND (provenance->>'retained_import_provenance_sha256') COLLATE "C" ~ '^[0-9a-f]{64}$'
        AND provenance->'projection'->>'transfer_sha256' = transfer_sha256
        AND provenance->'projection'->>'retained_artifact_sha256' = retained_artifact_sha256
        AND provenance->'projection'->>'target_artifact_sha256' = artifact_sha256
    ) IS TRUE);

CREATE TABLE mf_preparation.restored_ready_reconstruction_claims (
    project_id uuid PRIMARY KEY REFERENCES mf_app.projects(project_id) ON DELETE RESTRICT,
    operation_id uuid NOT NULL UNIQUE,
    principal text NOT NULL,
    project_revision integer NOT NULL CHECK (project_revision > 0),
    graph_id uuid NOT NULL,
    retained_sha256 text NOT NULL CHECK (retained_sha256 COLLATE "C" ~ '^[0-9a-f]{64}$'),
    material_sha256 text NOT NULL CHECK (material_sha256 COLLATE "C" ~ '^[0-9a-f]{64}$'),
    reconstruction_sha256 text NOT NULL CHECK (reconstruction_sha256 COLLATE "C" ~ '^[0-9a-f]{64}$'),
    identity_sha256 text NOT NULL CHECK (identity_sha256 COLLATE "C" ~ '^[0-9a-f]{64}$')
);

CREATE TRIGGER restored_ready_reconstruction_claim_guard
    BEFORE UPDATE OR DELETE ON mf_preparation.restored_ready_reconstruction_claims
    FOR EACH ROW EXECUTE FUNCTION mf_preparation.guard_restored_ready();
