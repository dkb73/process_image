-- Faces kept between runs of the service (fastpipe-dev/live/faces.py writes and reads them).
--
-- A row of face_templates is one face the pipeline matches against: the embedding (template), the picture it was
-- made from (image), and the gallery row of the pipeline it is loaded into (label). The service loads every row of
-- its recogniser into the pipeline each time the pipeline starts.
--
-- template and image are encrypted with pgcrypto (pgp_sym_encrypt_bytea) under a key only the service has
-- (FP_FACE_KEY): the tables, a dump and a copy of the disk hold no face. The key travels to the server with each
-- query, so whoever can read the server's traffic or its statement log could read it: keep the connection on the
-- loopback address or under TLS, and do not log statements with their parameters.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

ALTER TABLE face_templates
    ADD COLUMN label int CHECK (label >= 0),    -- the pipeline's gallery row; NULL = kept, not loaded
    ADD COLUMN image bytea,                     -- the picture the template was made from (PNG), encrypted like it
    ADD COLUMN image_w int,
    ADD COLUMN image_h int;

-- one face per gallery row of a recogniser
CREATE UNIQUE INDEX face_templates_label ON face_templates (model, label) WHERE label IS NOT NULL;

-- The audit log keeps neither the template nor the picture.
CREATE OR REPLACE FUNCTION audit() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
    r jsonb := to_jsonb(CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END);
BEGIN
    INSERT INTO audit_log (user_id, action, row_id, detail)
    VALUES (nullif(current_setting('app.user_id', true), '')::bigint, TG_TABLE_NAME || '.' || TG_OP,
            (r ->> 'id')::bigint, r - 'password_hash' - 'template' - 'image' - 'url');
    RETURN NULL;
END $$;

-- The service: adds a person it has no row for, stores a face, loads the faces, removes one. Give it a login of its
-- own:  CREATE ROLE service LOGIN PASSWORD '...' IN ROLE fp_service;
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fp_service') THEN CREATE ROLE fp_service NOLOGIN; END IF;
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO fp_service', current_schema());
END $$;
GRANT SELECT, INSERT ON people TO fp_service;
GRANT SELECT, INSERT, DELETE ON face_templates TO fp_service;
