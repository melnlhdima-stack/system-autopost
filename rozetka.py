"""ROZETKA supplier feed and category mapping."""
from datetime import datetime
from html import unescape
import re
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element, SubElement, tostring
from zoneinfo import ZoneInfo

from prom_export import INVALID_XML
from prom_import_builder import DescriptionParser


def clean(value):
    return INVALID_XML.sub('', str(value or '')).strip()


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
