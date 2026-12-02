BEGIN;
SET LOCAL lock_timeout = '3s';
CREATE TABLE IF NOT EXISTS autopost_ai.prom_bulk_discounts (
    store_id bigint PRIMARY KEY REFERENCES autopost_ai.stores(id) ON DELETE CASCADE,
    percent numeric(4,2) NOT NULL CHECK (percent >= 0 AND percent < 100),
    starts_on date NOT NULL,
    ends_on date NOT NULL CHECK (ends_on >= starts_on),
    last_id bigint CHECK (last_id >= 0),
    processed integer NOT NULL DEFAULT 0,
    attempts integer NOT NULL DEFAULT 0,
    state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','done','error')),
    last_error text,
    next_run_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE autopost_ai.prom_bulk_discounts ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON autopost_ai.prom_bulk_discounts FROM PUBLIC, anon, authenticated;
COMMIT;
