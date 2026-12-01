BEGIN;
SET LOCAL lock_timeout = '3s';

CREATE TABLE IF NOT EXISTS autopost_ai.rozetka_category_directory (
    rozetka_id bigint PRIMARY KEY CHECK (rozetka_id > 0),
    name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 255),
    normalized_name text NOT NULL
);
ALTER TABLE autopost_ai.rozetka_category_directory ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON autopost_ai.rozetka_category_directory FROM PUBLIC, anon, authenticated;
COMMIT;
