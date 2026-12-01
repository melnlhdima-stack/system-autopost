from decimal import Decimal
import unittest

from prom_sales_agent import order_payload, order_quote


class SalesAgentTest(unittest.TestCase):
    def setUp(self):
        self.product = dict(remote_id=21, title='Куртка', sku='SKU-44', available=True,
                            price=Decimal('1199.00'), quantity=2, attributes={'Розмір': 'L'})
        self.details = dict(first_name='Іван', last_name='Тест', phone='0501234567',
                            city='Київ', branch='4', size='l', color='')

    def test_order_uses_catalog_price_and_master_sku(self):
        quote = order_quote(self.product, self.details)
        payload = order_payload(quote, 'site.prom.ua', 'prom-stable')
        self.assertEqual(payload['products'][0]['costPerItem'], 1199)
        self.assertEqual(payload['products'][0]['sku'], 'SKU-44')
        self.assertEqual(payload['novaposhta']['WarehouseNumber'], '4')
        self.assertEqual(payload['externalId'], 'prom-stable')

    def test_no_order_for_unknown_stock_or_mismatched_variant(self):
        for product, details in (
            (dict(self.product, available=None), self.details),
            (dict(self.product, quantity=0), self.details),
            (dict(self.product, attributes={'Розмір': 'L, XL'}), self.details),
            (self.product, dict(self.details, size='XL')),
        ):
            self.assertIsNone(order_quote(product, details))
