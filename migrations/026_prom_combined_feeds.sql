BEGIN;
SET LOCAL lock_timeout = '3s';
CREATE TABLE IF NOT EXISTS autopost_ai.prom_combined_feeds (
    token text PRIMARY KEY CHECK (length(token) = 43),
    sources text[] NOT NULL CHECK (cardinality(sources) = 4),
    payload bytea,
    refreshed_at timestamptz
);
REVOKE ALL ON autopost_ai.prom_combined_feeds FROM PUBLIC;
COMMIT;
