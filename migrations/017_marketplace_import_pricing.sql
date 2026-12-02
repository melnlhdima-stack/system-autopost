BEGIN;
SET LOCAL lock_timeout = '3s';

CREATE TABLE IF NOT EXISTS autopost_ai.marketplace_import_pricing (
    marketplace text NOT NULL CHECK (marketplace IN ('prom','kasta','rozetka','olx','epicentr')),
    supplier_id bigint NOT NULL REFERENCES public.suppliers(id) ON DELETE CASCADE,
    commission numeric(5,2) NOT NULL CHECK (commission >= 0 AND commission < 100),
    rules jsonb NOT NULL,
    PRIMARY KEY (marketplace, supplier_id)
);
CREATE TABLE IF NOT EXISTS autopost_ai.kasta_feeds (
    supplier_id bigint PRIMARY KEY REFERENCES public.suppliers(id) ON DELETE CASCADE,
    token text NOT NULL UNIQUE,
    full_snapshot boolean NOT NULL DEFAULT false
);
CREATE TABLE IF NOT EXISTS autopost_ai.kasta_stock (
    supplier_id bigint NOT NULL REFERENCES autopost_ai.kasta_feeds(supplier_id) ON DELETE CASCADE,
    external_id text NOT NULL,
    quantity integer CHECK (quantity >= 0),
    PRIMARY KEY (supplier_id, external_id)
);
ALTER TABLE autopost_ai.marketplace_import_pricing ENABLE ROW LEVEL SECURITY;
ALTER TABLE autopost_ai.kasta_feeds ENABLE ROW LEVEL SECURITY;
ALTER TABLE autopost_ai.kasta_stock ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON autopost_ai.marketplace_import_pricing, autopost_ai.kasta_feeds,
    autopost_ai.kasta_stock FROM PUBLIC, anon, authenticated;
COMMIT;
