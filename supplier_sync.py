"""Transactional supplier feed synchronization. Never deletes or publishes products."""
from contextlib import closing
import rozetka as rozetka_feed
import logging
import os
from pricing import price_for

from psycopg2.extras import RealDictCursor, execute_batch

logger = logging.getLogger(__name__)
DUE = """active IS TRUE AND auto_sync IS TRUE AND source_type IN ('xml','yml')
          AND (last_sync_at IS NULL OR last_sync_at + make_interval(mins=>COALESCE(sync_interval,240)) <= NOW())"""

def sync_one(get_db, download, parse, sid, *, automatic=False):
    started = False
    try:
        with closing(get_db()) as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SET LOCAL lock_timeout = '3s'")
            cur.execute("SET LOCAL statement_timeout = '120s'")
            # Both manual and automatic paths share the same transaction lock.
            cur.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS acquired",
                        ('supplier-sync:' + str(sid),))
            if not cur.fetchone()['acquired']:
                return dict(status='busy', added=0, updated=0)
            cur.execute("SELECT * FROM public.suppliers WHERE id=%s FOR UPDATE", (sid,))
            supplier = cur.fetchone()
            if not supplier or not supplier['active'] or supplier['source_type'] not in ('xml','yml'):
                raise ValueError('Оберіть активного XML/YML постачальника.')
            if automatic:
                cur.execute("SELECT 1 FROM public.suppliers WHERE id=%s AND " + DUE, (sid,))
                if not cur.fetchone():
                    return dict(status='skipped', added=0, updated=0)
            started = True
            data = download(supplier['feed_url'])
            try:
                rows = parse(data, supplier)
            finally:
                if hasattr(data, 'close'):
                    data.close()
            cur.execute('SELECT * FROM public.pricing_rules WHERE active AND (supplier_id IS NULL OR supplier_id=%s)', (sid,))
            rules = cur.fetchall()
            cur.execute("""SELECT external_id,id FROM public.products
                WHERE supplier_id=%s AND external_id IS NOT NULL""", (sid,))
            existing = {}
            for row in cur.fetchall():
                if row['external_id'] in existing:
                    raise ValueError('У каталозі знайдено дубль ID постачальника.')
                existing[row['external_id']] = row['id']
            # Imported data only. Local titles, descriptions, photos and attributes
            # are preserved during scheduled price/availability updates.
            additions, updates = [], []
            for row in rows:
                sale, _ = price_for(row[7], rules, sid, fallback=row[8])
                row = row[:8] + (sale,) + row[9:]
                pid = existing.get(row[1])
                if pid is None:
                    additions.append(row)
                elif automatic:
                    updates.append((row[7], row[8], row[10], row[11], row[10], row[11], pid))
                else:
                    updates.append(row[2:] + (pid,))
            if additions:
                execute_batch(cur, """INSERT INTO public.products
                    (supplier_id,external_id,sku,title,description,category,brand,
                    purchase_price,sale_price,currency,quantity,available,images,attributes,source_url)
                    VALUES (""" + ','.join(['%s']*15) + ')', additions, page_size=200)
            if updates and automatic:
                execute_batch(cur, """UPDATE public.products SET purchase_price=%s,sale_price=%s,
                    quantity=CASE WHEN %s::integer IS NULL AND %s::boolean IS TRUE AND available IS FALSE AND quantity=0
                                  THEN NULL ELSE COALESCE(%s,quantity) END,
                    available=COALESCE(%s,available), updated_at=NOW() WHERE id=%s""", updates, page_size=200)
            elif updates:
                execute_batch(cur, """UPDATE public.products SET sku=%s,title=%s,description=%s,
                    category=%s,brand=%s,purchase_price=%s,sale_price=%s,currency=%s,
                    quantity=COALESCE(%s,quantity),available=COALESCE(%s,available),
                    images=%s,attributes=%s,source_url=%s,updated_at=NOW() WHERE id=%s""",
                    updates, page_size=200)
            cur.execute("""UPDATE public.products SET available=false, quantity=0, updated_at=NOW()
                WHERE supplier_id=%s AND external_id IS NOT NULL AND external_id <> ''
                  AND external_id NOT LIKE 'ai-%%' AND NOT (external_id=ANY(%s)) AND (available IS DISTINCT FROM false OR quantity IS DISTINCT FROM 0)
                  AND EXISTS (SELECT 1 FROM autopost_ai.prom_supplier_feeds
                              WHERE supplier_id=%s AND full_snapshot IS TRUE)""",
                (sid, [row[1] for row in rows], sid))
            cur.execute("SELECT full_snapshot FROM autopost_ai.rozetka_feeds WHERE supplier_id=%s", (sid,))
            rozetka = cur.fetchone()
            if rozetka:
                rozetka_feed.auto_map_categories(cur, sid)
                execute_batch(cur, """INSERT INTO autopost_ai.rozetka_stock (supplier_id,external_id,quantity)
                    VALUES (%s,%s,%s) ON CONFLICT (supplier_id,external_id)
                    DO UPDATE SET quantity=EXCLUDED.quantity""",
                    [(sid, row[1], (row[10] or 0) if row[11] is not False else 0) for row in rows],
                    page_size=200)
                if rozetka['full_snapshot']:
                    cur.execute("""UPDATE autopost_ai.rozetka_stock SET quantity=0
                        WHERE supplier_id=%s AND quantity>0 AND NOT (external_id=ANY(%s))""",
                        (sid, [row[1] for row in rows]))
            cur.execute("SELECT full_snapshot FROM autopost_ai.kasta_feeds WHERE supplier_id=%s", (sid,))
            kasta = cur.fetchone()
            if kasta:
                stock_rows = [(sid, row[1], 0 if row[11] is False else row[10])
                              for row in rows]
                execute_batch(cur, """INSERT INTO autopost_ai.kasta_stock (supplier_id,external_id,quantity)
                    VALUES (%s,%s,%s) ON CONFLICT (supplier_id,external_id)
                    DO UPDATE SET quantity=EXCLUDED.quantity""", stock_rows, page_size=200)
                if kasta['full_snapshot']:
                    cur.execute("""UPDATE autopost_ai.kasta_stock SET quantity=0
                        WHERE supplier_id=%s AND quantity IS DISTINCT FROM 0 AND NOT (external_id=ANY(%s))""",
                        (sid, [row[1] for row in rows]))
            cur.execute("UPDATE public.suppliers SET last_sync_at=NOW() WHERE id=%s", (sid,))
            cur.execute("""INSERT INTO public.sync_logs
                (supplier_id,status,total_products,added_products,updated_products,error_count,finished_at)
                VALUES (%s,'success',%s,%s,%s,0,NOW())""",
                (sid, len(rows), len(additions), len(updates)))
            return dict(status='success',added=len(additions),updated=len(updates))
    except Exception:
        # A failed feed must leave the catalog and last-success time untouched.
        if started:
            try:
                with closing(get_db()) as conn, conn, conn.cursor() as cur:
                    cur.execute("""INSERT INTO public.sync_logs
                        (supplier_id,status,total_products,added_products,updated_products,error_count,finished_at)
                        VALUES (%s,'error',0,0,0,1,NOW())""", (sid,))
            except Exception:
                logger.warning('Could not record supplier sync failure')
        raise

def run_due(get_db, download, parse, *, limit=5):
    if os.getenv('SUPPLIER_AUTO_SYNC_ENABLED') != '1':
        return []
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError('Invalid supplier batch size')
    with closing(get_db()) as conn, conn.cursor() as cur:
        prom_only = os.getenv('SUPPLIER_AUTO_SYNC_PROM_ONLY') == '1'
        scope = (" AND (EXISTS (SELECT 1 FROM autopost_ai.prom_supplier_feeds f "
                 "WHERE f.supplier_id=s.id) OR EXISTS (SELECT 1 FROM autopost_ai.rozetka_feeds r "
                 "WHERE r.supplier_id=s.id) OR EXISTS (SELECT 1 FROM autopost_ai.epicentr_feeds e "
                 "WHERE e.supplier_id=s.id) OR EXISTS (SELECT 1 FROM public.products p "
                 "JOIN autopost_ai.prom_listings l ON l.product_id=p.id "
                 "JOIN autopost_ai.stores store ON store.id=l.store_id AND store.is_active "
                 "WHERE p.supplier_id=s.id))") if prom_only else ""
        cur.execute("SELECT id FROM public.suppliers s WHERE " + DUE + scope +
                    " ORDER BY last_sync_at NULLS FIRST,id LIMIT %s", (limit,))
        ids = [row[0] for row in cur.fetchall()]
    results = []
    for sid in ids:
        try:
            result = sync_one(get_db, download, parse, sid, automatic=True)
        except Exception as exc:
            logger.warning('Supplier %s sync failed: %s', sid, type(exc).__name__)
            result = dict(status='error', added=0, updated=0)
        results.append(dict(supplier_id=sid, **result))
    return results
