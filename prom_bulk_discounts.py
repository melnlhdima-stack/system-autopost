"""Queue bounded changes to native Prom.ua product discounts."""
from contextlib import closing
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from psycopg2.extras import RealDictCursor

import prom_store_api as api
from pricing import number

PAGE_SIZE = 100


def enqueue(cur, form):
    if form.get('confirm') != 'yes':
        raise ValueError('Підтвердьте зміну знижок на всіх товарах активних магазинів.')
    percent = number(form.get('percent'), '99.99')
    today = datetime.now(ZoneInfo('Europe/Kyiv')).date()
    try:
        end = date.fromisoformat(form.get('ends_on', '')) if percent else today
    except ValueError:
        raise ValueError('Вкажіть дату завершення знижки.') from None
    if end < today or end > today + timedelta(days=365):
        raise ValueError('Вкажіть дату завершення в межах наступних 365 днів.')
    cur.execute("""INSERT INTO autopost_ai.prom_bulk_discounts
        (store_id,percent,starts_on,ends_on)
        SELECT id,%s,%s,%s FROM autopost_ai.stores WHERE is_active ORDER BY id
        ON CONFLICT (store_id) DO UPDATE SET percent=EXCLUDED.percent,
            starts_on=EXCLUDED.starts_on,ends_on=EXCLUDED.ends_on,last_id=NULL,
            processed=0,attempts=0,state='queued',last_error=NULL,next_run_at=now()""",
        (percent, today, end))
    if not cur.rowcount:
        raise ValueError('Додайте хоча б один активний магазин Prom.ua.')
    return cur.rowcount


def update_page(row, token):
    discount = None
    if row['percent']:
        discount = {
            'value': float(row['percent']), 'type': 'percent',
            'date_start': row['starts_on'].strftime('%d.%m.%Y'),
            'date_end': row['ends_on'].strftime('%d.%m.%Y'),
        }
    cursor = row['last_id']
    path = f'/products/list?limit={PAGE_SIZE}'
    if cursor is not None:
        path += f'&last_id={cursor}'
    response = api.call(token, path)
    products = response.get('products') if isinstance(response, dict) else None
    if not isinstance(products, list):
        raise ValueError('Prom повернув некоректний список товарів.')
    ids = [p.get('id') if isinstance(p, dict) else None for p in products]
    if any(type(i) is not int or i <= 0 or (cursor is not None and i > cursor) for i in ids):
        raise ValueError('Prom повернув некоректні ID товарів.')
    ids = sorted({pid for pid in ids if pid != cursor})
    if not ids:
        return None, 0
    result = api.call(token, '/products/edit', [{'id': pid, 'discount': discount} for pid in ids])
    if (not isinstance(result, dict) or result.get('errors')
            or set(result.get('processed_ids') or []) != set(ids)):
        raise ValueError('Prom не підтвердив оновлення всієї партії.')
    return min(ids), len(ids)


def run_pending(get_db):
    with closing(get_db()) as conn, conn.cursor() as cur:
        cur.execute("""SELECT q.store_id FROM autopost_ai.prom_bulk_discounts q
            JOIN autopost_ai.stores s ON s.id=q.store_id
            WHERE q.state='queued' AND q.next_run_at<=now() AND s.is_active
            ORDER BY q.next_run_at,q.store_id LIMIT 10""")
        stores = [row[0] for row in cur.fetchall()]
    results = []
    for store_id in stores:
        with closing(get_db()) as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""SELECT q.*,s.prom_api_token FROM autopost_ai.prom_bulk_discounts q
                JOIN autopost_ai.stores s ON s.id=q.store_id
                WHERE q.store_id=%s AND q.state='queued' AND q.next_run_at<=now() AND s.is_active
                FOR UPDATE OF q SKIP LOCKED""", (store_id,))
            row = cur.fetchone()
            if not row:
                continue
            try:
                if row['percent'] and row['ends_on'] < datetime.now(ZoneInfo('Europe/Kyiv')).date():
                    raise ValueError('Термін знижки завершився.')
                cursor, count = update_page(row, api.token_for(row['prom_api_token']))
            except (OSError, ValueError) as exc:
                cur.execute("""UPDATE autopost_ai.prom_bulk_discounts
                    SET attempts=attempts+1,state=CASE WHEN attempts>=2 THEN 'error' ELSE 'queued' END,
                        next_run_at=now()+interval '15 minutes',last_error=%s WHERE store_id=%s""",
                    (api.error_label(exc), store_id))
                results.append({'store_id': store_id, 'status': 'error'})
                continue
            cur.execute("""UPDATE autopost_ai.prom_bulk_discounts SET last_id=%s,
                processed=processed+%s,attempts=0,last_error=NULL,next_run_at=now(),
                state=%s WHERE store_id=%s""",
                (cursor, count, 'queued' if cursor else 'done', store_id))
            results.append({'store_id': store_id, 'status': 'success', 'processed': count})
    return results
