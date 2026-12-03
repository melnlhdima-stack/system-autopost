BEGIN;
SET LOCAL lock_timeout = '3s';

ALTER TABLE autopost_ai.marketplace_import_pricing
    DROP CONSTRAINT IF EXISTS marketplace_import_pricing_marketplace_check;
ALTER TABLE autopost_ai.marketplace_import_pricing
    ADD CONSTRAINT marketplace_import_pricing_marketplace_check
    CHECK (marketplace IN ('prom','kasta','rozetka','olx','epicentr','telegram'));

CREATE TABLE IF NOT EXISTS autopost_ai.telegram_posts (
    id text PRIMARY KEY,
    status text NOT NULL CHECK (status IN ('sending', 'published', 'review')),
    created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE autopost_ai.telegram_posts ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON autopost_ai.telegram_posts FROM PUBLIC, anon, authenticated;
COMMIT;
