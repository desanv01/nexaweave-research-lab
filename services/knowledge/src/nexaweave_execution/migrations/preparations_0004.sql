ALTER TABLE mf_preparation.plans
    ADD COLUMN restored_ready_id uuid UNIQUE;

CREATE TABLE mf_preparation.restored_ready (
    operation_id uuid PRIMARY KEY,
    project_id uuid NOT NULL,
    transfer_sha256 text NOT NULL CHECK (transfer_sha256 ~ '^[0-9a-f]{64}$'),
    retained_artifact_sha256 char(64) NOT NULL CHECK (retained_artifact_sha256 ~ '^[0-9a-f]{64}$'),
    artifact_sha256 text NOT NULL CHECK (artifact_sha256 ~ '^[0-9a-f]{64}$'),
    provenance_sha256 text NOT NULL CHECK (provenance_sha256 ~ '^[0-9a-f]{64}$'),
    provenance jsonb NOT NULL CHECK ((
        jsonb_typeof(provenance) = 'object'
        AND octet_length(provenance::text) <= 2097152
        AND provenance->'schema_version' = '1'::jsonb
        AND provenance->>'kind' = 'mirofish_restored_ready_authority'
        AND provenance->'projection'->>'transfer_sha256' = transfer_sha256
        AND provenance->'projection'->>'retained_artifact_sha256' = retained_artifact_sha256
        AND provenance->'projection'->>'target_artifact_sha256' = artifact_sha256
    ) IS TRUE),
    UNIQUE (project_id, transfer_sha256),
    FOREIGN KEY (operation_id) REFERENCES mf_preparation.plans(restored_ready_id)
        DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (project_id, retained_artifact_sha256)
        REFERENCES mf_app.research_imports(target_project_id, artifact_sha256) ON DELETE RESTRICT
);

ALTER TABLE mf_preparation.plans
    ADD CONSTRAINT plans_restored_ready_fk FOREIGN KEY (restored_ready_id)
        REFERENCES mf_preparation.restored_ready(operation_id) DEFERRABLE INITIALLY DEFERRED,
    DROP CONSTRAINT plans_ready_provenance,
    ADD CONSTRAINT plans_ready_provenance CHECK (
        state <> 'ready' OR (
            completed = 100 AND stage = 'ready' AND error_code IS NULL
            AND (model_calls_started OR seed_ensemble_id IS NOT NULL OR restored_ready_id IS NOT NULL)
        )
    ),
    ADD CONSTRAINT plans_restored_ready_cold CHECK (
        restored_ready_id IS NULL OR (
            restored_ready_id = operation_id AND state = 'ready'
            AND attempt_id IS NULL AND budget_attempt_id IS NULL
            AND NOT model_calls_started AND seed_ensemble_id IS NULL
            AND (receipt->>'simulation_id' = 'sim_' || replace(operation_id::text, '-', '')) IS TRUE
        )
    );

CREATE FUNCTION mf_preparation.guard_restored_ready() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $guard$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF EXISTS (
            SELECT 1 FROM mf_preparation.plans AS plan
            JOIN mf_app.research_imports AS retained
              ON retained.target_project_id = NEW.project_id
             AND retained.artifact_sha256 = NEW.retained_artifact_sha256
            WHERE plan.restored_ready_id = NEW.operation_id
              AND plan.project_id = NEW.project_id
              AND plan.receipt->>'artifact_sha256' = NEW.artifact_sha256
              AND plan.plan_sha256 = NEW.provenance->>'target_plan_sha256'
              AND plan.principal = NEW.provenance->>'target_principal'
              AND plan.project_revision::text = NEW.provenance->'projection'->'target'->>'revision'
              AND retained.provenance_sha256 = NEW.provenance->>'retained_import_provenance_sha256'
        ) THEN
            RETURN NEW;
        END IF;
        RAISE EXCEPTION 'invalid restored preparation authority' USING ERRCODE = '23514';
    END IF;
    RAISE EXCEPTION 'restored preparation authority is immutable' USING ERRCODE = '23514';
END;
$guard$;

CREATE TRIGGER restored_ready_authority_guard
    BEFORE INSERT OR UPDATE OR DELETE ON mf_preparation.restored_ready
    FOR EACH ROW EXECUTE FUNCTION mf_preparation.guard_restored_ready();

CREATE TRIGGER plans_restored_ready_update_guard
    BEFORE UPDATE ON mf_preparation.plans
    FOR EACH ROW WHEN (OLD.restored_ready_id IS NOT NULL OR NEW.restored_ready_id IS NOT NULL)
    EXECUTE FUNCTION mf_preparation.guard_restored_ready();

CREATE TRIGGER plans_restored_ready_delete_guard
    BEFORE DELETE ON mf_preparation.plans
    FOR EACH ROW WHEN (OLD.restored_ready_id IS NOT NULL)
    EXECUTE FUNCTION mf_preparation.guard_restored_ready();
