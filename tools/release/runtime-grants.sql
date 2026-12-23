-- Private example for a dedicated, freshly migrated database only. The fixture
-- administrator connects directly to nwmanaged after all migration sessions exit.
-- Replace example names consistently. Provision nwruntime's SCRAM password out
-- of band before enabling its login. No account password belongs in this file.
BEGIN;
DO $$
BEGIN
    IF current_database() <> 'nwmanaged' OR NOT EXISTS (
        SELECT FROM pg_database WHERE datname = current_database() AND datdba='nwmigrate'::regrole
    ) OR EXISTS (SELECT FROM pg_stat_activity WHERE usesysid='nwmigrate'::regrole) THEN
        RAISE EXCEPTION 'unexpected database or active migration session';
    END IF;
END $$;
ALTER ROLE nwmigrate NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD NULL;
CREATE ROLE nwruntime NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
REVOKE ALL ON DATABASE nwmanaged FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE nwmanaged TO nwruntime;
ALTER ROLE nwruntime IN DATABASE nwmanaged SET search_path = pg_catalog;

DO $$
DECLARE
    item record;
BEGIN
    FOR item IN SELECT nspname FROM pg_namespace WHERE nspname IN (
        'mf_app','mf_knowledge','mf_execution','mf_spending','mf_preparation','mf_native_execution',
        'mf_native_launch','mf_actor','mf_activity','mf_report','mf_followup','mf_transfer','mf_experiment'
    ) LOOP
        EXECUTE format('GRANT USAGE ON SCHEMA %I TO nwruntime', item.nspname);
    END LOOP;
    FOR item IN SELECT nspname,relname FROM pg_class JOIN pg_namespace n ON n.oid=relnamespace
                WHERE left(nspname,3)='mf_' AND relkind='r' LOOP
        EXECUTE format('GRANT SELECT ON %I.%I TO nwruntime',item.nspname,item.relname);
        IF item.relname IN ('schema_migrations','migration','version') THEN CONTINUE; END IF;
        IF item.nspname || '.' || item.relname NOT IN ('mf_knowledge.scope_bindings','mf_execution.accounts') THEN
            EXECUTE format('GRANT INSERT ON %I.%I TO nwruntime',item.nspname,item.relname);
        END IF;
        IF item.nspname || '.' || item.relname NOT IN (
                'mf_knowledge.scope_bindings','mf_execution.accounts','mf_knowledge.scopes','mf_app.projects') THEN
            EXECUTE format('GRANT UPDATE ON %I.%I TO nwruntime',item.nspname,item.relname);
        END IF;
    END LOOP;
END $$;
GRANT UPDATE (group_id) ON mf_knowledge.scope_bindings TO nwruntime;
GRANT UPDATE (tombstoned) ON mf_knowledge.scopes TO nwruntime;
GRANT UPDATE (current_revision) ON mf_app.projects TO nwruntime;
GRANT UPDATE (cap_microusd) ON mf_execution.accounts TO nwruntime;
GRANT DELETE ON mf_knowledge.scope_admissions TO nwruntime;
DO $$
BEGIN
    IF to_regclass('mf_transfer.parts') IS NOT NULL THEN
        GRANT DELETE ON mf_transfer.parts TO nwruntime;
    END IF;
END $$;
ALTER TABLE mf_knowledge.scope_bindings ENABLE ROW LEVEL SECURITY;
CREATE POLICY managed_read ON mf_knowledge.scope_bindings FOR SELECT TO nwruntime USING (true);
CREATE POLICY managed_lock ON mf_knowledge.scope_bindings FOR UPDATE TO nwruntime USING (true) WITH CHECK (false);
COMMIT;
-- After setting the runtime password securely, enable only the ordinary role.
-- ALTER ROLE nwruntime LOGIN;
