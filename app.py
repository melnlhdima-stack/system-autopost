from itsdangerous import BadSignature, URLSafeSerializer
from http.client import HTTPException
from hashlib import sha256
from PIL import Image
import os
import re
import hmac
import json
import socket
import secrets
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from contextlib import closing
from urllib.parse import quote, urlsplit
import psycopg2
import ai_import
import ai_usage
import operations
import crm_workspace
import olx_auth
import olx_screenshots
import telegram_posts
import telegram_olx
import store_removal
import supplier_sync
import prom_export
import prom_photo_frames
import prom_supplier_feeds
import prom_combined_feed
import prom_combined_stock
import prom_prepared_archive
import prom_prebuilt_covers
import prom_store_feed_copy
import prom_csv_export
import rozetka
import kasta
import marketplace_pricing
import marketplace_pricing_views
import epicentr_views
import prom_multi_views
import prom_store_jobs
from psycopg2.extras import RealDictCursor, Json, execute_values
from flask import Flask, request, render_template, jsonify, Response, redirect, url_for, session, flash, abort, send_file

app = Flask(__name__)
ADMIN_USERNAME = os.getenv('ADMIN_USERNAME', '')
ADMIN_PASSWORD = os.getenv('ADMIN_PASSWORD', '')
app.secret_key = os.getenv('SECRET_KEY') or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_SECURE=True, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax')
DB_HOST = os.getenv('DB_HOST', '').strip()
DB_PORT = os.getenv('DB_PORT', '5432').strip()
DB_NAME = os.getenv('DB_NAME', 'postgres').strip()
DB_USER = os.getenv('DB_USER', '').strip()
DB_PASSWORD = os.getenv('DB_PASSWORD', '')
VERSION = '2.3'
CATALOG_PAGE_SIZE = 50

def get_db():
    if not all([DB_HOST, DB_USER, DB_PASSWORD, DB_NAME]):
        raise RuntimeError('Database configuration is incomplete')
    return psycopg2.connect(host=DB_HOST, port=int(DB_PORT), dbname=DB_NAME, user=DB_USER, password=DB_PASSWORD, sslmode='require', connect_timeout=10)

def get_statistics():
    stats = dict(products=None, published=None, suppliers=None, olx_accounts=None, database_connected=False)
    try:
        with closing(get_db()) as conn, conn.cursor() as cur:
            for key, query in [('products','SELECT COUNT(*) FROM products'), ('suppliers','SELECT COUNT(*) FROM suppliers'), ('olx_accounts','SELECT COUNT(*) FROM olx_accounts'), ('published',"SELECT COUNT(*) FROM publications WHERE status = 'published'")]:
                cur.execute(query)
                stats[key] = cur.fetchone()[0]
            stats['database_connected'] = True
    except Exception as error:
        app.logger.error('Database query failed: %s', type(error).__name__)
    return stats

def olx_configured():
    return olx_auth.configured()

@app.before_request
def protect_application():
    if request.path == '/health' or request.endpoint in ('telegram_olx.receive', 'prom_supplier_feed', 'prom_combined_xml', 'prom_combined_archive', 'prom_combined_stock_archive', 'prom_combined_cover', 'prom_supplier_cover', 'rozetka_feed', 'kasta.feed', 'epicentr.feed', 'epicentr.stock_feed'):
        return None
    if not ADMIN_USERNAME or not ADMIN_PASSWORD:
        return Response('Admin credentials are not configured.', status=503)
    auth = request.authorization
    if not (auth and auth.type == 'basic' and hmac.compare_digest((auth.username or '').encode(), ADMIN_USERNAME.encode()) and hmac.compare_digest((auth.password or '').encode(), ADMIN_PASSWORD.encode())):
        return Response('Authorization required', status=401, headers={'WWW-Authenticate':'Basic realm="System AutoPost"'})
    if request.method == 'POST':
        if request.endpoint == 'rozetka_workspace':
            request.max_content_length = 2_100_000
        if request.endpoint in ('ai_analyze', 'ai_save'):
            request.max_content_length = ai_import.REQUEST_LIMIT
            request.max_form_parts = 64
        token = session.get('csrf', '')
        if not token or not hmac.compare_digest(token.encode(), request.form.get('csrf', '').encode()):
            abort(403)

@app.after_request
def security_headers(response):
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    if (request.endpoint == 'crm_workspace.assets' and request.path in ('/crm/assets/app.js', '/crm/assets/style.css')
            and request.args.get('v') == '20270101d' and response.status_code == 200):
        response.headers['Cache-Control'] = 'private, max-age=86400, immutable'
    elif request.endpoint not in ('prom_combined_cover', 'prom_supplier_cover') or response.status_code != 200:
        response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response

@app.route('/')
def index():
    return render_template('index.html', page='home', version=VERSION, stats=get_statistics(), olx_configured=olx_configured())

@app.route('/suppliers', methods=['GET','POST'])
def suppliers():
    if request.method == 'POST':
        try:
            name = request.form.get('name','').strip()
            feed = request.form.get('feed_url','').strip()
            source = request.form.get('source_type','xml')
            kind = request.form.get('markup_type','percent')
            percent = Decimal(request.form.get('markup_percent','0') or '0')
            fixed = Decimal(request.form.get('markup_fixed','0') or '0')
            interval = int(request.form.get('sync_interval','240'))
            notes = request.form.get('notes','').strip()
            sid = request.form.get('id','').strip()
            if not name or len(name)>200 or source not in ('xml','yml','api','manual') or kind not in ('percent','fixed'):
                raise ValueError()
            if not percent.is_finite() or not fixed.is_finite() or not (0 <= percent <= 100000 and 0 <= fixed <= 1000000000 and 5 <= interval <= 10080):
                raise ValueError()
            if feed and (urlsplit(feed).scheme not in ('http','https') or not urlsplit(feed).hostname):
                raise ValueError()
            if source != 'manual' and not feed:
                raise ValueError()
            values = (name, feed or None, source, request.form.get('active')=='on', interval, percent, fixed, kind, request.form.get('auto_sync')=='on', notes)
            with closing(get_db()) as conn, conn:
                with conn.cursor() as cur:
                    if sid:
                        cur.execute('UPDATE public.suppliers SET name=%s, feed_url=%s, source_type=%s, active=%s, sync_interval=%s, markup_percent=%s, markup_fixed=%s, markup_type=%s, auto_sync=%s, notes=%s, updated_at=NOW() WHERE id=%s', values+(int(sid),))
                        if cur.rowcount != 1:
                            raise ValueError()
                    else:
                        cur.execute('INSERT INTO public.suppliers (name,feed_url,source_type,active,sync_interval,markup_percent,markup_fixed,markup_type,auto_sync,notes) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)', values)
            flash('Постачальника збережено.','ok')
        except (ValueError, InvalidOperation):
            flash('Перевірте назву, URL, націнку та інтервал.','error')
        except Exception as error:
            app.logger.error('Supplier save failed: %s', type(error).__name__)
            flash('Не вдалося зберегти постачальника.','error')
        return redirect(url_for('suppliers'))
    session.setdefault('csrf', secrets.token_hex(32))
    rows, selected, db_error = [], None, False
    try:
        with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT * FROM public.suppliers ORDER BY id DESC')
            rows = cur.fetchall()
            edit = request.args.get('edit', type=int)
            selected = next((r for r in rows if r['id']==edit), None)
    except Exception as error:
        app.logger.error('Supplier read failed: %s', type(error).__name__)
        db_error = True
    return render_template('index.html', page='suppliers', suppliers=rows, selected=selected, db_error=db_error, csrf=session['csrf'])

@app.route('/health')
def health():
    return jsonify(status='ok', service='System AutoPost')

@app.route('/api/database')
def database_status():
    try:
        socket.getaddrinfo(DB_HOST, int(DB_PORT), type=socket.SOCK_STREAM)
        with closing(get_db()) as conn, conn.cursor() as cur:
            cur.execute('SELECT 1')
            cur.fetchone()
        return jsonify(status='connected', database='Supabase PostgreSQL', dns='ok', version=VERSION)
    except Exception as error:
        app.logger.error('Database connection failed: %s', type(error).__name__)
        return jsonify(status='error', database='not connected', version=VERSION), 503

@app.route('/api/status')
def api_status():
    return jsonify(application='System AutoPost', version=VERSION, server='online', protected=True, database_configured=bool(DB_HOST and DB_USER and DB_PASSWORD), statistics=get_statistics(), olx_configured=olx_configured())


def product_photo_url(value):
    if not isinstance(value, str) or len(value) > 2048 or any(c.isspace() or ord(c) < 32 for c in value):
        return False
    try:
        url = urlsplit(value)
        return (
            url.scheme in ('http', 'https') and bool(url.hostname)
            and url.username is None and url.password is None
        )
    except ValueError:
        return False


app.jinja_env.filters['product_photo_url'] = product_photo_url


@app.route('/rozetka', methods=['GET', 'POST'])
def rozetka_workspace():
    session.setdefault('csrf', secrets.token_hex(32))
    selected = request.form.get('supplier_id') if request.method == 'POST' else request.args.get('supplier_id')
    try:
        sid = operations.positive_id(selected) if selected else None
        with closing(get_db()) as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            if request.method == 'POST':
                action = request.form.get('action')
                if action == 'directory':
                    upload = request.files.get('directory')
                    if not upload:
                        raise ValueError('Оберіть файл довідника.')
                    records = rozetka.parse_directory(upload.stream.read(2_000_001))
                    cur.execute('DELETE FROM autopost_ai.rozetka_category_directory')
                    execute_values(cur, """INSERT INTO autopost_ai.rozetka_category_directory
                        (rozetka_id,name,normalized_name) VALUES %s""", records)
                    cur.execute('SELECT supplier_id FROM autopost_ai.rozetka_feeds')
                    for feed in cur.fetchall():
                        rozetka.auto_map_categories(cur, feed['supplier_id'])
                elif action in ('enable', 'create'):
                    if action == 'create':
                        name = request.form.get('supplier_name', '').strip()
                        source = request.form.get('source_url', '').strip()
                        parsed = urlsplit(source)
                        if not name or len(name) > 200 or '\x00' in name:
                            raise ValueError('Вкажіть назву постачальника.')
                        if (len(source) > 4096 or any(char.isspace() for char in source)
                                or parsed.scheme != 'https' or not parsed.hostname
                                or parsed.username is not None or parsed.password is not None
                                or parsed.port not in (None, 443) or parsed.fragment):
                            raise ValueError('Вкажіть публічне HTTPS-посилання на XML/YML.')
                        cur.execute("""INSERT INTO public.suppliers
                            (name,feed_url,source_type,active,auto_sync,sync_interval,markup_type,markup_percent,markup_fixed)
                            VALUES (%s,%s,'yml',true,true,15,'percent',0,0) RETURNING id""",
                            (name, source))
                    else:
                        cur.execute("""UPDATE public.suppliers SET auto_sync=true
                            WHERE id=%s AND active AND source_type IN ('xml','yml') AND feed_url IS NOT NULL
                            RETURNING id""", (sid,))
                    supplier_row = cur.fetchone()
                    if not supplier_row:
                        raise ValueError('Оберіть активного постачальника з XML/YML-фідом.')
                    sid = supplier_row['id']
                    cur.execute("""INSERT INTO autopost_ai.rozetka_feeds (supplier_id,token,full_snapshot)
                        VALUES (%s,%s,%s) ON CONFLICT (supplier_id)
                        DO UPDATE SET full_snapshot=EXCLUDED.full_snapshot""",
                        (sid, secrets.token_urlsafe(32), request.form.get('full_snapshot') == 'yes'))
                    rozetka.auto_map_categories(cur, sid)
                elif action == 'map' and sid:
                    source = request.form.get('source_category', '')
                    name = request.form.get('category_name', '').strip()
                    category = operations.positive_id(request.form.get('rozetka_id'))
                    if not source or not 1 <= len(name) <= 255 or '\x00' in name or '\x00' in source:
                        raise ValueError('Вкажіть назву і ID категорії ROZETKA.')
                    cur.execute("""INSERT INTO autopost_ai.rozetka_categories
                            (supplier_id,source_category,rozetka_id,name)
                        SELECT f.supplier_id,%s,%s,%s FROM autopost_ai.rozetka_feeds f
                        WHERE f.supplier_id=%s AND EXISTS (
                            SELECT 1 FROM public.products p
                            WHERE p.supplier_id=f.supplier_id AND p.category=%s)
                        ON CONFLICT (supplier_id,source_category)
                        DO UPDATE SET rozetka_id=EXCLUDED.rozetka_id,name=EXCLUDED.name
                        RETURNING id""", (source, category, name, sid, source))
                    if not cur.fetchone():
                        raise ValueError('Категорія постачальника недоступна.')
                else:
                    raise ValueError('Оберіть дію для фіда.')
                flash('Налаштування ROZETKA збережено.', 'ok')
                return redirect(url_for('rozetka_workspace', supplier_id=sid), code=303)
            cur.execute("""SELECT s.id,s.name,s.last_sync_at,f.token,f.full_snapshot
                FROM public.suppliers s LEFT JOIN autopost_ai.rozetka_feeds f ON f.supplier_id=s.id
                WHERE s.active AND s.source_type IN ('xml','yml') AND s.feed_url IS NOT NULL
                ORDER BY s.name,s.id""")
            suppliers = cur.fetchall()
            supplier = next((row for row in suppliers if row['id'] == sid), None)
            categories = []
            if supplier and supplier['token']:
                cur.execute("""SELECT p.category,COUNT(*) AS count,MIN(p.title) AS example,
                        c.rozetka_id,c.name
                    FROM public.products p LEFT JOIN autopost_ai.rozetka_categories c
                        ON c.supplier_id=p.supplier_id AND c.source_category=p.category
                    WHERE p.supplier_id=%s AND p.external_id IS NOT NULL
                        AND p.external_id NOT LIKE 'ai-%%'
                    GROUP BY p.category,c.rozetka_id,c.name ORDER BY p.category""", (sid,))
                categories = cur.fetchall()
    except ValueError as exc:
        flash(str(exc), 'error')
        return redirect(url_for('rozetka_workspace'), code=303)
    except (psycopg2.Error, RuntimeError) as exc:
        app.logger.warning('ROZETKA workspace failed: %s', type(exc).__name__)
        abort(503)
    return render_template('index.html', page='rozetka', suppliers=suppliers, supplier=supplier,
                           categories=categories, csrf=session['csrf'])


@app.get('/rozetka/feeds/<token>.xml')
def rozetka_feed(token):
    if not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
        abort(404)
    try:
        with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""SELECT f.supplier_id FROM autopost_ai.rozetka_feeds f
                JOIN public.suppliers s ON s.id=f.supplier_id AND s.active
                WHERE f.token=%s""", (token,))
            feed = cur.fetchone()
            if not feed:
                abort(404)
            cur.execute("""SELECT p.id,p.title,p.description,p.brand,p.sku,p.sale_price,p.purchase_price,p.category,p.images,p.attributes,
                    c.id AS category_key,c.rozetka_id,c.name AS category_name,stock.quantity AS stock,p.external_id
                FROM public.products p
                JOIN autopost_ai.rozetka_categories c
                    ON c.supplier_id=p.supplier_id AND c.source_category=p.category
                JOIN autopost_ai.rozetka_stock stock
                    ON stock.supplier_id=p.supplier_id AND stock.external_id=p.external_id
                WHERE p.supplier_id=%s AND p.currency='UAH' AND p.sale_price>0
                    AND (p.external_id NOT LIKE 'ai-%%' OR p.external_id LIKE 'ai-tg-rz-%%')
                    ORDER BY p.id""", (feed['supplier_id'],))
            rows = cur.fetchall()
            marketplace_pricing.apply(cur, 'rozetka', feed['supplier_id'],
                                      [row for row in rows if not row['external_id'].startswith('ai-')])
            payload = rozetka.build_feed(rows)
    except (psycopg2.Error, RuntimeError, ValueError) as exc:
        app.logger.warning('ROZETKA feed failed: %s', type(exc).__name__)
        abort(503)
    if not payload:
        return Response('Фід ще готується.', status=503, headers={'Retry-After': '300'})
    return Response(payload, mimetype='application/xml')


@app.route('/prom', methods=['GET', 'POST'])
def prom_workspace():
    session.setdefault('csrf', secrets.token_hex(32))
    try:
        with closing(get_db()) as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            if request.method == 'POST':
                frame, badges = prom_photo_frames.settings(request.form)
                supplier_id = request.form.get('supplier_id')
                brand = request.form.get('default_brand', '').strip()
                if not brand or len(brand) > 100 or '\x00' in brand:
                    raise ValueError('Вкажіть бренд за замовчуванням.')
                if supplier_id:
                    sid = operations.positive_id(supplier_id)
                    cur.execute("""UPDATE public.suppliers SET auto_sync=true
                        WHERE id=%s AND active IS TRUE AND source_type IN ('xml','yml') AND feed_url IS NOT NULL
                        RETURNING id""", (sid,))
                    if not cur.fetchone():
                        raise ValueError('Оберіть активного постачальника з XML/YML-посиланням.')
                else:
                    name = request.form.get('supplier_name', '').strip()
                    source = request.form.get('source_url', '').strip()
                    interval = int(request.form.get('sync_interval', '15'))
                    parsed = urlsplit(source)
                    if not name or len(name) > 200 or '\x00' in name or not 5 <= interval <= 10080:
                        raise ValueError('Перевірте назву постачальника та інтервал оновлення.')
                    if (len(source) > 4096 or any(char.isspace() for char in source)
                            or parsed.scheme != 'https' or not parsed.hostname
                            or parsed.username is not None or parsed.password is not None
                            or parsed.port not in (None, 443) or parsed.fragment):
                        raise ValueError('Вкажіть публічне HTTPS-посилання на прайс XML/YML.')
                    cur.execute("""INSERT INTO public.suppliers
                        (name,feed_url,source_type,active,auto_sync,sync_interval,markup_type,markup_percent,markup_fixed)
                        VALUES (%s,%s,'yml',true,true,%s,'percent',0,0) RETURNING id""",
                        (name, source, interval))
                    sid = cur.fetchone()['id']
                cur.execute("""INSERT INTO autopost_ai.prom_supplier_feeds
                    (supplier_id,token,default_brand,full_snapshot,photo_frame,photo_badges) VALUES (%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (supplier_id) DO UPDATE
                    SET default_brand=EXCLUDED.default_brand,full_snapshot=EXCLUDED.full_snapshot,
                        photo_frame=EXCLUDED.photo_frame,photo_badges=EXCLUDED.photo_badges""",
                    (sid, secrets.token_urlsafe(32), brand, request.form.get('full_snapshot') == 'yes', frame, badges))
                flash('Налаштування фіда збережено.', 'ok')
                return redirect(url_for('prom_workspace'), code=303)
            cur.execute("""SELECT s.id,s.name,f.token,f.default_brand,f.full_snapshot,f.photo_frame,f.photo_badges,s.last_sync_at,
                          (SELECT count(*) FROM public.products p
                           JOIN autopost_ai.ai_enriched_products c
                             ON c.store_id='prom-feed:' || p.supplier_id::text
                            AND c.sku=COALESCE(NULLIF(btrim(p.sku),''),'catalog:' || p.id::text)
                           WHERE p.supplier_id=s.id AND p.currency='UAH' AND p.sale_price>0) AS ready
                          FROM public.suppliers s LEFT JOIN autopost_ai.prom_supplier_feeds f ON f.supplier_id=s.id
                          WHERE s.active IS TRUE AND s.source_type IN ('xml','yml') AND s.feed_url IS NOT NULL
                          ORDER BY s.name,s.id""")
            suppliers = cur.fetchall()
            cur.execute("""SELECT token, cardinality(sources) AS supplier_count
                           FROM autopost_ai.prom_combined_feeds
                           ORDER BY refreshed_at DESC NULLS LAST, token""")
            combined_feeds = cur.fetchall()
    except ValueError as exc:
        flash(str(exc), 'error')
        return redirect(url_for('prom_workspace'), code=303)
    except (psycopg2.Error, RuntimeError) as exc:
        app.logger.warning('Prom supplier workspace failed: %s', type(exc).__name__)
        return render_template('index.html', page='prom', feed_error=True), 503
    return render_template('index.html', page='prom', feed_suppliers=suppliers, combined_feeds=combined_feeds, csrf=session['csrf'],
                           photo_frames=prom_photo_frames.FRAMES, photo_badges=prom_photo_frames.BADGES)


@app.route('/prom/feeds/<int:supplier_id>/prices', methods=['GET', 'POST'])
def prom_prices(supplier_id):
    session.setdefault('csrf', secrets.token_hex(32))
    page = min(10000, max(1, request.args.get('p', 1, type=int)))
    try:
        with closing(get_db()) as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""SELECT f.markup_percent,f.markup_fixed,s.name,f.import_categories,f.priority_requested_at
                FROM autopost_ai.prom_supplier_feeds f JOIN public.suppliers s ON s.id=f.supplier_id
                WHERE f.supplier_id=%s AND s.active IS TRUE""", (supplier_id,))
            feed = cur.fetchone()
            if not feed:
                abort(404)
            category_field = prom_supplier_feeds.CATEGORY
            cur.execute(f"""SELECT category,count(*) AS total FROM (
                SELECT {category_field} AS category FROM (
                    SELECT id,category FROM public.products
                    WHERE supplier_id=%s AND COALESCE(external_id,'') NOT LIKE 'ai-%%' AND currency='UAH'
                    UNION ALL
                    SELECT p.id,p.category FROM autopost_ai.prom_feed_products a
                    JOIN public.products p ON p.id=a.product_id
                    WHERE a.supplier_id=%s AND p.external_id LIKE 'ai-%%' AND p.currency='UAH'
                ) p
            ) categories GROUP BY category ORDER BY category""", (supplier_id, supplier_id))
            categories = {row['category']: row['total'] for row in cur.fetchall()}
            for name in feed['import_categories'] or ():
                categories.setdefault(name, 0)
            if request.method == 'POST':
                action = request.form.get('action')
                if action in ('select_categories', 'all_categories'):
                    selected = None
                    if action == 'select_categories':
                        selected = sorted(set(request.form.getlist('categories')))
                        if not selected or any(name not in categories for name in selected):
                            raise ValueError('Позначте хоча б одну категорію зі списку.')
                    cur.execute("""UPDATE autopost_ai.prom_supplier_feeds SET import_categories=%s
                        WHERE supplier_id=%s""", (selected, supplier_id))
                elif action == 'create_store_feed':
                    name = request.form.get('store_name', '').strip()
                    style = request.form.get('store_style')
                    intro_ua = request.form.get('intro_ua', '').strip()
                    intro_ru = request.form.get('intro_ru', '').strip()
                    if not 1 <= len(name) <= 100 or style not in prom_store_feed_copy.STYLES:
                        raise ValueError('Укажи назву магазину й вибери формат тексту.')
                    if any(len(value) > 350 or '\x00' in value for value in (name, intro_ua, intro_ru)):
                        raise ValueError('Перевір довжину тексту й видали службові символи.')
                    cur.execute("""INSERT INTO autopost_ai.prom_store_feed_links
                        (token,supplier_id,name,style,intro_ua,intro_ru) VALUES (%s,%s,%s,%s,%s,%s)
                        ON CONFLICT (supplier_id,name) DO NOTHING RETURNING token""",
                        (secrets.token_urlsafe(32), supplier_id, name, style, intro_ua, intro_ru))
                    if not cur.fetchone():
                        raise ValueError('Посилання для магазину з такою назвою вже є.')
                    flash('Посилання для магазину створено.', 'ok')
                    return redirect(url_for('prom_prices', supplier_id=supplier_id, p=page), code=303)
                elif action in ('prioritize', 'cancel_priority'):
                    cur.execute("""UPDATE autopost_ai.prom_supplier_feeds
                        SET priority_requested_at=CASE WHEN %s THEN now() END
                        WHERE supplier_id=%s""", (action == 'prioritize', supplier_id))
                    flash('Вибрані товари цього фіда отримали пріоритет у черзі.'
                          if action == 'prioritize' else 'Пріоритет фіда скасовано.', 'ok')
                    return redirect(url_for('prom_prices', supplier_id=supplier_id, p=page), code=303)
                elif action == 'markup':
                    raw_percent = request.form.get('markup_percent', '').strip()
                    percent = operations.number(raw_percent, '10000') if raw_percent else None
                    fixed = operations.number(request.form.get('markup_fixed') or '0')
                    if percent is None and fixed:
                        raise ValueError('Вкажіть відсоток націнки. Для фіксованої суми введіть 0%.')
                    cur.execute("""UPDATE autopost_ai.prom_supplier_feeds SET markup_percent=%s,markup_fixed=%s
                                   WHERE supplier_id=%s""", (percent, fixed, supplier_id))
                elif action == 'product':
                    product_id = operations.positive_id(request.form.get('product_id'))
                    raw_price = request.form.get('price', '').strip()
                    price = operations.number(raw_price) if raw_price else None
                    if price is not None and price <= 0:
                        raise ValueError('Ціна має бути більшою за нуль.')
                    cur.execute("""SELECT 1 FROM public.products WHERE id=%s AND currency='UAH'
                              AND (supplier_id=%s OR external_id LIKE 'ai-%%') FOR UPDATE""",
                                (product_id, supplier_id))
                    if not cur.fetchone():
                        raise ValueError('Оберіть товар цього постачальника або товар зі скриншота.')
                    cur.execute("""INSERT INTO autopost_ai.prom_feed_products (supplier_id,product_id,price)
                                   VALUES (%s,%s,%s) ON CONFLICT (supplier_id,product_id)
                                   DO UPDATE SET price=EXCLUDED.price""", (supplier_id, product_id, price))
                else:
                    abort(400)
                flash('Зміни для фіда Prom.ua збережено.', 'ok')
                return redirect(url_for('prom_prices', supplier_id=supplier_id, p=page), code=303)
            cur.execute("SELECT count(*) AS total FROM (" + prom_supplier_feeds.PRODUCTS
                        + f""" AND f.supplier_id=%s AND {prom_supplier_feeds.SELECTED_CATEGORY}
                        AND {prom_supplier_feeds.PENDING}) pending""",
                        (supplier_id, str(prom_supplier_feeds.CONTENT_VERSION)))
            pending = cur.fetchone()['total']
            cur.execute(prom_supplier_feeds.PRODUCTS + ' AND f.supplier_id=%s ORDER BY p.id LIMIT 51 OFFSET %s',
                        (supplier_id, (page-1)*50))
            rows = marketplace_pricing.apply(cur, 'prom', supplier_id, cur.fetchall())
            cur.execute("""SELECT p.id,p.title FROM public.products p
                WHERE p.external_id LIKE 'ai-%%' AND p.currency='UAH'
                AND NOT EXISTS (SELECT 1 FROM autopost_ai.prom_feed_products o
                                WHERE o.supplier_id=%s AND o.product_id=p.id)
                ORDER BY p.id DESC LIMIT 100""", (supplier_id,))
            screenshots = cur.fetchall()
            cur.execute("""SELECT name,token,style FROM autopost_ai.prom_store_feed_links
                WHERE supplier_id=%s ORDER BY name""", (supplier_id,))
            store_links = cur.fetchall()
    except ValueError as exc:
        flash(str(exc), 'error')
        return redirect(url_for('prom_prices', supplier_id=supplier_id, p=page), code=303)
    except (psycopg2.Error, RuntimeError) as exc:
        app.logger.warning('Prom prices unavailable: %s', type(exc).__name__)
        abort(503)
    return render_template('index.html', page='prom-prices', feed=feed, supplier_id=supplier_id,
                           products=rows[:50], screenshots=screenshots, categories=categories, page_no=page,
                           pending=pending, store_links=store_links, store_styles=prom_store_feed_copy.STYLES,
                           has_next=len(rows)>50, csrf=session['csrf'])


@app.get('/prom/feeds/<int:supplier_id>/import.csv')
def prom_supplier_import_csv(supplier_id):
    try:
        with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""SELECT f.token,s.name FROM autopost_ai.prom_supplier_feeds f
                JOIN public.suppliers s ON s.id=f.supplier_id
                WHERE f.supplier_id=%s AND s.active IS TRUE""", (supplier_id,))
            feed = cur.fetchone()
        if not feed:
            abort(404)
        token = feed['token']
        xml = prom_supplier_feeds.read_feed(
            get_db, token, lambda product_id, version: url_for(
                'prom_supplier_cover', token=token, product_id=product_id, version=version,
                _external=True, _scheme='https'))
        if not xml:
            abort(409, description='Фід ще не містить готових для імпорту товарів.')
        payload = prom_csv_export.build(xml, feed['name'])
    except (psycopg2.Error, RuntimeError, ValueError) as exc:
        app.logger.warning('Prom CSV export unavailable: %s', type(exc).__name__)
        abort(503)
    return Response(payload, mimetype='text/csv',
                    headers={'Content-Disposition': f'attachment; filename="prom-supplier-{supplier_id}.csv"',
                             'Cache-Control': 'no-store'})


@app.route('/prom/combined/settings', methods=['GET', 'POST'])
def prom_combined_settings():
    session.setdefault('csrf', secrets.token_hex(32))
    token = request.values.get('token', '')
    try:
        with closing(get_db()) as conn, conn, conn.cursor() as cur:
            if not token and request.method == 'GET':
                cur.execute("""SELECT token, refreshed_at FROM autopost_ai.prom_combined_feeds
                               ORDER BY refreshed_at DESC NULLS LAST, token""")
                feeds = cur.fetchall()
                if len(feeds) == 1:
                    return redirect(url_for('prom_combined_settings', token=feeds[0][0]), code=303)
                return render_template('index.html', page='prom_combined_settings', combined_feeds=feeds)
            if not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
                abort(404)
            cur.execute("SELECT payload, settings, sources FROM autopost_ai.prom_combined_feeds WHERE token=%s", (token,))
            row = cur.fetchone()
            if row is None:
                abort(404)
            payload, settings, sources = row
            categories = prom_combined_feed.category_rows(prom_combined_feed.unpack_snapshot(payload)) if payload else []
            if request.method == 'POST':
                try:
                    pricing_settings = prom_combined_feed.read_settings(
                        request.form, {entry[0] for entry in categories}, len(sources))
                    settings = (settings or {}) | pricing_settings
                    if 'photo_frame' in request.form:
                        frame, _ = prom_photo_frames.settings(request.form)
                        settings['photo_frame'] = frame
                except ValueError as exc:
                    flash(str(exc), 'error')
                else:
                    cur.execute("UPDATE autopost_ai.prom_combined_feeds SET settings=%s WHERE token=%s",
                                (Json(settings), token))
                    flash('Категорії та правила цін збережено.', 'ok')
                    return redirect(url_for('prom_combined_settings', token=token), code=303)
    except (psycopg2.Error, RuntimeError) as exc:
        app.logger.warning('Prom combined feed settings unavailable: %s', type(exc).__name__)
        abort(503)
    source_groups = []
    provider_counts = {}
    for number, source_url in enumerate(sources, 1):
        provider = {'easydrop.one': 'EasyDrop', 'backend.mydrop.com.ua': 'MyDrop'}.get(
            urlsplit(source_url).hostname, 'Постачальник')
        provider_counts[provider] = provider_counts.get(provider, 0) + 1
        prefix = prom_combined_feed.source_prefix(number)
        source_groups.append((str(number), f'{provider} {provider_counts[provider]}',
                              [entry for entry in categories if entry[0].startswith(prefix)]))
    return render_template('index.html', page='prom_combined_settings', combined_token=token,
                           combined_categories=categories, combined_settings=settings, source_groups=source_groups,
                           csrf=session['csrf'], photo_frames=prom_photo_frames.FRAMES)


def download_combined_stock_source(url, destination):
    return download_feed(url, destination=destination, max_bytes=128 * 1024 * 1024,
                         timeout=45, user_agent='Mozilla/5.0')


@app.get('/prom/combined/stock/<token>.xml.gz')
def prom_combined_stock_archive(token):
    from defusedxml.common import DefusedXmlException
    from xml.etree.ElementTree import ParseError

    if not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
        abort(404)

    try:
        payload = prom_combined_stock.get(get_db, token, download_combined_stock_source)
    except (OSError, ValueError, psycopg2.Error, HTTPException, ParseError, DefusedXmlException) as error:
        app.logger.warning('Prom stock refresh failed: %s', type(error).__name__)
        return Response('Не вдалося оновити залишки.', status=503, headers={'Retry-After': '60'})
    if payload is None:
        abort(404)
    return Response(payload, mimetype='application/gzip',
                    headers={'Cache-Control': 'no-store',
                             'Content-Disposition': 'attachment; filename="prom-stock.xml.gz"'})


@app.get('/prom/combined/<token>.xml.gz')
def prom_combined_archive(token):
    return prom_combined_xml(token, archive=True)


@app.get('/prom/combined/<token>.xml')
def prom_combined_xml(token, archive=False):
    from defusedxml.common import DefusedXmlException
    from xml.etree.ElementTree import ParseError

    if not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
        abort(404)
    try:
        def fetch(url, destination=None):
            large = urlsplit(url).hostname in ('opt-drop.com', 'dropt.in.ua')
            return download_feed(
                url, timeout=45 if large else 12,
                max_bytes=(128 if large else 25) * 1024 * 1024,
                user_agent='Mozilla/5.0', destination=destination)

        serializer = URLSafeSerializer(app.secret_key, salt='prom-combined-cover-v1')
        cover_path = url_for('prom_combined_cover', key='PHOTO_KEY', _external=True, _scheme='https')

        prebuild = False
        cover_storage = None

        def cover_url(source, frame):
            if frame in prom_photo_frames.FRAMES and frame != 'off' and len(source) <= 2048:
                if source.startswith('https://'):
                    return cover_path.replace('PHOTO_KEY', serializer.dumps([source, frame, cover_revision()]))
            return source

        def cover_revision():
            if cover_storage:
                return prom_prebuilt_covers.STORAGE_REVISION
            if prebuild:
                return prom_prebuilt_covers.READY_REVISION
            return prom_photo_frames.RENDER_REVISION

        def read_xml():
            return prom_combined_feed.read_feed(
                get_db, fetch, token, stream=True, download_to_file=fetch, cover_url=cover_url)

        if archive:
            with closing(get_db()) as conn, conn.cursor() as cur:
                cur.execute("SELECT settings FROM autopost_ai.prom_combined_feeds WHERE token=%s", (token,))
                row = cur.fetchone()
            if row is None:
                abort(404)
            if row[0].get('prepared_archive'):
                prebuild = row[0].get('prebuild_covers') is True
                if prebuild:
                    try:
                        cover_storage = ai_import.storage_settings()
                    except ai_import.ImportErrorMessage:
                        pass
                revision = sha256(json.dumps([row[0], cover_revision()], sort_keys=True).encode()).hexdigest()[:24]

                def archive_chunks():
                    xml = read_xml()
                    if cover_storage:
                        xml = prom_prebuilt_covers.prepare_storage_xml(xml, build_combined_cover, cover_storage)
                        yield from prom_combined_feed.gzip_chunks(xml, level=1)
                        return
                    chunks = prom_combined_feed.gzip_chunks(xml, level=1)
                    if prebuild:
                        yield from prom_prebuilt_covers.prepare_archive(chunks, build_combined_cover)
                    else:
                        yield from chunks

                path = prom_prepared_archive.get(
                    f'{token}-{revision}', archive_chunks,
                    lambda exc: app.logger.warning('Prom archive refresh failed: %s', str(exc)
                        if str(exc).endswith('Prom framed photos could not be prepared') else type(exc).__name__))
                if path is None:
                    return Response('Фід готується.', status=503, headers={'Retry-After': '60'})
                return send_file(path, mimetype='application/gzip', as_attachment=True,
                                 download_name='prom-feed.xml.gz', max_age=0)
        payload = read_xml()
    except (psycopg2.Error, OSError, RuntimeError, ValueError, InvalidOperation, HTTPException, ParseError, DefusedXmlException) as exc:
        app.logger.warning('Prom combined feed unavailable: %s', type(exc).__name__)
        return Response('Не вдалося оновити фід.', status=503, headers={'Retry-After': '300'})
    if payload is None:
        abort(404)
    if archive:
        return Response(prom_combined_feed.gzip_chunks(payload, level=4), mimetype='application/gzip',
                        headers={'Cache-Control': 'no-store',
                                 'Content-Disposition': 'attachment; filename="prom-feed.xml.gz"'})
    headers = {'Cache-Control': 'no-store', 'Vary': 'Accept-Encoding'}
    if request.accept_encodings['gzip'] > 0:
        headers['Content-Encoding'] = 'gzip'
        payload = prom_combined_feed.gzip_chunks(payload)
    return Response(payload, mimetype='application/xml', headers=headers)


def combined_cover_details(key):
    serializer = URLSafeSerializer(app.secret_key, salt='prom-combined-cover-v1')
    parts = serializer.loads(key)
    if not isinstance(parts, list) or len(parts) not in (2, 3):
        raise ValueError('Invalid cover')
    source, frame = parts[:2]
    if (not isinstance(frame, str) or frame not in prom_photo_frames.PALETTES
            or not isinstance(source, str) or not source.startswith('https://')):
        raise ValueError('Invalid cover')
    return source, frame


def build_combined_cover(key):
    source, frame = combined_cover_details(key)
    try:
        data = download_feed(source, max_bytes=10 * 1024 * 1024, timeout=6, user_agent='Mozilla/5.0')
        return prom_photo_frames.render(data, frame, ())
    except (Image.DecompressionBombError, HTTPException) as error:
        raise ValueError('Source photo unavailable') from error


@app.get('/prom/combined/photos/<key>.jpg')
def prom_combined_cover(key):
    if len(key) > 3000:
        abort(404)
    try:
        source, _ = combined_cover_details(key)
    except (BadSignature, ValueError, TypeError):
        abort(404)
    cached = prom_prebuilt_covers.cache_path(key)
    if cached.is_file():
        return send_file(cached, mimetype='image/jpeg', max_age=3600)
    try:
        image = build_combined_cover(key)
    except (OSError, ValueError):
        return redirect(source, code=302)
    return Response(image, mimetype='image/jpeg', headers={'Cache-Control': 'public, max-age=3600'})


@app.get('/prom/feeds/<token>.xml')
def prom_supplier_feed(token):
    if not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
        abort(404)
    try:
        payload = prom_supplier_feeds.read_feed(
            get_db, token, lambda product_id, version: url_for(
                'prom_supplier_cover', token=token, product_id=product_id, version=version,
                _external=True, _scheme='https'))
    except (psycopg2.Error, RuntimeError, ValueError) as exc:
        app.logger.warning('Prom supplier feed unavailable: %s', type(exc).__name__)
        abort(503)
    if payload is None:
        abort(404)
    if not payload:
        return Response('Фід ще готується.', status=503, headers={'Retry-After': '300'})
    return Response(payload, mimetype='application/xml')


@app.get('/prom/feeds/<token>/photos/<int:product_id>/<version>.jpg')
def prom_supplier_cover(token, product_id, version):
    if (not re.fullmatch(r'[A-Za-z0-9_-]{43}', token)
            or not re.fullmatch(r'[a-f0-9]{24}', version) or product_id >= 2**63):
        abort(404)
    with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""SELECT f.photo_frame,f.photo_badges,p.images
            FROM autopost_ai.prom_supplier_feeds f
            JOIN public.suppliers s ON s.id=f.supplier_id AND s.active IS TRUE
            JOIN public.products p ON p.id=%s
            WHERE (f.token=%s OR EXISTS (SELECT 1 FROM autopost_ai.prom_store_feed_links profile
                   WHERE profile.supplier_id=f.supplier_id AND profile.token=%s))
              AND f.photo_frame<>'off' AND (
                (p.supplier_id=f.supplier_id AND COALESCE(p.external_id,'') NOT LIKE 'ai-%%')
                OR (p.external_id LIKE 'ai-%%' AND EXISTS (
                    SELECT 1 FROM autopost_ai.prom_feed_products o
                    WHERE o.supplier_id=f.supplier_id AND o.product_id=p.id)))""", (product_id, token, token))
        row = cur.fetchone()
    source = prom_photo_frames.cover_source(row['images']) if row else None
    if (not source or not source.startswith('https://')
            or version != prom_photo_frames.revision(source, row['photo_frame'], row['photo_badges'])):
        abort(404)
    try:
        data = download_feed(source, max_bytes=10 * 1024 * 1024, timeout=6)
        image = prom_photo_frames.render(data, row['photo_frame'], row['photo_badges'])
    except (OSError, ValueError, Image.DecompressionBombError, HTTPException):
        abort(503)
    return Response(image, mimetype='image/jpeg', headers={'Cache-Control': 'public, max-age=3600'})


@app.get('/products/prom.xml', endpoint='prom_catalog')
@app.get('/products')
def products():
    exporting = request.endpoint == 'prom_catalog'
    session.setdefault('csrf', secrets.token_hex(32))
    q = request.args.get('q', '').strip()[:200]
    supplier = request.args.get('supplier', '')
    category = request.args.get('category', '')
    availability = request.args.get('availability', '')
    page_no = max(1, request.args.get('p', 1, type=int))
    conditions, params = [], []
    if q:
        term = q.replace('!', '!!').replace('%', '!%').replace('_', '!_')
        conditions.append("(p.title ILIKE %s ESCAPE '!' OR p.sku ILIKE %s ESCAPE '!')")
        params.extend([f'%{term}%'] * 2)
    if supplier == 'manual':
        conditions.append('p.supplier_id IS NULL')
    elif supplier.isascii() and supplier.isdecimal() and len(supplier) <= 19 and int(supplier) < 2**63:
        conditions.append('p.supplier_id = %s')
        params.append(int(supplier))
    else:
        supplier = ''
    if category:
        conditions.append('p.category = %s')
        params.append(category)
    availability_filter = {'yes': 'p.available IS TRUE', 'no': 'p.available IS FALSE', 'unknown': 'p.available IS NULL'}
    if availability in availability_filter:
        conditions.append(availability_filter[availability])
    else:
        availability = ''
    where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
    rows, suppliers, categories = [], [], []
    total, pages, db_error = 0, 1, False
    try:
        with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            if exporting:
                cur.execute(
                    'SELECT p.id, p.title, p.sku, p.category, p.brand, p.description, p.sale_price, '
                    'p.currency, p.quantity, p.available, p.images, p.attributes, p.external_id FROM products p'
                    + where + ' ORDER BY p.id LIMIT %s',
                    params + [prom_export.MAX_PRODUCTS + 1],
                )
                return prom_download(cur.fetchall())
            cur.execute('SELECT id, name FROM suppliers ORDER BY name, id')
            suppliers = cur.fetchall()
            cur.execute("SELECT DISTINCT category FROM products WHERE category <> '' ORDER BY category")
            categories = [row['category'] for row in cur.fetchall()]
            cur.execute('SELECT COUNT(*) AS total FROM products p' + where, params)
            total = cur.fetchone()['total']
            pages = max(1, (total + CATALOG_PAGE_SIZE - 1) // CATALOG_PAGE_SIZE)
            page_no = min(page_no, pages)
            cur.execute(
                'SELECT p.id, p.title, p.sku, p.category, p.supplier_id, p.purchase_price, '
                'p.sale_price, p.currency, p.available, s.name AS supplier_name '
                'FROM products p LEFT JOIN suppliers s ON s.id = p.supplier_id'
                + where + ' ORDER BY p.id DESC LIMIT %s OFFSET %s',
                params + [CATALOG_PAGE_SIZE, (page_no - 1) * CATALOG_PAGE_SIZE],
            )
            rows = cur.fetchall()
    except psycopg2.Error:
        app.logger.exception('Catalog query failed')
        db_error = True
    except RuntimeError:
        app.logger.error('Catalog database is not configured')
        db_error = True
    if exporting:
        abort(503, description='Не вдалося прочитати каталог для Prom.ua.')
    return render_template(
        'index.html', page='products', products=rows, suppliers=suppliers, categories=categories,
        filters=dict(q=q, supplier=supplier, category=category, availability=availability),
        page_no=page_no, pages=pages, total=total, db_error=db_error, csrf=session['csrf'],
    )


def catalog_price(raw):
    try:
        price = Decimal(raw.replace(',', '.'))
        if price.is_finite() and 0 <= price <= Decimal('99999999.99'):
            return price.quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        pass
    raise ValueError('Укажіть ціну від 0 до 99 999 999,99 грн.')


def read_product(product_id):
    with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            'SELECT p.*, s.name AS supplier_name FROM products p '
            'LEFT JOIN suppliers s ON s.id = p.supplier_id WHERE p.id = %s',
            (product_id,),
        )
        product = cur.fetchone()
    if product is None:
        abort(404)
    return product


def product_form_values(unknown_availability=False, form=None):
    form = request.form if form is None else form
    fields = {
        field: form.get(field, '').strip()
        for field in ('title', 'sku', 'category', 'brand', 'description', 'purchase_price', 'sale_price', 'quantity', 'photo_urls')
    }
    fields['available'] = {'on': True, 'yes': True, 'no': False, '': None}.get(form.get('available', '' if unknown_availability else 'no'), False)
    fields['images'] = [line.strip() for line in fields['photo_urls'].splitlines() if line.strip()]
    return fields


def validate_product(fields, photos_changed):
    limits = dict(title=255, sku=100, category=255, brand=100, description=20000)
    if not fields['title'] or any(len(fields[name]) > limit or '\x00' in fields[name] for name, limit in limits.items()):
        raise ValueError('Заповніть назву та перевірте довжину текстових полів.')
    images = fields['images']
    if photos_changed and (len(images) > 20 or any(not product_photo_url(url) for url in images)):
        raise ValueError('Укажіть до 20 коректних HTTP(S)-посилань, по одному на рядок.')
    quantity = fields['quantity']
    if quantity and (
        not quantity.isascii() or not quantity.isdecimal() or len(quantity) > 10 or int(quantity) > 2147483647
    ):
        raise ValueError('Залишок має бути цілим числом від 0 до 2 147 483 647.')
    return (
        fields['title'], fields['sku'], fields['category'], fields['brand'], fields['description'],
        catalog_price(fields['purchase_price']) if fields['purchase_price'] else None,
        catalog_price(fields['sale_price']) if fields['sale_price'] else None,
        int(quantity) if quantity else None, fields['available'], Json(images) if photos_changed else None,
    )


def prom_download(products, portal_category_id=None):
    if not products:
        abort(404, description='Немає товарів для експорту.')
    if len(products) > prom_export.MAX_PRODUCTS:
        abort(422, description='Звузьте фільтри до 1000 товарів на файл.')
    try:
        payload = prom_export.build_feed(products, portal_category_id)
    except ValueError as exc:
        abort(422, description=str(exc))
    return Response(payload, mimetype='application/xml',
                    headers={'Content-Disposition': 'attachment; filename="prom-products.xml"'})


@app.get('/products/<int:product_id>/prom.xml')
def prom_product(product_id):
    portal_category_id = request.args.get('portal_category_id', '').strip()
    if portal_category_id and not re.fullmatch(r'[1-9][0-9]{0,17}', portal_category_id):
        abort(422, description='ID категорії Prom.ua має бути додатним цілим числом.')
    try:
        return prom_download([read_product(product_id)], portal_category_id or None)
    except (psycopg2.Error, RuntimeError):
        app.logger.exception('Prom export database query failed')
        abort(503, description='Не вдалося прочитати товар для Prom.ua.')


@app.get('/products/<int:product_id>')
def product_detail(product_id):
    session.setdefault('csrf', secrets.token_hex(32))
    try:
        product = read_product(product_id)
    except (psycopg2.Error, RuntimeError):
        app.logger.exception('Product query failed')
        abort(503, description='Не вдалося прочитати товар.')
    return render_template('index.html', page='product_detail', product=product, csrf=session['csrf'],
                           attribute_labels=ai_import.ATTRIBUTE_LABELS)


@app.route('/products/new', methods=['GET', 'POST'])
@app.route('/products/<int:product_id>/edit', methods=['GET', 'POST'])
def product_form(product_id=None):
    session.setdefault('csrf', secrets.token_hex(32))
    try:
        product = read_product(product_id) if product_id is not None else None
    except (psycopg2.Error, RuntimeError):
        app.logger.exception('Product query failed')
        abort(503, description='Не вдалося прочитати товар.')

    images = product.get('images') if product else None
    stored_urls = '\n'.join(url for url in images if isinstance(url, str)) if isinstance(images, list) else ''
    if request.method == 'GET':
        fields = dict(product or dict(purchase_price=0, sale_price=0, quantity=0))
        fields['photo_urls'] = stored_urls
        return render_template('index.html', page='product_form', product=product, fields=fields, csrf=session['csrf'])

    fields = product_form_values()
    try:
        submitted_urls = fields['photo_urls'].replace('\r\n', '\n')
        values = validate_product(fields, product is None or submitted_urls != stored_urls.strip())
    except ValueError as error:
        return render_template(
            'index.html', page='product_form', product=product, fields=fields,
            error=str(error), csrf=session['csrf'],
        ), 400
    try:
        with closing(get_db()) as conn, conn, conn.cursor() as cur:
            if product is None:
                cur.execute(
                    'INSERT INTO products (supplier_id, external_id, title, sku, category, brand, '
                    'description, purchase_price, sale_price, currency, quantity, available, images, attributes, source_url) '
                    "VALUES (NULL, %s, %s, %s, %s, %s, %s, %s, %s, 'UAH', %s, %s, %s, %s, '') RETURNING id",
                    ('manual-' + secrets.token_hex(12), *values, Json({})),
                )
                product_id = cur.fetchone()[0]
            else:
                cur.execute(
                    'UPDATE products SET title=%s, sku=%s, category=%s, brand=%s, description=%s, '
                    'purchase_price=%s, sale_price=%s, quantity=%s, available=%s, images=COALESCE(%s, images), updated_at=NOW() '
                    'WHERE id=%s',
                    (*values, product_id),
                )
                if cur.rowcount != 1:
                    abort(404)
    except (psycopg2.Error, RuntimeError):
        app.logger.exception('Product save failed')
        return render_template(
            'index.html', page='product_form', product=product, fields=fields,
            error='Не вдалося зберегти товар.', csrf=session['csrf'],
        ), 503
    flash('Товар збережено.', 'ok')
    return redirect(url_for('product_detail', product_id=product_id))


@app.errorhandler(413)
def request_too_large(error):
    if request.endpoint in ('ai_analyze', 'ai_save'):
        return jsonify(error='Забагато файлів або перевищено ліміт запиту 19 МБ.'), 413
    return error


@app.get('/ai-import')
def ai_draft():
    session.setdefault('csrf', secrets.token_hex(32))
    suppliers = []
    supplier_error = False
    prom_quick = request.args.get('prom') == '1'
    prom_stores = []
    try:
        with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT id::text AS id, name FROM suppliers ORDER BY name, id')
            suppliers = cur.fetchall()
            if prom_quick:
                cur.execute('SELECT id,name FROM autopost_ai.stores WHERE is_active ORDER BY name,id')
                prom_stores = cur.fetchall()
    except (psycopg2.Error, RuntimeError):
        supplier_error = True
        app.logger.warning('Unable to list AI draft suppliers')
    return render_template(
        'index.html', page='ai_import', csrf=session['csrf'], draft_id=secrets.token_hex(16),
        suppliers=suppliers, supplier_error=supplier_error, attribute_labels=ai_import.ATTRIBUTE_LABELS,
        screenshot_limit=ai_import.SCREENSHOT_LIMIT, photo_limit=ai_import.PHOTO_LIMIT,
        prom_quick=prom_quick, prom_stores=prom_stores,
    )


@app.post('/ai-import/analyze')
def ai_analyze():
    files = request.files.getlist('screenshots')
    if not 1 <= len(files) <= ai_import.SCREENSHOT_LIMIT:
        return jsonify(error='Додайте від одного до чотирьох скриншотів одного товару.'), 400
    try:
        images = [ai_import.normalized_image(file) for file in files]
    except ai_import.ImportErrorMessage as error:
        return jsonify(error=str(error)), 400
    return analyze_product_images(images, request.form)


def analyze_product_images(images, form):
    repeat_from = form.get('repeat_from')
    if repeat_from is not None and (
        form.get('confirm_repeat') != 'yes' or not re.fullmatch(r'[1-9][0-9]{0,18}', repeat_from)
    ):
        return jsonify(error='Підтвердьте новий платний аналіз.'), 400

    fingerprint, images = ai_usage.screenshot_batch(images)
    source_fingerprint = fingerprint
    prom_quick = form.get('prom') == 'yes'
    olx_batch = not prom_quick and form.get('olx_batch') == 'yes'
    supplier_prices = not prom_quick and form.get('olx_supplier_prices') == 'yes'
    telegram_market = form.get('telegram_market')
    telegram_text = form.get('telegram_product_text', '')
    if telegram_market:
        fingerprint = sha256(f'telegram:{telegram_market}:{supplier_prices}:{fingerprint}:{telegram_text}'.encode()).hexdigest()
    elif prom_quick:
        fingerprint = sha256(('prom:' + fingerprint).encode()).hexdigest()
    elif supplier_prices:
        fingerprint = sha256(('olx-supplier:' + fingerprint).encode()).hexdigest()
    model = os.getenv('PROM_VISION_MODEL', 'gpt-4o-mini') if prom_quick else os.getenv('OPENAI_MODEL', 'gpt-4.1-mini')
    try:
        limit = ai_usage.daily_limit()
        rates = ai_usage.configured_rates(model)
    except ValueError as error:
        return jsonify(error=str(error)), 503
    try:
        with closing(get_db()) as conn:
            reservation = ai_usage.reserve(conn, fingerprint, model, limit, repeat_from,
                                           bool(os.getenv('OPENAI_API_KEY')))
    except (psycopg2.Error, RuntimeError):
        app.logger.warning('AI reservation unavailable')
        return jsonify(error='Облік AI недоступний. Платний аналіз не запущено.'), 503

    state = reservation['state']
    if state == 'cached':
        extra = {'analysis_token': olx_screenshots.analysis_token(source_fingerprint)} if olx_batch else {}
        return jsonify(draft=reservation['draft'], cached=True, repeat_from=reservation['repeat_from'], **extra)
    if state == 'repeat_required':
        return jsonify(error='Попередній результат відсутній або застарів. Новий виклик потребує підтвердження.',
                       repeat_from=reservation['repeat_from']), 409
    errors = {
        'pending': ('Ці скриншоти вже аналізуються. Дочекайтеся результату.', 409),
        'stale': ('Стан запиту змінився. Отримайте актуальний результат кнопкою «Розпізнати товар».', 409),
        'unconfigured': ('AI-аналіз недоступний: на сервері не налаштовано ключ OpenAI.', 503),
        'quota': (f'Досягнуто денного ліміту ({limit}). Ліміт оновлюється опівночі за UTC.', 429),
    }
    if state in errors:
        message, code = errors[state]
        return jsonify(error=message), code

    attempt_id = reservation['id']
    draft, failure = None, None
    try:
        options = {'prom': True} if prom_quick else {'supplier_prices': True} if supplier_prices else {}
        if telegram_market:
            options.update(listing_market=telegram_market, product_text=telegram_text)
        draft, usage = ai_import.analyze_images(images, model, **options)
    except ai_import.ImportErrorMessage as error:
        failure, usage = str(error), error.usage
    try:
        with closing(get_db()) as conn:
            ai_usage.finish(conn, attempt_id, draft, usage, rates)
    except (psycopg2.Error, RuntimeError):
        app.logger.warning('AI result could not be recorded')
        return jsonify(error='Результат не вдалося підтвердити. Автоматичного повтору не буде.'), 503
    if failure:
        return jsonify(error=failure, repeat_from=str(attempt_id)), 422
    extra = {'analysis_token': olx_screenshots.analysis_token(source_fingerprint)} if olx_batch else {}
    return jsonify(draft=draft, cached=False, repeat_from=str(attempt_id), **extra)


@app.get('/ai-import/usage')
def ai_daily_usage():
    try:
        limit = ai_usage.daily_limit()
        with closing(get_db()) as conn:
            summary = ai_usage.daily_summary(conn)
    except (psycopg2.Error, RuntimeError, ValueError):
        return jsonify(error='Облік AI тимчасово недоступний.'), 503
    return jsonify(limit=limit, **summary)


@app.post('/ai-import/save')
def ai_save():
    return save_ai_product(request.form, request.files.getlist('photos'))


def save_ai_product(form, files, *, telegram_target=None):
    draft_id = form.get('draft_id', '')
    olx_batch = form.get('olx_batch') == 'yes'
    prom_quick = form.get('prom') == 'yes'
    if (form.get('confirm') != 'yes' or (olx_batch and prom_quick)
            or (not olx_batch and not re.fullmatch(r'[a-f0-9]{32}', draft_id))):
        return jsonify(error='Підтвердьте збереження цієї чернетки.'), 400

    fields = product_form_values(unknown_availability=True, form=form)
    attributes = {}
    destination = 'prom_multi.cards' if prom_quick else 'product_detail'
    store_ids = []
    linked_photos = []
    try:
        if olx_batch:
            publication = olx_screenshots.prepare(form, fields)
            draft_id = publication['draft_id']
            linked_photos = olx_screenshots.photo_urls(form.get('photo_urls', ''))
        values = validate_product(fields, False)
        extra_attributes = ai_import.OLX_ATTRIBUTE_LABELS if olx_batch else ()
        for name in (*ai_import.ATTRIBUTE_LABELS, *extra_attributes, 'source_title'):
            value = form.get(name, '').strip()
            if len(value) > ai_import.AI_FIELDS[name] or '\x00' in value:
                raise ValueError('Перевірте довжину додаткових характеристик.')
            if value:
                attributes[name] = value
        raw_supplier = form.get('supplier_id', '')
        if raw_supplier and (
            not raw_supplier.isascii() or not raw_supplier.isdecimal() or len(raw_supplier) > 19
            or not 0 < int(raw_supplier) < 2**63
        ):
            raise ValueError('Виберіть постачальника зі списку.')
        supplier_id = int(raw_supplier) if raw_supplier else None
        if prom_quick:
            store_ids = list(dict.fromkeys(operations.positive_id(value)
                                           for value in form.getlist('store_id')))
            if not 1 <= len(store_ids) <= 10:
                raise ValueError('Оберіть від одного до десяти магазинів Prom.ua.')
            linked_photos = prom_store_jobs.parse_photo_urls(form.get('photo_urls', ''))
        if telegram_target:
            marketplace, mapped_category = telegram_target
            linked_photos = olx_screenshots.photo_urls(form.get('photo_urls', ''))
            if marketplace == 'prom':
                store_ids = []  # Resolve all 11 active stores in the save transaction.
            else:
                supplier_id = operations.positive_id(os.getenv('TELEGRAM_ROZETKA_SUPPLIER_ID', ''))
        if (prom_quick or olx_batch or telegram_target) and not (files or linked_photos):
            raise ValueError('Додайте чисті фото товару або HTTPS-посилання на них.')
        if len(files) + len(linked_photos) > ai_import.PHOTO_LIMIT:
            raise ValueError('Можна додати до шести фотографій.')
        photos = [ai_import.normalized_image(file) for file in files]
        base, key = ai_import.storage_settings() if photos else (None, None)
    except (ValueError, ai_import.ImportErrorMessage) as error:
        return jsonify(error=str(error)), 400

    paths, urls = [], list(linked_photos)
    external_id = ('ai-tg-rz-' if telegram_target and marketplace == 'rozetka' else 'ai-') + draft_id
    committing = False
    error_message = 'Не вдалося зберегти чернетку. Спробуйте ще раз.'
    error_status = 503
    try:
        with closing(get_db()) as conn:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '3s'")
                cur.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', (external_id,))
                cur.execute('SELECT id FROM public.products WHERE external_id = %s LIMIT 1', (external_id,))
                existing = cur.fetchone()
                if existing:
                    if telegram_target:
                        cur.execute('SELECT sale_price FROM public.products WHERE id=%s', (existing[0],))
                        return jsonify(product_id=existing[0], price=str(cur.fetchone()[0]))
                    if olx_batch:
                        return jsonify(olx_screenshots.existing(cur, existing[0], publication))
                    return jsonify(url=url_for(destination, product_id=existing[0]))
                if supplier_id is not None:
                    cur.execute('SELECT id FROM public.suppliers WHERE id = %s FOR KEY SHARE', (supplier_id,))
                    if cur.fetchone() is None:
                        return jsonify(error='Постачальника вже немає. Виберіть іншого або залиште поле порожнім.'), 400
                if telegram_target and marketplace == 'prom':
                    cur.execute('SELECT id FROM autopost_ai.stores WHERE is_active AND prom_api_token IS NOT NULL ORDER BY id FOR SHARE')
                    store_ids = [row[0] for row in cur.fetchall()]
                    if len(store_ids) != 11:
                        return jsonify(error=f'Потрібно 11 активних магазинів Prom із підключеним API. Знайдено {len(store_ids)}.'), 400
                if store_ids:
                    cur.execute('SELECT id FROM autopost_ai.stores WHERE id=ANY(%s) AND is_active FOR SHARE',
                                (store_ids,))
                    if len(cur.fetchall()) != len(store_ids):
                        return jsonify(error='Список активних магазинів змінився. Оновіть сторінку.'), 400
                if olx_batch and supplier_id is not None:
                    with conn.cursor(cursor_factory=RealDictCursor) as pricing_cur:
                        fields['sale_price'] = str(olx_screenshots.sale_price(
                            pricing_cur, supplier_id, fields, form.get('markup_uah', '0'),
                            form.get('pricing_group'),
                        ))
                    values = validate_product(fields, False)
                if telegram_target and marketplace == 'rozetka':
                    cur.execute('''SELECT id,source_category,rozetka_id,name FROM autopost_ai.rozetka_categories
                        WHERE supplier_id=%s AND rozetka_id=%s ORDER BY id LIMIT 1''', (supplier_id, int(mapped_category)))
                    category = cur.fetchone()
                    if not category:
                        return jsonify(error='Для фіду ROZETKA зіставте категорію в AutoPost.'), 400
                    fields['category'] = category[1]
                    values = validate_product(fields, False)
                    if not fields['brand'] or not fields['description'].strip() or not attributes:
                        return jsonify(error='Для ROZETKA потрібні бренд, опис і характеристики, наприклад розмір.'), 400
                    if not fields['quantity'] or int(fields['quantity']) < 1:
                        return jsonify(error='Для ROZETKA вкажіть «Кількість» більше нуля.'), 400
                for photo in photos:
                    path = f'{draft_id}/{secrets.token_hex(16)}.jpg'
                    paths.append(path)
                    urls.append(ai_import.store_image(base, key, path, photo))
                cur.execute(
                    'INSERT INTO public.products (supplier_id, external_id, title, sku, category, brand, '
                    'description, purchase_price, sale_price, currency, quantity, available, images, attributes) '
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'UAH', %s, %s, %s, %s) RETURNING id",
                    (supplier_id, external_id, *values[:-1], Json(urls), Json(attributes)),
                )
                product_id = cur.fetchone()[0]
                if store_ids:
                    prom_store_jobs.create_drafts(cur, product_id, store_ids)
                if telegram_target and marketplace == 'prom':
                    cur.execute('''UPDATE autopost_ai.prom_listings SET state='preparing',price=%s,
                        manual_price=true,portal_category_id=%s,card=%s WHERE product_id=%s AND store_id=ANY(%s)''',
                        (fields['sale_price'], mapped_category, Json({'telegram_auto_queue': True}),
                         product_id, store_ids))
                if telegram_target and marketplace == 'rozetka':
                    cur.execute('''INSERT INTO autopost_ai.rozetka_stock (supplier_id,external_id,quantity)
                        VALUES (%s,%s,%s)''', (supplier_id, external_id, int(fields['quantity'])))
                if olx_batch:
                    publication_id = olx_screenshots.enqueue(conn, product_id, publication)
            committing = True
            conn.commit()
    except (psycopg2.Error, RuntimeError, OSError, ValueError) as error:
        app.logger.warning('AI draft save failed: %s', type(error).__name__)
        if committing:
            error_message = 'Не вдалося підтвердити результат. Повторіть збереження цієї самої чернетки.'
        elif paths:
            try:
                ai_import.discard_images(base, key, paths)
            except (OSError, ValueError) as cleanup_error:
                app.logger.warning('Unable to clean AI draft photos: %s', type(cleanup_error).__name__)
            if isinstance(error, (OSError, ValueError)):
                error_message = 'Не вдалося завантажити фото. Перевірте сховище або повторіть спробу.'
        if olx_batch and not committing and isinstance(error, ValueError):
            error_message, error_status = str(error), 400
        return jsonify(error=error_message), error_status
    if telegram_target:
        return jsonify(product_id=product_id, price=fields['sale_price'])
    if olx_batch:
        return jsonify(publication_id=publication_id, url=url_for('operations.workspace', section='queue'))
    flash('Товар зі скриншотів збережено.', 'ok')
    return jsonify(url=url_for(destination, product_id=product_id))


@app.post('/products/<int:product_id>/delete')
def delete_product(product_id):
    if request.form.get('confirm') != 'yes':
        abort(400, description='Підтвердьте видалення товару.')
    try:
        with closing(get_db()) as conn, conn, conn.cursor() as cur:
            # Serialize the dependency check with DDL that can change delete behavior.
            cur.execute("SET LOCAL lock_timeout = '3s'")
            cur.execute('LOCK TABLE public.products IN ROW EXCLUSIVE MODE')
            cur.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_constraint "
                "WHERE contype = 'f' AND confrelid = 'public.products'::regclass "
                "AND confdeltype NOT IN ('a', 'r')) OR EXISTS ("
                "SELECT 1 FROM pg_catalog.pg_trigger WHERE tgrelid = 'public.products'::regclass "
                "AND NOT tgisinternal AND tgenabled <> 'D' AND (tgtype & 8) <> 0)"
            )
            if cur.fetchone()[0]:
                flash('Видалення заблоковано: у базі є каскадна дія або тригер видалення.', 'error')
                return redirect(url_for('product_detail', product_id=product_id))
            cur.execute('SELECT id FROM public.products WHERE id = %s FOR UPDATE', (product_id,))
            if cur.fetchone() is None:
                abort(404)
            cur.execute('SELECT 1 FROM public.publications WHERE product_id = %s LIMIT 1', (product_id,))
            if cur.fetchone() is not None:
                flash('Товар має пов’язані публікації. Видалення скасовано.', 'error')
                return redirect(url_for('product_detail', product_id=product_id))
            cur.execute('DELETE FROM autopost_ai.prom_feed_products WHERE product_id = %s', (product_id,))
            cur.execute('DELETE FROM public.products WHERE id = %s', (product_id,))
    except psycopg2.IntegrityError:
        flash('Товар має пов’язані записи. Видалення скасовано.', 'error')
        return redirect(url_for('product_detail', product_id=product_id))
    except (psycopg2.Error, RuntimeError):
        app.logger.exception('Product deletion failed')
        flash('Не вдалося видалити товар.', 'error')
        return redirect(url_for('product_detail', product_id=product_id))
    flash('Товар видалено.', 'ok')
    return redirect(url_for('products'))


@app.post('/products/bulk-edit')
def bulk_edit_products():
    raw_ids = request.form.getlist('product_ids')
    assignments, params = [], []
    try:
        if not 1 <= len(raw_ids) <= CATALOG_PAGE_SIZE or any(
            not value.isascii() or not value.isdecimal() or len(value) > 19
            or not 0 < int(value) < 2**63 for value in raw_ids
        ):
            raise ValueError('Оберіть від 1 до 50 товарів на сторінці.')
        product_ids = sorted({int(value) for value in raw_ids})
        for field, assignment in (('purchase_price', 'purchase_price = %s'), ('sale_price', 'sale_price = %s')):
            if request.form.get(field, '').strip():
                assignments.append(assignment)
                params.append(catalog_price(request.form[field].strip()))
        if request.form.get('change_description') == 'on':
            description = request.form.get('description', '').strip()
            if len(description) > 20000 or '\x00' in description:
                raise ValueError('Опис має містити до 20 000 символів.')
            assignments.append('description = %s')
            params.append(description)
        if not assignments:
            raise ValueError('Укажіть нову ціну або позначте заміну опису.')
        with closing(get_db()) as conn, conn, conn.cursor() as cur:
            cur.execute('SELECT id FROM products WHERE id = ANY(%s) ORDER BY id FOR UPDATE', (product_ids,))
            if len(cur.fetchall()) != len(product_ids):
                raise ValueError('Список товарів змінився. Оновіть сторінку та повторіть вибір.')
            cur.execute(
                'UPDATE products SET ' + ', '.join(assignments) + ', updated_at = NOW() WHERE id = ANY(%s)',
                (*params, product_ids),
            )
        flash(f'Оновлено товарів: {len(product_ids)}.', 'ok')
    except ValueError as error:
        flash(str(error), 'error')
    except (psycopg2.Error, RuntimeError):
        app.logger.exception('Bulk product update failed')
        flash('Не вдалося оновити вибрані товари.', 'error')
    return redirect(url_for('products', **{
        key: request.form.get(key, '')
        for key in ('q', 'supplier', 'category', 'availability', 'p')
    }))


def download_feed(url, *, max_bytes=25 * 1024 * 1024, timeout=20, destination=None,
                  user_agent='SystemAutoPost/1.6'):
    # Admin-only public HTTPS sources; pin the resolved public IP to prevent DNS rebinding.
    import ipaddress, http.client, ssl
    u = urlsplit(url)
    if u.scheme != 'https' or not u.hostname or u.username or u.password or u.port not in (None,443):
        raise ValueError('Потрібне публічне HTTPS-посилання без нестандартного порту.')
    ips = socket.getaddrinfo(u.hostname, 443, type=socket.SOCK_STREAM)
    if not ips or any(not ipaddress.ip_address(x[4][0]).is_global for x in ips):
        raise ValueError('Непублічна адреса джерела.')
    ip = ips[0][4][0]
    conn = http.client.HTTPSConnection(u.hostname, timeout=timeout, context=ssl.create_default_context())
    conn._create_connection = lambda address, timeout, source_address=None: socket.create_connection((ip,443),timeout,source_address)
    try:
        # Preserve encoded octets and query delimiters while encoding Unicode in the HTTP target.
        target = quote(u.path or '/', safe="/:@!$&'()*+,;=%")
        if u.query:
            target += '?' + quote(u.query, safe="/?:@!$&'()*+,;=%[]")
        conn.request('GET', target, headers={'Accept-Encoding':'identity','User-Agent':user_agent})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError('Джерело повернуло HTTP '+str(response.status)+' (редиректи не підтримуються).')
        if destination is not None:
            size = 0
            while chunk := response.read(min(1024 * 1024, max_bytes - size + 1)):
                size += len(chunk)
                if size > max_bytes:
                    raise ValueError('Файл перевищує дозволений розмір.')
                destination.write(chunk)
            destination.seek(0)
            return destination
        data = response.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError('Файл перевищує дозволений розмір.')
        return data
    finally:
        conn.close()


def download_supplier_feed(url):
    from tempfile import TemporaryFile
    destination = TemporaryFile()
    try:
        return download_feed(url, max_bytes=128 * 1024 * 1024, destination=destination)
    except BaseException:
        destination.close()
        raise


def parse_feed(data, supplier):
    from io import BytesIO
    from defusedxml import ElementTree as ET

    source = BytesIO(data) if isinstance(data, bytes) else data
    categories = {}
    result = []
    seen = set()
    stack = []
    for event, o in ET.iterparse(source, events=('start', 'end')):
        if event == 'start':
            o.tag = o.tag.rsplit('}', 1)[-1]
            stack.append(o)
            continue
        stack.pop()
        parent = stack[-1] if stack else None
        if parent is None:
            continue
        if o.tag == 'category' and parent.tag in ('categories', 'catalog'):
            categories[o.get('id')] = (o.text or '').strip()
            parent.remove(o)
            continue
        easy_drop = o.tag == 'item' and parent.tag == 'items' and len(stack) == 2 and stack[0].tag == 'shop'
        if not easy_drop and (o.tag != 'offer' or parent.tag != 'offers'):
            continue
        if len(result) == 30000:
            raise ValueError('Очікується YML/XML з 1–30000 позицій (offers/offer або shop/items/item).')
        parent.remove(o)
        def val(*keys):
            return next((o.findtext(k).strip() for k in keys if o.findtext(k) and o.findtext(k).strip()), '')
        eid = (o.get('id') or '').strip()
        title = val('name_ua','name','title')
        currency = val('currencyId','currency') or 'UAH'
        if not eid or not title or eid in seen or currency.upper() not in ('UAH','ГРН'):
            raise ValueError('Некоректний ID, назва, дубль ID або валюта не UAH.')
        seen.add(eid)
        price = Decimal(val('priceuah' if easy_drop else 'price').replace(',','.'))
        if not price.is_finite() or price<=0:
            raise ValueError('Некоректна ціна товару.')
        sale = price + (Decimal(supplier['markup_fixed'] or 0) if supplier['markup_type']=='fixed' else price*Decimal(supplier['markup_percent'] or 0)/100)
        qty_text = val('quantity_in_stock','quantity','stock_quantity')
        raw_available = (o.get('available') or (val('available') if easy_drop else '')).strip().lower()
        if raw_available not in ('','true','1','yes','false','0','no'):
            raise ValueError('Некоректна ознака наявності.')
        available = raw_available in ('true','1','yes') if raw_available else None
        qty = int(qty_text) if qty_text else None
        if qty is not None and not 0 <= qty <= 2147483647:
            raise ValueError('Некоректний залишок.')
        if qty == 0: available=False
        if available is None and qty is not None and qty>0: available=True
        images = [(n.text or '').strip() for n in o.findall('image' if easy_drop else 'picture') if (n.text or '').strip().startswith(('https://','http://'))]
        attrs = {n.get('name'): (n.text or '').strip() for n in o.findall('param') if n.get('name')}
        result.append((supplier['id'],eid,val('vendorCode','sku','article'),title,val('description_ua','description'),val('categoryId'),val('vendor','brand'),price,sale.quantize(Decimal('.01'),rounding=ROUND_HALF_UP),'UAH',qty,available,Json(images),Json(attrs),val('url')))
    if not result:
        raise ValueError('Очікується YML/XML з 1–30000 позицій (offers/offer або shop/items/item).')
    return [row[:5] + (categories.get(row[5], row[5]),) + row[6:] for row in result]


@app.post('/suppliers/<int:sid>/sync')
def sync_supplier(sid):
    try:
        result = supplier_sync.sync_one(get_db, download_supplier_feed, parse_feed, sid)
        if result['status'] == 'busy':
            flash('Імпорт цього постачальника вже виконується.', 'error')
        else:
            flash(f"Імпорт завершено: додано {result['added']}, оновлено {result['updated']}. Відсутні у фіді позиції не змінено.", 'ok')
    except (ValueError, InvalidOperation) as e:
        flash('Імпорт не виконано: '+str(e),'error')
    except Exception as e:
        app.logger.error('Import failed: %s',type(e).__name__)
        flash('Помилка імпорту. Перевірте XML та журнал Render.','error')
    return redirect(url_for('suppliers'))


@app.get('/prom/sales-agent')
def prom_sales_dashboard():
    rows, review, handoffs, market_rooms, market_orders, unavailable = [], [], [], [], [], False
    try:
        with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""SELECT s.name, COUNT(a.room_ident) AS dialogs,
                COUNT(*) FILTER (WHERE a.order_status='created') AS orders,
                COUNT(*) FILTER (WHERE a.order_status IN ('sending','review')) AS review,
                MAX(a.updated_at) AS updated_at
                FROM autopost_ai.stores s LEFT JOIN autopost_ai.prom_sales_rooms a ON a.store_id=s.id
                GROUP BY s.id,s.name ORDER BY s.name""")
            rows = cur.fetchall()
            cur.execute("""SELECT s.name, a.crm_external_id, a.updated_at
                FROM autopost_ai.prom_sales_rooms a JOIN autopost_ai.stores s ON s.id=a.store_id
                WHERE a.order_status IN ('sending','review') ORDER BY a.updated_at DESC LIMIT 50""")
            review = cur.fetchall()
            cur.execute("""SELECT s.name, a.room_ident,a.handoff_reason,a.updated_at
                FROM autopost_ai.prom_sales_rooms a JOIN autopost_ai.stores s ON s.id=a.store_id
                WHERE a.handoff_reason IS NOT NULL ORDER BY a.updated_at DESC LIMIT 50""")
            handoffs = cur.fetchall()
            cur.execute("""SELECT channel,account_id,thread_id,state,updated_at
                FROM autopost_ai.marketplace_sales_rooms WHERE state IN ('handoff','review')
                ORDER BY updated_at DESC LIMIT 50""")
            market_rooms = cur.fetchall()
            cur.execute("""SELECT channel,account_id,external_id,status,crm_order_id,updated_at
                FROM autopost_ai.marketplace_sales_orders ORDER BY updated_at DESC LIMIT 50""")
            market_orders = cur.fetchall()
    except (psycopg2.Error, RuntimeError):
        unavailable = True
    return render_template('index.html', page='prom-sales-agent', rows=rows, review=review,
                           handoffs=handoffs, market_rooms=market_rooms, market_orders=market_orders,
                           unavailable=unavailable)


epicentr_views.register(app, lambda: get_db())
kasta.register(app, lambda: get_db())
marketplace_pricing_views.register(app, lambda: get_db())
prom_multi_views.register(app, lambda: get_db())
olx_screenshots.register(app, lambda: get_db())
telegram_posts.register(app, lambda: get_db())
telegram_olx.register(app, lambda: get_db(), analyze_product_images, save_ai_product)
store_removal.register(app, lambda: get_db())
operations.register(app, lambda: get_db())
olx_auth.register(app, lambda: get_db())
crm_workspace.register(app, lambda: get_db())


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.getenv('PORT',10000)), debug=False)
