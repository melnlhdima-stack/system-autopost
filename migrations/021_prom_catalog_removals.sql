BEGIN;
SET LOCAL lock_timeout = '3s';
CREATE TABLE IF NOT EXISTS autopost_ai.prom_catalog_removals (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    store_id bigint NOT NULL REFERENCES autopost_ai.stores(id) ON DELETE CASCADE,
    store_name text NOT NULL,
    token_hash text NOT NULL,
    state text NOT NULL DEFAULT 'scanning' CHECK (state IN ('scanning','ready','queued','done','review','cancelled')),
    product_ids bigint[] NOT NULL DEFAULT '{}',
    last_id bigint,
    processed integer NOT NULL DEFAULT 0,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS prom_catalog_removals_open
    ON autopost_ai.prom_catalog_removals(store_id) WHERE state IN ('scanning','ready','queued');
ALTER TABLE autopost_ai.prom_catalog_removals ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON autopost_ai.prom_catalog_removals FROM PUBLIC, anon, authenticated;
COMMIT;
