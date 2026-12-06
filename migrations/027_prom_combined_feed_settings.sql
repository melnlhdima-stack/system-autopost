BEGIN;
SET LOCAL lock_timeout = '3s';
ALTER TABLE autopost_ai.prom_combined_feeds ADD COLUMN IF NOT EXISTS settings jsonb NOT NULL DEFAULT '{}';
COMMIT;
