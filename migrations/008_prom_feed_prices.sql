BEGIN;
SET LOCAL lock_timeout = '3s';

ALTER TABLE autopost_ai.prom_supplier_feeds
    ADD COLUMN IF NOT EXISTS markup_percent numeric(8,2) CHECK (markup_percent BETWEEN 0 AND 10000),
    ADD COLUMN IF NOT EXISTS markup_fixed numeric(10,2) NOT NULL DEFAULT 0 CHECK (markup_fixed >= 0);

CREATE TABLE IF NOT EXISTS autopost_ai.prom_feed_products (
    supplier_id bigint NOT NULL REFERENCES autopost_ai.prom_supplier_feeds(supplier_id) ON DELETE CASCADE,
    product_id bigint NOT NULL REFERENCES public.products(id) ON DELETE RESTRICT,
    price numeric(10,2) CHECK (price > 0),
    PRIMARY KEY (supplier_id, product_id)
);
CREATE INDEX IF NOT EXISTS prom_feed_products_product_idx ON autopost_ai.prom_feed_products (product_id);
ALTER TABLE autopost_ai.prom_feed_products ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON autopost_ai.prom_feed_products FROM PUBLIC, anon, authenticated;
COMMIT;
