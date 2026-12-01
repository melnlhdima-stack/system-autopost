BEGIN;
CREATE TABLE IF NOT EXISTS autopost_ai.marketplace_sales_rooms (
    channel text NOT NULL CHECK (channel IN ('olx','rozetka')),
    account_id bigint NOT NULL,
    thread_id text NOT NULL,
    last_message_key text NOT NULL,
    last_message_at timestamptz NOT NULL,
    quote bytea,
    state text NOT NULL DEFAULT 'open' CHECK (state IN ('open','handoff','closed','review')),
    handoff_reason text,
    notice_pending boolean NOT NULL DEFAULT false,
    sent_photos text[] NOT NULL DEFAULT '{}',
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (channel,account_id,thread_id)
);
CREATE TABLE IF NOT EXISTS autopost_ai.marketplace_sales_orders (
    channel text NOT NULL CHECK (channel IN ('olx','rozetka')),
    account_id bigint NOT NULL,
    order_key text NOT NULL,
    external_id text NOT NULL UNIQUE,
    status text NOT NULL CHECK (status IN ('sending','created','review')),
    crm_order_id bigint,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (channel,account_id,order_key)
);
ALTER TABLE autopost_ai.marketplace_sales_rooms ENABLE ROW LEVEL SECURITY;
ALTER TABLE autopost_ai.marketplace_sales_orders ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON autopost_ai.marketplace_sales_rooms,autopost_ai.marketplace_sales_orders FROM PUBLIC, anon, authenticated;
COMMIT;
