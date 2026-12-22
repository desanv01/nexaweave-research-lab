-- A slot is identified by its ordinal, never by its (repeatable) seed.
CREATE TABLE mf_preparation.controlled_variants (
    experiment_id uuid PRIMARY KEY,
    principal text NOT NULL,
    account_id uuid NOT NULL,
    donor_operation_id uuid NOT NULL REFERENCES mf_preparation.plans(operation_id),
    donor_plan_sha256 text NOT NULL CHECK (donor_plan_sha256 ~ '^[0-9a-f]{64}$'),
    donor_artifact_sha256 text NOT NULL CHECK (donor_artifact_sha256 ~ '^[0-9a-f]{64}$'),
    request_sha256 text NOT NULL CHECK (request_sha256 ~ '^[0-9a-f]{64}$')
);

CREATE TABLE mf_preparation.controlled_members (
    experiment_id uuid NOT NULL REFERENCES mf_preparation.controlled_variants(experiment_id),
    ordinal smallint NOT NULL CHECK (ordinal BETWEEN 1 AND 16),
    operation_id uuid NOT NULL UNIQUE REFERENCES mf_preparation.plans(operation_id),
    launch_id uuid NOT NULL UNIQUE,
    seed bigint NOT NULL CHECK (seed BETWEEN 0 AND 4294967295),
    model_label text NOT NULL CHECK (length(model_label) BETWEEN 1 AND 128),
    PRIMARY KEY (experiment_id, ordinal),
    UNIQUE (operation_id, experiment_id)
);

ALTER TABLE mf_preparation.plans
    ADD COLUMN controlled_id uuid,
    ADD CONSTRAINT plans_controlled_member_fk FOREIGN KEY (operation_id, controlled_id)
        REFERENCES mf_preparation.controlled_members(operation_id, experiment_id)
        DEFERRABLE INITIALLY DEFERRED,
    DROP CONSTRAINT plans_ready_provenance,
    ADD CONSTRAINT plans_ready_provenance CHECK (
        state <> 'ready' OR (
            completed = 100 AND stage = 'ready' AND error_code IS NULL
            AND (model_calls_started OR seed_ensemble_id IS NOT NULL
                 OR restored_ready_id IS NOT NULL OR controlled_id IS NOT NULL)
        )
    ),
    ADD CONSTRAINT plans_controlled_cold CHECK (
        controlled_id IS NULL OR (
            state = 'ready' AND attempt_id IS NULL AND budget_attempt_id IS NULL
            AND NOT model_calls_started AND seed_ensemble_id IS NULL AND restored_ready_id IS NULL
            AND (receipt->>'simulation_id' = 'sim_' || replace(operation_id::text, '-', '')) IS TRUE
        )
    );

CREATE FUNCTION mf_preparation.guard_controlled_variant() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $guard$
BEGIN
    RAISE EXCEPTION 'controlled preparation authority is immutable' USING ERRCODE = '23514';
END;
$guard$;

CREATE TRIGGER controlled_variants_guard BEFORE UPDATE OR DELETE ON mf_preparation.controlled_variants
    FOR EACH ROW EXECUTE FUNCTION mf_preparation.guard_controlled_variant();
CREATE TRIGGER controlled_members_guard BEFORE UPDATE OR DELETE ON mf_preparation.controlled_members
    FOR EACH ROW EXECUTE FUNCTION mf_preparation.guard_controlled_variant();
CREATE TRIGGER plans_controlled_update_guard BEFORE UPDATE ON mf_preparation.plans
    FOR EACH ROW WHEN (NEW.controlled_id IS NOT NULL OR OLD.controlled_id IS NOT NULL)
    EXECUTE FUNCTION mf_preparation.guard_controlled_variant();
CREATE TRIGGER plans_controlled_delete_guard BEFORE DELETE ON mf_preparation.plans
    FOR EACH ROW WHEN (OLD.controlled_id IS NOT NULL)
    EXECUTE FUNCTION mf_preparation.guard_controlled_variant();
