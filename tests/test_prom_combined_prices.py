import gzip
import unittest
from xml.etree.ElementTree import fromstring

from prom_combined_feed import apply_settings, gzip_chunks


class PromCombinedPricesTest(unittest.TestCase):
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
