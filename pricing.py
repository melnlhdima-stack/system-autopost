"""Shared pricing rules for catalog and supplier imports."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

def number(value, maximum='99999999.99'):
    try:
        d = Decimal(str(value).replace(',', '.'))
        if d.is_finite() and 0 <= d <= Decimal(maximum):
            return d.quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        pass
    raise ValueError('Некоректне числове значення.')

def price_for(cost, rules, supplier_id, *, fallback=None):
    cost = number(cost)
    eligible = [r for r in rules if r['active'] and
                r['supplier_id'] in (None, supplier_id) and
                (r['min_price'] is None or cost >= r['min_price']) and
                (r['max_price'] is None or cost <= r['max_price'])]
    # Supplier-specific rules override global rules. Ambiguous tiers fail closed.
    specific = [r for r in eligible if r['supplier_id'] is not None]
    eligible = specific or eligible
    if not eligible and fallback is not None:
        return number(fallback), 'Націнка постачальника'
    if len(eligible) != 1:
        raise ValueError('Потрібне рівно одне відповідне правило ціни.')
    r = eligible[0]
    return number(cost * (1 + number(r['markup_percent'] or 0, '100000') / 100)
                  + number(r['markup_fixed'] or 0)), r['name']

