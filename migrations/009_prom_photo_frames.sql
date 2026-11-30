BEGIN;
SET LOCAL lock_timeout = '3s';

ALTER TABLE autopost_ai.prom_supplier_feeds
    ADD COLUMN IF NOT EXISTS photo_frame text NOT NULL DEFAULT 'off'
        CHECK (photo_frame IN ('off', 'purple', 'blue')),
    ADD COLUMN IF NOT EXISTS photo_badges text[] NOT NULL DEFAULT '{}'
        CHECK (photo_badges <@ ARRAY['dispatch', 'payment', 'no_prepayment']::text[]);

COMMIT;
