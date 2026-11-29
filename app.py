import os
import hmac
import socket
import secrets
from decimal import Decimal, InvalidOperation
from contextlib import closing
from urllib.parse import urlsplit
import psycopg2
from psycopg2.extras import RealDictCursor, Json
from flask import Flask, request, render_template, jsonify, Response, redirect, url_for, session, flash, abort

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
    return bool(os.getenv('OLX_CLIENT_ID') and os.getenv('OLX_CLIENT_SECRET'))

@app.before_request
def protect_application():
    if request.path == '/health':
        return None
    if not ADMIN_USERNAME or not ADMIN_PASSWORD:
        return Response('Admin credentials are not configured.', status=503)
    auth = request.authorization
    if not (auth and auth.type == 'basic' and hmac.compare_digest((auth.username or '').encode(), ADMIN_USERNAME.encode()) and hmac.compare_digest((auth.password or '').encode(), ADMIN_PASSWORD.encode())):
        return Response('Authorization required', status=401, headers={'WWW-Authenticate':'Basic realm="System AutoPost"'})
    if request.method == 'POST':
        token = session.get('csrf', '')
        if not token or not hmac.compare_digest(token, request.form.get('csrf', '')):
            abort(403)

@app.after_request
def security_headers(response):
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response

@app.route('/')
def index():
    return render_template('index.html', page='home', stats=get_statistics(), olx_configured=olx_configured())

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
        return jsonify(status='connected', database='Supabase PostgreSQL', dns='ok', version='1.6')
    except Exception as error:
        app.logger.error('Database connection failed: %s', type(error).__name__)
        return jsonify(status='error', database='not connected', version='1.6'), 503

@app.get('/api/database/access')
def database_access():
    if os.getenv('ENABLE_DB_ACCESS_DIAGNOSTICS') != '1':
        abort(404)

    required = {
        'products': ('SELECT', 'INSERT', 'UPDATE', 'DELETE'),
        'suppliers': ('SELECT', 'INSERT', 'UPDATE'),
        'publications': ('SELECT',),
        'olx_accounts': ('SELECT',),
    }
    try:
        with closing(get_db()) as conn, conn.cursor() as cur:
            conn.set_session(readonly=True)
            cur.execute("SET LOCAL statement_timeout = '5s'")
            cur.execute("SET LOCAL lock_timeout = '2s'")
            cur.execute("""
                SELECT current_setting('transaction_read_only') = 'on',
                       current_setting('row_security') = 'on',
                       session_user = current_user,
                       has_schema_privilege(current_user, 'public', 'USAGE'),
                       (SELECT rolsuper OR rolbypassrls FROM pg_catalog.pg_roles
                        WHERE rolname = current_user)
            """)
            read_only, row_security, same_role, schema_usage, bypass_rls = cur.fetchone()
            tables = {}
            for table, privileges in required.items():
                cur.execute("""
                    SELECT c.oid, to_regclass(%s) = c.oid, c.relrowsecurity,
                           c.relforcerowsecurity, row_security_active(c.oid),
                           pg_has_role(current_user, c.relowner, 'USAGE')
                    FROM pg_catalog.pg_class c
                    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'public' AND c.relname = %s
                      AND c.relkind IN ('r', 'p')
                """, (table, table))
                row = cur.fetchone()
                if row is None:
                    tables[table] = {'exists': False}
                    continue
                oid, resolves, rls_enabled, rls_forced, rls_active, owner_rights = row
                cur.execute("""
                    SELECT ARRAY(
                        SELECT p FROM unnest(%s::text[]) AS permission(p)
                        WHERE NOT has_table_privilege(current_user, %s::oid, p)
                    ), ARRAY(
                        SELECT p FROM unnest(%s::text[]) AS permission(p)
                        WHERE NOT EXISTS (
                            SELECT 1 FROM pg_catalog.pg_policy
                            WHERE polrelid = %s::oid AND polpermissive
                              AND polcmd IN ('*', CASE p
                                  WHEN 'SELECT' THEN 'r' WHEN 'INSERT' THEN 'a'
                                  WHEN 'UPDATE' THEN 'w' WHEN 'DELETE' THEN 'd'
                              END::"char")
                              AND EXISTS (
                                  SELECT 1 FROM unnest(polroles) AS policy_role(role_id)
                                  WHERE CASE WHEN role_id = 0 THEN true
                                             ELSE pg_has_role(current_user, role_id, 'USAGE')
                                        END
                              )
                        )
                    )
                """, (list(privileges), oid, list(privileges), oid))
                missing, without_policy = cur.fetchone()
                tables[table] = {
                    'exists': True,
                    'resolves_to_public': bool(resolves),
                    'missing_table_privileges': missing,
                    'rls_enabled': rls_enabled,
                    'rls_forced': rls_forced,
                    'rls_active_for_connection': rls_active,
                    'connection_has_owner_rights': owner_rights,
                    'operations_without_permissive_policy': without_policy if rls_active else [],
                }
            conn.rollback()
        return jsonify(
            transaction_read_only=read_only,
            row_security_setting_on=row_security,
            login_equals_effective_role=same_role,
            connection_role_has_rls_bypass=bypass_rls,
            public_schema_usage=schema_usage,
            tables=tables,
        )
    except Exception as error:
        app.logger.warning('Database access diagnostics failed: %s', type(error).__name__)
        return jsonify(status='diagnostic_unavailable'), 503


@app.route('/auth/olx/callback')
def olx_callback():
    return 'System AutoPost: OLX authorization is not configured yet.', 200

@app.route('/api/status')
def api_status():
    return jsonify(application='System AutoPost', version='1.6', server='online', protected=True, database_configured=bool(DB_HOST and DB_USER and DB_PASSWORD), statistics=get_statistics(), olx_configured=olx_configured())


@app.route('/products')
def products():
    q = request.args.get('q', '').strip()[:200]
    page_no = max(1, min(100000, request.args.get('p', 1, type=int)))
    rows, error = [], False
    try:
        with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT p.*, s.name AS supplier_name FROM products p LEFT JOIN suppliers s ON s.id=p.supplier_id WHERE p.title ILIKE %s OR p.sku ILIKE %s ORDER BY p.id DESC LIMIT 51 OFFSET %s', ('%'+q+'%', '%'+q+'%', (page_no-1)*50))
            rows = cur.fetchall()
    except Exception:
        error = True
        app.logger.exception('Catalog query failed')
    return render_template('index.html', page='products', products=rows[:50], q=q, page_no=page_no, more=len(rows)>50, db_error=error)


def download_feed(url):
    # Admin-only public HTTPS sources; pin the resolved public IP to prevent DNS rebinding.
    from urllib.parse import urlsplit
    import ipaddress, http.client, ssl
    u = urlsplit(url)
    if u.scheme != 'https' or not u.hostname or u.username or u.password or u.port not in (None,443):
        raise ValueError('Потрібне публічне HTTPS-посилання без нестандартного порту.')
    ips = socket.getaddrinfo(u.hostname, 443, type=socket.SOCK_STREAM)
    if not ips or any(not ipaddress.ip_address(x[4][0]).is_global for x in ips):
        raise ValueError('Непублічна адреса джерела.')
    ip = ips[0][4][0]
    conn = http.client.HTTPSConnection(u.hostname, timeout=20, context=ssl.create_default_context())
    conn._create_connection = lambda address, timeout, source_address=None: socket.create_connection((ip,443),timeout,source_address)
    try:
        conn.request('GET', (u.path or '/') + ('?'+u.query if u.query else ''), headers={'Accept-Encoding':'identity','User-Agent':'SystemAutoPost/1.6'})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError('Джерело повернуло HTTP '+str(response.status)+' (редиректи не підтримуються).')
        data = response.read(25*1024*1024+1)
        if len(data)>25*1024*1024:
            raise ValueError('Файл перевищує 25 МБ.')
        return data
    finally:
        conn.close()


def parse_feed(data, supplier):
    from defusedxml import ElementTree as ET
    from decimal import ROUND_HALF_UP
    root = ET.fromstring(data)
    for node in root.iter():
        node.tag = node.tag.rsplit('}',1)[-1]
    categories = {n.get('id'): (n.text or '').strip() for n in root.findall('.//categories/category')}
    offers = root.findall('.//offers/offer')
    if not offers or len(offers)>30000:
        raise ValueError('Очікується YML/XML з 1–30000 offer.')
    result = []
    seen = set()
    for o in offers:
        def val(*keys):
            return next((o.findtext(k).strip() for k in keys if o.findtext(k) and o.findtext(k).strip()), '')
        eid = (o.get('id') or '').strip()
        title = val('name_ua','name','title')
        currency = val('currencyId','currency') or 'UAH'
        if not eid or not title or eid in seen or currency.upper() not in ('UAH','ГРН'):
            raise ValueError('Некоректний ID, назва, дубль ID або валюта не UAH.')
        seen.add(eid)
        price = Decimal(val('price').replace(',','.'))
        if not price.is_finite() or price<=0:
            raise ValueError('Некоректна ціна товару.')
        sale = price + (Decimal(supplier['markup_fixed'] or 0) if supplier['markup_type']=='fixed' else price*Decimal(supplier['markup_percent'] or 0)/100)
        qty_text = val('quantity_in_stock','quantity','stock_quantity')
        available = o.get('available','').lower() in ('true','1','yes')
        qty = int(qty_text) if qty_text else 0
        if qty<0: raise ValueError('Некоректний залишок.')
        if qty_text and qty==0: available=False
        if not o.get('available') and qty>0: available=True
        images = [(n.text or '').strip() for n in o.findall('picture') if (n.text or '').strip().startswith(('https://','http://'))]
        attrs = {n.get('name'): (n.text or '').strip() for n in o.findall('param') if n.get('name')}
        result.append((supplier['id'],eid,val('vendorCode','sku'),title,val('description_ua','description'),categories.get(val('categoryId'),val('categoryId')),val('vendor','brand'),price,sale.quantize(Decimal('.01'),rounding=ROUND_HALF_UP),'UAH',qty,available,Json(images),Json(attrs),val('url')))
    return result


@app.post('/suppliers/<int:sid>/sync')
def sync_supplier(sid):
    try:
        with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT * FROM suppliers WHERE id=%s',(sid,))
            supplier=cur.fetchone()
        if not supplier or not supplier['active'] or supplier['source_type'] not in ('xml','yml'):
            raise ValueError('Оберіть активного XML/YML постачальника.')
        rows=parse_feed(download_feed(supplier['feed_url']),supplier)
        with closing(get_db()) as conn, conn, conn.cursor() as cur:
            cur.execute('SELECT id FROM suppliers WHERE id=%s FOR UPDATE',(sid,))
            if not cur.fetchone(): raise ValueError('Постачальника не знайдено.')
            cur.execute('SELECT external_id,id FROM products WHERE supplier_id=%s',(sid,))
            existing=dict(cur.fetchall())
            added=updated=0
            for row in rows:
                if row[1] in existing:
                    cur.execute('UPDATE products SET sku=%s,title=%s,description=%s,category=%s,brand=%s,purchase_price=%s,sale_price=%s,currency=%s,quantity=%s,available=%s,images=%s,attributes=%s,source_url=%s,updated_at=NOW() WHERE id=%s',row[2:]+(existing[row[1]],))
                    updated+=1
                else:
                    cur.execute('INSERT INTO products (supplier_id,external_id,sku,title,description,category,brand,purchase_price,sale_price,currency,quantity,available,images,attributes,source_url) VALUES ('+','.join(['%s']*15)+')',row)
                    added+=1
            cur.execute('UPDATE suppliers SET last_sync_at=NOW() WHERE id=%s',(sid,))
        flash(f'Імпорт завершено: додано {added}, оновлено {updated}. Відсутні у фіді позиції не змінено.','ok')
    except (ValueError, InvalidOperation) as e:
        flash('Імпорт не виконано: '+str(e),'error')
    except Exception as e:
        app.logger.error('Import failed: %s',type(e).__name__)
        flash('Помилка імпорту. Перевірте XML та журнал Render.','error')
    return redirect(url_for('suppliers'))


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.getenv('PORT',10000)), debug=False)
