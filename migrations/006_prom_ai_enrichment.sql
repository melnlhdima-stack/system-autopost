BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '15s';
CREATE TABLE IF NOT EXISTS autopost_ai.ai_enriched_products (
    store_id text NOT NULL,
    sku text NOT NULL,
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (store_id, sku)
);
ALTER TABLE autopost_ai.ai_enriched_products ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON autopost_ai.ai_enriched_products FROM PUBLIC, anon, authenticated;
COMMIT;
