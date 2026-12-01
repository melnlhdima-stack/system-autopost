"""Prom store price tiers. Catalog and OLX pricing are independent."""
from decimal import Decimal, ROUND_CEILING

from operations import positive_id
from pricing import number

PRIORITY = {(True, True): 0, (False, True): 1, (True, False): 2, (False, False): 3}
SOURCE_JOIN = """
    LEFT JOIN LATERAL (
        SELECT min(candidate.id) AS id FROM public.products candidate
        WHERE left(p.external_id,3)='ai-' AND p.sku <> ''
          AND candidate.supplier_id=p.supplier_id AND candidate.sku=p.sku
          AND candidate.external_id <> '' AND left(candidate.external_id,3)<>'ai-'
        HAVING count(*)=1
    ) matched ON true
    LEFT JOIN public.products stock ON stock.id=matched.id
"""


def price_for(cost, rules, store_id, supplier_id):
    cost = number(cost)
    if not cost:
        raise ValueError('Вкажіть додатну закупівельну ціну.')
    candidates = [rule for rule in rules if
                  (rule['store_id'] is None or rule['store_id'] == store_id)
                  and (rule['supplier_id'] is None or rule['supplier_id'] == supplier_id)
                  and rule['min_price'] <= cost
                  and (rule['max_price'] is None or cost <= rule['max_price'])]
    if not candidates:
        raise ValueError('Для цієї закупівельної ціни та магазину немає правила.')
    rule = min(candidates, key=lambda item: PRIORITY[item['store_id'] is not None,
                                                    item['supplier_id'] is not None])
    base = cost + rule['margin'] if rule['mode'] == 'fixed_net' else cost * (1 + rule['margin'] / 100)
    gross = (base + rule['fixed_overhead']) / (1 - rule['commission_percent'] / 100)
    return number((gross / rule['round_to']).to_integral_value(rounding=ROUND_CEILING) * rule['round_to'])


def save_rule(cur, form):
    scope = tuple(positive_id(form[key]) if form.get(key) else None for key in ('store_id', 'supplier_id'))
    smallest = number(form.get('min_price'))
    biggest = number(form['max_price']) if form.get('max_price') else None
    mode = form.get('mode')
    step = number(form.get('round_to'), '5')
    if (mode not in ('fixed_net', 'percent') or step not in (Decimal('.01'), 1, 5)
            or (biggest is not None and smallest > biggest)):
        raise ValueError('Перевірте режим, діапазон і крок округлення.')
    values = (*scope, smallest, biggest, mode, number(form.get('margin')),
              number(form.get('commission_percent'), '99.99'), number(form.get('fixed_overhead')), step)
    rule_id = positive_id(form['id']) if form.get('id') else None
    cur.execute('LOCK TABLE autopost_ai.pricing_rules IN SHARE ROW EXCLUSIVE MODE')
    cur.execute("""SELECT 1 FROM autopost_ai.pricing_rules
        WHERE store_id IS NOT DISTINCT FROM %s AND supplier_id IS NOT DISTINCT FROM %s
          AND id IS DISTINCT FROM %s AND (max_price IS NULL OR max_price >= %s)
          AND min_price <= COALESCE(%s,99999999.99)""", (*scope, rule_id, smallest, biggest))
    if cur.fetchone():
        raise ValueError('Діапазони одного правила вже перетинаються.')
    if rule_id:
        cur.execute("""UPDATE autopost_ai.pricing_rules SET
            (store_id,supplier_id,min_price,max_price,mode,margin,commission_percent,fixed_overhead,round_to)
                = (%s,%s,%s,%s,%s,%s,%s,%s,%s) WHERE id=%s""", (*values, rule_id))
        if not cur.rowcount:
            raise ValueError('Правило не знайдено.')
    else:
        cur.execute("""INSERT INTO autopost_ai.pricing_rules
            (store_id,supplier_id,min_price,max_price,mode,margin,commission_percent,fixed_overhead,round_to)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""", values)


def recalculate(cur, rules):
    cur.execute("""SELECT l.id,l.store_id,p.supplier_id,COALESCE(stock.purchase_price,p.purchase_price) AS purchase_price
        FROM autopost_ai.prom_listings l JOIN public.products p ON p.id=l.product_id
        JOIN autopost_ai.stores s ON s.id=l.store_id AND s.is_active""" + SOURCE_JOIN + """
        WHERE NOT l.manual_price AND l.state IN ('draft','published')
        ORDER BY l.id FOR UPDATE OF l""")
    count = skipped = 0
    for row in cur.fetchall():
        try:
            price = price_for(row['purchase_price'], rules, row['store_id'], row['supplier_id'])
        except ValueError:
            skipped += 1
            continue
        cur.execute("""UPDATE autopost_ai.prom_listings SET price=%s,next_check_at=now()
            WHERE id=%s""", (price, row['id']))
        count += 1
    return count, skipped
