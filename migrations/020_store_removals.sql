BEGIN;
SET LOCAL lock_timeout = '3s';
CREATE TABLE IF NOT EXISTS autopost_ai.store_removals (
    market text NOT NULL CHECK (market IN ('prom','olx')),
    account_id bigint NOT NULL,
    item_id bigint NOT NULL,
    remote_id text NOT NULL,
    state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','done','review')),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (market,account_id,item_id)
);
ALTER TABLE autopost_ai.store_removals ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON autopost_ai.store_removals FROM PUBLIC, anon, authenticated;
COMMIT;
