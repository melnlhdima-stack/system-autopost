BEGIN;
SET LOCAL lock_timeout = '3s';

CREATE TABLE IF NOT EXISTS autopost_ai.rozetka_feeds (
    supplier_id bigint PRIMARY KEY REFERENCES public.suppliers(id) ON DELETE CASCADE,
    token text NOT NULL UNIQUE,
    full_snapshot boolean NOT NULL DEFAULT false
);
CREATE TABLE IF NOT EXISTS autopost_ai.rozetka_categories (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    supplier_id bigint NOT NULL REFERENCES autopost_ai.rozetka_feeds(supplier_id) ON DELETE CASCADE,
    source_category text NOT NULL,
    rozetka_id bigint NOT NULL CHECK (rozetka_id > 0),
    name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 255),
    UNIQUE (supplier_id, source_category)
);
CREATE TABLE IF NOT EXISTS autopost_ai.rozetka_stock (
    supplier_id bigint NOT NULL REFERENCES autopost_ai.rozetka_feeds(supplier_id) ON DELETE CASCADE,
    external_id text NOT NULL,
    quantity integer NOT NULL CHECK (quantity >= 0),
    PRIMARY KEY (supplier_id, external_id)
);
ALTER TABLE autopost_ai.rozetka_feeds ENABLE ROW LEVEL SECURITY;
ALTER TABLE autopost_ai.rozetka_categories ENABLE ROW LEVEL SECURITY;
ALTER TABLE autopost_ai.rozetka_stock ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON autopost_ai.rozetka_feeds, autopost_ai.rozetka_categories,
    autopost_ai.rozetka_stock FROM PUBLIC, anon, authenticated;
COMMIT;
