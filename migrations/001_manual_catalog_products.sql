BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '15s';

LOCK TABLE public.products IN ROW EXCLUSIVE MODE;

DO $migration$
DECLARE
    supplier_required boolean;
BEGIN
    SELECT attnotnull INTO STRICT supplier_required
    FROM pg_catalog.pg_attribute
    WHERE attrelid = 'public.products'::regclass
      AND attname = 'supplier_id' AND attnum > 0 AND NOT attisdropped;

    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint
        WHERE contype = 'f' AND confrelid = 'public.products'::regclass
          AND confdeltype NOT IN ('a', 'r')
    ) OR EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger
        WHERE tgrelid = 'public.products'::regclass
          AND NOT tgisinternal AND tgenabled <> 'D' AND (tgtype & 8) <> 0
    ) THEN
        RAISE EXCEPTION 'Unsafe delete dependency on public.products';
    END IF;

    IF supplier_required THEN
        ALTER TABLE public.products ALTER COLUMN supplier_id DROP NOT NULL;
    END IF;
END;
$migration$;

COMMIT;
