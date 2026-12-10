BEGIN;
SET LOCAL lock_timeout = '3s';

ALTER TABLE autopost_ai.prom_supplier_feeds
    DROP CONSTRAINT IF EXISTS prom_supplier_feeds_photo_frame_check,
    ADD CONSTRAINT prom_supplier_feeds_photo_frame_check
        CHECK (photo_frame IN (
            'off', 'blue', 'purple', 'royal_blue', 'yellow',
            'emerald', 'coral', 'graphite', 'terracotta'
        ));

COMMIT;
