"""Build a downloadable Prom.ua YML file from catalog products."""

from datetime import datetime
from hashlib import sha256
from secrets import token_hex
import re
from xml.etree.ElementTree import Element, SubElement, tostring
from zoneinfo import ZoneInfo

from prom_listing_descriptions import expanded_description
from prom_listing_titles import brand_end, exact_title

MAX_PRODUCTS = 1000
INVALID_XML = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]')
AI_ATTRIBUTES = {'model': 'Модель', 'color': 'Колір', 'sizes': 'Розміри',
                 'season': 'Сезон', 'material': 'Матеріал'}
BRAND_UKRAINIAN = {
    "acg": "Ей-Сі-Джі",
    "adidas": "Адідас",
    "arc’teryx": "Арктерікс",
    "armani exchange": "Армані Ексчендж",
    "asics": "Асікс",
    "boss": "Босс",
    "burberry": "Барберрі",
    "coach": "Коуч",
    "corteiz": "Кортейз",
    "cp company": "Сі Пі Компані",
    "denim tears": "Денім Тірс",
    "dime": "Дайм",
    "dior": "Діор",
    "essentials": "Есеншлс",
    "goyard": "Гоярд",
    "guess": "Гесс",
    "jordan": "Джордан",
    "lacoste": "Лакост",
    "louis vuitton": "Луї Віттон",
    "moncler": "Монклер",
    "new balance": "Нью Баланс",
    "nike": "Найк",
    "off-white": "Оф-Вайт",
    "palm angels": "Палм Енджелс",
    "polo": "Поло",
    "polo ralph lauren": "Поло Ральф Лорен",
    "ralph lauren": "Ральф Лорен",
    "salomon": "Саломон",
    "sane": "Сейн",
    "stone island": "Стоун Айленд",
    "stussy": "Стуссі",
    "stüssy": "Стуссі",
    "supreme": "Супрім",
    "syna world": "Сайна Ворлд",
    "the north face": "Зе Норт Фейс",
}


def ukrainian_brand_title(title, brand, alias=None, limit=130):
    brand = (brand or '').strip()
    alias = BRAND_UKRAINIAN.get(brand.casefold(), (alias or '').strip())
    if not brand or not alias or alias.casefold() == brand.casefold():
        return title
    match = re.search(r'(?<!\w)' + re.escape(brand) + r'(?!\w)', title, re.I)
    named = title if match else f'{title}, {brand}'
    if alias.casefold() in named.casefold() and len(named) <= limit:
        return named
    if match:
        offset = match.end()
        prefix, suffix = named[:offset], named[offset:]
        prefix += f' ({alias})'
    else:
        prefix, suffix = f'{brand} ({alias}), ', title
    title = prefix + suffix
    if len(title) <= limit:
        return title
    shortened = title[:limit + 1].rsplit(' ', 1)[0].rstrip(' ,–—')
    if len(shortened) >= len(prefix.rstrip(' ,–—')):
        return shortened
    return prefix.rstrip(' ,–—')[:limit]


def build_feed(products, portal_category_id=None):
    from prom_combined_content import enrich_offer

    catalog = Element('yml_catalog', date=datetime.now(ZoneInfo('Europe/Kyiv')).strftime('%Y-%m-%d %H:%M'))
    shop = SubElement(catalog, 'shop')
    SubElement(shop, 'name').text = 'System AutoPost'
    SubElement(shop, 'company').text = 'System AutoPost'
    currencies = SubElement(shop, 'currencies')
    SubElement(currencies, 'currency', id='UAH', rate='1')
    categories = SubElement(shop, 'categories')
    offers = SubElement(shop, 'offers')
    category_ids = {}

    descriptions = []
    marker = token_hex(16)
    for product in products:
        enrichment = product.get('prom_ai')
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
        if product.get('prom_group_id'):
            offer.set('group_id', product['prom_group_id'])
        brand = enrichment['brand'] if enrichment else product['brand']
        alias = BRAND_UKRAINIAN.get((brand or '').casefold(), enrichment.get('brand_uk') if enrichment else None)
        title_ua = ukrainian_brand_title(enrichment['seo_title'] if enrichment else product['title'], brand, alias)
        title_ru = ukrainian_brand_title(enrichment.get('seo_title_ru', enrichment['seo_title'])
                                       if enrichment else product['title'], brand, alias)
        facts = tuple(value for key, value in (product.get('attributes') or {}).items()
                      if key in ('Колір', 'Матеріал', 'Сезон', 'Країна виробник', 'Розмір')
                      and (key != 'Розмір' or not product.get('prom_group_id'))
                      and isinstance(value, str) and value.strip()) if isinstance(product.get('attributes'), dict) else ()
        for tag, value in (
            ('name', exact_title(title_ru, facts, ua=False, has_photo=bool(product['images']),
                                 preserve=brand_end(title_ru, alias)) if enrichment else product['title']),
            ('name_ua', exact_title(title_ua, facts, has_photo=bool(product['images']),
                                    preserve=brand_end(title_ua, alias)) if enrichment else None),
            ('price', format(price, 'f')),
            ('currencyId', 'UAH'),
            ('categoryId', category_ids[category]),
            ('portal_category_id', portal_category_id),
            ('vendorCode', product['sku']),
            ('vendor', enrichment['brand'] if enrichment else product['brand']),
            ('keywords', enrichment.get('keywords_ru', enrichment['keywords']) if enrichment else None),
            ('keywords_ua', enrichment['keywords'] if enrichment else None),
            ('description', product['description'] if not enrichment else None),
        ):
            if value:
                SubElement(offer, tag).text = INVALID_XML.sub('', value)
        if enrichment:
            ukrainian = enrichment['description_html']
            for tag, description in (
                ('description', enrichment.get('description_html_ru', ukrainian)),
                ('description_ua', ukrainian),
            ):
                SubElement(offer, tag).text = f'{marker}:{len(descriptions)}'
                descriptions.append(expanded_description(description, (), ua=tag.endswith('_ua')))
        if quantity is not None:
            SubElement(offer, 'quantity_in_stock').text = str(quantity if available else 0)
        images = product['images']
        if isinstance(images, list):
            for url in images:
                if isinstance(url, str) and url.startswith(('https://', 'http://')):
                    SubElement(offer, 'picture').text = INVALID_XML.sub('', url)
        attributes = product['attributes']
        if enrichment:
            sources = attributes if isinstance(attributes, dict) else {}
            screenshot = (product['external_id'] or '').startswith('ai-')
            params = dict(enrichment['characteristics'])
            params.update({
                (AI_ATTRIBUTES.get(key) if screenshot else key): value.strip()
                for key, value in sources.items() if isinstance(value, str) and value.strip()
            })
            params.pop(None, None)
            size = next((value for value in (product.get('size'), sources.get('Розмір'),
                         sources.get('Розміри'), sources.get('sizes'), sources.get('size'))
                         if isinstance(value, str) and value.strip()), None)
            if size:
                for alias in ('Розміри', 'sizes', 'size'):
                    params.pop(alias, None)
                params['Розмір'] = size.strip()
            for key, value in params.items():
                label = INVALID_XML.sub('', key).strip()
                if label:
                    SubElement(offer, 'param', name=label).text = INVALID_XML.sub('', value)
        elif isinstance(attributes, dict):
            screenshot = (product['external_id'] or '').startswith('ai-')
            for key, value in attributes.items():
                label = AI_ATTRIBUTES.get(key) if screenshot else key
                label = INVALID_XML.sub('', label).strip() if label else ''
                if label and isinstance(value, str) and value.strip():
                    SubElement(offer, 'param', name=label).text = INVALID_XML.sub('', value)
        if not enrichment:
            enrich_offer(offer, category, '')
    xml = tostring(catalog, encoding='unicode', xml_declaration=False)
    if descriptions:
        # Replace only the generated description nodes. Split CDATA terminators safely.
        def cdata(match):
            value = INVALID_XML.sub('', descriptions[int(match[2])])
            return f'<{match[1]}><![CDATA[' + value.replace(']]>', ']]]]><![CDATA[>') + f']]></{match[1]}>'

        xml = re.sub(rf'<(description(?:_ua)?)>{marker}:(\d+)</\1>', cdata, xml)
    return (b'<?xml version="1.0" encoding="UTF-8"?>\n'
            b'<!DOCTYPE yml_catalog SYSTEM "shops.dtd">\n'
            + xml.encode('utf-8'))
