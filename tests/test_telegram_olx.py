import unittest
from decimal import Decimal
from unittest.mock import Mock, patch

from flask import Blueprint, Flask, jsonify

import telegram_olx


class PhotoReplyTests(unittest.TestCase):
    def setUp(self):
        self.chat = {'id': -100123, 'type': 'supergroup'}
        self.original = {
            'chat': self.chat, 'message_id': 12,
            'text': 'Джинси Stone Island\nКолір: темно-синій\nРозмір: 30,31,32\nДроп ціна: 1800 грн',
        }
        self.message = {
            'chat': self.chat, 'message_id': 19, 'from': {'id': 50},
            'photo': [{'file_id': 'new-photo'}], 'reply_to_message': self.original,
        }

    def test_photo_reply_uses_original_product_and_new_photo(self):
        app = Flask(__name__)
        app.secret_key = 'local-test'
        analyze = Mock(side_effect=AssertionError('Unnecessary image analysis'))
        save = Mock(side_effect=lambda *_: jsonify(publication_id=75))
        with patch.object(telegram_olx, 'bp', Blueprint('telegram_olx', __name__)):
            telegram_olx.register(app, Mock(), analyze, save)
        env = {
            'TELEGRAM_OLX_BOT_TOKEN': '123:test',
            'TELEGRAM_OLX_WEBHOOK_SECRET': 'telegram-test',
            'TELEGRAM_OLX_USER_ID': '50',
            'TELEGRAM_OLX_CHAT_ID': '-100123',
            'TELEGRAM_OLX_KYIV_CITY_ID': '268',
            'TELEGRAM_OLX_KYIV_DISTRICT_ID': '3',
            'TELEGRAM_OLX_PHOTO_REPLY_MARKUP_UAH': '340',
        }
        upload = object()
        with (
            patch.dict(telegram_olx.os.environ, env, clear=True),
            patch.object(telegram_olx, 'telegram_json') as telegram,
            patch.object(telegram_olx, 'get_photo', return_value=upload) as get_photo,
            patch.object(telegram_olx.publish_queue, 'enabled', return_value=True),
            patch.object(telegram_olx.publish_queue, 'run_due', return_value=[{'state': 'submitted'}]),
        ):
            result = app.test_client().post('/integrations/telegram/olx', json={'message': self.message},
                                            headers={'X-Telegram-Bot-Api-Secret-Token': 'telegram-test'})

        self.assertEqual(result.status_code, 204)
        form, photos = save.call_args.args
        self.assertEqual(form['title'], 'Джинси Stone Island')
        self.assertIn('темно-синій', form['description'])
        self.assertEqual(form['sizes'], '30,31,32')
        self.assertEqual(Decimal(form['purchase_price']), 1800)
        self.assertEqual(form['markup_uah'], '340')
        self.assertEqual((form['city_id'], form['district_id'], form['olx_category_id']), ('268', '3', '2823'))
        self.assertEqual(get_photo.call_args.args[-1], self.message['photo'])
        self.assertEqual(photos, [upload])
        self.assertIn('2140.00 грн', telegram.call_args.kwargs['text'])
        analyze.assert_not_called()

    def test_reply_retains_original_identity_and_rejects_cross_chat_source(self):
        product, markup = telegram_olx.olx_markup_reply(self.message, photo_reply_markup='340')
        self.assertEqual(product['message_id'], self.original['message_id'])
        self.assertEqual(markup, '340')
        self.assertNotIn('photo', self.original)
        self.assertIsNone(telegram_olx.olx_markup_reply(self.message))
        with self.assertRaisesRegex(ValueError, 'цій самій групі'):
            telegram_olx.olx_markup_reply({**self.message, 'chat': {'id': -100124}}, photo_reply_markup='340')

    def test_luxemandrop_caption_and_markup_without_colon(self):
        caption = 'Куртка 223zkur\nАртикул: 223zkur\n💵 Дроп. ціна: 5600 грн\n👗 Розміри: m, l, xl, xxl, 3хл'
        original = {**self.original, 'caption': caption}
        message = {**self.message, 'photo': [], 'text': 'націнка 1190\nНазва: Чоловіча куртка',
                   'reply_to_message': original}
        self.assertEqual(telegram_olx.olx_markup_reply(message), (original, '1190'))
        self.assertEqual(telegram_olx.supplier_drop_cost(caption), '5600')
        fields = telegram_olx.supplier_listing_fields(caption)
        self.assertEqual(fields['title'], 'Чоловіча куртка 223zkur')
        self.assertEqual(fields['sizes'], 'm, l, xl, xxl, 3хл')
        self.assertEqual(fields['supplier_product_type'], 'JACKETS')
        self.assertIn('Артикул: 223zkur', fields['description'])

    def test_luxemandrop_jeans_caption_is_normalized(self):
        fields = telegram_olx.supplier_listing_fields('Джинсы 185dj флис\nАртикул: 185dj\nДроп. ціна: 2800 грн')
        self.assertEqual(fields['title'], 'Джинси 185dj на флісі')
        self.assertEqual(fields['supplier_product_type'], 'JEANS')
