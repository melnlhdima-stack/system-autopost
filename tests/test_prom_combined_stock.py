import gzip
import unittest
from xml.etree.ElementTree import fromstring

from prom_combined_feed import apply_settings
from prom_combined_stock import build


def catalog(offers):
    return (
        f'<yml_catalog><shop><categories><category id="11">Ybox</category>'
        f'<category id="21">Source 2</category></categories><offers>{offers}</offers></shop></yml_catalog>'
    ).encode()


def offer(identifier, category, available='true'):
    return (
        f'<offer id="{identifier}" available="{available}"><name>Товар</name><price>100</price>'
        f'<categoryId>{category}</categoryId><quantity_in_stock>1</quantity_in_stock></offer>'
    )


class PromCombinedStockTest(unittest.TestCase):
    def test_excludes_source_without_changing_ids_and_marks_missing(self):
        old = gzip.compress(catalog(offer('11', '11') + offer('21', '21') + offer('22', '21')))
        requested = []

        def download(url, destination):
            requested.append(url)
            destination.write(b'<shop><items><item id="1" available="true"/></items></shop>')
            destination.seek(0)

        out = build(['https://ybox.invalid', 'https://source.invalid'], old, old, download,
                    excluded=[1], store_name='УкрТоргПром')
        root = fromstring(gzip.decompress(out))
        self.assertEqual(root.findtext('./shop/name'), 'УкрТоргПром')
        rows = root.findall('./shop/offers/offer')
        self.assertEqual(requested, ['https://source.invalid'])
        self.assertEqual([(row.get('id'), row.get('available'), row.findtext('quantity_in_stock'))
                          for row in rows], [('21', 'true', None), ('22', 'false', '0')])
        self.assertEqual([row.get('id') for row in root.findall('./shop/categories/category')], ['21'])

    def test_catalog_export_filters_cards_from_excluded_source(self):
        data = catalog(offer('11', '11') + offer('21', '21'))
        root = fromstring(apply_settings(data, {'excluded_sources': [1]}))
        self.assertEqual([row.get('id') for row in root.findall('./shop/offers/offer')], ['21'])
