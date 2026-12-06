"""Live Prom export from a fixed, ordered set of supplier sources."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from decimal import Decimal, InvalidOperation

from marketplace_pricing import adjusted_price
from gzip import compress, decompress
from html import unescape
import re
from xml.etree import ElementTree as XML
from zoneinfo import ZoneInfo

from defusedxml import ElementTree as SafeXML


MAX_SOURCES = 20


def source_prefix(source):
    return str(source) if source <= 4 else f'9{source:02}'


def source_number(identifier):
    return identifier[1:3].lstrip('0') if identifier.startswith('9') else identifier[0]


def namespaced_id(source, value):
    if not re.fullmatch(r'[0-9]{1,16}', value or ''):
        raise ValueError('Invalid supplier identifier')
    return f'{source_prefix(source)}{value}'


def stock(offer, available, quantity):
    offer.set('available', available)
    for tag, value in (('available', available), ('quantity_in_stock', quantity)):
        node = offer.find(tag)
        if value is not None:
            if node is None:
                node = XML.SubElement(offer, tag)
            node.text = value


def serialize(root):
    xml = XML.tostring(root, encoding='unicode')
    return ('<?xml version="1.0" encoding="utf-8"?>\n' + xml).encode('utf-8')


def merge(sources, previous=None):
    now = datetime.now(ZoneInfo('Europe/Kyiv'))
    root = XML.Element('yml_catalog', date=now.strftime('%Y-%m-%d %H:%M'))
    shop = XML.SubElement(root, 'shop')
    XML.SubElement(shop, 'name').text = 'System AutoPost'
    XML.SubElement(shop, 'company').text = 'System AutoPost'
    currencies = XML.SubElement(shop, 'currencies')
    XML.SubElement(currencies, 'currency', id='UAH', rate='1')
    categories = XML.SubElement(shop, 'categories')
    offers = XML.SubElement(shop, 'offers')
    category_ids = set()
    offer_ids = set()
    for source, data in enumerate(sources, 1):
        catalog = SafeXML.fromstring(data)
        easy_drop = catalog.tag == 'shop'
        source_shop = catalog if easy_drop else catalog.find('shop')
        category_list = source_shop.find('catalog' if easy_drop else 'categories') if source_shop is not None else None
        offer_list = source_shop.find('items' if easy_drop else 'offers') if source_shop is not None else None
        if category_list is None or offer_list is None:
            raise ValueError('Invalid supplier catalog')
        category_rows = category_list.findall('category')
        source_ids = {row.get('id') for row in category_rows}
        if len(source_ids) != len(category_rows):
            raise ValueError('Duplicate supplier category')
        for category in category_rows:
            identifier = namespaced_id(source, category.get('id'))
            parent = category.attrib.pop('parentId', None)
            if parent in source_ids:
                category.set('parentId', namespaced_id(source, parent))
            category.set('id', identifier)
            category.text = unescape(category.text or '')
            categories.append(category)
            category_ids.add(identifier)
        for offer in offer_list.findall('item' if easy_drop else 'offer'):
            identifier = namespaced_id(source, offer.get('id'))
            if identifier in offer_ids:
                raise ValueError('Duplicate supplier offer')
            offer_ids.add(identifier)
            offer.tag = 'offer'
            offer.set('id', identifier)
            if offer.get('group_id'):
                offer.set('group_id', namespaced_id(source, offer.get('group_id')))
            category = offer.find('categoryId')
            if category is None:
                category = XML.SubElement(offer, 'categoryId')
            raw_category = (category.text or '').strip()
            if not raw_category:
                raw_category = '0'
                fallback_id = namespaced_id(source, raw_category)
                if fallback_id not in category_ids:
                    XML.SubElement(categories, 'category', id=fallback_id).text = 'Без категорії'
                    category_ids.add(fallback_id)
            category.text = namespaced_id(source, raw_category)
            if category.text not in category_ids:
                raise ValueError('Unknown offer category')
            if easy_drop:
                price = offer.find('priceuah')
                if price is None:
                    raise ValueError('Missing offer price')
                price.tag = 'price'
                for picture in offer.findall('image'):
                    picture.tag = 'picture'
            if offer.find('currencyId') is None:
                XML.SubElement(offer, 'currencyId').text = 'UAH'
            code = offer.find('vendorCode')
            if code is None:
                code = XML.SubElement(offer, 'vendorCode')
            code.text = f'{source}-{code.text or identifier[len(source_prefix(source)):]}'
            quantity = offer.findtext('quantity_in_stock')
            available = offer.get('available') or offer.findtext('available')
            if quantity is not None and (int(quantity) < 0 or available == 'false'):
                if int(quantity) < 0:
                    raise ValueError('Invalid stock quantity')
                quantity = '0'
            if quantity == '0':
                available = 'false'
            elif available is None and quantity is not None:
                available = 'true'
            if available not in ('true', 'false'):
                raise ValueError('Invalid offer availability')
            stock(offer, available, quantity)
            offers.append(offer)
    if previous:
        old = SafeXML.fromstring(previous)
        for category in old.findall('./shop/categories/category'):
            if category.get('id') not in category_ids:
                categories.append(category)
        for offer in old.findall('./shop/offers/offer'):
            if offer.get('id') not in offer_ids:
                stock(offer, 'false', '0')
                offers.append(offer)
    return serialize(root)


def unpack_snapshot(payload):
    if payload is None:
        return None
    data = bytes(payload)
    return decompress(data) if data.startswith(b'\x1f\x8b') else data


def read_feed(get_db, download, token):
    with closing(get_db()) as conn, conn, conn.cursor() as cur:
        cur.execute("""SELECT sources, payload, refreshed_at > now() - interval '2 minutes', settings
                       FROM autopost_ai.prom_combined_feeds WHERE token=%s FOR UPDATE""", (token,))
        row = cur.fetchone()
        if row is None:
            return None
        sources, snapshot, fresh, settings = row
        payload = unpack_snapshot(snapshot)
        if payload is not None and fresh:
            return apply_settings(payload, settings)
        with ThreadPoolExecutor(max_workers=min(MAX_SOURCES, len(sources))) as pool:
            feeds = list(pool.map(download, sources))
        payload = merge(feeds, payload)
        cur.execute("""UPDATE autopost_ai.prom_combined_feeds SET payload=%s, refreshed_at=clock_timestamp()
                       WHERE token=%s""", (compress(payload, compresslevel=1), token))
        return apply_settings(payload, settings)

def category_rows(payload):
    root = SafeXML.fromstring(payload)
    counts = Counter(offer.findtext('categoryId') for offer in root.findall('./shop/offers/offer')
                     if offer.get('available') == 'true')
    categories = {node.get('id'): node for node in root.findall('./shop/categories/category')}
    return sorted(
        ((identifier, category.text or identifier, counts[identifier])
         for identifier, category in categories.items()),
        key=lambda row: (int(source_number(row[0])), row[1].casefold()),
    )


def read_settings(form, category_ids, supplier_count):
    selected = set(form.getlist('categories'))
    if not selected or not selected <= category_ids:
        raise ValueError('Виберіть щонайменше одну категорію зі списку.')

    def amount(raw, limit):
        if not raw.strip():
            return None
        try:
            value = Decimal(raw.strip().replace(',', '.'))
            if value.is_finite() and 0 <= value <= limit and value == value.quantize(Decimal('.01')):
                return str(value.quantize(Decimal('.01')))
        except InvalidOperation:
            pass
        raise ValueError('Перевірте комісії та суми прибутку. Дозволено до двох знаків після коми.')

    def rule(key):
        return {field: value for field, limit in (('commission', Decimal('99.99')), ('margin', 1000000))
                if (value := amount(form.get(f'{field}_{key}', ''), limit)) is not None}

    return {
        'categories': sorted(selected),
        'suppliers': {source: rule(source) for source in map(str, range(1, supplier_count + 1))},
        'rules': {identifier: values for identifier in selected if (values := rule(identifier))},
    }


def apply_settings(payload, settings):
    if not settings:
        return payload
    root = SafeXML.fromstring(payload)
    offers = root.find('./shop/offers')
    selected = set(settings['categories'])
    for offer in list(offers):
        identifier = offer.findtext('categoryId')
        if identifier not in selected:
            offers.remove(offer)
            continue
        rule = settings['suppliers'].get(source_number(identifier), {}) | settings['rules'].get(identifier, {})
        if 'margin' in rule:
            price = offer.find('price')
            cost = Decimal(price.text.replace(',', '.'))
            config = {'commission': rule.get('commission', '0'),
                      'rules': {'tier_mode': 'fixed_net', 'tiers': [('0', rule['margin'])]}}
            price.text = str(adjusted_price({'purchase_price': cost, 'sale_price': cost}, config))
    categories = root.find('./shop/categories')
    by_id = {category.get('id'): category for category in categories}
    required = set(selected)
    for identifier in selected:
        while identifier in by_id:
            identifier = by_id[identifier].get('parentId')
            if identifier is None or identifier in required:
                break
            required.add(identifier)
    for identifier, category in by_id.items():
        if identifier not in required:
            categories.remove(category)
    return serialize(root)
