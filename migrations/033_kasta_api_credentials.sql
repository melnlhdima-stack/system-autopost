BEGIN;
CREATE TABLE IF NOT EXISTS autopost_ai.kasta_api_credentials (
    id smallint PRIMARY KEY CHECK (id = 1),
    encrypted_token bytea NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE autopost_ai.kasta_api_credentials ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON autopost_ai.kasta_api_credentials FROM PUBLIC, anon, authenticated;
COMMIT;
