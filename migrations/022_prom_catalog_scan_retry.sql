BEGIN;
SET LOCAL lock_timeout = '3s';
ALTER TABLE autopost_ai.prom_catalog_removals
    ADD COLUMN IF NOT EXISTS scan_attempts integer NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS scan_retry_at timestamptz,
    ADD COLUMN IF NOT EXISTS last_error text;
COMMIT;
