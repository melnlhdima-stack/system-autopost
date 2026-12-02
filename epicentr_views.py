"""Admin workspace and tokenized Epicentr XML endpoint."""
from contextlib import closing
import json
import re
import secrets

from flask import Blueprint, Response, abort, current_app, flash, redirect, render_template, request, session, url_for
import psycopg2
from psycopg2.extras import Json, RealDictCursor

import epicentr
import marketplace_pricing
from operations import positive_id

bp = Blueprint('epicentr', __name__)


def register(app, get_db):
    @bp.route('/epicentr', methods=['GET', 'POST'])
    def workspace():
        session.setdefault('csrf', secrets.token_hex(32))
        form = request.form if request.method == 'POST' else request.args
        sid = None
        try:
            if form.get('supplier_id'):
                sid = positive_id(form['supplier_id'])
            with closing(get_db()) as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                if request.method == 'POST':
                    if sid is None:
                        raise ValueError('Оберіть постачальника.')
                    action = form.get('action')
                    if action == 'enable':
                        enable_feed(cur, sid)
                    elif action == 'map':
                        map_category(cur, sid, form)
                    else:
                        raise ValueError('Оберіть дію для фіда.')
                    flash('Налаштування Епіцентру збережено.', 'ok')
                    return redirect(url_for('.workspace', supplier_id=sid), code=303)
                cur.execute("""SELECT s.id,s.name,s.last_sync_at,s.auto_sync,f.token FROM public.suppliers s
                    LEFT JOIN autopost_ai.epicentr_feeds f ON f.supplier_id=s.id
                    WHERE s.active AND s.source_type IN ('xml','yml') AND s.feed_url IS NOT NULL
                    ORDER BY s.name,s.id""")
                suppliers = cur.fetchall()
                supplier = next((row for row in suppliers if row['id'] == sid), None)
                groups = []
                if supplier and supplier['token']:
                    groups = category_groups(cur, sid)
        except ValueError as exc:
            flash(str(exc), 'error')
            return redirect(url_for('.workspace', supplier_id=sid), code=303)
        except (psycopg2.Error, RuntimeError) as exc:
            current_app.logger.warning('Epicentr workspace failed: %s', type(exc).__name__)
            abort(503)
        return render_template('index.html', page='epicentr', suppliers=suppliers, supplier=supplier,
                               groups=groups, csrf=session['csrf'])

    @bp.get('/epicentr/feeds/<token>.xml')
    def feed(token):
        return feed_response(token, stock_only=False)

    @bp.get('/epicentr/feeds/<token>/stock.xml')
    def stock_feed(token):
        return feed_response(token, stock_only=True)

    def feed_response(token, *, stock_only):
        if not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
            abort(404)
        try:
            with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""SELECT 1 FROM autopost_ai.epicentr_feeds f
                    JOIN public.suppliers s ON s.id=f.supplier_id AND s.active WHERE f.token=%s""", (token,))
                if not cur.fetchone():
                    abort(404)
                cur.execute(epicentr.PRODUCTS + ' AND f.token=%s AND content.payload IS NOT NULL'
                            ' ORDER BY c.category_code,p.id', (token,))
                rows = cur.fetchall()
                if rows:
                    marketplace_pricing.apply(cur, 'epicentr', rows[0]['supplier_id'], rows)
            payload = epicentr.build_feed(rows, stock_only=stock_only)
        except (psycopg2.Error, RuntimeError, ValueError) as exc:
            current_app.logger.warning('Epicentr feed failed: %s', type(exc).__name__)
            abort(503)
        if not payload:
            return Response('Фід ще готується.', status=503, headers={'Retry-After': '300'})
        return Response(payload, mimetype='application/xml')

    app.register_blueprint(bp)


def enable_feed(cur, supplier_id):
    cur.execute("""UPDATE public.suppliers SET auto_sync=true
        WHERE id=%s AND active AND source_type IN ('xml','yml') AND feed_url IS NOT NULL
        RETURNING id""", (supplier_id,))
    if not cur.fetchone():
        raise ValueError('Оберіть активного постачальника з XML/YML-прайсом.')
    cur.execute("""INSERT INTO autopost_ai.epicentr_feeds (supplier_id,token)
        VALUES (%s,%s) ON CONFLICT (supplier_id) DO NOTHING""",
        (supplier_id, secrets.token_urlsafe(32)))


def map_category(cur, supplier_id, form):
    source = form.get('source_category', '')
    category_code = str(positive_id(form.get('category_code')))
    attribute_set_code = str(positive_id(form.get('attribute_set_code')))
    category_name = form.get('category_name', '').strip()
    attribute_set_name = form.get('attribute_set_name', '').strip()
    if not source or '\x00' in source or any(not 1 <= len(name) <= 255 or '\x00' in name
                                             for name in (category_name, attribute_set_name)):
        raise ValueError('Вкажіть назви категорії та набору атрибутів.')
    attributes = epicentr.parse_mappings(form.get('attributes', ''))
    cur.execute("""INSERT INTO autopost_ai.epicentr_categories
            (supplier_id,source_category,category_code,category_name,attribute_set_code,attribute_set_name,attributes)
        SELECT f.supplier_id,%s,%s,%s,%s,%s,%s FROM autopost_ai.epicentr_feeds f
        WHERE f.supplier_id=%s AND EXISTS (
            SELECT 1 FROM public.products p WHERE p.supplier_id=f.supplier_id AND p.category=%s
                AND p.external_id NOT LIKE 'ai-%%')
        ON CONFLICT (supplier_id,source_category) DO UPDATE SET
            category_code=EXCLUDED.category_code,category_name=EXCLUDED.category_name,
            attribute_set_code=EXCLUDED.attribute_set_code,attribute_set_name=EXCLUDED.attribute_set_name,
            attributes=EXCLUDED.attributes
        RETURNING supplier_id""",
        (source, category_code, category_name, attribute_set_code, attribute_set_name,
         Json(attributes), supplier_id, source))
    if not cur.fetchone():
        raise ValueError('Категорію постачальника не знайдено.')


def category_groups(cur, supplier_id):
    cur.execute("""SELECT p.category, COUNT(*) AS count, MIN(p.title) AS example,
            COUNT(content.sku) AS copy_ready, MIN(content.payload->>'title') AS example_copy, c.category_code,c.category_name,
            c.attribute_set_code,c.attribute_set_name,
            CASE WHEN NOT (c.attributes->0 ? 'sources') THEN c.attributes END AS attributes
        FROM public.products p
        LEFT JOIN autopost_ai.epicentr_categories c ON c.supplier_id=p.supplier_id AND c.source_category=p.category
        LEFT JOIN autopost_ai.ai_enriched_products content
            ON content.store_id='epicentr:' || p.supplier_id::text AND content.sku=p.id::text
        WHERE p.supplier_id=%s AND p.external_id NOT LIKE 'ai-%%'
        GROUP BY p.category,c.category_code,c.category_name,c.attribute_set_code,c.attribute_set_name,c.attributes
        ORDER BY c.category_code NULLS LAST,p.category""", (supplier_id,))
    groups = cur.fetchall()
    for group in groups:
        group['attributes_json'] = json.dumps(group['attributes'] or [], ensure_ascii=False, indent=2)
    return groups
