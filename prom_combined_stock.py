"""Refresh stock for combined Prom catalogs without preparing their photos."""
from contextlib import closing
from datetime import datetime
from zoneinfo import ZoneInfo
from gzip import GzipFile, compress
from io import BytesIO
import logging
from tempfile import TemporaryFile
from urllib.parse import urlsplit
from xml.etree import ElementTree as XML

from defusedxml import ElementTree as SafeXML
from openpyxl import load_workbook

import prom_combined_feed as combined

logger = logging.getLogger(__name__)

_REFRESH_WINDOW = "date_bin(interval '4 hours', now(), timestamptz '2000-01-01 00:00:00+00')"
_FIELDS = {'vendorCode', 'name', 'name_ua', 'description', 'description_ua', 'price', 'currencyId', 'categoryId'}


def supplier_rows(file, host):
    if host == 'vladlhvr.1b.app':
        workbook = load_workbook(file, read_only=True, data_only=True)
        try:
            for row in workbook['Export Products Sheet'].iter_rows(min_row=2, values_only=True):
                identifier = row[20] or row[19]
                if identifier is not None:
                    yield str(identifier), {'+': 'true', '-': 'false'}.get(row[12]), row[26] if row[26] is not None else row[7]
        finally:
            workbook.close()
        return
    stack = []
    for event, node in SafeXML.iterparse(file, events=('start', 'end')):
        if event == 'start':
            stack.append(node)
            continue
        stack.pop()
        if not stack:
            if node.tag not in ('yml_catalog', 'shop'):
                raise ValueError('Invalid supplier catalog')
        elif stack[-1].tag in ('offers', 'items') and node.tag in ('offer', 'item'):
            yield (node.get('id'), node.get('available') or node.findtext('available'),
                   node.findtext('quantity_in_stock') or node.findtext('stock_quantity'))
            stack[-1].remove(node)


def stock_value(available, quantity):
    value = str(quantity).strip()
    count = int(value) if value.isascii() and value.isdecimal() and len(value) <= 9 else None
    if count == 0 or available == 'false':
        return 'false', '0'
    if available == 'true' or count is not None:
        return 'true', str(count) if count is not None else None
    raise ValueError('Unknown supplier stock status')


def build(sources, catalog, previous, download, *, excluded=(), store_name='System AutoPost'):
    excluded = {str(source) for source in excluded}
    offers = {}
    categories = {}
    for payload in (previous, catalog):
        if not payload:
            continue
        rows = []
        with GzipFile(fileobj=BytesIO(payload)) as xml:
            for offer in combined.offer_rows(xml, rows):
                if combined.source_number(offer.get('id')) in excluded:
                    continue
                for element in list(offer):
                    if element.tag not in _FIELDS:
                        offer.remove(element)
                description = offer.find('description')
                if description is None:
                    description = XML.SubElement(offer, 'description')
                if not (description.text or '').strip():
                    description.text = (offer.findtext('description_ua') or offer.findtext('name')
                                        or offer.findtext('name_ua'))
                offers[offer.get('id')] = offer
        categories.update((row.get('id'), row) for row in rows
                          if combined.source_number(row.get('id')) not in excluded)

    for source, url in enumerate(sources, 1):
        known = {key for key in offers if key.startswith(combined.source_prefix(source))}
        if not known:
            continue
        found = {}
        with TemporaryFile() as file:
            download(url, file)
            for identifier, available, quantity in supplier_rows(file, urlsplit(url).hostname):
                key = combined.source_prefix(source) + (identifier or '')
                if key in known:
                    found[key] = stock_value(available, quantity)
        if not found:
            raise ValueError('Supplier catalog matched none of the tracked products')
        for key in known:
            combined.stock(offers[key], *found.get(key, ('false', '0')))

    root = XML.Element('yml_catalog', date=datetime.now(ZoneInfo('Europe/Kyiv')).strftime('%Y-%m-%d %H:%M'))
    shop = XML.SubElement(root, 'shop')
    XML.SubElement(shop, 'name').text = store_name
    XML.SubElement(shop, 'company').text = store_name
    XML.SubElement(XML.SubElement(shop, 'currencies'), 'currency', id='UAH', rate='1')
    XML.SubElement(shop, 'categories').extend(categories.values())
    XML.SubElement(shop, 'offers').extend(offers.values())
    return compress(XML.tostring(root, encoding='utf-8', xml_declaration=True), compresslevel=1)


def get(get_db, token, download):
    with closing(get_db()) as conn, conn, conn.cursor() as cur:
        cur.execute(f"""SELECT feed.sources, feed.payload, stock.payload, feed.settings,
                               CASE WHEN feed.settings->'stock_refresh_hours' = '4'::jsonb
                                    THEN stock.refreshed_at >= {_REFRESH_WINDOW}
                                    ELSE stock.refreshed_at > now() - interval '10 minutes' END
                       FROM autopost_ai.prom_combined_feeds feed
                       LEFT JOIN autopost_ai.prom_combined_stock stock USING (token)
                       WHERE token=%s""", (token,))
        row = cur.fetchone()
        if row is None:
            return None
        sources, catalog, previous, settings, fresh = row
        if fresh:
            return bytes(previous)
        if catalog is None:
            raise ValueError('Combined catalog snapshot is unavailable')
        cur.execute("SELECT pg_try_advisory_xact_lock(hashtext('prom-stock:' || %s))", (token,))
        if not cur.fetchone()[0]:
            raise ValueError('Prom stock refresh is already running')
        data = build(sources, bytes(catalog), bytes(previous) if previous else None, download,
                     excluded=settings.get('excluded_sources', ()),
                     store_name=settings.get('store_name') or 'System AutoPost')
        cur.execute("""INSERT INTO autopost_ai.prom_combined_stock(token,payload,refreshed_at)
                       VALUES (%s,%s,clock_timestamp()) ON CONFLICT (token) DO UPDATE
                       SET payload=excluded.payload, refreshed_at=excluded.refreshed_at""", (token, data))
        return data


def run_due(get_db, download):
    with closing(get_db()) as conn, conn.cursor() as cur:
        cur.execute(f"""SELECT feed.token FROM autopost_ai.prom_combined_feeds feed
                        LEFT JOIN autopost_ai.prom_combined_stock stock USING (token)
                        WHERE feed.settings->'stock_refresh_hours' = '4'::jsonb
                          AND (stock.refreshed_at IS NULL OR stock.refreshed_at < {_REFRESH_WINDOW})
                        ORDER BY feed.token""")
        tokens = [row[0] for row in cur.fetchall()]
    results = []
    for token in tokens:
        try:
            get(get_db, token, download)
        except Exception as error:
            logger.warning('Scheduled Prom combined stock refresh failed: %s', type(error).__name__)
            results.append({'status': 'error'})
        else:
            results.append({'status': 'success'})
    return results
