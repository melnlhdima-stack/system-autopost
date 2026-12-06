from decimal import Decimal
import unittest
from xml.etree.ElementTree import fromstring

from prom_export import build_feed, ukrainian_brand_title
from prom_supplier_feeds import group_size_variants


class PromSizeVariantsTest(unittest.TestCase):
    def product(self, identifier, size, photo='https://example.com/polo-black.jpg'):
        return dict(
            id=identifier, supplier_id=9, external_id=str(identifier),
            sku=f'POLO-{size}', title='Чорна кофта Polo', description='Кофта',
            brand='Polo', category='Кофти', images=[photo],
            attributes={'Розмір': size}, currency='UAH',
            sale_price=Decimal(1000 + identifier), quantity=identifier, available=True,
            prom_ai=dict(brand='Polo', seo_title=f'Чоловіча кофта Polo, розмір {size}',
                         seo_title_ru=f'Мужская кофта Polo, размер {size}',
                         keywords='кофта Polo', description_html='<p>Кофта</p>',
                         characteristics={'Стать': 'чоловіча'}),
        )

    def test_export_groups_only_matching_distinct_sizes(self):
        products = [
            self.product(1, 'S'), self.product(2, 'M'),
            self.product(3, 'L', 'https://example.com/polo-grey.jpg'),
        ]
        group_size_variants(products)
        first, second, different = fromstring(build_feed(products)).findall('.//offer')
        self.assertTrue(first.get('group_id'))
        self.assertEqual(first.get('group_id'), second.get('group_id'))
        self.assertIsNone(different.get('group_id'))
        self.assertEqual(first.findtext('name_ua'), second.findtext('name_ua'))
        self.assertEqual(second.findtext("param[@name='Розмір']"), 'M')
        self.assertEqual((second.get('id'), second.findtext('vendorCode')), ('2', 'POLO-M'))
        self.assertEqual((second.findtext('price'), second.findtext('quantity_in_stock')), ('1002', '2'))

    def test_duplicate_sizes_and_dimensions_are_not_grouped(self):
        products = [self.product(1, 'M'), self.product(2, 'm'), self.product(3, '20x20x20')]
        group_size_variants(products)
        self.assertTrue(all('prom_group_id' not in product for product in products))


class PromUkrainianBrandTitleTest(unittest.TestCase):
    def test_adds_local_alias_and_preserves_existing_spelling(self):
        title = 'Чоловіча кофта Nike Tech Fleece'
        formatted = ukrainian_brand_title(title, 'Nike')
        self.assertEqual(formatted, 'Чоловіча кофта Nike (Найк) Tech Fleece')
        self.assertEqual(ukrainian_brand_title(formatted, 'Nike'), formatted)

    def test_includes_supplied_alias_within_title_limit(self):
        title = 'Чоловіча кофта Example ' + 'з капюшоном ' * 12
        result = ukrainian_brand_title(title, 'Example', 'Екзампл')
        self.assertIn('Example (Екзампл)', result)
        self.assertLessEqual(len(result), 130)

    def test_does_not_add_brand_when_absent(self):
        title = 'Чоловічі лляні шорти'
        self.assertEqual(ukrainian_brand_title(title, ''), title)
