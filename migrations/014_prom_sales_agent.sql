BEGIN;
CREATE TABLE IF NOT EXISTS autopost_ai.prom_sales_rooms (
    store_id bigint NOT NULL REFERENCES autopost_ai.stores(id),
    room_ident text NOT NULL,
    last_message_id bigint NOT NULL,
    quote bytea,
    order_status text CHECK (order_status IN ('sending','created','review')),
    crm_order_id bigint,
    crm_external_id text,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (store_id, room_ident)
);
ALTER TABLE autopost_ai.prom_sales_rooms ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON autopost_ai.prom_sales_rooms FROM PUBLIC, anon, authenticated;
COMMIT;
