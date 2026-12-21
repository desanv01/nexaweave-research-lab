-- Ordinary launches and controls retain their existing forms. All three
-- fork types use the same immutable plan slot, including cancelled plans.
ALTER TABLE mf_native_launch.plans
    DROP CONSTRAINT native_launch_checkpoint_identity_check,
    ADD CONSTRAINT native_launch_checkpoint_identity_check CHECK (COALESCE(
        (
            intervention IS NULL
            AND frozen #> '{identity,request,intervention}' IS NULL
            AND (
                frozen #> '{identity,schema_version}' IN ('1'::jsonb,'2'::jsonb)
                OR (
                    frozen #> '{declaration,schema_version}' = frozen #> '{identity,schema_version}'
                    AND frozen #> '{declaration,checkpoint}' = frozen #> '{identity,checkpoint}'
                    AND (
                        (frozen #> '{identity,schema_version}' = '4'::jsonb
                         AND frozen #> '{identity,request,platforms}' = '["reddit"]'::jsonb
                         AND frozen #> '{identity,request,max_rounds}' = '1'::jsonb)
                        OR
                        (frozen #> '{identity,schema_version}' = '5'::jsonb
                         AND frozen #> '{identity,request,platforms}' = '["twitter","reddit"]'::jsonb
                         AND jsonb_typeof(frozen #> '{identity,request,max_rounds}') = 'number'
                         AND (frozen #>> '{identity,request,max_rounds}') ~ '^([2-9]|1[0-9]|2[0-4])$')
                    )
                )
            )
            AND (
                (source_run_id IS NULL
                 AND frozen #> '{identity,request,schema_version}' = '1'::jsonb
                 AND frozen #> '{identity,request,source_run_id}' IS NULL
                 AND frozen #> '{identity,request,checkpoint_sha256}' IS NULL
                 AND CASE WHEN frozen #> '{identity,schema_version}' = '1'::jsonb
                          THEN frozen #> '{identity,checkpoint}' IS NULL
                          ELSE frozen #> '{identity,checkpoint}' = '{"mode":"capture"}'::jsonb END)
                OR
                (source_run_id IS NOT NULL AND source_run_id <> run_id
                 AND frozen #> '{identity,schema_version}' <> '1'::jsonb
                 AND frozen #> '{identity,request,schema_version}' = frozen #> '{identity,schema_version}'
                 AND frozen #> '{identity,request,source_run_id}' = to_jsonb(source_run_id::text)
                 AND jsonb_typeof(frozen #> '{identity,request,checkpoint_sha256}') = 'string'
                 AND (frozen #>> '{identity,request,checkpoint_sha256}') ~ '^[0-9a-f]{64}$'
                 AND frozen #> '{identity,checkpoint}' = jsonb_build_object(
                     'mode', 'continue', 'source_run_id', source_run_id::text,
                     'checkpoint_sha256', frozen #>> '{identity,request,checkpoint_sha256}'))
            )
        )
        OR (
            intervention IS NOT NULL AND source_run_id IS NOT NULL AND source_run_id <> run_id
            AND frozen #> '{identity,request,source_run_id}' = to_jsonb(source_run_id::text)
            AND jsonb_typeof(frozen #> '{identity,request,checkpoint_sha256}') = 'string'
            AND (frozen #>> '{identity,request,checkpoint_sha256}') ~ '^[0-9a-f]{64}$'
            AND frozen #> '{identity,request,schema_version}' = frozen #> '{identity,schema_version}'
            AND frozen #> '{declaration,schema_version}' = frozen #> '{identity,schema_version}'
            AND frozen #> '{declaration,checkpoint}' = frozen #> '{identity,checkpoint}'
            AND frozen #> '{identity,request,intervention}' = intervention
            AND frozen #> '{identity,checkpoint}' = jsonb_build_object(
                'mode', 'fork', 'source_run_id', source_run_id::text,
                'checkpoint_sha256', frozen #>> '{identity,request,checkpoint_sha256}',
                'intervention', intervention)
            AND (
                (frozen #> '{identity,schema_version}' = '3'::jsonb AND frozen #> '{identity,request,platforms}' = '["twitter"]'::jsonb
                 AND frozen #> '{identity,request,max_rounds}' = '1'::jsonb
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
                        (frozen #> '{identity,schema_version}' = '4'::jsonb AND frozen #> '{identity,request,platforms}' = '["reddit"]'::jsonb
                         AND frozen #> '{identity,request,max_rounds}' = '1'::jsonb
                         AND (NOT (intervention ? 'selected_event')
                              OR intervention #>> '{selected_event,platform}' = 'reddit')
                         AND (intervention - 'selected_event') = jsonb_build_object(
                             'kind', 'replace_commenter_v1', 'actor_id', intervention->'actor_id'))
                        OR
                        (frozen #> '{identity,schema_version}' = '5'::jsonb AND frozen #> '{identity,request,platforms}' = '["twitter","reddit"]'::jsonb
                         AND jsonb_typeof(frozen #> '{identity,request,max_rounds}') = 'number'
                         AND (frozen #>> '{identity,request,max_rounds}') ~ '^([2-9]|1[0-9]|2[0-4])$'
                         AND (intervention->>'platform') IN ('twitter','reddit')
                         AND jsonb_typeof(intervention->'round') = 'number'
                         AND (intervention->>'round') ~ '^([2-9]|1[0-9]|2[0-4])$'
                         AND (intervention->'round') <= (frozen #> '{identity,request,max_rounds}')
                         AND (intervention - 'selected_event') = jsonb_build_object(
                             'kind', 'withhold_turn_v1', 'actor_id', intervention->'actor_id',
                             'platform', intervention->>'platform', 'round', intervention->'round'))
                    )
                )
            )
        ), false));
