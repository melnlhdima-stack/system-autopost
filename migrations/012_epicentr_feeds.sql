BEGIN;
SET LOCAL lock_timeout = '3s';

CREATE TABLE IF NOT EXISTS autopost_ai.epicentr_feeds (
    supplier_id bigint PRIMARY KEY REFERENCES public.suppliers(id) ON DELETE CASCADE,
    token text NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS autopost_ai.epicentr_categories (
    supplier_id bigint NOT NULL REFERENCES autopost_ai.epicentr_feeds(supplier_id) ON DELETE CASCADE,
    source_category text NOT NULL,
    category_code text NOT NULL CHECK (category_code ~ '^[0-9]+$'),
    category_name text NOT NULL,
    attribute_set_code text NOT NULL CHECK (attribute_set_code ~ '^[0-9]+$'),
    attribute_set_name text NOT NULL,
    attributes jsonb NOT NULL CHECK (jsonb_typeof(attributes) = 'array'),
    PRIMARY KEY (supplier_id, source_category)
);
ALTER TABLE autopost_ai.epicentr_feeds ENABLE ROW LEVEL SECURITY;
ALTER TABLE autopost_ai.epicentr_categories ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON autopost_ai.epicentr_feeds, autopost_ai.epicentr_categories FROM PUBLIC, anon, authenticated;
COMMIT;
