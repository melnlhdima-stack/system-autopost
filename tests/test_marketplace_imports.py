from decimal import Decimal
import unittest
from xml.etree.ElementTree import fromstring

import kasta
from marketplace_pricing import adjusted_price, catalog_rule_id, group_for


class MarketplaceImportTests(unittest.TestCase):
    def test_net_margin_and_manual_override(self):
        config = {'commission': Decimal('20'), 'rules': {'groups': {'loafer': '500'}}}
        row = {'purchase_price': Decimal('1000'), 'sale_price': Decimal('1200'),
               'category': 'Взуття', 'title': 'Жіночі лофери'}
        self.assertEqual(group_for('Взуття', 'Жіночі лофери'), 'loafer')
        self.assertEqual(adjusted_price(row, config), Decimal('1875.00'))
        self.assertEqual(adjusted_price(dict(row, manual_price=1200), config), Decimal('1200'))

    def test_supplier_category_and_brand_rules_override_individual_fields(self):
        row = {'purchase_price': Decimal('100'), 'sale_price': Decimal('120'),
               'category': 'Сумки &amp; аксесуари', 'title': 'Сумка',
               'brand': '', 'prom_ai': {'brand': ' Goyard '}}
        config = {'commission': Decimal('20'), 'rules': {
            'groups': {'bag': '20'},
            'catalog_rules': {
                catalog_rule_id('Сумки & аксесуари'): {'margin': '50', 'commission': '25'},
                catalog_rule_id('Сумки & аксесуари', 'goyard'): {'margin': '80'},
            },
        }}
        self.assertEqual(adjusted_price(row, config), Decimal('240.00'))
        self.assertEqual(adjusted_price(dict(row, brand='Guess'), config), Decimal('200.00'))
        self.assertEqual(adjusted_price(dict(row, category='Сумки'), config), Decimal('150.00'))
        self.assertEqual(adjusted_price(dict(row, manual_price=Decimal('120')), config), Decimal('120'))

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

    def test_winter_jacket_uses_its_own_commission(self):
        row = {'purchase_price': Decimal('1000'), 'sale_price': Decimal('1200'),
               'category': 'Куртки', 'title': 'Чоловічий пуховик'}
        config = {'commission': Decimal('16'), 'rules': {'groups': {'winter_jacket': '500'},
                  'group_commissions': {'winter_jacket': '19'}}}
        self.assertEqual(adjusted_price(row, config), Decimal('1851.86'))

    def test_epicentr_fixed_net_tiers(self):
        from marketplace_pricing_views import EPICENTR_PRESET
        config = {'commission': Decimal('20'), 'rules': {
            'tiers': EPICENTR_PRESET, 'tier_mode': 'fixed_net'}}
        for cost, price in [('249.99', '300.00'), ('250', '387.50'),
                            ('350', '525.00'), ('2750', '3843.75')]:
            row = {'purchase_price': Decimal(cost), 'sale_price': Decimal('300.00')}
            self.assertEqual(adjusted_price(row, config), Decimal(price))
        self.assertEqual(EPICENTR_PRESET[-1], (100000, 10050))
