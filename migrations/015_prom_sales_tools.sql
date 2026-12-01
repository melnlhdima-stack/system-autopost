BEGIN;
ALTER TABLE autopost_ai.prom_sales_rooms
    ADD COLUMN IF NOT EXISTS closed_at timestamptz,
    ADD COLUMN IF NOT EXISTS handoff_reason text,
    ADD COLUMN IF NOT EXISTS notice_pending boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS sent_photos text[] NOT NULL DEFAULT '{}';
COMMIT;
