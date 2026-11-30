BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '15s';

CREATE SCHEMA IF NOT EXISTS autopost_ai;
REVOKE ALL ON SCHEMA autopost_ai FROM PUBLIC, anon, authenticated;

CREATE TABLE IF NOT EXISTS autopost_ai.analysis_attempts (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    fingerprint text NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    model text NOT NULL,
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz,
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'complete', 'unconfirmed')),
    draft jsonb,
    input_tokens integer,
    output_tokens integer,
    estimated_usd numeric(16, 8),
    CHECK (state = 'complete' OR draft IS NULL)
);
ALTER TABLE autopost_ai.analysis_attempts ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE autopost_ai.analysis_attempts FROM PUBLIC, anon, authenticated;
CREATE INDEX IF NOT EXISTS ai_attempt_fingerprint_idx
    ON autopost_ai.analysis_attempts (fingerprint, id DESC);
CREATE INDEX IF NOT EXISTS ai_attempt_started_idx
    ON autopost_ai.analysis_attempts (started_at);
CREATE INDEX IF NOT EXISTS ai_attempt_cached_idx
    ON autopost_ai.analysis_attempts (finished_at) WHERE draft IS NOT NULL;

COMMIT;
