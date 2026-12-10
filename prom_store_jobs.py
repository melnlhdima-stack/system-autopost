"""Prepare and submit reviewed Prom cards, then reconcile imports and stock."""
import asyncio
from contextlib import closing
from datetime import timedelta
import os
import re
from urllib.error import HTTPError
from urllib.parse import urlsplit

from openai import AsyncOpenAI
from psycopg2.extras import Json, RealDictCursor

from prom_export import build_feed
from prom_import_builder import DescriptionParser, enrich_product_with_ai
import prom_store_api as api
from publish_queue import listing_title
from prom_store_pricing import SOURCE_JOIN, price_for

ROWS = """
    SELECT l.*,s.name AS store_name,s.prom_api_token,s.style_prompt,s.is_active,
           p.supplier_id,p.title,p.sku,p.brand,p.description,p.category,
           COALESCE(stock.purchase_price,p.purchase_price) AS purchase_price,p.currency,
           CASE WHEN stock.id IS NULL THEN p.quantity ELSE stock.quantity END AS quantity,
           CASE WHEN stock.id IS NULL THEN p.available ELSE stock.available END AS available,
           p.images,p.attributes
    FROM autopost_ai.prom_listings l
    JOIN autopost_ai.stores s ON s.id=l.store_id
    JOIN public.products p ON p.id=l.product_id
""" + SOURCE_JOIN
CONTACT = re.compile(r'https?\s*://|www\.|[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?:\+?380)[\s().-]*\d[\d\s().-]{7,}', re.I)


def parse_photo_urls(text):
    from ipaddress import ip_address

    urls = list(dict.fromkeys(text.split()))
    if len(urls) > 6:
        raise ValueError('Додайте до шести HTTPS-посилань на чисті фото.')
    for url in urls:
        parsed = urlsplit(url)
        host = parsed.hostname
        if (len(url) > 2048 or not host or '.' not in host or parsed.scheme != 'https'
                or parsed.username is not None or parsed.password is not None
                or parsed.port not in (443, None) or host.endswith(('.localhost', '.local', '.internal'))):
            raise ValueError('Вкажіть публічні HTTPS-посилання на фото.')
        try:
            address = ip_address(host)
        except ValueError:
            continue
        if not address.is_global:
            raise ValueError('Вкажіть публічні HTTPS-посилання на фото.')
    return urls


def create_drafts(cur, product_id, store_ids):
    cur.execute("""INSERT INTO autopost_ai.prom_listings (product_id,store_id,external_id)
        SELECT %s,id,'SAP' || id || 'P' || %s FROM autopost_ai.stores
        WHERE is_active AND id=ANY(%s)
        ON CONFLICT (product_id,store_id) DO NOTHING""", (product_id, product_id, store_ids))


def validate_card(card):
    card = dict(card)
    for suffix in ('', '_ru'):
        title = ' '.join(card['seo_title' + suffix].split())
        keywords = ', '.join(dict.fromkeys(
            phrase.strip() for phrase in card['keywords' + suffix].split(',') if phrase.strip()))
        body = card['description_html' + suffix].strip()
        parser = DescriptionParser()
        parser.feed(body)
        parser.close()
        if (not 1 <= len(title) <= 150 or not 1 <= len(keywords) <= 1024
                or not re.sub(r'<[^>]+>', '', parser.result()).strip()
                or len(body) > 20000 or CONTACT.search(' '.join((title, keywords, body)))
                or '<' in title or '<' in keywords
                or any('\x00' in value for value in (title, keywords, body))):
            raise ValueError('Перевірте довжину назви, ключові слова й опис. Видаліть посилання та контакти.')
        card.update({'seo_title' + suffix: title, 'keywords' + suffix: keywords,
                     'description_html' + suffix: parser.result()})
    return card


def state(conn_factory, row_id, value, error=None, **updates):
    with closing(conn_factory()) as conn, conn, conn.cursor() as cur:
        cur.execute("""UPDATE autopost_ai.prom_listings SET state=%s,
            state_changed_at=CASE WHEN state<>%s THEN now() ELSE state_changed_at END,
            last_error=%s, next_check_at=now()+interval '1 minute',
            import_id=COALESCE(%s,import_id), remote_id=COALESCE(%s,remote_id)
            WHERE id=%s""",
            (value, value, error, updates.get('import_id'), updates.get('remote_id'), row_id))


def get_rows(get_db, states, limit):
    with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(ROWS + """ WHERE s.is_active AND l.state=ANY(%s) AND l.next_check_at<=now()
            ORDER BY l.next_check_at,l.id LIMIT %s""", (states, limit))
        return cur.fetchall()


async def prepare_cards(get_db, rows, client, rules):
    semaphore = asyncio.Semaphore(4)

    async def prepare(row):
        try:
            raw = {**row, 'id': row['product_id'], 'sku': f"catalog:{row['product_id']}"}
            auto_queue = row['manual_price'] and (row['card'] or {}).get('telegram_auto_queue') is True
            settings = {
                'store_id': f"prom-store:{row['store_id']}", 'default_brand': row['brand'] or 'Без бренду',
                'style_prompt': row['style_prompt'], 'style_variant': row['store_id'] % 4,
                'get_db': get_db, 'client': client, 'semaphore': semaphore,
            }
            if auto_queue:
                settings['telegram_title_limit'] = 120
            card = await enrich_product_with_ai(raw, settings)
            if auto_queue:
                card = {**card, 'seo_title': listing_title(card['seo_title'], 120)}
            card = validate_card(card)
            same = False
            with closing(get_db()) as conn, conn, conn.cursor() as cur:
                cur.execute('SELECT pg_advisory_xact_lock(%s)', (row['product_id'],))
                cur.execute("""SELECT 1 FROM autopost_ai.prom_listings
                    WHERE product_id=%s AND id<>%s AND
                      (lower(card->>'seo_title')=lower(%s) OR card->>'description_html'=%s) LIMIT 1""",
                    (row['product_id'], row['id'], card['seo_title'], card['description_html']))
                same = cur.fetchone() is not None
                if auto_queue:
                    card['photos'] = list(row['images'])
                    price = row['price']
                else:
                    try:
                        price = price_for(row['purchase_price'], rules, row['store_id'], row['supplier_id'])
                    except ValueError:
                        price = None
                warning = 'Відредагуйте назву або опис: є збіг з іншим магазином.' if same else None
                next_state = 'queued' if auto_queue and price and not same else 'draft'
                cur.execute("""UPDATE autopost_ai.prom_listings SET card=%s,price=%s,state=%s,
                    state_changed_at=now(),next_check_at=now(),last_error=%s WHERE id=%s AND state='preparing'""",
                    (Json(card), price, next_state, warning, row['id']))
        except Exception as exc:
            state(get_db, row['id'], 'review', 'Підготовка тексту: ' + api.error_label(exc))

    await asyncio.gather(*(prepare(row) for row in rows))


def ordered_photos(images, position):
    offset = position % len(images)
    return images[offset:] + images[:offset]


def import_xml(row):
    available = row['available'] is True or (row['available'] is None and bool(row['quantity']))
    offer = dict(row, id=row['external_id'], sku=row['external_id'], sale_price=row['price'],
                 prom_ai=row['card'], external_id='ai-screenshot', images=row['card']['photos'],
                 available=available)
    return build_feed([offer], portal_category_id=row['portal_category_id'])


def submit(get_db, row, token):
    xml = import_xml(row)
    with closing(get_db()) as conn, conn, conn.cursor() as cur:
        cur.execute('SELECT id FROM autopost_ai.stores WHERE id=%s AND is_active FOR UPDATE', (row['store_id'],))
        if not cur.fetchone():
            return
        cur.execute("""UPDATE autopost_ai.prom_listings l SET state='submitting',state_changed_at=now(),
            next_check_at=now()+interval '2 minutes',last_error=NULL
            WHERE id=%s AND state='queued' AND NOT EXISTS (
                SELECT 1 FROM autopost_ai.prom_listings other WHERE other.store_id=l.store_id
                  AND other.state IN ('submitting','importing'))""", (row['id'],))
        if not cur.rowcount:
            return
    try:
        import_id = api.import_file(token, xml)
    except HTTPError as exc:
        if exc.code in (400, 401, 403, 413, 422):
            state(get_db, row['id'], 'review', api.error_label(exc))
            return
        state(get_db, row['id'], 'submitting', api.error_label(exc))
        return
    except (OSError, ValueError) as exc:
        state(get_db, row['id'], 'submitting', api.error_label(exc))
        return
    if import_id:
        state(get_db, row['id'], 'importing', import_id=import_id)
    else:
        state(get_db, row['id'], 'review', 'Prom відхилив параметри імпорту.')


def reconcile(get_db, row, token):
    from datetime import datetime, timezone
    age = datetime.now(timezone.utc) - row['state_changed_at']
    error = None
    if row['state'] == 'importing':
        try:
            result = api.call(token, '/products/import/status/' + row['import_id'])
        except HTTPError as exc:
            if exc.code not in (404, 409):
                raise
            result = {}
        status = result.get('status') if isinstance(result, dict) else None
        if status not in ('SUCCESS', 'PARTIAL', 'FATAL') and age < timedelta(hours=1):
            state(get_db, row['id'], 'importing')
            return
        if status in ('PARTIAL', 'FATAL'):
            error = f'Prom: {status}. Позицій із помилками: {result.get("with_errors_count", 0) if type(result.get("with_errors_count")) is int else "—"}.'
    product = api.remote_product(token, row['external_id'])
    if product is not None:
        state(get_db, row['id'], 'published', error, remote_id=product['id'])
    elif row['state'] == 'submitting' and age < timedelta(minutes=15):
        state(get_db, row['id'], 'submitting', row['last_error'])
    elif row['state'] == 'importing' and not error and age < timedelta(hours=1):
        state(get_db, row['id'], 'importing')
    else:
        state(get_db, row['id'], 'review', error or 'Prom поки не підтвердив товар за зовнішнім ID.')


def synchronize(get_db, row, token, rules):
    quantity = row['quantity']
    price = row['price']
    warning = None
    if not row['manual_price']:
        try:
            price = price_for(row['purchase_price'], rules, row['store_id'], row['supplier_id'])
        except ValueError as exc:
            warning = str(exc)
    payload = {'id': row['external_id'], 'price': float(price)}
    if row['available'] is not None or quantity is not None:
        available = row['available'] is not False and quantity != 0
        payload['presence'] = 'available' if available else 'not_available'
        if quantity is not None:
            payload['quantity_in_stock'] = quantity if available else 0
    if payload != row['last_synced']:
        result = api.call(token, '/products/edit_by_external_id', [payload])
        if (not isinstance(result, dict) or row['remote_id'] not in (result.get('processed_ids') or [])
                or result.get('errors')):
            raise ValueError('Prom не підтвердив оновлення')
    with closing(get_db()) as conn, conn, conn.cursor() as cur:
        cur.execute("""UPDATE autopost_ai.prom_listings SET last_synced=%s,price=%s,last_error=%s,
            next_check_at=now()+interval '15 minutes' WHERE id=%s AND state='published'""",
            (Json(payload), price, warning, row['id']))


def run_pending(get_db):
    with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute('SELECT * FROM autopost_ai.pricing_rules')
        rules = cur.fetchall()
    preparations = get_rows(get_db, ['preparing'], 8)
    if preparations and os.getenv('OPENAI_API_KEY'):
        async def run():
            async with AsyncOpenAI(timeout=45, max_retries=1) as client:
                await prepare_cards(get_db, preparations, client, rules)
        asyncio.run(run())
    elif preparations:
        for row in preparations:
            state(get_db, row['id'], 'review', 'У планувальнику потрібно налаштувати OPENAI_API_KEY.')
    operations = get_rows(get_db, ['submitting', 'importing', 'verifying'], 12)
    operations += get_rows(get_db, ['queued'], 8)
    operations += get_rows(get_db, ['published'], 25)
    errors = 0
    for row in operations:
        try:
            token = api.token_for(row['prom_api_token'])
            if row['state'] == 'queued':
                submit(get_db, row, token)
            elif row['state'] == 'published':
                synchronize(get_db, row, token, rules)
            else:
                reconcile(get_db, row, token)
        except (OSError, ValueError) as exc:
            errors += 1
            state(get_db, row['id'], row['state'], 'Prom: ' + api.error_label(exc))
    return [{'status': 'error' if errors else 'success', 'checked': len(operations),
             'preparations': len(preparations), 'errors': errors}] if preparations or operations else []
