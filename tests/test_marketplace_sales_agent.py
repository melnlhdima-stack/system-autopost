from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import marketplace_sales_agent as sales
from marketplace_sales_api import OLX, Rozetka


class MarketplaceSalesTest(unittest.TestCase):
    def test_olx_thread_and_attachment_use_partner_api(self):
        api = OLX(None, 7, 'fixture')
        thread_id, message_id = str(uuid4()), str(uuid4())
        with patch.object(api, 'api', side_effect=[
            [{'uuid':thread_id,'advert_id':15,'unread_count':1}],
            [{'uuid':message_id,'created_at':'2026-12-01T00:00:00Z','type':'received','text':'Фото'}],
            {},
        ]) as remote:
            thread = next(api.threads())
            self.assertEqual(api.history(thread)[0]['key'],message_id)
            api.send(thread,'Фото','https://images.example/item.png')
        remote.assert_called_with(f'/threads/{thread_id}/messages',
                                  {'text':'Фото','attachments':[{'url':'https://images.example/item.png'}]})

    def test_olx_stale_supplier_stock_is_unknown(self):
        factory=MagicMock()
        cur=factory.return_value.cursor.return_value.__enter__.return_value
        cur.fetchall.return_value=[dict(sku='ABC',fresh=False,available=True,quantity=20)]
        api=OLX(factory, 7, 'fixture')
        with patch.object(api,'api',return_value={'id':15,'status':'active','price':{'currency':'UAH','value':900}}):
            product=api.product({'product_id':15})
        self.assertIsNone(product['available'])
        self.assertIsNone(product['quantity'])
        self.assertEqual(product['price'],Decimal('900'))

    def test_rozetka_does_not_treat_system_messages_as_buyers(self):
        api=Rozetka('fixture', 7)
        history=api.history({'messages':[
            {'id':1,'sender':0,'created':'2026-12-01T12:00:00','body':'Нове замовлення'},
            {'id':2,'sender':2,'created':'2026-12-01T12:01:00','body':'Вітаю'},
            {'id':3,'sender':3,'created':'2026-12-01T12:02:00','body':'Фото'},
        ]})
        self.assertEqual([(msg['key'],msg['customer']) for msg in history],[('2',False),('3',True)])

    def test_rozetka_customer_checkout_stays_on_platform(self):
        api=Rozetka('fixture', 7)
        history=[dict(key='7', at=datetime.now(timezone.utc), customer=True, body='беру', seq=7)]
        thread=dict(id='21',receiver=4,product_id=18,order_id=None)
        with patch.object(api,'history',return_value=history), patch.object(api,'product',return_value={'available': True}), \
                patch.object(api,'send') as send, patch.object(sales,'room_state',return_value=None), \
                patch.object(sales,'claim',return_value=True), patch.object(sales,'export_order') as export, \
                patch.object(sales.agent,'decide',return_value=(SimpleNamespace(name='create_salesdrive_order'),{})):
            sales.process(None,None,api,thread)
        self.assertIn('кошик ROZETKA',send.call_args.args[1])
        export.assert_not_called()

    def test_rozetka_native_order_and_no_repeat_crm_write(self):
        order={'id':9,'status':2,'user_title':{'first_name':'Тест','last_name':'Тест'},
               'purchases':[{'quantity':2,'item':{'article':'TEST','name_ua':'Куртка'},'price_with_discount':'900.00'}]}
        payload=sales.rozetka_payload(order,7)
        self.assertEqual(payload['externalId'],'rozetka-7-9')
        self.assertEqual(payload['products'],[{'sku':'TEST','name':'Куртка','amount':2,'costPerItem':900.0}])
        self.assertIsNone(sales.rozetka_payload(dict(order,status=1),7))
        self.assertIsNone(sales.rozetka_payload(dict(order,duplicate_order_id=4),7))
        factory=MagicMock()
        cur=factory.return_value.cursor.return_value.__enter__.return_value
        cur.fetchone.side_effect=[(1,),None]
        api=Rozetka('fixture', 7)
        with patch.object(sales.agent,'crm_settings',return_value=('host','token')), \
                patch.object(sales.agent,'salesdrive',return_value=52) as crm:
            self.assertEqual(sales.export_order(factory,api,'9',payload),52)
            self.assertIsNone(sales.export_order(factory,api,'9',payload))
        crm.assert_called_once()

    def test_handoff_stops_before_product_or_model_calls(self):
        api=Mock(channel='olx',account=1)
        api.history.return_value=[dict(key='7',at=datetime.now(timezone.utc),customer=True,
                                       body='Маю скаргу, хочу повернути товар',seq=7)]
        with patch.object(sales,'claim',return_value=True) as claim, patch.object(sales,'room_state',return_value=None):
            result=sales.process(None,None,api,{'id':'1'})
        self.assertEqual(result,{'state':'handoff'})
        self.assertEqual(claim.call_args.kwargs['state'],'handoff')
        api.product.assert_not_called()
        api.send.assert_called_once()
