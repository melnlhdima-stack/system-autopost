BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '15s';

-- Private application schema already covered by the existing encrypted backup.
CREATE TABLE IF NOT EXISTS autopost_ai.olx_connections (
    account_id bigint PRIMARY KEY REFERENCES public.olx_accounts(id) ON DELETE RESTRICT,
    external_user_id text NOT NULL UNIQUE,
    encrypted_tokens text NOT NULL,
    expires_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS autopost_ai.olx_oauth_pending (
    account_id bigint PRIMARY KEY REFERENCES public.olx_accounts(id) ON DELETE RESTRICT,
    state_hash text NOT NULL UNIQUE CHECK (state_hash ~ '^[0-9a-f]{64}$'),
    expires_at timestamptz NOT NULL
);
ALTER TABLE autopost_ai.olx_connections ENABLE ROW LEVEL SECURITY;
ALTER TABLE autopost_ai.olx_oauth_pending ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE autopost_ai.olx_connections, autopost_ai.olx_oauth_pending FROM PUBLIC, anon, authenticated;
COMMIT;
