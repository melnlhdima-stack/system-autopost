BEGIN;
SET LOCAL lock_timeout = '3s';
CREATE TABLE IF NOT EXISTS autopost_ai.prom_supplier_feeds (
    supplier_id bigint PRIMARY KEY REFERENCES public.suppliers(id) ON DELETE CASCADE,
    token text UNIQUE NOT NULL,
    default_brand text NOT NULL,
    full_snapshot boolean NOT NULL DEFAULT false
);
ALTER TABLE autopost_ai.prom_supplier_feeds ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON autopost_ai.prom_supplier_feeds FROM PUBLIC, anon, authenticated;
COMMIT;
