from contextlib import closing
import secrets

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for
from psycopg2.extras import Json, RealDictCursor

from marketplace_pricing import EPICENTR_COMMISSION, EPICENTR_PRESET, GROUPS, prom_catalog_rows, read
from operations import positive_id
from pricing import number

MARKETS = {'prom':'Prom.ua', 'kasta':'Kasta', 'rozetka':'ROZETKA', 'olx':'OLX', 'telegram':'Telegram', 'epicentr':'Епіцентр'}


COMMISSION_RANGES = {'prom': (16, 19), 'rozetka': (19, 21), 'kasta': (15, 17)}

def read_catalog_rules(form, categories, existing):
    rules = dict(existing)
    for category in categories:
        for row in (category, *category['brands'].values()):
            key = row['key']
            commission_field = f'catalog_commission_{key}'
            margin_field = f'catalog_margin_{key}'
            if commission_field not in form and margin_field not in form:
                continue
            values = {}
            commission = form.get(commission_field, '').strip()
            margin = form.get(margin_field, '').strip()
            if commission:
                values['commission'] = str(number(commission, '99.99'))
            if margin:
                values['margin'] = str(number(margin))
            if values:
                rules[key] = values
            else:
                rules.pop(key, None)
    return rules

def register(app, get_db):
    bp = Blueprint('import_pricing', __name__)

    @bp.route('/import-pricing/<marketplace>', methods=['GET', 'POST'])
    def workspace(marketplace):
        if marketplace not in MARKETS:
            abort(404)
        session.setdefault('csrf', secrets.token_hex(32))
        try:
            sid = positive_id(request.values['supplier_id']) if request.values.get('supplier_id') else None
            with closing(get_db()) as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute('SELECT id,name FROM public.suppliers ORDER BY name,id')
                suppliers = cur.fetchall()
                if sid is not None and not any(row['id'] == sid for row in suppliers):
                    abort(404)
                catalog_categories = prom_catalog_rows(cur, sid) if marketplace == 'prom' and sid else []
                config = read(cur, marketplace, sid) if sid else None
                if request.method == 'POST':
                    if sid is None:
                        raise ValueError('Оберіть постачальника.')
                    commission = number(request.form.get('commission'), '99.99')
                    rules = {'groups': {}, 'tiers': []}
                    if marketplace == 'epicentr':
                        mode = request.form.get('tier_mode')
                        if mode not in ('fixed_net', 'percent'):
                            raise ValueError('Оберіть одиницю націнки.')
                        rules['tier_mode'] = mode
                        tiers = {}
                        for line in request.form.get('tiers', '').splitlines():
                            if not line.strip():
                                continue
                            lower, separator, markup = line.partition(':')
                            if not separator:
                                raise ValueError('Формат рядка: від суми : націнка.')
                            threshold = number(lower.strip(), '100000')
                            if threshold in tiers:
                                raise ValueError('Межі діапазонів мають бути унікальними.')
                            tiers[threshold] = number(markup.strip(), '100000')
                        rules['tiers'] = [[str(lower), str(tiers[lower])] for lower in sorted(tiers)]
                    else:
                        rules['group_commissions'] = {
                            key: str(number(request.form[f'commission_{key}'], '99.99'))
                            for key in GROUPS if request.form.get(f'commission_{key}', '').strip()
                        }
                        rules['groups'] = {
                            key: str(number(request.form[key]))
                            for key in GROUPS if request.form.get(key, '').strip()
                        }
                        if marketplace == 'prom':
                            existing = config['rules'].get('catalog_rules', {}) if config else {}
                            rules['catalog_rules'] = read_catalog_rules(request.form, catalog_categories, existing)
                    cur.execute("""INSERT INTO autopost_ai.marketplace_import_pricing
                        (marketplace,supplier_id,commission,rules) VALUES (%s,%s,%s,%s)
                        ON CONFLICT (marketplace,supplier_id) DO UPDATE
                        SET commission=EXCLUDED.commission,rules=EXCLUDED.rules""",
                        (marketplace, sid, commission, Json(rules)))
                    flash('Правила цін збережено.', 'ok')
                    return redirect(url_for('.workspace', marketplace=marketplace, supplier_id=sid), code=303)
        except ValueError as exc:
            flash(str(exc), 'error')
            return redirect(url_for('.workspace', marketplace=marketplace), code=303)
        return render_template('index.html', page='import-pricing', marketplace=marketplace,
                               markets=MARKETS, groups=GROUPS, suppliers=suppliers, sid=sid,
                               config=config, csrf=session['csrf'],
                               catalog_categories=catalog_categories,
                               commission_range=COMMISSION_RANGES.get(marketplace),
                               epicentr_preset=EPICENTR_PRESET, epicentr_commission=EPICENTR_COMMISSION)

    app.register_blueprint(bp)
