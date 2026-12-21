-- Keep the existing immutable identities and the two partial unique indexes.
ALTER TABLE mf_native_execution.schema_migrations
    DROP CONSTRAINT schema_migrations_version_check,
    ADD CONSTRAINT schema_migrations_version_check CHECK (version IN (1, 2, 3, 4));

ALTER TABLE mf_native_execution.runs
    DROP CONSTRAINT runs_fork_intervention_check,
    ADD CONSTRAINT runs_fork_intervention_check CHECK (intervention IS NULL OR COALESCE(
        source_run_id IS NOT NULL AND (
                (platforms = ARRAY['twitter']::text[]
                 AND max_rounds = 1
                 AND intervention = jsonb_build_object(
                     'kind', 'swap_active_actor_v1',
                     'manifest_sha256', intervention->>'manifest_sha256',
                     'runner_state_sha256', intervention->>'runner_state_sha256')
                 AND (intervention->>'manifest_sha256') ~ '^[0-9a-f]{64}$'
                 AND (intervention->>'runner_state_sha256') ~ '^[0-9a-f]{64}$')
                OR (
                    jsonb_typeof(intervention->'actor_id') = 'number'
                    AND (intervention->>'actor_id') ~ '^[0-7]$'
                    AND (NOT (intervention ? 'selected_event') OR (
                        intervention->'selected_event' = jsonb_build_object(
                            'platform', intervention #>> '{selected_event,platform}',
                            'index', intervention #> '{selected_event,index}',
                            'sha256', intervention #>> '{selected_event,sha256}')
                        AND (intervention #>> '{selected_event,platform}') IN ('reddit','twitter')
                        AND jsonb_typeof(intervention #> '{selected_event,index}') = 'number'
                        AND (intervention #>> '{selected_event,index}') ~ '^[0-9]{1,10}$'
                        AND (intervention #> '{selected_event,index}') <= '2147483647'::jsonb
                        AND (intervention #>> '{selected_event,sha256}') ~ '^[0-9a-f]{64}$'
                    ))
                    AND (
                        (platforms = ARRAY['reddit']::text[]
                         AND max_rounds = 1
                         AND (NOT (intervention ? 'selected_event')
                              OR intervention #>> '{selected_event,platform}' = 'reddit')
                         AND (intervention - 'selected_event') = jsonb_build_object(
                             'kind', 'replace_commenter_v1', 'actor_id', intervention->'actor_id'))
                        OR
                        (platforms = ARRAY['twitter', 'reddit']::text[]
                         AND max_rounds BETWEEN 2 AND 24
                         AND (intervention->>'platform') IN ('twitter','reddit')
                         AND jsonb_typeof(intervention->'round') = 'number'
                         AND (intervention->>'round') ~ '^([2-9]|1[0-9]|2[0-4])$'
                         AND (intervention->'round') <= to_jsonb(max_rounds)
                         AND (intervention - 'selected_event') = jsonb_build_object(
                             'kind', 'withhold_turn_v1', 'actor_id', intervention->'actor_id',
                             'platform', intervention->>'platform', 'round', intervention->'round'))
                    )
                )
            ), false));
