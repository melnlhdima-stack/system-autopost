import gzip
import unittest
from xml.etree.ElementTree import fromstring

from prom_combined_feed import apply_settings, gzip_chunks


class PromCombinedPricesTest(unittest.TestCase):
    def test_storefront_increases_final_price_and_keeps_product_identity(self):
        payload = (b'<yml_catalog><shop><name>Original</name><company>Original</company>'
                   b'<categories><category id="21">Lighting</category></categories><offers>'
                   b'<offer id="211" available="true"><vendorCode>LAMP-42</vendorCode><name>Lamp</name>'
                   b'<price>100</price><categoryId>21</categoryId><picture>https://example.org/lamp.jpg</picture>'
                   b'</offer></offers></shop></yml_catalog>')
        pricing = {'suppliers': {'2': {'margin': '10', 'commission': '19'}}}
        original = fromstring(apply_settings(payload, pricing)).find('./shop/offers/offer')
        settings = pricing | {'store_name': 'УкрТоргПром', 'retail_price_increase': '35',
                              'content_style': 'storefront', 'photo_frame': 'royal_blue'}
        new = fromstring(apply_settings(payload, settings, cover_url=lambda image, frame: f'{image}?frame={frame}'))
        row = new.find('./shop/offers/offer')
        self.assertEqual(new.findtext('./shop/name'), 'УкрТоргПром')
        self.assertEqual(new.findtext('./shop/company'), 'УкрТоргПром')
        self.assertEqual(row.attrib, original.attrib)
        self.assertEqual(row.findtext('vendorCode'), 'LAMP-42')
        self.assertEqual(row.findtext('price'), '170.81')
        self.assertNotEqual(row.findtext('name_ua'), original.findtext('name_ua'))
        self.assertIn('Артикул — LAMP-42', row.findtext('description_ua'))
        self.assertIn('lamp-42', row.findtext('keywords_ua'))
        self.assertEqual(row.findtext('picture'), 'https://example.org/lamp.jpg?frame=royal_blue')

    def test_invalid_cost_does_not_truncate_archive(self):
        prices = ('<price>100</price>', '<price />', '', '<price>NaN</price>',
                  '<price>0</price>', '<price>invalid</price>', '<price>200,50</price>')
        offers = ''.join(
            f'<offer id="1{index}" available="true"><name>Куртка Nike</name>{price}'
            '<categoryId>11</categoryId><quantity_in_stock>2</quantity_in_stock></offer>'
            for index, price in enumerate(prices, 1)
        )
        payload = (f'<yml_catalog><shop><categories><category id="11">Куртки</category></categories>'
                   f'<offers>{offers}</offers></shop></yml_catalog>').encode()
        settings = {'categories': ['11'], 'suppliers': {'1': {'margin': '10', 'commission': '19'}}}
        with self.assertLogs('prom_combined_feed', level='WARNING') as logs:
            archive = b''.join(gzip_chunks(apply_settings(payload, settings, stream=True)))
        rows = fromstring(gzip.decompress(archive)).findall('./shop/offers/offer')
        self.assertEqual([(row.get('id'), row.findtext('price')) for row in rows],
                         [('11', '135.81'), ('17', '259.88')])
        self.assertTrue(all(row.findtext('quantity_in_stock') == '2' for row in rows))
        self.assertIn('skipped 5 offers', logs.output[0])
