BEGIN;
SET LOCAL lock_timeout = '3s';
CREATE TABLE IF NOT EXISTS autopost_ai.telegram_olx_batch_context (
    chat_id bigint NOT NULL,
    message_id bigint NOT NULL,
    product jsonb NOT NULL,
    saved_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (chat_id, message_id)
);
ALTER TABLE autopost_ai.telegram_olx_batch_context ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON autopost_ai.telegram_olx_batch_context FROM PUBLIC, anon, authenticated;
CREATE INDEX IF NOT EXISTS telegram_olx_batch_album
    ON autopost_ai.telegram_olx_batch_context (chat_id, (product->>'media_group_id'), message_id DESC);
INSERT INTO autopost_ai.telegram_olx_batch_context (chat_id, message_id, product, saved_at)
SELECT chat_id, message_id, product, saved_at
FROM autopost_ai.telegram_olx_product_context
WHERE saved_at > now() - interval '7 days'
ON CONFLICT DO NOTHING;
COMMIT;
