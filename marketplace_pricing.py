"""Pricing for supplier imports, isolated by marketplace and supplier."""
from decimal import Decimal, ROUND_CEILING
from hashlib import sha256
from html import unescape
import json
import re

from pricing import number
from prom_export import BRAND_UKRAINIAN

EPICENTR_COMMISSION = Decimal("15.00")
EPICENTR_PRESET = [
    (250, 60), (350, 70), (500, 85), (750, 125), (1000, 150), (1250, 175),
    (1500, 200), (1750, 225), (2000, 250), (2250, 275), (2500, 300),
    *((threshold, 300 + (threshold - 2500) // 250 * 25)
      for threshold in range(2750, 100001, 250)),
]

GROUPS = {
    'knitwear': ('Кофти, светри, худі, кардигани, зіп-худі', r'кофт|светр|свитер|худі|худи|кардиган|толстов|світшот|свитшот|джемпер'),
    'vest': ('Жилетки', r'жилет'),
    'winter_jacket': ('Зимові куртки та пуховики', r'пухов|(?:зимов|зимн)\w*[^,;]*куртк|куртк[^,;]*(?:зимов|зимн)'),
    'jacket': ('Куртки осінь–весна', r'куртк|демісезонн.*пальт'),
    'windbreaker': ('Вітровки', r'вітров|ветров'),
    'tee': ('Футболки', r'футболк'),
    'shoes': ('Взуття', r'взут|обув|кросів|кроссов|черевик|ботин|туфл|кеди|кеды|сандал'),
    'loafer': ('Лофери', r'лофер'),
    'joggers': ('Спортивні штани', r'джогер|джоггер|спорт\w*\s+(?:штани|штаны)|(?:штани|штаны)\s+спорт'),
    'trousers': ('Брюки', r'брюк|штани|штаны'),
    'jeans': ('Джинси', r'джинс'),
    'cap': ('Кепки', r'кепк|бейсбол'),
    'hat': ('Шапки', r'шапк'),
    'polo': ('Поло', r'\bполо\b'),
    'scarf': ('Шарфи', r'шарф'),
    'tracksuit': ('Спортивні костюми', r'спорт\w*\s+костюм|костюм\w*\s+спорт'),
    'bag': ('Сумки', r'сумк'),
    'summer': ('Літні комплекти', r'(?:літн|летн)\w*\s+(?:комплект|костюм)|комплект\w*\s+(?:літн|летн)'),
    'belt': ('Ремені', r'ремен|ремін|ремень'),
}
SPECIFIC = ('tracksuit', 'summer', 'windbreaker', 'winter_jacket', 'loafer', 'joggers', 'jeans', 'polo')
ORDER = (*SPECIFIC, *(key for key in GROUPS if key not in SPECIFIC))


def group_for(category, title):
    for key in ORDER:
        if re.search(GROUPS[key][1], str(category or ''), re.I):
            if key == 'shoes' and re.search(GROUPS['loafer'][1], str(title or ''), re.I):
                return 'loafer'
            if key == 'trousers':
                for specific in ('joggers', 'jeans'):
                    if re.search(GROUPS[specific][1], str(title or ''), re.I):
                        return specific
            if key == 'jacket':
                for specific in ('winter_jacket', 'windbreaker'):
                    if re.search(GROUPS[specific][1], str(title or ''), re.I):
                        return specific
            return key
    for key in ORDER:
        if re.search(GROUPS[key][1], str(title or ''), re.I):
            return key
    return None


def read(cur, marketplace, supplier_id):
    cur.execute("""SELECT commission,rules FROM autopost_ai.marketplace_import_pricing
        WHERE marketplace=%s AND supplier_id=%s""", (marketplace, supplier_id))
    return cur.fetchone()


def pricing_label(value):
    return ' '.join(unescape(str(value or '')).split())


PRICING_BRANDS = {
    **{name: name for name in BRAND_UKRAINIAN},
    **{name: name for name in ('balenciaga', 'bottega veneta', 'bvlgari', 'celine',
                              'chanel', 'dolce & gabbana', 'fendi', 'gucci', 'hermes',
                              'jacquemus', 'loewe', 'miu miu', 'prada', 'valentino')},
    'christian dior': 'dior', 'hermès': 'hermes', 'd&g': 'dolce & gabbana',
    'saint laurent': 'ysl', 'yves saint laurent': 'ysl', 'ysl': 'ysl',
}
BRAND_IN_TITLE = re.compile(
    r'(?<!\w)(?:' + '|'.join(re.escape(name) for name in
                              sorted(PRICING_BRANDS, key=len, reverse=True)) + r')(?!\w)', re.I)


def pricing_brand(row):
    source_title = pricing_label(row.get('title'))
    detected = BRAND_IN_TITLE.search(source_title)
    for value in (row.get('brand'), detected[0] if detected else '', (row.get('prom_ai') or {}).get('brand')):
        brand = pricing_label(value)
        if brand.casefold() not in ('', 'власне виробництво', 'собственное производство',
                                   'без бренду', 'постачальник', 'не бренд'):
            canonical = PRICING_BRANDS.get(brand.casefold(), brand.casefold())
            return canonical.upper() if canonical == 'ysl' else canonical.title()
    return ''


def catalog_rule_id(category, brand=''):
    key = json.dumps([pricing_label(category).casefold(), pricing_label(brand).casefold()])
    return sha256(key.encode()).hexdigest()


def prom_catalog_rows(cur, supplier_id):
    cur.execute("""SELECT p.category,p.brand,p.title,a.payload->>'brand' AS prepared_brand,count(*) AS total
        FROM public.products p
        LEFT JOIN autopost_ai.ai_enriched_products a
          ON a.store_id='prom-feed:' || p.supplier_id::text
         AND a.sku=COALESCE(NULLIF(btrim(p.sku),''),'catalog:' || p.id::text)
        WHERE p.supplier_id=%s AND p.currency='UAH'
          AND COALESCE(p.external_id,'') NOT LIKE 'ai-%%'
        GROUP BY p.category,p.brand,p.title,a.payload->>'brand' ORDER BY p.category,p.brand""", (supplier_id,))
    categories = {}
    for row in cur.fetchall():
        category = pricing_label(row['category']) or 'Товари'
        key = catalog_rule_id(category)
        section = categories.setdefault(key, dict(key=key, name=category, total=0, brands={}))
        section['total'] += row['total']
        brand = pricing_brand({'brand': row['brand'], 'title': row['title'],
                               'prom_ai': {'brand': row['prepared_brand']}})
        if brand:
            brand_key = catalog_rule_id(category, brand)
            entry = section['brands'].setdefault(brand_key, dict(key=brand_key, name=brand, total=0))
            entry['total'] += row['total']
    return sorted(categories.values(), key=lambda row: row['name'].casefold())


def adjusted_price(row, config):
    if not config or row.get('manual_price') is not None or row.get('screenshot'):
        return row['sale_price']
    cost = number(row.get('purchase_price') or 0)
    if not cost:
        return row['sale_price']
    rules = config['rules']
    group = row.get('pricing_group') or group_for(row.get('category'), row.get('title'))
    catalog_rules = rules.get('catalog_rules', {})
    margin = rules.get('groups', {}).get(group)
    commission = Decimal(rules.get('group_commissions', {}).get(group, config['commission']))
    if catalog_rules:
        category = pricing_label(row.get('category')) or 'Товари'
        brand = pricing_brand(row)
        for key in [catalog_rule_id(category), *([catalog_rule_id(category, brand)] if brand else [])]:
            rule = catalog_rules.get(key, {})
            margin = rule.get('margin', margin)
            commission = Decimal(rule.get('commission', commission))
    if margin is not None:
        target = cost + Decimal(margin)
    else:
        tiers = rules.get('tiers', [])
        tier = next((pct for threshold, pct in reversed(tiers)
                     if Decimal(threshold) <= cost), None)
        if tier is None:
            return row['sale_price']
        if rules.get('tier_mode') == 'fixed_net':
            target = cost + Decimal(tier)
        else:
            target = cost * (1 + Decimal(tier) / 100)
    return (target / (1 - commission / 100)).quantize(Decimal('.01'), rounding=ROUND_CEILING)


def apply(cur, marketplace, supplier_id, rows):
    config = read(cur, marketplace, supplier_id)
    if config is None and marketplace == 'epicentr':
        config = {'commission': EPICENTR_COMMISSION,
                  'rules': {'tier_mode': 'fixed_net', 'tiers': EPICENTR_PRESET}}
    for row in rows:
        row['sale_price'] = adjusted_price(row, config)
    return rows
