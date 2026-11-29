-- Apply before deploying V1.7. A NULL supplier identifies a manually created product.
BEGIN;
ALTER TABLE public.products ALTER COLUMN supplier_id DROP NOT NULL;
COMMIT;
