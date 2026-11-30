"""Build a downloadable Prom.ua YML file from catalog products."""

from datetime import datetime
from hashlib import sha256
import re
from xml.etree.ElementTree import Element, SubElement, tostring
from zoneinfo import ZoneInfo

MAX_PRODUCTS = 1000
INVALID_XML = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]')
AI_ATTRIBUTES = {'model': 'Модель', 'color': 'Колір', 'sizes': 'Розміри',
                 'season': 'Сезон', 'material': 'Матеріал'}


def build_feed(products, portal_category_id=None):
    catalog = Element('yml_catalog', date=datetime.now(ZoneInfo('Europe/Kyiv')).strftime('%Y-%m-%d %H:%M'))
    shop = SubElement(catalog, 'shop')
    SubElement(shop, 'name').text = 'System AutoPost'
    SubElement(shop, 'company').text = 'System AutoPost'
    currencies = SubElement(shop, 'currencies')
    SubElement(currencies, 'currency', id='UAH', rate='1')
    categories = SubElement(shop, 'categories')
    offers = SubElement(shop, 'offers')
    category_ids = {}

    for product in products:
        price = product['sale_price']
        if product['currency'] != 'UAH' or price is None or not price.is_finite() or price <= 0:
            raise ValueError(f"Товар №{product['id']} потребує додатної ціни в UAH.")
        category = INVALID_XML.sub('', product['category'] or '').strip() or 'Товари'
        if category not in category_ids:
            category_id = int.from_bytes(sha256(category.encode()).digest()[:6], 'big') + 1
            category_ids[category] = str(category_id)
            SubElement(categories, 'category', id=str(category_id)).text = category
        quantity = product['quantity']
        available = product['available'] is True and quantity != 0
        offer = SubElement(offers, 'offer', id=str(product['id']), available=str(available).lower())
        for tag, value in (
            ('name', product['title']),
            ('price', format(price, 'f')),
            ('currencyId', 'UAH'),
            ('categoryId', category_ids[category]),
            ('portal_category_id', portal_category_id),
            ('vendorCode', product['sku']),
            ('vendor', product['brand']),
            ('description', product['description']),
        ):
            if value:
                SubElement(offer, tag).text = INVALID_XML.sub('', value)
        if quantity is not None:
            SubElement(offer, 'quantity_in_stock').text = str(quantity if available else 0)
        images = product['images']
        if isinstance(images, list):
            for url in images:
                if isinstance(url, str) and url.startswith(('https://', 'http://')):
                    SubElement(offer, 'picture').text = INVALID_XML.sub('', url)
        attributes = product['attributes']
        if isinstance(attributes, dict):
            screenshot = (product['external_id'] or '').startswith('ai-')
            for key, value in attributes.items():
                label = AI_ATTRIBUTES.get(key) if screenshot else key
                label = INVALID_XML.sub('', label).strip() if label else ''
                if label and isinstance(value, str) and value.strip():
                    SubElement(offer, 'param', name=label).text = INVALID_XML.sub('', value)
    return (b'<?xml version="1.0" encoding="UTF-8"?>\n'
            b'<!DOCTYPE yml_catalog SYSTEM "shops.dtd">\n'
            + tostring(catalog, encoding='utf-8', xml_declaration=False))
