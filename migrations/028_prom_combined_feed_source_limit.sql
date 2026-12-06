BEGIN;
SET LOCAL lock_timeout = '3s';
ALTER TABLE autopost_ai.prom_combined_feeds
    DROP CONSTRAINT IF EXISTS prom_combined_feeds_sources_check,
    ADD CONSTRAINT prom_combined_feeds_sources_check CHECK (cardinality(sources) BETWEEN 1 AND 20);
COMMIT;
