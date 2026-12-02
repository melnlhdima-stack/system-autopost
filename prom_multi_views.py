"""Admin forms for Prom shops, tiers and review of generated cards."""
from contextlib import closing
from secrets import token_hex

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for
import psycopg2
from psycopg2.extras import Json, RealDictCursor

from operations import positive_id
from pricing import number
import prom_bulk_discounts
import prom_store_api as api
import prom_store_jobs as jobs
import prom_store_pricing as pricing

bp = Blueprint('prom_multi', __name__)


def token(store_form):
    value = store_form.get('prom_api_token', '').strip()
    if value and (len(value) > 512 or any(not 33 <= ord(char) <= 126 for char in value)):
        raise ValueError('Введіть токен Prom.ua без пробілів.')
    return api.cipher().encrypt(value.encode()) if value else None


def save_store(cur, form):
    name = form.get('name', '').strip()
    style = form.get('style_prompt', '').strip()
    if not 1 <= len(name) <= 150 or len(style) > 2000 or '\x00' in name + style:
        raise ValueError('Перевірте назву магазину й налаштування стилю.')
    encrypted = token(form)
    if form.get('id'):
        cur.execute("""UPDATE autopost_ai.stores SET name=%s,style_prompt=%s,is_active=%s,
            prom_api_token=COALESCE(%s,prom_api_token),
            connection_status=CASE WHEN %s THEN NULL ELSE connection_status END,
            checked_at=CASE WHEN %s THEN NULL ELSE checked_at END WHERE id=%s""",
            (name, style, form.get('is_active') == 'yes', encrypted,
             encrypted is not None, encrypted is not None, positive_id(form['id'])))
        if not cur.rowcount:
            raise ValueError('Магазин не знайдено.')
    elif encrypted:
        cur.execute("""INSERT INTO autopost_ai.stores (name,style_prompt,is_active,prom_api_token)
            VALUES (%s,%s,%s,%s)""", (name, style, form.get('is_active') == 'yes', encrypted))
    else:
        raise ValueError('Додайте токен доступу нового магазину.')


def check_store(cur, store_id):
    cur.execute('SELECT prom_api_token FROM autopost_ai.stores WHERE id=%s', (store_id,))
    row = cur.fetchone()
    if not row:
        raise ValueError('Магазин не знайдено.')
    try:
        groups = api.call(api.token_for(row['prom_api_token']), '/groups/list?limit=1')
        if not isinstance(groups, dict) or not isinstance(groups.get('groups'), list):
            raise ValueError('Invalid Prom response')
        result = 'Підключено'
    except (OSError, ValueError) as error:
        result = 'Помилка підключення: ' + api.error_label(error)
    cur.execute("""UPDATE autopost_ai.stores SET connection_status=%s,checked_at=now()
        WHERE id=%s AND prom_api_token=%s""", (result, store_id, row['prom_api_token']))
    return result


def get_choices(cur):
    cur.execute('SELECT id,name FROM autopost_ai.stores ORDER BY name,id')
    stores = cur.fetchall()
    cur.execute('SELECT id,name FROM public.suppliers ORDER BY name,id')
    return stores, cur.fetchall()


def review_rows(cur, product_id):
    cur.execute("""SELECT l.id,l.store_id,l.external_id,l.state,l.price,l.manual_price,l.card,
            l.portal_category_id,l.import_id,l.remote_id,l.last_error,s.name AS store_name,s.is_active,
            (SELECT jsonb_agg(to_jsonb(event) ORDER BY event.id DESC) FROM (
                SELECT id,state,message,to_char(created_at AT TIME ZONE 'Europe/Kyiv','DD.MM.YYYY HH24:MI') AS time
                FROM autopost_ai.prom_listing_events WHERE listing_id=l.id ORDER BY id DESC LIMIT 12
            ) event) AS events
        FROM autopost_ai.prom_listings l JOIN autopost_ai.stores s ON s.id=l.store_id
        WHERE l.product_id=%s ORDER BY l.id""", (product_id,))
    return cur.fetchall()


def queue_drafts(cur, rows, product, form):
    if not product['images']:
        raise ValueError('Для публікації потрібне хоча б одне чисте фото.')
    selected = {positive_id(value) for value in form.getlist('listing_id')}
    if form.get('confirm') != 'yes' or not selected <= {row['id'] for row in rows} or not selected:
        raise ValueError('Оберіть чернетки та підтвердьте відправлення в магазини Prom.')
    edits = {}
    for pos, row in enumerate(rows):
        item = row['id']
        if item not in selected:
            continue
        if row['state'] != 'draft' or not row['is_active']:
            raise ValueError('До черги можна додавати чернетки активних магазинів.')
        card = dict(row['card'])
        for key in ('seo_title', 'seo_title_ru', 'description_html', 'description_html_ru', 'keywords', 'keywords_ru'):
            card[key] = form.get(f'{key}_{item}', '')
        card = jobs.validate_card(card)
        card['photos'] = jobs.ordered_photos(product['images'], pos)
        price = number(form.get(f'price_{item}'))
        if not price:
            raise ValueError('Вкажіть додатну ціну для кожного вибраного магазину.')
        raw_category = form.get(f'portal_category_id_{item}', '').strip()
        category = str(positive_id(raw_category)) if raw_category else None
        edits[item] = (card, price, form.get(f'manual_price_{item}') == 'yes'
                       or price != row['price'], category)
    for item, (card, price, manual, category) in edits.items():
        for other in rows:
            other_card = edits[other['id']][0] if other['id'] in edits else other['card']
            if other['id'] == item or not other_card:
                continue
            if (card['seo_title'].casefold() == other_card['seo_title'].casefold()
                    or card['description_html'] == other_card['description_html']):
                raise ValueError('Для кожного магазину потрібні окремі назва й опис.')
        cur.execute("""UPDATE autopost_ai.prom_listings SET card=%s,price=%s,manual_price=%s,
            portal_category_id=%s,state='queued',state_changed_at=now(),next_check_at=now(),last_error=NULL
            WHERE id=%s AND state='draft'""", (Json(card), price, manual, category, item))
        if not cur.rowcount:
            raise ValueError('Стан чернетки змінився. Оновіть сторінку.')


def register(app, get_db):
    @bp.route('/prom/stores', methods=['GET', 'POST'])
    def stores():
        csrf = session.setdefault('csrf', token_hex(32))
        try:
            with closing(get_db()) as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                if request.method == 'POST':
                    if request.form.get('action') == 'bulk_discount':
                        count = prom_bulk_discounts.enqueue(cur, request.form)
                        flash(f'Зміну знижок заплановано для {count} активних магазинів.', 'ok')
                    elif request.form.get('action') == 'check':
                        message = check_store(cur, positive_id(request.form.get('id')))
                        flash(message, 'ok' if message == 'Підключено' else 'error')
                    else:
                        save_store(cur, request.form)
                        flash('Магазин збережено.', 'ok')
                    return redirect(url_for('.stores'), code=303)
                cur.execute("""SELECT s.id,s.name,s.is_active,s.style_prompt,s.connection_status,s.checked_at,
                        q.percent AS discount_percent,q.ends_on AS discount_end,q.state AS discount_state,
                        q.processed AS discount_processed,q.last_error AS discount_error
                    FROM autopost_ai.stores s LEFT JOIN autopost_ai.prom_bulk_discounts q ON q.store_id=s.id
                    ORDER BY s.name,s.id""")
                rows = cur.fetchall()
                cur.execute("""SELECT p.id,p.title,MAX(l.id) AS latest,
                    string_agg(DISTINCT l.state, ', ') AS states
                    FROM autopost_ai.prom_listings l JOIN public.products p ON p.id=l.product_id
                    GROUP BY p.id,p.title ORDER BY latest DESC LIMIT 50""")
                products = cur.fetchall()
        except ValueError as error:
            flash(str(error), 'error')
            return redirect(url_for('.stores'), code=303)
        except psycopg2.IntegrityError:
            flash('Назва цього магазину вже використовується.', 'error')
            return redirect(url_for('.stores'), code=303)
        return render_template('index.html', page='prom-stores', stores=rows, products=products, csrf=csrf)

    @bp.route('/prom/store-pricing', methods=['GET', 'POST'])
    def tiers():
        csrf = session.setdefault('csrf', token_hex(32))
        preview = None
        try:
            with closing(get_db()) as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                stores, suppliers = get_choices(cur)
                cur.execute("""SELECT * FROM autopost_ai.pricing_rules ORDER BY store_id NULLS LAST,
                    supplier_id NULLS LAST,min_price,id""")
                rules = cur.fetchall()
                if request.method == 'POST':
                    action = request.form.get('action')
                    if action == 'preview':
                        store_id = positive_id(request.form.get('store_id'))
                        supplier_id = positive_id(request.form['supplier_id']) if request.form.get('supplier_id') else None
                        preview = pricing.price_for(request.form['cost'], rules, store_id, supplier_id)
                    elif action == 'recalculate':
                        count, skipped = pricing.recalculate(cur, rules)
                        flash(f'Перераховано {count} позицій. Без відповідного правила або закупівельної ціни: {skipped}.', 'ok')
                        return redirect(url_for('.tiers'), code=303)
                    else:
                        pricing.save_rule(cur, request.form)
                        flash('Діапазон збережено.', 'ok')
                        return redirect(url_for('.tiers'), code=303)
        except ValueError as error:
            flash(str(error), 'error')
            return redirect(url_for('.tiers'), code=303)
        except psycopg2.IntegrityError:
            flash('Магазин або постачальник недоступний.', 'error')
            return redirect(url_for('.tiers'), code=303)
        return render_template('index.html', page='prom-store-pricing', stores=stores, suppliers=suppliers,
                               rules=rules, preview=preview, csrf=csrf)

    @bp.route('/prom/store-cards/<int:product_id>', methods=['GET', 'POST'])
    def cards(product_id):
        csrf = session.setdefault('csrf', token_hex(32))
        try:
            with closing(get_db()) as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                if request.method == 'POST':
                    cur.execute('SELECT pg_advisory_xact_lock(%s)', (product_id,))
                cur.execute('SELECT id,title,category,images,available,quantity FROM public.products WHERE id=%s',
                            (product_id,))
                product = cur.fetchone()
                if not product:
                    abort(404)
                rows = review_rows(cur, product_id)
                if request.method == 'POST':
                    if request.form.get('action') == 'retry':
                        item = positive_id(request.form.get('id'))
                        cur.execute("""UPDATE autopost_ai.prom_listings SET state='preparing',last_error=NULL,
                            next_check_at=now(),state_changed_at=now()
                            WHERE id=%s AND product_id=%s AND state='review' AND card IS NULL
                            RETURNING store_id""", (item, product_id))
                        store = cur.fetchone()
                        if not store:
                            raise ValueError('Цю чернетку вже оброблено.')
                        cur.execute('DELETE FROM autopost_ai.ai_enriched_products WHERE store_id=%s AND sku=%s',
                                    (f"prom-store:{store['store_id']}", f'catalog:{product_id}'))
                        flash('Повторну підготовку додано до черги.', 'ok')
                    elif request.form.get('action') == 'verify':
                        cur.execute("""UPDATE autopost_ai.prom_listings SET state='verifying',last_error=NULL,
                            next_check_at=now(),state_changed_at=now()
                            WHERE id=%s AND product_id=%s AND state='review' AND card IS NOT NULL""",
                            (positive_id(request.form.get('id')), product_id))
                        if not cur.rowcount:
                            raise ValueError('Стан картки змінився. Оновіть сторінку.')
                        flash('Перевірку товару в Prom.ua додано до черги.', 'ok')
                    elif request.form.get('action') == 'reopen' and request.form.get('confirm') == 'yes':
                        cur.execute("""UPDATE autopost_ai.prom_listings SET state='draft',last_error=NULL,
                            import_id=NULL,state_changed_at=now()
                            WHERE id=%s AND product_id=%s AND state='review' AND card IS NOT NULL AND remote_id IS NULL""",
                            (positive_id(request.form.get('id')), product_id))
                        if not cur.rowcount:
                            raise ValueError('Стан картки змінився. Оновіть сторінку.')
                        flash('Картку повернено до чернеток. Зовнішній ID збережено.', 'ok')
                    else:
                        queue_drafts(cur, rows, product, request.form)
                        flash('Підтверджені картки додано до черги Prom.', 'ok')
                    return redirect(url_for('.cards', product_id=product_id), code=303)
        except ValueError as error:
            flash(str(error), 'error')
            return redirect(url_for('.cards', product_id=product_id), code=303)
        for pos, row in enumerate(rows):
            photos = product['images'] or []
            row['photos'] = (row['card'] or {}).get('photos') or (jobs.ordered_photos(photos, pos) if photos else [])
        return render_template('index.html', page='prom-store-cards', product=product, listings=rows, csrf=csrf)

    app.register_blueprint(bp)
