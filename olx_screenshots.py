"""Batch screenshot review and reuse of the OLX publication queue."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from secrets import token_hex

from cryptography.fernet import InvalidToken
from flask import Blueprint, current_app, jsonify, render_template, request, session, url_for
from itsdangerous import BadSignature, URLSafeTimedSerializer
import psycopg2
from psycopg2.extras import RealDictCursor

import ai_import
import marketplace_pricing
import olx_api
import olx_auth
from pricing import number
import publish_queue

BATCH_LIMIT = 50
bp = Blueprint('olx_screenshots', __name__)
ACCOUNTS = """FROM public.olx_accounts a
    JOIN autopost_ai.olx_connections c ON c.account_id=a.id
    WHERE a.active IS TRUE AND a.status='connected'"""


def serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt='olx-screenshot-source')


def analysis_token(fingerprint):
    return serializer().dumps(fingerprint)


def sale_price(cur, supplier_id, fields, markup, group=None):
    cost = publish_queue.amount(fields['purchase_price'].replace(',', '.'))
    base = publish_queue.amount(cost + number(markup))
    if group and group not in marketplace_pricing.GROUPS:
        raise ValueError('Оберіть категорію зі списку.')
    config = marketplace_pricing.read(cur, 'olx', supplier_id) if supplier_id else None
    return publish_queue.amount(marketplace_pricing.adjusted_price({
        'category': fields.get('category'), 'title': fields.get('title'),
        'purchase_price': cost, 'sale_price': base, 'pricing_group': group,
    }, config))


def prepare(form, fields):
    account_id = publish_queue.positive(form.get('olx_account_id'))
    category_id = publish_queue.positive(form.get('olx_category_id'))
    try:
        fingerprint = serializer().loads(form.get('analysis_token', ''), max_age=7 * 24 * 3600)
    except BadSignature:
        raise ValueError('Розпізнайте цей товар перед відправленням до OLX.') from None
    retail = form.get('olx_retail_price')
    if retail:
        if form.get('supplier_id') or fields['purchase_price']:
            raise ValueError('Роздрібну ціну вказуйте окремо від закупівельної.')
        fields['sale_price'] = str(publish_queue.amount(retail))
    else:
        cost = publish_queue.amount(fields['purchase_price'].replace(',', '.'))
        markup = number(form.get('markup_uah', '0'))
        fields['purchase_price'] = str(cost)
        fields['sale_price'] = str(publish_queue.amount(cost + markup))
    if fields['available'] is not True or (fields['quantity'] and not fields['quantity'].strip('0')):
        raise ValueError('Підтвердьте, що товар у наявності.')
    draft_id = sha256(f'olx-screenshot:{account_id}:{fingerprint}'.encode()).hexdigest()[:32]
    return {
        'draft_id': draft_id, 'account_id': account_id, 'category_id': category_id,
        'contact_name': form.get('contact_name', ''), 'phone': form.get('phone', ''),
        'city_id': form.get('city_id', ''), 'district_id': form.get('district_id', ''),
        'attributes': form.get('olx_attributes', '[]'),
    }


def photo_urls(raw):
    urls = list(dict.fromkeys(raw.split()))
    if not all(publish_queue.photo(url) for url in urls):
        raise ValueError('Введіть публічні HTTPS-посилання на чисті фото.')
    return urls


def existing(cur, product_id, publication):
    cur.execute('''SELECT id,status FROM public.publications WHERE product_id=%s AND account_id=%s
                   ORDER BY id LIMIT 1''', (product_id, publication['account_id']))
    row = cur.fetchone()
    if not row:
        raise ValueError('Цей товар уже є в каталозі. Перевірте його публікації.')
    return {'publication_id': row[0], 'duplicate': True, 'status': row[1],
            'url': url_for('operations.workspace', section='queue')}


def enqueue(conn, product_id, publication):
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute('SELECT a.id ' + ACCOUNTS + ' AND a.id=%s FOR UPDATE OF a', (publication['account_id'],))
        if not cur.fetchone():
            raise ValueError('Підключіть і активуйте вибраний OLX-акаунт.')
        cur.execute('''INSERT INTO public.publications (product_id,account_id,olx_category_id,status)
                       VALUES (%s,%s,%s,'draft') RETURNING id''',
                    (product_id, publication['account_id'], str(publication['category_id'])))
        publication_id = cur.fetchone()['id']
        publish_queue.enqueue(cur, publication_id, {
            **publication, 'confirm': 'yes', 'scheduled_at': datetime.now(timezone.utc).isoformat(),
        })
    return publication_id


def register(app, get_db):
    @bp.get('/ai-import/olx')
    def workspace():
        session.setdefault('csrf', token_hex(32))
        try:
            with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute('SELECT a.id,a.name ' + ACCOUNTS + ' ORDER BY a.name,a.id')
                accounts = cur.fetchall()
                cur.execute('SELECT id,name FROM public.suppliers ORDER BY name,id')
                suppliers = cur.fetchall()
        except (psycopg2.Error, RuntimeError):
            app.logger.warning('OLX screenshot account list unavailable')
            accounts, suppliers = [], []
        return render_template('index.html', page='olx-screenshots', accounts=accounts, suppliers=suppliers, groups=marketplace_pricing.GROUPS,
                               csrf=session['csrf'], batch_limit=BATCH_LIMIT,
                               screenshot_limit=ai_import.SCREENSHOT_LIMIT, photo_limit=ai_import.PHOTO_LIMIT)

    @bp.get('/ai-import/olx/price')
    def price():
        try:
            supplier_id = publish_queue.positive(request.args.get('supplier_id'))
            with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                quote = sale_price(cur, supplier_id, request.args, request.args.get('markup_uah', '0'),
                                   request.args.get('pricing_group'))
            return jsonify(price=str(quote))
        except ValueError as error:
            return jsonify(error=str(error)), 400
        except (psycopg2.Error, RuntimeError):
            return jsonify(error='Не вдалося розрахувати ціну OLX.'), 503

    @bp.get('/ai-import/olx/categories')
    def categories():
        try:
            account_id = publish_queue.positive(request.args.get('account_id'))
            selected = request.args.get('category_id')
            category_id = publish_queue.positive(selected) if selected else None
            _, _, _, cipher = olx_auth.configuration()
            with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute('SELECT c.external_user_id,c.encrypted_tokens ' + ACCOUNTS +
                            ' AND a.id=%s AND c.expires_at>now()', (account_id,))
                link = cur.fetchone()
            if not link:
                return jsonify(error='Підключіть активний OLX-акаунт для вибору категорій.'), 409
            token = olx_auth.unseal(cipher, link['encrypted_tokens'], account_id,
                                   link['external_user_id'])['access_token']
            selected = olx_api.category(token, category_id) if category_id else None
            if selected and selected.get('is_leaf') is True:
                return jsonify(selected=str(category_id), name=selected.get('name', str(category_id)), entries=[])
            result = olx_api.categories(token, category_id)
            entries = result.get('data') if isinstance(result, dict) else result
            if not isinstance(entries, list):
                raise olx_api.OLXError('Unexpected categories response')
            return jsonify(entries=[{'id': str(entry['id']), 'name': entry['name']} for entry in entries
                                    if isinstance(entry, dict) and type(entry.get('id')) is int
                                    and isinstance(entry.get('name'), str)])
        except (ValueError, InvalidToken, olx_api.OLXError, KeyError, psycopg2.Error, RuntimeError):
            return jsonify(error='Не вдалося завантажити категорії. Перевірте авторизацію OLX.'), 502

    app.register_blueprint(bp)
