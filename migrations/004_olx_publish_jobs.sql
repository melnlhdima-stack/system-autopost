BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '15s';
CREATE TABLE IF NOT EXISTS autopost_ai.olx_publish_jobs (
    publication_id bigint PRIMARY KEY REFERENCES public.publications(id) ON DELETE RESTRICT,
    external_id text NOT NULL UNIQUE,
    payload jsonb NOT NULL,
    scheduled_at timestamptz NOT NULL,
    state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','sending','submitted','review','cancelled')),
    remote_id text,
    remote_status text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE autopost_ai.olx_publish_jobs ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE autopost_ai.olx_publish_jobs FROM PUBLIC, anon, authenticated;
CREATE INDEX IF NOT EXISTS olx_publish_due_idx ON autopost_ai.olx_publish_jobs (scheduled_at) WHERE state='queued';
COMMIT;
