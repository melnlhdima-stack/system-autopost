BEGIN;
SET LOCAL lock_timeout = '3s';
CREATE TABLE IF NOT EXISTS autopost_ai.telegram_olx_product_context (
    chat_id bigint PRIMARY KEY,
    message_id bigint NOT NULL,
    product jsonb NOT NULL,
    saved_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE autopost_ai.telegram_olx_product_context ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON autopost_ai.telegram_olx_product_context FROM PUBLIC, anon, authenticated;
COMMIT;
