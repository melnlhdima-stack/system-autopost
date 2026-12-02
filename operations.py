"""Catalog, publication and account operations for OLX."""
from contextlib import closing
from cryptography.fernet import InvalidToken
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pricing import number, price_for
import re
import secrets
import psycopg2
import olx_api
import olx_auth
import publish_queue
import olx_maintenance
from psycopg2.extras import RealDictCursor
from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, session, url_for

bp = Blueprint('operations', __name__)
PAGES = {'accounts': 'OLX-акаунти', 'pricing': 'Ціноутворення',
         'publications': 'Публікації', 'sync': 'Синхронізація', 'queue': 'Автопостинг'}

def positive_id(value):
    if not re.fullmatch(r'[1-9][0-9]{0,18}', str(value)) or int(value) >= 2**63:
        raise ValueError('Оберіть запис зі списку.')
    return int(value)

def batch_ids(value):
    raw = re.split(r'[\s,;]+', value.strip())
    if not 1 <= len(raw) <= 100:
        raise ValueError('Оберіть від 1 до 100 ID.')
    return sorted(set(positive_id(x) for x in raw))

def register(app, get_db):
    @bp.get('/operations/olx/check')
    def olx_check():
        if not olx_auth.configured():
            return jsonify(status='oauth_disabled')
        try:
            _, _, _, cipher = olx_auth.configuration()
            with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""SELECT a.id, c.external_user_id, c.encrypted_tokens
                    FROM public.olx_accounts a JOIN autopost_ai.olx_connections c ON c.account_id=a.id
                    WHERE a.active IS TRUE AND a.status='connected' AND c.expires_at>now()
                    ORDER BY c.expires_at DESC, a.id LIMIT 1""")
                link = cur.fetchone()
            if not link:
                return jsonify(status='authorization_required')
            token = olx_auth.unseal(cipher, link['encrypted_tokens'], link['id'],
                                    link['external_user_id'])['access_token']
            category_id = olx_api.check_category_read(token)
        except (olx_api.OLXError, InvalidToken, KeyError, ValueError, RuntimeError, psycopg2.Error) as exc:
            app.logger.warning('OLX read check failed: %s', type(exc).__name__)
            return jsonify(status='read_failed'), 502
        return jsonify(status='ok', category_id=category_id)

    @bp.route('/operations/drafts/<int:publication_id>/category', methods=['GET', 'POST'])
    def draft_category(publication_id):
        session.setdefault('csrf', secrets.token_hex(32))
        try:
            requested = request.form.get('category_id') if request.method == 'POST' else request.args.get('category_id')
            category_id = positive_id(requested) if requested else None
            _, _, _, cipher = olx_auth.configuration()
            with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""SELECT b.account_id,c.external_user_id,c.encrypted_tokens
                    FROM public.publications b JOIN public.olx_accounts a ON a.id=b.account_id
                    JOIN autopost_ai.olx_connections c ON c.account_id=a.id
                    WHERE b.id=%s AND b.status='draft' AND b.olx_ad_id IS NULL
                    AND a.active IS TRUE AND a.status='connected' AND c.expires_at>now()""",
                    (publication_id,))
                link = cur.fetchone()
            if not link:
                raise ValueError('Потрібна чернетка та чинна авторизація активного магазину OLX.')
            token = olx_auth.unseal(cipher, link['encrypted_tokens'], link['account_id'],
                                    link['external_user_id'])['access_token']
            category = olx_api.category(token, category_id) if category_id else None
            leaf = category is not None and category.get('is_leaf') is True
            if request.method == 'POST':
                if not leaf:
                    raise ValueError('Оберіть кінцеву категорію OLX.')
                with closing(get_db()) as conn, conn, conn.cursor() as cur:
                    cur.execute("""UPDATE public.publications SET olx_category_id=%s
                        WHERE id=%s AND account_id=%s AND status='draft' AND olx_ad_id IS NULL""",
                        (str(category_id), publication_id, link['account_id']))
                    if cur.rowcount != 1:
                        raise ValueError('Чернетку вже змінено або заплановано.')
                flash('Категорію чернетки збережено.', 'ok')
                return redirect(url_for('operations.workspace', section='queue'), code=303)
            raw = olx_api.category_attributes(token, category_id) if leaf else olx_api.categories(token, category_id)
            entries = raw.get('data') if isinstance(raw, dict) else raw
            if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
                raise olx_api.OLXError('Invalid category response')
        except ValueError as exc:
            flash(str(exc), 'error')
            return redirect(url_for('operations.workspace', section='queue'), code=303)
        except (olx_api.OLXError, InvalidToken, KeyError, RuntimeError, psycopg2.Error):
            flash('Не вдалося завантажити категорії. Перевірте авторизацію магазину OLX.', 'error')
            return redirect(url_for('operations.workspace', section='queue'), code=303)
        return render_template('index.html', page='olx-category', publication_id=publication_id,
                               category=category, leaf=leaf, entries=entries, csrf=session['csrf'])

    @bp.route('/operations/<section>', methods=['GET', 'POST'])
    def workspace(section):
        if section not in PAGES:
            abort(404)
        session.setdefault('csrf', secrets.token_hex(32))
        rows, accounts, products, suppliers, sync_history, preview, error = [], [], [], [], [], None, None
        try:
            with closing(get_db()) as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                if request.method == 'POST':
                    action = request.form.get('action')
                    if section == 'accounts' and action == 'add':
                        name = request.form.get('name', '').strip()
                        if not name or len(name) > 200 or '\x00' in name:
                            raise ValueError('Вкажіть назву магазину.')
                        cur.execute("INSERT INTO public.olx_accounts (name, active, status) VALUES (%s, true, 'disconnected')", (name,))
                        flash('Магазин додано локально. Авторизацію OLX ще не виконано.', 'ok')
                    elif section == 'accounts' and action == 'toggle':
                        cur.execute('UPDATE public.olx_accounts SET active=NOT COALESCE(active,false) WHERE id=%s', (positive_id(request.form.get('id')),))
                        if cur.rowcount != 1:
                            raise ValueError('Магазин не знайдено.')
                        flash('Локальний статус магазину змінено.', 'ok')
                    elif section == 'pricing' and action == 'add':
                        name = request.form.get('name', '').strip()
                        low = number(request.form.get('min_price', '0'))
                        high = number(request.form['max_price']) if request.form.get('max_price') else None
                        percent = number(request.form.get('markup_percent', '0'), '100000')
                        fixed = number(request.form.get('markup_fixed', '0'))
                        supplier = positive_id(request.form['supplier_id']) if request.form.get('supplier_id') else None
                        if not name or len(name) > 200 or '\x00' in name or (high is not None and high < low):
                            raise ValueError('Перевірте назву та діапазон.')
                        cur.execute('LOCK TABLE public.pricing_rules IN SHARE ROW EXCLUSIVE MODE')
                        cur.execute('SELECT 1 FROM public.pricing_rules WHERE active AND supplier_id IS NOT DISTINCT FROM %s AND (max_price IS NULL OR max_price >= %s) AND (%s::numeric IS NULL OR min_price IS NULL OR min_price <= %s) LIMIT 1', (supplier, low, high, high))
                        if cur.fetchone():
                            raise ValueError('Діапазон перетинається з активним правилом.')
                        cur.execute('INSERT INTO public.pricing_rules (name,supplier_id,min_price,max_price,markup_percent,markup_fixed,active) VALUES (%s,%s,%s,%s,%s,%s,true)', (name,supplier,low,high,percent,fixed))
                        flash('Правило збережено.', 'ok')
                    elif section == 'pricing' and action == 'disable':
                        cur.execute('UPDATE public.pricing_rules SET active=false WHERE id=%s', (positive_id(request.form.get('id')),))
                        flash('Правило вимкнено.', 'ok')
                    elif section == 'pricing' and action in ('preview', 'apply'):
                        pid = positive_id(request.form.get('product_id'))
                        cur.execute('SELECT id,title,purchase_price,sale_price,supplier_id,currency FROM public.products WHERE id=%s FOR UPDATE', (pid,))
                        product = cur.fetchone()
                        if not product or product['purchase_price'] is None or product['currency'] != 'UAH':
                            raise ValueError('Товар без закупівельної ціни в UAH.')
                        cur.execute('SELECT * FROM public.pricing_rules WHERE active')
                        sale, rule = price_for(product['purchase_price'], cur.fetchall(), product['supplier_id'])
                        if action == 'apply':
                            if request.form.get('confirm') != 'yes' or number(request.form.get('expected_price')) != sale or number(request.form.get('expected_cost')) != number(product['purchase_price']):
                                raise ValueError('Ціна або правило змінилися. Повторіть попередній розрахунок.')
                            cur.execute('UPDATE public.products SET sale_price=%s,updated_at=NOW() WHERE id=%s', (sale,pid))
                            flash('Ціну в локальному каталозі оновлено.', 'ok')
                        else:
                            preview = dict(product=product, sale=sale, rule=rule)
                    elif section == 'publications' and action in ('bulk_draft', 'supplier_draft'):
                        ids = batch_ids(' '.join(request.form.getlist('product_id')) if action == 'supplier_draft'
                                        else request.form.get('ids',''))
                        aid = positive_id(request.form.get('account_id'))
                        category = str(positive_id(request.form.get('category_id')))
                        if request.form.get('confirm')!='yes':
                            raise ValueError('Підтвердьте спільну категорію для всіх товарів.')
                        supplier_filter = ''
                        params = (ids, 'UAH')
                        if action == 'supplier_draft':
                            supplier_filter = " AND supplier_id=%s AND external_id NOT LIKE 'ai-%%'"
                            params += (positive_id(request.form.get('supplier_id')),)
                        cur.execute("SELECT id FROM public.products WHERE id=ANY(%s) AND available IS TRUE"
                                    " AND currency=%s AND sale_price>0" + supplier_filter
                                    + " ORDER BY id FOR UPDATE", params)
                        if [r['id'] for r in cur.fetchall()] != ids:
                            raise ValueError('Усі товари мають бути наявними та мати ціну в UAH.')
                        cur.execute('SELECT id FROM public.olx_accounts WHERE id=%s AND active FOR UPDATE',(aid,))
                        if not cur.fetchone():
                            raise ValueError('Оберіть активний магазин.')
                        cur.execute("""INSERT INTO public.publications (product_id,account_id,olx_category_id,status)
                            SELECT p.id,%s,%s,'draft' FROM public.products p WHERE p.id=ANY(%s)
                            AND NOT EXISTS (SELECT 1 FROM public.publications b WHERE b.product_id=p.id AND b.account_id=%s)""",(aid,category,ids,aid))
                        flash(f'Створено чернеток: {cur.rowcount}. На OLX нічого не надіслано.', 'ok')
                    elif section == 'publications' and action in ('bulk_maintenance_on','bulk_maintenance_off'):
                        if request.form.get('confirm')!='yes':
                            raise ValueError('Підтвердьте масову зміну налаштувань.')
                        for pid in batch_ids(request.form.get('ids','')):
                            olx_maintenance.set_enabled(cur,pid,action=='bulk_maintenance_on')
                        flash('Масові налаштування збережено.', 'ok')
                    elif section == 'queue' and action == 'bulk_cancel':
                        for pid in batch_ids(request.form.get('ids','')):
                            publish_queue.cancel(cur,pid)
                        flash('Вибрані завдання скасовано.', 'ok')
                    elif section == 'publications' and action == 'draft':
                        pid, aid = (positive_id(request.form.get(k)) for k in ('product_id','account_id'))
                        category = str(positive_id(request.form.get('category_id')))
                        cur.execute('SELECT id,sale_price,available,currency FROM public.products WHERE id=%s FOR UPDATE', (pid,))
                        p = cur.fetchone()
                        if not p or p['available'] is not True or p['currency'] != 'UAH' or p['sale_price'] is None or number(p['sale_price']) <= 0:
                            raise ValueError('Потрібен наявний товар з додатною ціною в UAH.')
                        cur.execute('SELECT id FROM public.olx_accounts WHERE id=%s AND active FOR UPDATE', (aid,))
                        if not cur.fetchone():
                            raise ValueError('Оберіть активний локальний магазин.')
                        cur.execute('SELECT id FROM public.publications WHERE product_id=%s AND account_id=%s LIMIT 1', (pid,aid))
                        if cur.fetchone():
                            raise ValueError('Для цього товару й магазину вже існує запис.')
                        cur.execute("INSERT INTO public.publications (product_id,account_id,olx_category_id,status) VALUES (%s,%s,%s,'draft')", (pid,aid,category))
                        flash('Локальну чернетку створено. На OLX нічого не надіслано.', 'ok')
                    elif section == 'publications' and action in ('maintenance_on','maintenance_off'):
                        if action == 'maintenance_on' and request.form.get('confirm') != 'yes':
                            raise ValueError('Підтвердьте автоматичне оновлення ціни та деактивацію.')
                        olx_maintenance.set_enabled(cur, positive_id(request.form.get('id')), action=='maintenance_on')
                        flash('Налаштування обслуговування збережено.', 'ok')
                    elif section == 'queue' and action == 'cancel':
                        publish_queue.cancel(cur, positive_id(request.form.get('id')))
                        flash('Завдання скасовано до надсилання.', 'ok')
                    elif section == 'queue' and action == 'schedule':
                        publish_queue.enqueue(cur, positive_id(request.form.get('id')), request.form)
                        flash('Завдання збережено. Надсилання залежить від активації планувальника.', 'ok')
                    else:
                        abort(400)
                    if preview is None:
                        return redirect(url_for('operations.workspace', section=section))
                if section == 'accounts':
                    cur.execute('SELECT id,name,active,status FROM public.olx_accounts ORDER BY id DESC LIMIT 500')
                elif section == 'pricing':
                    cur.execute('SELECT r.*,s.name AS supplier_name FROM public.pricing_rules r LEFT JOIN public.suppliers s ON s.id=r.supplier_id ORDER BY r.id DESC LIMIT 500')
                elif section in ('publications','queue'):
                    cur.execute("SELECT b.id,b.status,b.olx_category_id,b.olx_ad_id,p.title,p.available,p.sale_price,a.name AS account_name,a.active AS account_active,a.status AS account_status,j.state AS job_state,j.scheduled_at,j.remote_status,m.enabled AS maintenance_enabled,m.state AS maintenance_state,m.last_action AS maintenance_action,m.last_result AS maintenance_result FROM public.publications b JOIN public.products p ON p.id=b.product_id JOIN public.olx_accounts a ON a.id=b.account_id LEFT JOIN autopost_ai.olx_publish_jobs j ON j.publication_id=b.id LEFT JOIN autopost_ai.olx_maintenance m ON m.publication_id=b.id ORDER BY b.id DESC LIMIT 500")
                else:
                    cur.execute("SELECT id,name,source_type,active,auto_sync,sync_interval,last_sync_at,(active IS TRUE AND auto_sync IS TRUE AND source_type IN ('xml','yml') AND (last_sync_at IS NULL OR last_sync_at + make_interval(mins=>COALESCE(sync_interval,240)) <= NOW())) AS due FROM public.suppliers ORDER BY id DESC LIMIT 500")
                rows = cur.fetchall()
                if section == 'sync':
                    cur.execute('SELECT l.status,l.total_products,l.added_products,l.updated_products,l.error_count,l.finished_at,s.name FROM public.sync_logs l LEFT JOIN public.suppliers s ON s.id=l.supplier_id ORDER BY l.finished_at DESC NULLS LAST LIMIT 100')
                    sync_history = cur.fetchall()
                if section in ('pricing','publications'):
                    cur.execute('SELECT id,title,sale_price FROM public.products ORDER BY id DESC LIMIT 500')
                    products = cur.fetchall()
                if section == 'pricing':
                    cur.execute('SELECT id,name FROM public.suppliers ORDER BY name LIMIT 500')
                    suppliers = cur.fetchall()
                if section == 'publications':
                    cur.execute('SELECT id,name FROM public.olx_accounts WHERE active ORDER BY name LIMIT 500')
                    accounts = cur.fetchall()
        except ValueError as exc:
            flash(str(exc), 'error')
            return redirect(url_for('operations.workspace', section=section))
        except (psycopg2.Error, RuntimeError) as exc:
            app.logger.warning('Operations failure: %s', type(exc).__name__)
            error = 'Не вдалося прочитати або зберегти дані.'
        import_supplier = None
        import_products = []
        if section == 'publications' and not error:
            try:
                with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute("SELECT id,name FROM public.suppliers WHERE active AND source_type IN ('xml','yml') ORDER BY name,id")
                    suppliers = cur.fetchall()
                    if request.args.get('import_supplier'):
                        sid = positive_id(request.args['import_supplier'])
                        import_supplier = next((supplier for supplier in suppliers if supplier['id'] == sid), None)
                        if import_supplier:
                            cur.execute("""SELECT id,title,category,sale_price,purchase_price
                                FROM public.products WHERE supplier_id=%s AND available IS TRUE
                                AND currency='UAH' AND sale_price>0 AND external_id NOT LIKE 'ai-%%'
                                ORDER BY id DESC LIMIT 500""", (sid,))
                            from marketplace_pricing import apply
                            import_products = apply(cur, 'olx', sid, cur.fetchall())
            except (ValueError, psycopg2.Error, RuntimeError):
                flash('Не вдалося завантажити товари постачальника.', 'error')
        return render_template('index.html', page='operations', import_supplier=import_supplier,
                               import_products=import_products, section=section, heading=PAGES[section],
                               rows=rows, accounts=accounts, products=products, suppliers=suppliers,
                               sync_history=sync_history, preview=preview, error=error, csrf=session['csrf'], oauth_ready=olx_auth.configured()), (503 if error else 200)
    app.register_blueprint(bp)
