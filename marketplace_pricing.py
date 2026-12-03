"""Pricing for supplier imports, isolated by marketplace and supplier."""
from decimal import Decimal, ROUND_CEILING
import re

from pricing import number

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


def adjusted_price(row, config):
    if not config or row.get('manual_price') is not None or row.get('screenshot'):
        return row['sale_price']
    cost = number(row.get('purchase_price') or 0)
    if not cost:
        return row['sale_price']
    rules = config['rules']
    group = row.get('pricing_group') or group_for(row.get('category'), row.get('title'))
    margin = rules.get('groups', {}).get(group)
    commission = config['commission']
    if margin is not None:
        commission = Decimal(rules.get('group_commissions', {}).get(group, commission))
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
