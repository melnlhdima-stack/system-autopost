import unittest

from prom_store_feed_copy import build_store_copy


class PromStoreFeedCopyTest(unittest.TestCase):
    def test_profiles_preserve_product_details(self):
        original = {
            'brand': 'Nike', 'seo_title': 'Чоловіча кофта Nike (Найк), колір чорний, розмір S',
            'seo_title_ru': 'Мужская кофта Nike, цвет чёрный, размер S',
            'description_html': '<p>Кофта на блискавці.</p><p>Характеристики</p><ul><li>Чорний</li></ul>',
            'description_html_ru': '<p>Кофта на молнии.</p>',
            'characteristics': {'Колір': 'Чорний', 'Розмір': 'S'},
        }
        brand = build_store_copy(original, {'style': 'brand'})
        details = build_store_copy(original, {'style': 'details', 'intro_ua': '<Наш магазин>'})
        product_type = build_store_copy(original, {'style': 'type'})
        self.assertEqual(len({brand['seo_title'], details['seo_title'], product_type['seo_title']}), 3)
        self.assertTrue(brand['seo_title'].startswith('Nike (Найк)'))
        self.assertTrue(details['seo_title'].startswith('Колір чорний'))
        self.assertIn('&lt;Наш магазин&gt;', details['description_html'])
        self.assertIn('<li>Чорний</li>', details['description_html'])
        self.assertEqual(details['characteristics'], original['characteristics'])
