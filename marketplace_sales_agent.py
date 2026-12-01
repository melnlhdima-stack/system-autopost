"""Shared sales workflow with marketplace-specific transport and checkout."""
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
import os
from urllib.parse import urlencode
from urllib.request import Request, build_opener
from zoneinfo import ZoneInfo

from openai import OpenAI
from psycopg2.extras import RealDictCursor

from ai_import import NoRedirect
from marketplace_sales_api import money, numeric_id, olx_accounts, recent, rozetka_account
import prom_sales_agent as agent


def claim(factory, channel, account, thread_id, message, *, quote=None, state='open', reason=None):
    with closing(factory()) as conn, conn, conn.cursor() as cur:
        cur.execute("""INSERT INTO autopost_ai.marketplace_sales_rooms AS room
            (channel,account_id,thread_id,last_message_key,last_message_at,quote,state,handoff_reason,notice_pending)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (channel,account_id,thread_id) DO UPDATE SET
              last_message_key=EXCLUDED.last_message_key, last_message_at=EXCLUDED.last_message_at,
              quote=EXCLUDED.quote,
              state=CASE WHEN room.state='open' OR EXCLUDED.state='handoff' THEN EXCLUDED.state ELSE room.state END,
              handoff_reason=EXCLUDED.handoff_reason,notice_pending=EXCLUDED.notice_pending, updated_at=now()
            WHERE room.state<>'handoff'
              AND room.last_message_key<>EXCLUDED.last_message_key AND room.last_message_at<=EXCLUDED.last_message_at
              AND (room.state='open' OR EXCLUDED.state='handoff')
            RETURNING 1""", (channel, account, thread_id, message['key'], message['at'], quote, state, reason, bool(reason)))
        return cur.fetchone() is not None


def room_state(factory, api, thread):
    with closing(factory()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""SELECT * FROM autopost_ai.marketplace_sales_rooms
            WHERE channel=%s AND account_id=%s AND thread_id=%s""", (api.channel, api.account, thread['id']))
        return cur.fetchone()


def note_photo(factory, api, thread, url):
    with closing(factory()) as conn, conn, conn.cursor() as cur:
        cur.execute("""UPDATE autopost_ai.marketplace_sales_rooms SET sent_photos=array_append(sent_photos,%s)
            WHERE channel=%s AND account_id=%s AND thread_id=%s AND NOT %s=ANY(sent_photos)""",
                    (url, api.channel, api.account, thread['id'], url))


def export_order(factory, api, order_key, payload):
    external = payload['externalId']
    host, token = agent.crm_settings()
    with closing(factory()) as conn, conn, conn.cursor() as cur:
        cur.execute("""INSERT INTO autopost_ai.marketplace_sales_orders
            (channel,account_id,order_key,external_id,status) VALUES (%s,%s,%s,%s,'sending')
            ON CONFLICT DO NOTHING RETURNING 1""", (api.channel, api.account, order_key, external))
        once = cur.fetchone()
    if not once:
        return None
    try:
        result = agent.salesdrive(host, token, payload)
    except (OSError, ValueError, TypeError, AttributeError):
        result = None
    with closing(factory()) as conn, conn, conn.cursor() as cur:
        cur.execute("""UPDATE autopost_ai.marketplace_sales_orders SET status=%s,crm_order_id=%s,updated_at=now()
            WHERE external_id=%s AND status='sending'""", ('created' if result else 'review', result, external))
    return result


def finish_direct_order(factory, api, thread, last, quote):
    product = api.product(thread)
    current = agent.order_quote(product, {**quote['details'], 'quantity': quote['quantity'],
                                         'comment': quote.get('comment')}, quote['discount'])
    key = (api.channel, api.account, thread['id'])
    if current != quote:
        if claim(factory, *key, last):
            api.send(thread, 'Ціна або наявність змінилися. Уточнімо товар і кількість перед оформленням.')
        return
    # Claim before the CRM request. A missing response is recorded for review and is never replayed.
    if not claim(factory, *key, last, state='review'):
        return
    order_key = thread['id'] + ':' + last['key']
    order_id = 'olx-' + sha256(f'{api.account}:{order_key}'.encode()).hexdigest()[:30]
    payload = agent.order_payload(quote, api.site, order_id)
    payload.update(utmSource=api.site, comment=f'OLX · акаунт {api.account}')
    result = export_order(factory, api, order_key, payload)
    if result:
        with closing(factory()) as conn, conn, conn.cursor() as cur:
            cur.execute("""UPDATE autopost_ai.marketplace_sales_rooms SET state='closed',updated_at=now()
                WHERE channel=%s AND account_id=%s AND thread_id=%s AND last_message_key=%s""", (*key, last['key']))
        api.send(thread, f'Дякую! Замовлення №{result} прийнято в роботу ✅ Номер ТТН надійде повідомленням.')
        return {'status': 'success', 'order_id': result}
    api.send(thread, 'Дані отримали. Підтвердження замовлення ще очікуємо.')
    return {'state': 'review'}


def ask_for_checkout(api, product, thread):
    if thread.get('order_id'):
        return 'Замовлення вже оформлено на ROZETKA. Його стан можна перевірити в кабінеті покупця.'
    if not product or product['available'] is not True:
        return 'Поки не можу підтвердити наявність. Уточніть, будь ласка, товар або його артикул.'
    if api.channel == 'rozetka':
        return 'Товар є в наявності. Додайте його в кошик ROZETKA й оформіть замовлення там.'
    return 'Товар є в наявності. Якщо в оголошенні доступна OLX Доставка, скористайтеся кнопкою покупки в оголошенні.'


def process(factory, client, api, thread):
    history = sorted(api.history(thread), key=lambda message: (message['at'], message['seq']))
    if not history or not history[-1]['customer'] or history[-1]['at'] < recent():
        return
    last = history[-1]
    key = (api.channel, api.account, thread['id'])
    previous = room_state(factory, api, thread)
    if previous and (previous['state']=='handoff' or previous['last_message_key']==last['key']
                     or previous['last_message_at']>last['at']):
        return
    latest = last['body'].strip()
    handoff = bool(agent.HANDOFF.search(latest))
    if handoff:
        if claim(factory, *key, last, state='handoff', reason='customer_issue'):
            api.send(thread, agent.HANDOFF_REPLY)
            return {'state': 'handoff'}
        return

    direct = api.direct and not thread.get('order_id')
    prior_reply = history[-2]['body'] if len(history)>1 and not history[-2]['customer'] else ''
    if (direct and previous and previous['state']=='open' and previous['quote']
            and latest.upper().rstrip('!.')==agent.CONFIRM and prior_reply.endswith(agent.QUOTE)):
        quote = json.loads(agent.prom.cipher().decrypt(bytes(previous['quote'])))
        return finish_direct_order(factory, api, thread, last, quote)

    product = api.product(thread)
    conversation = [{'role': 'customer' if msg['customer'] else 'manager', 'body': msg['body'][:1000]}
                    for msg in history[-12:]]
    discount = direct and agent.requested_discount(conversation)
    options = dict(channel=api.label, native_checkout=not direct, discount=discount)
    call, data = agent.decide(client, product, conversation, thread['id'], api.account, **options)
    if call.name == 'escalate_to_human':
        if claim(factory, *key, last, state='handoff', reason='customer_issue'):
            api.send(thread, agent.HANDOFF_REPLY)
            return {'state': 'handoff'}
        return
    if previous and previous['state'] != 'open':
        return
    reply, quote = '', None
    if call.name == 'search_product_info_web':
        facts = agent.search_product_info_web(client, product, data['query'])
        _, reply_data = agent.decide(client, product, conversation, thread['id'], api.account,
                                     tool_output=(call,facts), **options)
        reply = reply_data['reply']
    elif call.name == 'send_product_photos':
        photos = agent.select_photos(product, data, thread['id'], set(previous['sent_photos'] if previous else []))
        if not claim(factory, *key, last):
            return
        if not photos:
            api.send(thread, 'Зараз додаткові фото недоступні. Можу уточнити деталі про товар.')
        for url in photos:
            api.send(thread, 'Фото товару', photo=url)
            note_photo(factory, api, thread, url)
        return {'status': 'success', 'photos': len(photos)}
    elif call.name == 'create_salesdrive_order':
        if not direct:
            reply = ask_for_checkout(api, product, thread)
        else:
            details = dict(first_name=data['first_name'],last_name=data['last_name'], phone=data['phone'],
                           city=data['city'],branch=data['novaposhta_branch'],size=data['selected_size'],
                           color=data['selected_color'],quantity=data['quantity'],comment=data['comment'])
            quote = agent.order_quote(product, details, discount)
            if quote:
                count = quote['quantity']
                total = Decimal(quote['price'])*count
                description = ' · '.join(v for v in (quote['title'], details['size'], details['color']) if v)
                promo = ' Знижка 200 грн за одиницю.' if discount else ''
                reply = (f'{description}, {count} шт. — {total:.2f} грн.{promo} Нова Пошта, '
                         f"{details['city']}, відділення №{details['branch']}.\n{agent.QUOTE}")
            elif not product or product['available'] is not True or not product['quantity'] or not product['sku']:
                reply = 'Поки не можу підтвердити залишок. Уточніть, будь ласка, товар або артикул.'
            elif discount and product['price'] is not None and product['price'] <= agent.DISCOUNT:
                reply = 'Знижка 200 грн для цього товару недоступна. Можу уточнити умови з менеджером.'
            else:
                reply = agent.COLLECT
    elif call.name == 'answer':
        reply = data['reply']
    if not direct and agent.DISCOUNT_REQUEST.search(latest) and not agent.DISCOUNT_CANCEL.search(latest):
        reply = f'Актуальну ціну й чинні акції можна побачити в картці товару на {api.label}.'
    elif direct and call.name=='answer' and discount and agent.DISCOUNT_REQUEST.search(latest):
        price = product['price'] if product and product['available'] is True else None
        reply = (f'Можу зробити знижку 200 грн. Ціна за одиницю — {price-agent.DISCOUNT:.2f} грн.'
                 if price and price > agent.DISCOUNT else 'Поки не можу підтвердити знижку для цього товару.')
    if isinstance(reply,str) and reply.strip():
        encrypted = agent.prom.cipher().encrypt(json.dumps(quote,ensure_ascii=False).encode()) if quote else None
        if claim(factory, *key, last, quote=encrypted):
            api.send(thread, reply)
            return {'status': 'success'}


def rozetka_payload(order, shop):
    identifier = numeric_id(order.get('id'))
    if not identifier or order.get('status') != 2 or order.get('duplicate_order_id'):
        return None
    purchases = order.get('active_purchases') or order.get('purchases') or []
    if not purchases:
        return None
    products = []
    for row in purchases:
        item = row.get('item') or {}
        count = numeric_id(row.get('quantity'))
        unit = money(row.get('price_with_discount')) or money(row.get('price'))
        sku = item.get('article') or item.get('price_offer_id')
        title = item.get('name_ua') or row.get('item_name') or item.get('name')
        if not (count and unit and sku and title) or row.get('status') not in (1, None):
            return None
        products.append({'sku': str(sku)[:100], 'name': str(title)[:230], 'amount': count, 'costPerItem': float(unit)})
    recipient = order.get('recipient_title') or order.get('user_title') or {}
    phone = order.get('recipient_phone') or order.get('user_phone')
    delivery = order.get('delivery') or {}
    carrier = delivery.get('delivery_service_name') or (order.get('delivery_service') or {}).get('name')
    address = delivery.get('place_title') or delivery.get('address') or delivery.get('place_street')
    comment = f'ROZETKA · магазин {shop} · замовлення №{identifier}. Доставка оформлена на ROZETKA.'
    return {'getResultData': 1, 'externalId': f'rozetka-{shop}-{identifier}', 'products': products,
            'sajt': 'rozetka.com.ua', 'utmSource': 'rozetka.com.ua', 'comment': comment,
            'fName': recipient.get('first_name') or '', 'lName': recipient.get('last_name') or '',
            'phone': phone or '', 'shipping_method': carrier or '', 'shipping_address': address or ''}


def import_rozetka(factory, api):
    since = recent().astimezone(ZoneInfo('Europe/Kyiv')).strftime('%Y-%m-%d %H:%M:%S')
    response = api.api('/orders/search?' + urlencode({'status':2,'status_updated_from':since,'page':1}))
    orders = response.get('orders') if isinstance(response,dict) else None
    if not isinstance(orders,list):
        raise ValueError('Invalid ROZETKA order list')
    results = []
    for summary in orders[:20]:
        order_id = numeric_id(summary.get('id'))
        if not order_id:
            continue
        with closing(factory()) as conn, conn.cursor() as cur:
            cur.execute("""SELECT 1 FROM autopost_ai.marketplace_sales_orders
                WHERE channel='rozetka' AND account_id=%s AND order_key=%s""", (api.account,str(order_id)))
            if cur.fetchone():
                continue
        order = api.api(f'/orders/{order_id}?expand=purchases,item_details,delivery,delivery_service')
        payload = rozetka_payload(order,api.account) if isinstance(order,dict) and numeric_id(order.get('id'))==order_id else None
        if not payload:
            results.append({'status':'error','native_order':order_id})
            continue
        result = export_order(factory,api,str(order_id),payload)
        results.append({'status':'success' if result else 'error','native_order':order_id})
    return results


def notify_owner(factory, channel):
    token = os.getenv('PROM_SALES_TELEGRAM_TOKEN','')
    destination = os.getenv('PROM_SALES_TELEGRAM_CHAT_ID','')
    if not token or not destination:
        return
    import re
    if not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+',token) or not re.fullmatch(r'-?[0-9]+',destination):
        raise ValueError('Invalid owner notification settings')
    with closing(factory()) as conn, conn.cursor() as cur:
        cur.execute("""SELECT account_id,thread_id FROM autopost_ai.marketplace_sales_rooms
            WHERE channel=%s AND notice_pending ORDER BY updated_at LIMIT 10""", (channel,))
        pending=cur.fetchall()
    for account, thread in pending:
        body=json.dumps({'chat_id':destination,'text':f'{channel.upper()} · акаунт {account}: чат {thread} потребує менеджера.'}).encode()
        req=Request(f'https://api.telegram.org/bot{token}/sendMessage', data=body,
                    headers={'Content-Type':'application/json'})
        with build_opener(NoRedirect).open(req,timeout=8) as response:
            if json.loads(response.read(64_000)).get('ok') is not True:
                raise ValueError('Owner notification not acknowledged')
        with closing(factory()) as conn, conn, conn.cursor() as cur:
            cur.execute("""UPDATE autopost_ai.marketplace_sales_rooms SET notice_pending=false
                WHERE channel=%s AND account_id=%s AND thread_id=%s""", (channel,account,thread))


def run_due(factory, channel):
    prefix = channel.upper() + '_SALES_'
    check = os.getenv(prefix+'CHECK') == '1'
    if not check and os.getenv(prefix+'ENABLED') != '1':
        return []
    accounts, missing = olx_accounts(factory) if channel=='olx' else ([rozetka_account()],[])
    results = [{'status':'error','check':'account_access','account_id':account} for account in missing]
    if check:
        for api in accounts:
            next(api.threads(),None)
            results.append({'status':'success','check':'chat_read','account_id':api.account})
        return results
    with OpenAI(timeout=25,max_retries=0) as client:
        for api in accounts:
            try:
                handled = 0
                for thread in api.threads():
                    if api.channel=='olx' and thread.get('unread')==0:
                        continue
                    try:
                        result = process(factory,client,api,thread)
                        if result:
                            results.append(result)
                            handled += 1
                            if handled >= 10:
                                break
                    except Exception as exc:
                        results.append({'status':'error','action':'chat','error_type':type(exc).__name__})
                if api.channel=='rozetka' and os.getenv('ROZETKA_SALES_SYNC_ORDERS')=='1':
                    results.extend(import_rozetka(factory,api))
            except Exception as exc:
                results.append({'status':'error','action':'account','account_id':api.account,'error_type':type(exc).__name__})
    try:
        notify_owner(factory,channel)
    except (OSError,ValueError):
        results.append({'status':'error','action':'owner_notification'})
    return results
