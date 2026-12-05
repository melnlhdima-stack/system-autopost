BEGIN;
SET LOCAL lock_timeout = '3s';
ALTER TABLE autopost_ai.prom_supplier_feeds
    ADD COLUMN IF NOT EXISTS import_categories text[];
COMMIT;
