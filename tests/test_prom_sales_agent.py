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

    def test_discount_is_once_per_unit_and_quantity_is_checked(self):
        from prom_sales_agent import requested_discount

        buyer = lambda body: {'role': 'customer', 'body': body}
        self.assertFalse(requested_discount([{'role': 'manager', 'body': 'Запропоную знижку'}]))
        self.assertTrue(requested_discount([buyer('Можно скидку?')]))
        self.assertFalse(requested_discount([buyer('Можна знижку?'), buyer('Оформляйте без знижки')]))
        quote = order_quote(self.product, dict(self.details, quantity=2), discount=True)
        self.assertEqual(quote['price'], '999.00')
        self.assertEqual(order_payload(quote, 'prom.ua', 'id')['products'][0]['amount'], 2)
        self.assertIsNone(order_quote(self.product, dict(self.details, quantity=3), discount=True))
        self.assertIsNone(order_quote(dict(self.product, price=Decimal('199.00')), self.details, discount=True))

    def test_live_stock_uses_selected_prom_store(self):
        from unittest.mock import MagicMock, patch
        import prom_sales_agent as agent

        factory = MagicMock()
        cur = factory.return_value.cursor.return_value.__enter__.return_value
        cur.fetchall.return_value = [dict(sku='MASTER', price=100, available=True, quantity=5, attributes={})]
        published = {'id': 21, 'sku': 'PROM', 'name': 'Куртка', 'status': 'on_display', 'price': '1100.00',
                     'currency': 'UAH', 'presence': 'not_available', 'quantity_in_stock': 0,
                     'images': [{'url': 'https://images.example/prom.jpg'}]}
        with patch.object(agent.prom, 'call', return_value={'product': published}) as get:
            result = agent.stock(factory, 3, 21, 'store-token')
        get.assert_called_once_with('store-token', '/products/21')
        self.assertEqual(result['sku'], 'MASTER')
        self.assertEqual(result['images'], ['https://images.example/prom.jpg'])
        self.assertFalse(result['available'])
        self.assertEqual(result['price'], Decimal('1100.00'))
        self.assertIsNone(order_quote(result, self.details))

    def test_catalog_photos_are_sent_as_files_and_deduplicated(self):
        from email import policy
        from email.parser import BytesParser
        from unittest.mock import Mock, patch
        import prom_sales_agent as agent

        gallery = ['https://images.example/a.jpg', 'https://images.example/b.jpg']
        args = {'chat_id': 'room_1', 'photo_urls': ['https://attacker.example/a.jpg', *gallery]}
        photos = agent.select_photos({'images': gallery}, args, 'room_1', {gallery[0]})
        self.assertEqual(photos, gallery[1:])
        self.assertEqual(agent.select_photos({'images': gallery}, args, 'other_room', set()), [])
        callback = Mock()
        with patch.object(agent,'photo_file', return_value=b'jpegbinary'), \
                patch.object(agent,'request_json', return_value={'status': 'ok'}) as send:
            agent.send_product_photos('token', 'room_1', photos, callback)
        callback.assert_called_once_with(gallery[1])
        self.assertTrue(send.call_args.args[1].endswith('/chat/send_file'))
        body = send.call_args.args[3]
        entity = BytesParser(policy=policy.default).parsebytes(
            f"Content-Type: {send.call_args.kwargs['content_type']}\r\n\r\n".encode() + body)
        fields = {p.get_param('name', header='Content-Disposition'): p.get_payload(decode=True)
                  for p in entity.iter_parts()}
        self.assertEqual(fields, {'room_ident': b'room_1', 'project': b'promua', 'file': b'jpegbinary'})

    def test_case_is_escalated_once_and_clears_pending_quote(self):
        from unittest.mock import MagicMock, patch
        import prom_sales_agent as agent

        factory = MagicMock()
        cur = factory.return_value.cursor.return_value.__enter__.return_value
        cur.fetchone.side_effect = [(3,), None]
        with patch.object(agent,'send') as send:
            agent.escalate_to_human(factory, 3, 'token', 'room', 12, 'customer_issue')
            agent.escalate_to_human(factory, 3, 'token', 'room', 13, 'customer_issue')
        self.assertIn('quote=NULL', cur.execute.call_args.args[0])
        send.assert_called_once()

    def test_changed_stock_does_not_create_remote_order(self):
        from unittest.mock import patch
        import prom_sales_agent as agent

        quote = order_quote(self.product, self.details)
        with patch.object(agent, 'stock', return_value=dict(self.product, quantity=0)), \
                patch.object(agent, 'salesdrive') as crm, patch.object(agent, 'save'), patch.object(agent, 'send'):
            agent.create_salesdrive_order(None, ('host', 'key', 'site'), 3, 'token', 'room', 12, quote)
        crm.assert_not_called()
