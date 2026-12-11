BEGIN;
SET LOCAL lock_timeout = '3s';
CREATE TABLE IF NOT EXISTS autopost_ai.prom_combined_stock (
    token text PRIMARY KEY REFERENCES autopost_ai.prom_combined_feeds(token) ON DELETE CASCADE,
    payload bytea NOT NULL,
    refreshed_at timestamptz NOT NULL
);
REVOKE ALL ON autopost_ai.prom_combined_stock FROM PUBLIC;
COMMIT;
