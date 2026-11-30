"""Local operations workspace. No external OLX calls or paid actions."""
from contextlib import closing
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
import secrets
import psycopg2
import olx_auth
import publish_queue
from psycopg2.extras import RealDictCursor
from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for

bp = Blueprint('operations', __name__)
PAGES = {'accounts': 'OLX-акаунти', 'pricing': 'Ціноутворення',
         'publications': 'Публікації', 'sync': 'Синхронізація', 'queue': 'Автопостинг'}

def number(value, maximum='99999999.99'):
    try:
        d = Decimal(str(value).replace(',', '.'))
        if d.is_finite() and 0 <= d <= Decimal(maximum):
            return d.quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        pass
    raise ValueError('Некоректне числове значення.')

def positive_id(value):
    if not re.fullmatch(r'[1-9][0-9]{0,18}', str(value)) or int(value) >= 2**63:
        raise ValueError('Оберіть запис зі списку.')
    return int(value)

def price_for(cost, rules, supplier_id):
    cost = number(cost)
    eligible = [r for r in rules if r['active'] and
                r['supplier_id'] in (None, supplier_id) and
                (r['min_price'] is None or cost >= r['min_price']) and
                (r['max_price'] is None or cost <= r['max_price'])]
    # Supplier-specific rules override global rules. Ambiguous tiers fail closed.
    specific = [r for r in eligible if r['supplier_id'] is not None]
    eligible = specific or eligible
    if len(eligible) != 1:
        raise ValueError('Потрібне рівно одне відповідне правило ціни.')
    r = eligible[0]
    return number(cost * (1 + number(r['markup_percent'] or 0, '100000') / 100)
                  + number(r['markup_fixed'] or 0)), r['name']

def register(app, get_db):
    @bp.route('/operations/<section>', methods=['GET', 'POST'])
    def workspace(section):
        if section not in PAGES:
            abort(404)
        session.setdefault('csrf', secrets.token_hex(32))
        rows, accounts, products, suppliers, preview, error = [], [], [], [], None, None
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
                    cur.execute("SELECT b.id,b.status,b.olx_category_id,b.olx_ad_id,p.title,p.available,p.sale_price,a.name AS account_name,a.active AS account_active,a.status AS account_status,j.state AS job_state,j.scheduled_at FROM public.publications b JOIN public.products p ON p.id=b.product_id JOIN public.olx_accounts a ON a.id=b.account_id LEFT JOIN autopost_ai.olx_publish_jobs j ON j.publication_id=b.id ORDER BY b.id DESC LIMIT 500")
                else:
                    cur.execute("SELECT id,name,source_type,active,auto_sync,sync_interval,last_sync_at,(active IS TRUE AND auto_sync IS TRUE AND source_type IN ('xml','yml') AND (last_sync_at IS NULL OR last_sync_at + make_interval(mins=>COALESCE(sync_interval,240)) <= NOW())) AS due FROM public.suppliers ORDER BY id DESC LIMIT 500")
                rows = cur.fetchall()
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
        return render_template('index.html', page='operations', section=section, heading=PAGES[section],
                               rows=rows, accounts=accounts, products=products, suppliers=suppliers,
                               preview=preview, error=error, csrf=session['csrf'], oauth_ready=olx_auth.configured()), (503 if error else 200)
    app.register_blueprint(bp)
