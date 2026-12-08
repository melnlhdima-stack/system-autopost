"""Normalize supplier-specific catalogs for the mixed Prom feed."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from io import BytesIO
from shutil import copyfileobj
from tempfile import TemporaryFile
from xml.etree import ElementTree as XML

from defusedxml import ElementTree as SafeXML
from openpyxl import load_workbook

YBOX_TIERS = (
    (100, 100), (250, 80), (500, 60), (750, 50), (1000, 37),
    (1500, 32), (2000, 29), (4000, 25), (6000, 20), (10000, 18),
)
LIMITS = {'opt-drop.com': (450, 4500), 'drop-ship.in.ua': (450, 4000)}


def price_amount(value):
    try:
        price = Decimal(str(value).strip().replace(',', '.'))
    except InvalidOperation:
        return None
    return price if price.is_finite() and price > 0 else None


def from_ybox(data, limits=None):
    root = XML.Element('yml_catalog')
    shop = XML.SubElement(root, 'shop')
    categories = XML.SubElement(shop, 'categories')
    offers = XML.SubElement(shop, 'offers')
    workbook = load_workbook(BytesIO(data), read_only=True, data_only=True)
    try:
        for row in workbook['Export Groups Sheet'].iter_rows(min_row=2, values_only=True):
            identifier, name, _, parent, *_ = row
            if identifier and name:
                attrib = {'id': str(identifier)}
                if parent:
                    attrib['parentId'] = str(parent)
                XML.SubElement(categories, 'category', attrib).text = str(name)
        for row in workbook['Export Products Sheet'].iter_rows(min_row=2, values_only=True):
            sku, title, description, _, value, currency, _, quantity = row[:8]
            if row[12] != '+' or currency != 'UAH':
                continue
            cost = price_amount(value)
            if cost is None or (limits and not limits[0] <= cost <= limits[1]):
                continue
            rate = next((rate for limit, rate in YBOX_TIERS if cost <= limit), None)
            if rate is None:
                continue
            price = (cost * (100 + rate) / 100).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
            offer = XML.SubElement(offers, 'offer', id=str(row[20] or row[19]), available='true')
            offer.set('_purchase_price', str(cost))
            if row[23]:
                offer.set('group_id', str(row[23]))
            for tag, field in (
                ('vendorCode', sku), ('name', title), ('name_ua', row[24]),
                ('description', description), ('description_ua', row[25]),
                ('price', price), ('currencyId', currency), ('categoryId', row[16]),
                ('vendor', row[14]), ('country_of_origin', row[15]),
                ('quantity_in_stock', row[26] if row[26] is not None else quantity),
            ):
                if field is not None and field != '':
                    XML.SubElement(offer, tag).text = str(field)
            for image in str(row[11] or '').split(','):
                if image.strip().startswith(('https://', 'http://')):
                    XML.SubElement(offer, 'picture').text = image.strip()
            for offset in range(27, len(row) - 2, 3):
                label, unit, value = row[offset:offset + 3]
                if label and value is not None:
                    param = XML.SubElement(offer, 'param', name=str(label))
                    if unit:
                        param.set('unit', str(unit))
                    param.text = str(value)
    finally:
        workbook.close()
    return XML.tostring(root, encoding='utf-8')


def in_range(price, limits):
    if limits is None:
        return True
    low, high = limits
    return (low is None or low <= price) and (high is None or price <= high)


def normalize(data, hostname, limits=None, category_roots=None, outside_limits=None,
              *, reserve_outside=False, destination=None):
    if hostname == 'vladlhvr.1b.app':
        payload = from_ybox(data.read() if hasattr(data, "read") else data, limits)
        if destination is None:
            return payload
        destination.write(payload)
        destination.seek(0)
        return None

    limits = limits if limits is not None else LIMITS.get(hostname)
    root = XML.Element('yml_catalog')
    shop = XML.SubElement(root, 'shop')
    categories = XML.SubElement(shop, 'categories')
    XML.SubElement(shop, 'offers')
    selected = None
    stack = []
    with TemporaryFile() as offers:
        for event, item in SafeXML.iterparse(data if hasattr(data, 'read') else BytesIO(data), events=('start', 'end')):
            if event == 'start':
                stack.append(item)
                continue
            stack.pop()
            if not stack:
                continue
            if item.tag == 'category' and stack[-1].tag == 'categories':
                categories.append(XML.Element('category', item.attrib))
                categories[-1].text = item.text
                parent = categories[-1].attrib.pop('parent_id', None)
                if parent and not categories[-1].get('parentId'):
                    categories[-1].set('parentId', parent)
                stack[-1].remove(item)
            elif item.tag == 'offer' and stack[-1].tag == 'offers':
                if selected is None and category_roots is not None:
                    selected = set(category_roots)
                    while True:
                        children = {c.get('id') for c in categories if c.get('parentId') in selected}
                        if children <= selected:
                            break
                        selected.update(children)
                outside = selected is not None and item.findtext('categoryId') not in selected
                applicable = outside_limits if outside else limits
                price = price_amount(item.findtext('price'))
                if (item.get('available') == 'true' and item.findtext('currencyId') == 'UAH'
                        and price is not None and (not outside or applicable is not None)
                        and in_range(price, applicable)):
                    quantity = item.find('stock_quantity')
                    if quantity is not None and item.find('quantity_in_stock') is None:
                        quantity.tag = 'quantity_in_stock'
                    if reserve_outside and outside:
                        item.set('_reserve', '1')
                    item.find('price').text = str(price)
                    offers.write(XML.tostring(item, encoding='utf-8'))
                stack[-1].remove(item)
        start, end = XML.tostring(root, encoding='utf-8').rsplit(b'<offers />', 1)
        offers.seek(0)
        if destination is None:
            return b''.join((start, b'<offers>', offers.read(), b'</offers>', end))
        destination.write(start + b'<offers>')
        copyfileobj(offers, destination, 256 * 1024)
        destination.write(b'</offers>' + end)
        destination.seek(0)
        return None
