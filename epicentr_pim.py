"""Read Epicentr's PIM directory and map unambiguous supplier categories."""
from collections import defaultdict
from contextlib import closing
from functools import lru_cache
import os
import re
from urllib.parse import quote, urlencode

from psycopg2.extras import Json, RealDictCursor

from ai_import import request_json
from rozetka import clean, normalized_category

BASE = 'https://merchant-api.epicentrm.com.ua/v2/pim'
IDENTIFIER = re.compile(r'[A-Za-z0-9_-]{1,100}')
REQUIRED_CODES = {'brand', 'country_of_origin'}
ALIASES = {
    'brand': ['brand', 'Бренд', 'Виробник', 'Торгова марка'],
    'country_of_origin': ['Країна-виробник товару', 'Країна виробник', 'Країна-виробник', 'Страна производитель'],
    'barcodes': ['Штрихкод', 'Штрих код', 'EAN', 'GTIN'],
}


class DirectoryError(ValueError):
    """The official dictionary response is incomplete or invalid."""


def pages(token, path, **filters):
    pages_count = 1
    page = 1
    records = []
    while page <= pages_count:
        query = urlencode({'page': page, **filters})
        payload = request_json('GET', f'{BASE}/{path}?{query}', token, timeout=12)
        if (not isinstance(payload, dict) or not isinstance(payload.get('items'), list)
                or type(payload.get('pages')) is not int or not 0 <= payload['pages'] <= 600
                or (page > 1 and payload['pages'] != pages_count)
                or any(not isinstance(item, dict) for item in payload['items'])):
            raise DirectoryError('Invalid Epicentr pagination')
        pages_count = payload['pages']
        records.extend(payload['items'])
        page += 1
    return records


def titles(item):
    translations = item.get('translations')
    if not isinstance(translations, list):
        return []
    preferred = []
    alternate = []
    for item in translations:
        if not isinstance(item, dict) or not isinstance(item.get('title'), str):
            continue
        title = clean(item['title'])
        if not title or len(title) > 255:
            continue
        language = str(item.get('languageCode', '')).lower()
        values = preferred if language in ('ua', 'uk', 'ukr', 'uk-ua') else alternate
        values.append(title)
    return preferred + alternate


def unique_option_codes(items):
    options = defaultdict(set)
    for item in items:
        code = str(item.get('code', ''))
        if IDENTIFIER.fullmatch(code):
            for title in titles(item):
                options[normalized_category(title)].add(code)
    return {title: next(iter(codes)) for title, codes in options.items() if len(codes) == 1}


class Directory:
    def __init__(self, token):
        self.token = token

    def category_index(self):
        index = defaultdict(list)
        for item in pages(self.token, 'categories', **{'filter[hasChild]': 'false'}):
            code = str(item.get('code', ''))
            if (item.get('hasChild') is not False or item.get('deleted') is True
                    or not code.isascii() or not code.isdecimal()):
                continue
            for name in dict.fromkeys(normalized_category(title) for title in titles(item)):
                index[name].append(item)
        return index

    @lru_cache(maxsize=32)
    def attribute_rules(self, set_code):
        items = pages(self.token, 'attribute-sets', **{'filter[codes][]': set_code})
        matching = [item for item in items if str(item.get('code')) == set_code]
        if len(matching) != 1:
            return None
        item = matching[0]
        names = titles(item)
        attributes = item.get('attributes')
        if not names or not isinstance(attributes, list):
            return None
        rules = []
        for attribute in attributes:
            if not isinstance(attribute, dict):
                return None
            code = str(attribute.get('code', ''))
            names_for_source = titles(attribute)
            required = attribute.get('isRequired') is True or code in REQUIRED_CODES
            if not IDENTIFIER.fullmatch(code) or not names_for_source:
                if required:
                    return None
                continue
            rule = {
                'code': code, 'name': names_for_source[0], 'source': names_for_source[0],
                'sources': ALIASES.get(code, []) + names_for_source,
                'required': required,
            }
            kind = str(attribute.get('type', '')).lower().replace('_', '').replace('-', '')
            if kind in {'integer', 'float', 'decimal', 'number', 'numeric'}:
                rule['type'] = 'integer' if kind == 'integer' else 'number'
            elif code in REQUIRED_CODES or kind in {'select', 'multiselect', 'checkbox', 'boolean', 'radio'}:
                path = f'attribute-sets/{quote(set_code, safe="")}/attributes/{quote(code, safe="")}/options'
                rule['official_options'] = unique_option_codes(pages(self.token, path))
            elif kind not in {'text', 'string', 'textarea'}:
                if required:
                    return None
                continue
            rules.append(rule)
        if not REQUIRED_CODES <= {rule['code'] for rule in rules}:
            return None
        return names[0], rules


def update_categories(get_db):
    token = os.getenv('EPICENTR_API_TOKEN', '').strip()
    if not token:
        return []
    with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""SELECT DISTINCT p.supplier_id,p.category FROM public.products p
            JOIN autopost_ai.epicentr_feeds f ON f.supplier_id=p.supplier_id
            JOIN public.suppliers s ON s.id=p.supplier_id AND s.active IS TRUE
            WHERE p.category IS NOT NULL AND p.category<>''
              AND p.external_id NOT LIKE 'ai-%%'
              AND NOT EXISTS (SELECT 1 FROM autopost_ai.epicentr_categories c
                  WHERE c.supplier_id=p.supplier_id AND c.source_category=p.category)
            ORDER BY p.supplier_id,p.category""")
        groups = cur.fetchall()
    if not groups:
        return []
    directory = Directory(token)
    index = directory.category_index()
    matched = 0
    unmapped = 0
    for group in groups:
        matches = index.get(normalized_category(group['category']), [])
        if len(matches) != 1:
            unmapped += 1
            continue
        category = matches[0]
        sets = category.get('attributeSets')
        if not isinstance(sets, list) or len(sets) != 1 or not isinstance(sets[0], dict):
            unmapped += 1
            continue
        set_code = str(sets[0].get('code', ''))
        if not set_code.isascii() or not set_code.isdecimal():
            unmapped += 1
            continue
        details = directory.attribute_rules(set_code)
        if details is None:
            unmapped += 1
            continue
        set_name, rules = details
        with closing(get_db()) as conn, conn, conn.cursor() as cur:
            cur.execute("""INSERT INTO autopost_ai.epicentr_categories
                (supplier_id,source_category,category_code,category_name,
                 attribute_set_code,attribute_set_name,attributes)
                VALUES (%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (supplier_id,source_category) DO NOTHING""",
                (group['supplier_id'], group['category'], category['code'], titles(category)[0],
                 set_code, set_name, Json(rules)))
            matched += cur.rowcount
        if matched >= 8:
            break
    return [{'status': 'success', 'mapped': matched, 'unresolved_checked': unmapped}]
