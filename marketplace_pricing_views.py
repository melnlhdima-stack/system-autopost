from contextlib import closing
import secrets

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for
from psycopg2.extras import Json, RealDictCursor

from marketplace_pricing import GROUPS, read
from operations import positive_id
from pricing import number

MARKETS = {'prom':'Prom.ua', 'kasta':'Kasta', 'rozetka':'ROZETKA', 'olx':'OLX', 'epicentr':'Епіцентр'}


COMMISSION_RANGES = {'prom': (16, 19), 'rozetka': (19, 21), 'kasta': (15, 17)}
EPICENTR_PRESET = [
    (250, 60), (350, 70), (500, 85), (750, 125), (1000, 150), (1250, 175),
    (1500, 200), (1750, 225), (2000, 250), (2250, 275), (2500, 300),
    *((threshold, 300 + (threshold - 2500) // 250 * 25)
      for threshold in range(2750, 100001, 250)),
]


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
                    cur.execute("""INSERT INTO autopost_ai.marketplace_import_pricing
                        (marketplace,supplier_id,commission,rules) VALUES (%s,%s,%s,%s)
                        ON CONFLICT (marketplace,supplier_id) DO UPDATE
                        SET commission=EXCLUDED.commission,rules=EXCLUDED.rules""",
                        (marketplace, sid, commission, Json(rules)))
                    flash('Правила цін збережено.', 'ok')
                    return redirect(url_for('.workspace', marketplace=marketplace, supplier_id=sid), code=303)
                config = read(cur, marketplace, sid) if sid else None
        except ValueError as exc:
            flash(str(exc), 'error')
            return redirect(url_for('.workspace', marketplace=marketplace), code=303)
        return render_template('index.html', page='import-pricing', marketplace=marketplace,
                               markets=MARKETS, groups=GROUPS, suppliers=suppliers, sid=sid,
                               config=config, csrf=session['csrf'],
                               commission_range=COMMISSION_RANGES.get(marketplace),
                               epicentr_preset=EPICENTR_PRESET)

    app.register_blueprint(bp)
