BEGIN;
SET LOCAL lock_timeout='3s';
SET LOCAL statement_timeout='15s';
CREATE TABLE IF NOT EXISTS autopost_ai.olx_maintenance (
    publication_id bigint PRIMARY KEY REFERENCES autopost_ai.olx_publish_jobs(publication_id) ON DELETE RESTRICT,
    enabled boolean NOT NULL DEFAULT false,
    state text NOT NULL DEFAULT 'idle' CHECK (state IN ('idle','sending','review')),
    last_action text,
    last_result text,
    updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE autopost_ai.olx_maintenance ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE autopost_ai.olx_maintenance FROM PUBLIC,anon,authenticated;
COMMIT;
