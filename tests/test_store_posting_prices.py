from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

import olx_screenshots
import telegram_posts


class StorePostingTests(TestCase):
    def test_olx_screenshot_applies_category_pricing(self):
        fields = {'category': 'Одяг', 'title': 'Чоловіче худі', 'purchase_price': '500'}
        config = {'commission': Decimal(20), 'rules': {'groups': {'knitwear': '200'}}}
        with patch('marketplace_pricing.read', return_value=config) as read:
            self.assertEqual(olx_screenshots.sale_price(None, 7, fields, '50'), Decimal('875'))
            self.assertEqual(olx_screenshots.sale_price(None, 7, fields, '50', 'vest'), Decimal('550'))
            read.assert_called_with(None, 'olx', 7)

    def test_telegram_caption_has_only_sizes_price_and_manager(self):
        form = {'supplier_id': '7', 'pricing_group': 'tracksuit', 'purchase_price': '500'}
        config = {'commission': Decimal(0), 'rules': {'groups': {'tracksuit': '200'}}}
        with patch('marketplace_pricing.read', return_value=config):
            price = telegram_posts.quote(None, form)
        self.assertEqual(telegram_posts.caption('S M L', price),
                         'Розміри: S M L\n\nЦіна: 700 грн\n\nПисати до менеджера:\n@mad3r_29 ⚜️')

    def test_telegram_upload_groups_photos_into_one_post(self):
        with patch('httpx.post') as post:
            post.return_value.json.return_value = {'ok': True}
            telegram_posts.send(('123:mock', '@test_channel'), [b'photo'], ['https://example.com/2.jpg'], 'Текст')
        url, = post.call_args.args
        self.assertTrue(url.endswith('/sendMediaGroup'))
        self.assertIn('image0', post.call_args.kwargs['files'])
        self.assertIn('"caption": "Текст"', post.call_args.kwargs['data']['media'])
