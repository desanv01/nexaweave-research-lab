-- Keep existing PDF bytes and historical text-only sources untouched.
ALTER TABLE mf_app.source_binaries
    DROP CONSTRAINT source_binaries_contract_version_check,
    DROP CONSTRAINT source_binaries_media_type_check,
    ALTER COLUMN media_type TYPE varchar(96),
    ADD COLUMN document_map jsonb,
    ADD COLUMN binding_sha256 char(64),
    ADD CONSTRAINT source_document_contract CHECK (
        (contract_version = 1 AND media_type = 'application/pdf')
        OR (contract_version = 2 AND document_map IS NOT NULL AND (
            (media_type IN ('text/plain', 'text/markdown') AND byte_length <= 1048576)
            OR media_type = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
        ))
    ),
    ADD CONSTRAINT source_document_binding CHECK (
        (document_map IS NULL AND binding_sha256 IS NULL)
        OR (document_map IS NOT NULL AND jsonb_typeof(document_map) = 'object'
            AND binding_sha256 IS NOT NULL AND binding_sha256 ~ '^[0-9a-f]{64}$')
    );

-- Keep the expectation on the revision itself. A lost binary must never
-- turn a protected revision into an apparently legacy text-only source.
ALTER TABLE mf_app.source_revisions
    ADD COLUMN original_sha256 char(64) CHECK (original_sha256 ~ '^[0-9a-f]{64}$'),
    ADD COLUMN original_binding_sha256 char(64) CHECK (original_binding_sha256 IS NULL OR
        (original_sha256 IS NOT NULL AND original_binding_sha256 ~ '^[0-9a-f]{64}$'));

-- Abort the migration atomically rather than pin a damaged historical PDF.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM mf_app.source_binaries
               WHERE sha256 <> encode(pg_catalog.sha256(original_bytes), 'hex')) THEN
        RAISE check_violation USING MESSAGE = 'invalid_original_digest';
    END IF;
END;
$$;

UPDATE mf_app.source_revisions s SET original_sha256 = b.sha256
FROM mf_app.source_binaries b
WHERE s.project_id = b.project_id AND s.source_revision = b.source_revision;

CREATE FUNCTION mf_app.pin_original() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE mf_app.source_revisions
    SET original_sha256 = NEW.sha256, original_binding_sha256 = NEW.binding_sha256
    WHERE project_id = NEW.project_id AND source_revision = NEW.source_revision
      AND original_sha256 IS NULL;
    IF NOT FOUND THEN
        RAISE check_violation USING MESSAGE = 'original_already_pinned';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER pin_original AFTER INSERT ON mf_app.source_binaries
FOR EACH ROW EXECUTE FUNCTION mf_app.pin_original();

CREATE FUNCTION mf_app.guard_original() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.original_sha256 IS NOT NULL AND
       (OLD.original_sha256 IS DISTINCT FROM NEW.original_sha256 OR
        OLD.original_binding_sha256 IS DISTINCT FROM NEW.original_binding_sha256) THEN
        RAISE check_violation USING MESSAGE = 'original_pin_immutable';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER guard_original BEFORE UPDATE ON mf_app.source_revisions
FOR EACH ROW EXECUTE FUNCTION mf_app.guard_original();
