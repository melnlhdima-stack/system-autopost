BEGIN;
SET LOCAL lock_timeout = '3s';
CREATE TABLE IF NOT EXISTS autopost_ai.prom_store_feed_links (
    token text PRIMARY KEY CHECK (length(token) = 43),
    supplier_id bigint NOT NULL REFERENCES autopost_ai.prom_supplier_feeds(supplier_id) ON DELETE CASCADE,
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 100),
    style text NOT NULL CHECK (style IN ('brand', 'details', 'type')),
    intro_ua text NOT NULL DEFAULT '' CHECK (length(intro_ua) <= 350),
    intro_ru text NOT NULL DEFAULT '' CHECK (length(intro_ru) <= 350),
    UNIQUE (supplier_id, name)
);
REVOKE ALL ON autopost_ai.prom_store_feed_links FROM PUBLIC;
COMMIT;
