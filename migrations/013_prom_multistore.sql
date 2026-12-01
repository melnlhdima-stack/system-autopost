BEGIN;
SET LOCAL lock_timeout = '3s';

CREATE TABLE IF NOT EXISTS autopost_ai.stores (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL UNIQUE CHECK (char_length(name) BETWEEN 1 AND 150),
    prom_api_token bytea NOT NULL,
    is_active boolean NOT NULL DEFAULT true,
    style_prompt text NOT NULL DEFAULT '' CHECK (char_length(style_prompt) <= 2000),
    connection_status text,
    checked_at timestamptz
);

CREATE TABLE IF NOT EXISTS autopost_ai.pricing_rules (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    store_id bigint REFERENCES autopost_ai.stores(id) ON DELETE RESTRICT,
    supplier_id bigint REFERENCES public.suppliers(id) ON DELETE RESTRICT,
    min_price numeric(10,2) NOT NULL CHECK (min_price >= 0),
    max_price numeric(10,2) CHECK (max_price >= min_price),
    mode text NOT NULL CHECK (mode IN ('fixed_net', 'percent')),
    margin numeric(10,2) NOT NULL CHECK (margin >= 0),
    commission_percent numeric(4,2) NOT NULL CHECK (commission_percent >= 0 AND commission_percent < 100),
    fixed_overhead numeric(10,2) NOT NULL CHECK (fixed_overhead >= 0),
    round_to numeric(4,2) NOT NULL CHECK (round_to IN (0.01, 1, 5)),
    UNIQUE NULLS NOT DISTINCT (store_id, supplier_id, min_price)
);
CREATE INDEX IF NOT EXISTS prom_pricing_rules_supplier_idx ON autopost_ai.pricing_rules(supplier_id);

CREATE TABLE IF NOT EXISTS autopost_ai.prom_listings (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    product_id bigint NOT NULL REFERENCES public.products(id) ON DELETE RESTRICT,
    store_id bigint NOT NULL REFERENCES autopost_ai.stores(id) ON DELETE RESTRICT,
    external_id text NOT NULL UNIQUE,
    state text NOT NULL DEFAULT 'preparing' CHECK (state IN (
        'preparing','draft','queued','submitting','importing','verifying','published','review')),
    card jsonb,
    price numeric(10,2) CHECK (price > 0),
    manual_price boolean NOT NULL DEFAULT false,
    portal_category_id text CHECK (portal_category_id ~ '^[0-9]{1,19}$'),
    import_id text CHECK (import_id ~ '^[0-9]{1,30}$'),
    remote_id bigint,
    last_synced jsonb,
    last_error text,
    next_check_at timestamptz NOT NULL DEFAULT now(),
    state_changed_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (product_id, store_id)
);
CREATE INDEX IF NOT EXISTS prom_listings_store_idx ON autopost_ai.prom_listings(store_id);
CREATE INDEX IF NOT EXISTS prom_listings_work_idx ON autopost_ai.prom_listings(state, next_check_at, id);
CREATE INDEX IF NOT EXISTS prom_supplier_sku_idx ON public.products(supplier_id, sku)
    WHERE external_id <> '' AND left(external_id,3)<>'ai-' AND sku <> '';

ALTER TABLE autopost_ai.stores ENABLE ROW LEVEL SECURITY;
ALTER TABLE autopost_ai.pricing_rules ENABLE ROW LEVEL SECURITY;
ALTER TABLE autopost_ai.prom_listings ENABLE ROW LEVEL SECURITY;
CREATE TABLE IF NOT EXISTS autopost_ai.prom_listing_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    listing_id bigint NOT NULL REFERENCES autopost_ai.prom_listings(id) ON DELETE CASCADE,
    state text NOT NULL,
    message text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS prom_listing_events_recent_idx ON autopost_ai.prom_listing_events(listing_id,id DESC);
CREATE OR REPLACE FUNCTION autopost_ai.record_prom_listing_event() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    IF TG_OP = 'INSERT' OR NEW.state IS DISTINCT FROM OLD.state OR NEW.last_error IS DISTINCT FROM OLD.last_error THEN
        INSERT INTO autopost_ai.prom_listing_events (listing_id,state,message)
        VALUES (NEW.id,NEW.state,NEW.last_error);
    END IF;
    RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS prom_listing_event ON autopost_ai.prom_listings;
CREATE TRIGGER prom_listing_event AFTER INSERT OR UPDATE OF state,last_error ON autopost_ai.prom_listings
FOR EACH ROW EXECUTE FUNCTION autopost_ai.record_prom_listing_event();
ALTER TABLE autopost_ai.prom_listing_events ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON FUNCTION autopost_ai.record_prom_listing_event() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON autopost_ai.stores, autopost_ai.pricing_rules, autopost_ai.prom_listings, autopost_ai.prom_listing_events
    FROM PUBLIC, anon, authenticated;
COMMIT;
