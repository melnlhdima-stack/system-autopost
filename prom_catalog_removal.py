"""Snapshot and remove an explicitly confirmed Prom catalog."""
from contextlib import closing
from hashlib import sha256
import logging
from urllib.error import HTTPError

import psycopg2

from psycopg2.extras import RealDictCursor

import prom_store_api as api
from publish_queue import positive

PAGE = 100
logger = logging.getLogger(__name__)


def token_hash(store):
    return sha256(bytes(store['prom_api_token'])).hexdigest()


def store_for(cur, store_id):
    cur.execute('SELECT name,prom_api_token FROM autopost_ai.stores WHERE id=%s AND is_active FOR SHARE',
                (store_id,))
    store = cur.fetchone()
    if not store or not store['prom_api_token']:
        raise ValueError('Оберіть активний магазин із токеном Prom.ua.')
    return store


def change(cur, action, form):
    if action == 'catalog_scan':
        store_id = positive(form.get('prom_account'))
        store = store_for(cur, store_id)
        cur.execute("""INSERT INTO autopost_ai.prom_catalog_removals (store_id,store_name,token_hash)
            VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""", (store_id, store['name'], token_hash(store)))
        if not cur.rowcount:
            raise ValueError('Для цього магазину вже є активне завдання.')
        return 'Підрахунок каталогу поставлено в чергу.'
    job_id = positive(form.get('job_id'))
    cur.execute('SELECT * FROM autopost_ai.prom_catalog_removals WHERE id=%s FOR UPDATE', (job_id,))
    job = cur.fetchone()
    if action == 'catalog_resume':
        if not job or job['state'] != 'review' or job['last_id'] is None:
            raise ValueError('Це завдання підрахунку вже недоступне.')
        try:
            cur.execute("""UPDATE autopost_ai.prom_catalog_removals SET state='scanning',
                scan_attempts=0,scan_retry_at=NULL,last_error=NULL,updated_at=now() WHERE id=%s""", (job_id,))
        except psycopg2.errors.UniqueViolation:
            raise ValueError('Для цього магазину вже є активне завдання.') from None
        return 'Підрахунок продовжиться зі збереженої позиції.'
    if not job or job['state'] not in ('scanning', 'ready', 'queued'):
        raise ValueError('Завдання вже завершене або недоступне.')
    if action == 'catalog_cancel':
        cur.execute("UPDATE autopost_ai.prom_catalog_removals SET state='cancelled',updated_at=now() WHERE id=%s",
                    (job_id,))
        return 'Завдання зупинено. Уже видалені позиції можна відновити в Prom.ua.'
    store = store_for(cur, job['store_id'])
    if (job['state'] != 'ready' or not job['product_ids'] or store['name'] != job['store_name']
            or token_hash(store) != job['token_hash']):
        raise ValueError('Каталог не готовий або підключення змінилося. Перевірте завдання.')
    if form.get('store_name', '').strip() != job['store_name'].strip():
        raise ValueError('Введіть точну назву магазину для підтвердження.')
    cur.execute("UPDATE autopost_ai.prom_catalog_removals SET state='queued',updated_at=now() WHERE id=%s",
                (job_id,))
    return 'Видалення каталогу поставлено в чергу.'


def scan(token, last_id):
    path = f'/products/list?limit={PAGE}'
    if last_id is not None:
        path += f'&last_id={last_id}'
    result = api.call(token, path)
    products = result.get('products') if isinstance(result, dict) else None
    if not isinstance(products, list):
        raise ValueError('Invalid Prom product list')
    page = {}
    for product in products:
        if not isinstance(product, dict):
            raise ValueError('Invalid Prom product')
        product_id = positive(product.get('id'))
        if last_id is not None and product_id > last_id:
            raise ValueError('Invalid Prom pagination')
        page[product_id] = product.get('status')
    ids = sorted((pid for pid, status in page.items() if status != 'deleted'), reverse=True)
    lower = min(page, default=0)
    return ids, lower - 1 if lower > 1 else None


def remove_batch(token, ids):
    result = api.call(token, '/products/edit', [{'id': pid, 'status': 'deleted'} for pid in ids])
    if (not isinstance(result, dict) or result.get('errors')
            or set(result.get('processed_ids') or []) != set(ids)):
        raise ValueError('Prom did not confirm the batch')


def advance(cur, job):
    store = store_for(cur, job['store_id'])
    if token_hash(store) != job['token_hash'] or store['name'] != job['store_name']:
        raise ValueError('Prom store changed')
    token = api.token_for(store['prom_api_token'])
    if job['state'] == 'scanning':
        ids, cursor = scan(token, job['last_id'])
        state = 'scanning' if cursor is not None else 'ready' if job['product_ids'] or ids else 'done'
        cur.execute("""UPDATE autopost_ai.prom_catalog_removals
            SET product_ids=product_ids || %s::bigint[],last_id=%s,state=%s,
                scan_attempts=0,scan_retry_at=NULL,last_error=NULL,updated_at=now() WHERE id=%s""",
                    (ids, cursor, state, job['id']))
    else:
        processed = job['processed']
        ids = job['product_ids'][processed:processed + PAGE]
        if ids:
            remove_batch(token, ids)
        processed += len(ids)
        state = 'done' if processed == len(job['product_ids']) else 'queued'
        cur.execute("""UPDATE autopost_ai.prom_catalog_removals
            SET processed=%s,state=%s,updated_at=now() WHERE id=%s""", (processed, state, job['id']))
    return state


def run_due(get_db):
    results = []
    for _ in range(10):
        with closing(get_db()) as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""SELECT * FROM autopost_ai.prom_catalog_removals WHERE state IN ('scanning','queued')
                AND (scan_retry_at IS NULL OR scan_retry_at<=now())
                ORDER BY updated_at,id LIMIT 1 FOR UPDATE SKIP LOCKED""")
            job = cur.fetchone()
            if not job:
                break
            try:
                state = advance(cur, job)
            except (OSError, ValueError, TypeError) as error:
                label = api.error_label(error)
                transient = (error.code in (408, 429) or 500 <= error.code < 600
                             if isinstance(error, HTTPError) else isinstance(error, OSError))
                retry = job['state'] == 'scanning' and transient and job['scan_attempts'] < 4
                state = 'scanning' if retry else 'review'
                logger.warning('Prom catalog job %s %s: %s', job['id'], state, label)
                cur.execute("""UPDATE autopost_ai.prom_catalog_removals SET state=%s,
                    scan_attempts=scan_attempts+1,last_error=%s,
                    scan_retry_at=CASE WHEN %s THEN now()+interval '5 minutes' END,
                    updated_at=now() WHERE id=%s""", (state, label, retry, job['id']))
            results.append({'id': job['id'], 'state': state})
    return results
