"""ROZETKA supplier feed and category mapping."""
from datetime import datetime
from html import unescape
import re
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element, SubElement, tostring
from zoneinfo import ZoneInfo
import unicodedata

from psycopg2.extras import execute_values

from prom_export import INVALID_XML
from prom_import_builder import DescriptionParser


def clean(value):
    return INVALID_XML.sub('', str(value or '')).strip()


def normalized_category(value):
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


def parse_directory(data):
    if not data or len(data) > 2_000_000:
        raise ValueError('Довідник має містити до 2 МБ.')
    try:
        lines = data.decode('utf-8-sig').splitlines()
    except UnicodeError as exc:
        raise ValueError('Збережіть довідник як TSV у кодуванні UTF-8.') from exc
    rows = {}
    for index, line in enumerate(lines):
        if not line.strip() or (index == 0 and line.strip().casefold() == 'id\tname'):
            continue
        raw_id, sep, name = line.partition('\t')
        raw_id, name = raw_id.strip(), name.strip()
        if (not sep or not re.fullmatch(r'[1-9][0-9]{0,18}', raw_id)
                or int(raw_id) >= 2**63 or not 1 <= len(name) <= 255
                or clean(name) != name or '\t' in name):
            raise ValueError(f'Некоректний запис у рядку {index + 1}. Очікується ID, табуляція, назва.')
        category_id = int(raw_id)
        if category_id in rows:
            raise ValueError(f'Дубль ID категорії в рядку {index + 1}.')
        rows[category_id] = (category_id, name, normalized_category(name))
    if not rows or len(rows) > 30_000:
        raise ValueError('Додайте від 1 до 30 000 кінцевих категорій ROZETKA.')
    return list(rows.values())


def auto_map_categories(cur, supplier_id):
    cur.execute("""SELECT DISTINCT p.category FROM public.products p
        WHERE p.supplier_id=%s AND p.external_id NOT LIKE 'ai-%%'
          AND p.category IS NOT NULL AND p.category<>''
          AND NOT EXISTS (SELECT 1 FROM autopost_ai.rozetka_categories c
                          WHERE c.supplier_id=p.supplier_id AND c.source_category=p.category)""",
        (supplier_id,))
    pending = [row['category'] for row in cur.fetchall()]
    if not pending:
        return
    cur.execute("""SELECT min(rozetka_id) AS id,min(name) AS name,normalized_name
        FROM autopost_ai.rozetka_category_directory WHERE normalized_name=ANY(%s)
        GROUP BY normalized_name HAVING count(*)=1""",
        ([normalized_category(name) for name in pending],))
    matches = {row['normalized_name']: (row['id'], row['name']) for row in cur.fetchall()}
    mappings = [(supplier_id, name, *matches[normalized_category(name)]) for name in pending
                if normalized_category(name) in matches]
    if mappings:
        execute_values(cur, """INSERT INTO autopost_ai.rozetka_categories
            (supplier_id,source_category,rozetka_id,name) VALUES %s
            ON CONFLICT (supplier_id,source_category) DO NOTHING""", mappings)


def picture_url(value):
    if not isinstance(value, str) or not value.isascii() or len(value) > 1999:
        return False
    try:
        url = urlsplit(value)
        return (url.scheme == 'https' and bool(url.hostname) and url.username is None
                and url.password is None and not any(char.isspace() for char in value))
    except ValueError:
        return False


def build_feed(rows):
    root = Element('yml_catalog', date=datetime.now(ZoneInfo('Europe/Kyiv')).strftime('%Y-%m-%d %H:%M'))
    shop = SubElement(root, 'shop')
    SubElement(SubElement(shop, 'currencies'), 'currency', id='UAH', rate='1')
    categories = SubElement(shop, 'categories')
    offers = SubElement(shop, 'offers')
    added = set()
    used_names = set()
    for row in rows:
        title = re.sub(r'[λΩ™½@^*]', '', clean(row['title']))[:255].strip()
        vendor = clean(row['brand'])
        pictures = list(dict.fromkeys(url for url in (row['images'] or []) if picture_url(url)))[:15]
        parser = DescriptionParser()
        parser.feed(clean(row['description']))
        parser.close()
        description = unescape(re.sub(r'</?(?:p|ul|li)>', ' ', parser.result())).strip()[:50000]
        attributes = row['attributes'] if isinstance(row['attributes'], dict) else {}
        params = [(clean(key), clean(value)) for key, value in attributes.items()
                  if isinstance(value, str)]
        params = [(key, value) for key, value in params if key and value and len(key) <= 500 and len(value) <= 500]
        if not all((title, vendor, pictures, description, params)):
            continue
        article = clean(row['sku'])
        if title.casefold() in used_names and article:
            title = f'{title[:max(0, 252-len(article))].rstrip()} ({article})'[:255]
        if title.casefold() in used_names:
            continue
        used_names.add(title.casefold())
        cid = str(row['category_key'])
        if cid not in added:
            SubElement(categories, 'category', id=cid, rz_id=str(row['rozetka_id'])).text = clean(row['category_name'])
            added.add(cid)
        quantity = row['stock'] or 0
        offer = SubElement(offers, 'offer', id=str(row['id']), available='true' if quantity else 'false')
        for tag, value in (
            ('price', row['sale_price']), ('currencyId', 'UAH'), ('categoryId', cid),
            *(('picture', url) for url in pictures), ('vendor', vendor),
            ('stock_quantity', quantity), ('name', title), ('name_ua', title),
            ('description', description), ('description_ua', description),
        ):
            SubElement(offer, tag).text = str(value)
        if article:
            SubElement(offer, 'article').text = article
        for key, value in params:
            SubElement(offer, 'param', name=key).text = value
    return tostring(root, encoding='utf-8', xml_declaration=True) if len(offers) else b''
