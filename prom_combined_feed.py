"""Live Prom export from a fixed, ordered set of supplier sources."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from datetime import datetime
from decimal import Decimal, InvalidOperation

from marketplace_pricing import adjusted_price
from prom_combined_content import enrich_offer
from gzip import GzipFile, compress, decompress
from html import unescape
from io import BytesIO
from itertools import chain
from shutil import copyfileobj
from tempfile import TemporaryFile
import logging
import re
from xml.etree import ElementTree as XML
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit

from defusedxml import ElementTree as SafeXML

import prom_live_sources


MAX_SOURCES = 20
logger = logging.getLogger(__name__)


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


def offer_rows(payload, categories=None):
    stack = []
    # Only AutoPost snapshots reach this reader. External supplier XML is parsed separately.
    source = payload if hasattr(payload, 'read') else BytesIO(payload)
    if source is payload:
        source.seek(0)
    for event, node in XML.iterparse(source, events=('start', 'end')):
        if event == 'start':
            stack.append(node)
            continue
        stack.pop()
        if len(stack) != 3:
            continue
        parent = stack[-1]
        if parent.tag == 'categories' and categories is not None:
            categories.append(node)
        if parent.tag == 'offers' and node.tag == 'offer':
            yield node
        parent.remove(node)


def offer_xml(offer):
    return XML.tostring(offer, encoding='utf-8', xml_declaration=False)


def write_catalog(root, offers, *, stream=False):
    xml = XML.tostring(root, encoding='utf-8', xml_declaration=True)
    start, end = xml.rsplit(b'<offers />', 1)
    output = TemporaryFile()
    try:
        output.write(start)
        output.write(b'<offers>')
        offers.seek(0)
        copyfileobj(offers, output)
        output.write(b'</offers>')
        output.write(end)
        output.seek(0)
        if stream:
            return output
        data = output.read()
    except BaseException:
        output.close()
        raise
    output.close()
    return data


def merge(sources, previous=None, *, reserve_ids=None, normalized=False):
    with TemporaryFile() as offers:
        return merge_to_file(sources, previous, offers, reserve_ids=reserve_ids, normalized=normalized)


def merge_to_file(sources, previous, offers, *, reserve_ids=None, normalized=False, stream=False):
    now = datetime.now(ZoneInfo('Europe/Kyiv'))
    root = XML.Element('yml_catalog', date=now.strftime('%Y-%m-%d %H:%M'))
    shop = XML.SubElement(root, 'shop')
    XML.SubElement(shop, 'name').text = 'System AutoPost'
    XML.SubElement(shop, 'company').text = 'System AutoPost'
    currencies = XML.SubElement(shop, 'currencies')
    XML.SubElement(currencies, 'currency', id='UAH', rate='1')
    categories = XML.SubElement(shop, 'categories')
    XML.SubElement(shop, 'offers')
    category_ids = set()
    offer_ids = set()
    for source, data in enumerate(sources, 1):
        if data is None:
            continue
        if normalized:
            category_rows = []
            entries = offer_rows(data, category_rows)
            first = next(entries, None)
            offer_list = chain((first,), entries) if first is not None else ()
            easy_drop = False
        else:
            catalog = SafeXML.fromstring(data)
            easy_drop = catalog.tag == 'shop'
            source_shop = catalog if easy_drop else catalog.find('shop')
            category_list = source_shop.find('catalog' if easy_drop else 'categories') if source_shop is not None else None
            offers_element = source_shop.find('items' if easy_drop else 'offers') if source_shop is not None else None
            if category_list is None or offers_element is None:
                raise ValueError('Invalid supplier catalog')
            category_rows = category_list.findall('category')
            offer_list = offers_element.findall('item' if easy_drop else 'offer')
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
        for offer in offer_list:
            if offer.attrib.pop('_reserve', None) is not None and (source, offer.get('id')) not in (reserve_ids or ()):
                continue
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
            offers.write(offer_xml(offer))
    if previous:
        previous_categories = []
        for offer in offer_rows(previous, previous_categories):
            if offer.get('id') not in offer_ids:
                stock(offer, 'false', '0')
                offers.write(offer_xml(offer))
        for category in previous_categories:
            if category.get('id') not in category_ids:
                categories.append(category)
    return write_catalog(root, offers, stream=stream)


def select_reserve(feeds, target):
    primary = 0
    reserve = []
    for source, feed in enumerate(feeds, 1):
        if feed is None:
            continue
        for offer in offer_rows(feed):
            identifier = offer.get('id')
            if offer.get('_reserve'):
                reserve.append((source, identifier))
            else:
                primary += 1
    reserve.sort(key=lambda entry: (entry[0], int(entry[1])))
    return set(reserve[:max(0, target - primary)])


def unpack_snapshot(payload):
    if payload is None:
        return None
    data = bytes(payload)
    return decompress(data) if data.startswith(b'\x1f\x8b') else data


def read_feed(get_db, download, token, *, stream=False, download_to_file=None, cover_url=None):
    with closing(get_db()) as conn, conn, conn.cursor() as cur:
        cur.execute("""SELECT sources, payload, refreshed_at > now() - interval '2 minutes', settings
                       FROM autopost_ai.prom_combined_feeds WHERE token=%s FOR UPDATE""", (token,))
        row = cur.fetchone()
        if row is None:
            return None
        sources, snapshot, fresh, settings = row
        mixed = settings.get('mixed_catalog')
        excluded = set(settings.get('excluded_sources', ()))
        if snapshot is not None and fresh:
            if mixed:
                return apply_compressed_snapshot(bytes(snapshot), settings, stream=stream, cover_url=cover_url)
            return apply_settings(unpack_snapshot(snapshot), settings, stream=stream, cover_url=cover_url)
        if mixed:
            with ExitStack() as stack:
                feeds = []
                for number, url in enumerate(sources, 1):
                    if number in excluded:
                        feeds.append(None)
                        continue
                    hostname = urlsplit(url).hostname
                    rule = settings.get('source_selection', {}).get(hostname, {})
                    normalized = stack.enter_context(TemporaryFile())
                    with TemporaryFile() as source:
                        if download_to_file is None:
                            source.write(download(url))
                            source.seek(0)
                        else:
                            download_to_file(url, source)
                        prom_live_sources.normalize(
                            source, hostname, rule.get('purchase_price_range'), rule.get('category_roots'),
                            rule.get('outside_category_price_range'),
                            reserve_outside=bool(settings.get('stock_target') and rule.get('reserve_outside')),
                            destination=normalized)
                    feeds.append(normalized)
                reserve_ids = select_reserve(feeds, settings['stock_target']) if settings.get('stock_target') else None
                offers = stack.enter_context(TemporaryFile())
                merged = stack.enter_context(merge_to_file(
                    feeds, None, offers, reserve_ids=reserve_ids, normalized=True, stream=True))
                packed = BytesIO()
                with GzipFile(fileobj=packed, mode='wb', compresslevel=1) as zipped:
                    copyfileobj(merged, zipped, 256 * 1024)
                compressed = packed.getvalue()
        else:
            with ThreadPoolExecutor(max_workers=min(MAX_SOURCES, len(sources))) as pool:
                feeds = list(pool.map(
                    lambda source: None if source[0] in excluded else download(source[1]),
                    enumerate(sources, 1)))
            payload = merge(feeds, unpack_snapshot(snapshot))
            compressed = compress(payload, compresslevel=1)
        cur.execute("""UPDATE autopost_ai.prom_combined_feeds SET payload=%s, refreshed_at=clock_timestamp()
                       WHERE token=%s""", (compressed, token))
    if mixed:
        return apply_compressed_snapshot(compressed, settings, stream=stream, cover_url=cover_url)
    return apply_settings(payload, settings, stream=stream, cover_url=cover_url)


def apply_compressed_snapshot(payload, settings, *, stream, cover_url=None):
    def chunks():
        with GzipFile(fileobj=BytesIO(payload)) as source:
            yield from iter_listing_xml(source, settings, cover_url=cover_url)

    return chunks() if stream else b''.join(chunks())


def category_rows(payload):
    categories = []
    counts = Counter(offer.findtext('categoryId') for offer in offer_rows(payload, categories)
                     if offer.get('available') == 'true')
    return sorted(
        ((identifier, category.text or identifier, counts[identifier])
         for category in categories for identifier in (category.get('id'),)),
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


def apply_settings(payload, settings, *, stream=False, cover_url=None):
    chunks = iter_listing_xml(payload, settings, cover_url=cover_url)
    return chunks if stream else b''.join(chunks)


SUMMER = re.compile(r'\b(?:літо|літн\w*|л[её]то|летн\w*|summer)\b', re.IGNORECASE)
COOL_SEASON = re.compile(
    r'\b(?:весн\w*|веснян\w*|осін\w*|осен\w*|зим\w*|дем[іи]ж?сезон\w*|'
    r'winter|autumn|spring|demi[ -]?season)\b', re.IGNORECASE)
SEASON_FIELD = re.compile(r'сезон|season', re.IGNORECASE)


def is_cool_season(offer, categories):
    labels = [offer.findtext('name_ua') or '', offer.findtext('name') or '']
    identifier = offer.findtext('categoryId')
    seen = set()
    while identifier in categories and identifier not in seen:
        seen.add(identifier)
        category = categories[identifier]
        labels.append(category.text or '')
        identifier = category.get('parentId')
    labels.extend(p.text or '' for p in offer.findall('param') if SEASON_FIELD.search(p.get('name', '')))
    evidence = ' '.join(labels)
    return bool(COOL_SEASON.search(evidence) and not SUMMER.search(evidence))


def iter_listing_xml(payload, settings, *, cover_url=None):
    selected = set(settings.get('categories', ()))
    filter_categories = 'categories' in settings
    excluded = {str(source) for source in settings.get('excluded_sources', ())}
    if hasattr(payload, 'read'):
        prefix = bytearray()
        while b'<offers>' not in prefix:
            chunk = payload.read(65536)
            if not chunk:
                raise ValueError('Missing offers section in snapshot')
            prefix.extend(chunk)
        start = bytes(prefix.split(b'<offers>', 1)[0])
    else:
        start = payload.split(b'<offers>', 1)[0]
    root = SafeXML.fromstring(start + b'<offers /></shop></yml_catalog>')
    if store_name := settings.get('store_name'):
        shop = root.find('shop')
        for index, tag in enumerate(('name', 'company')):
            node = shop.find(tag)
            if node is None:
                node = XML.Element(tag)
                shop.insert(index, node)
            node.text = store_name
    categories = root.find('./shop/categories')
    by_id = {category.get('id'): category for category in categories}
    if excluded:
        for category in list(categories):
            if source_number(category.get('id')) in excluded:
                categories.remove(category)
    if filter_categories:
        required = set(selected)
        for identifier in selected:
            while identifier in by_id:
                identifier = by_id[identifier].get('parentId')
                if identifier is None or identifier in required:
                    break
                required.add(identifier)
        for category in list(categories):
            if category.get('id') not in required:
                categories.remove(category)

    header, footer = XML.tostring(root, encoding='utf-8', xml_declaration=True).rsplit(b'<offers />', 1)
    yield header + b'<offers>'
    chunk = bytearray()
    frame = settings.get('photo_frame', 'off')
    price_increase = Decimal(settings.get('retail_price_increase', '0'))
    if not price_increase.is_finite() or price_increase < 0:
        raise ValueError('Invalid retail price increase')
    content_style = settings.get('content_style')
    missing_cover_urls = settings.get('missing_cover_urls', {})
    skipped_prices = 0
    season_filter = settings.get('cool_seasons_only')
    limit = settings.get('offer_limit')
    exported = 0
    for offer in offer_rows(payload):
        if limit is not None and exported >= limit:
            break
        identifier = offer.findtext('categoryId')
        if excluded and source_number(offer.get('id')) in excluded:
            continue
        if settings.get('mixed_catalog') and offer.get('available') != 'true':
            continue
        if filter_categories and identifier not in selected:
            continue
        if season_filter and (offer.get('available') != 'true' or not is_cool_season(offer, by_id)):
            continue
        price = offer.find('price')
        try:
            cost = Decimal((price.text or '').strip().replace(',', '.')) if price is not None else None
            if cost is None or not cost.is_finite() or cost <= 0:
                skipped_prices += 1
                continue
            source = source_number(identifier)
            pricing = settings.get('net_profit_tiers', {}).get(source, {})
            rule = pricing | settings.get('suppliers', {}).get(source, {}) | settings.get('rules', {}).get(identifier, {})
            tiers = [('0', rule['margin'])] if 'margin' in rule else rule.get('tiers')
            if tiers:
                config = {'commission': rule.get('commission', '0'),
                          'rules': {'tier_mode': 'fixed_net', 'tiers': tiers}}
                purchase = Decimal(offer.attrib.pop('_purchase_price', str(cost))) if pricing else cost
                price.text = str(adjusted_price({'purchase_price': purchase, 'sale_price': cost}, config))
            if price_increase:
                retail = Decimal(price.text) if tiers else cost
                price.text = format(retail + price_increase, '.2f')
            offer.attrib.pop('_purchase_price', None)
        except InvalidOperation:
            skipped_prices += 1
            continue
        category = by_id.get(identifier)
        parent = by_id.get(category.get('parentId')) if category is not None else None
        enrich_offer(offer, (category.text or '') if category is not None else '',
                     (parent.text or '') if parent is not None else '',
                     seller_style=content_style == 'seller', alternate=content_style == 'alternate',
                     storefront=content_style == 'storefront')
        pictures = offer.findall('picture')
        fallback = missing_cover_urls.get(offer.get('id'))
        if fallback and not any((picture.text or '').strip() for picture in pictures):
            for picture in pictures:
                offer.remove(picture)
            picture = XML.SubElement(offer, 'picture')
            picture.text = fallback
            pictures = [picture]
        if cover_url and frame != 'off':
            if settings.get('frame_all_photos') is not True:
                pictures = pictures[:1]
            for picture in pictures:
                if picture.text and picture.text.strip():
                    picture.text = cover_url(picture.text.strip(), frame)
        chunk.extend(offer_xml(offer))
        exported += 1
        if len(chunk) >= 256 * 1024:
            yield bytes(chunk)
            chunk.clear()
    if chunk:
        yield bytes(chunk)
    if skipped_prices:
        logger.warning('Prom combined feed skipped %s offers with invalid prices', skipped_prices)
    yield b'</offers>' + footer


def gzip_chunks(chunks, *, level=1):
    from zlib import compressobj

    compressor = compressobj(level=level, wbits=31)
    for chunk in chunks:
        data = compressor.compress(chunk)
        if data:
            yield data
    yield compressor.flush()
