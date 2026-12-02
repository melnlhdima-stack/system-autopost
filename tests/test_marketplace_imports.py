from decimal import Decimal
import unittest
from xml.etree.ElementTree import fromstring

import kasta
from marketplace_pricing import adjusted_price, group_for


class MarketplaceImportTests(unittest.TestCase):
    def test_net_margin_and_manual_override(self):
        config = {'commission': Decimal('20'), 'rules': {'groups': {'loafer': '500'}}}
        row = {'purchase_price': Decimal('1000'), 'sale_price': Decimal('1200'),
               'category': 'Взуття', 'title': 'Жіночі лофери'}
        self.assertEqual(group_for('Взуття', 'Жіночі лофери'), 'loafer')
        self.assertEqual(adjusted_price(row, config), Decimal('1875.00'))
        self.assertEqual(adjusted_price(dict(row, manual_price=1200), config), Decimal('1200'))

    def test_epicentr_uses_highest_matching_tier(self):
        config = {'commission': Decimal(10), 'rules': {'tiers': [['100', '20'], ['250', '40']]}}
        row = {'purchase_price': Decimal('250'), 'sale_price': Decimal('300')}
        self.assertEqual(adjusted_price(row, config), Decimal('388.89'))

    def test_kasta_uses_stable_ids_groups_variants_and_exports_zero_stock(self):
        row = dict(id=5, sku='A1', brand='', category='Худі', title='Худі жіноче',
                   attributes={'Колір': 'Чорний', 'Розмір': 'S'}, images=['https://example.com/a.jpg'],
                   quantity=0, sale_price=Decimal('1000.00'), rozetka_id=123,
                   content={'brand': 'Example', 'title': 'Худі жіноче з кишенею',
                            'description': 'Має кишеню. https://example.com/contact'})
        variant = dict(row, id=6, quantity=3, attributes={'Колір': 'Чорний', 'Розмір': 'M'})
        root = fromstring(kasta.build_feed([row, variant]))
        first, second = root.findall('./shop/offers/offer')
        self.assertEqual(root.find('./shop/categories/category').get('rz_id'), '123')
        self.assertEqual((first.get('id'), first.get('available'), first.findtext('stock_quantity')),
                         ('5', 'false', '0'))
        self.assertEqual(second.findtext('stock_quantity'), '3')
        self.assertEqual(first.findtext('article'), second.findtext('article'))
        self.assertEqual(first.findtext('vendor'), 'Example')
        self.assertEqual(first.findtext('description_ua'), 'Має кишеню.')
