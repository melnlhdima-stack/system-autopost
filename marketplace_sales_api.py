"""Documented OLX Partner and ROZETKA seller APIs used by the sales agent."""
from base64 import b64encode
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import os
import re
from secrets import token_hex
from urllib.parse import urlencode
from urllib.request import Request, build_opener
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg2.extras import RealDictCursor

from ai_import import NoRedirect
import olx_api
import olx_auth

RZ = 'https://api-seller.rozetka.com.ua'


def recent():
    return datetime.now(timezone.utc) - timedelta(minutes=45)


def timestamp(value, default_zone=timezone.utc):
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=default_zone)).astimezone(timezone.utc)


def numeric_id(value):
    if re.fullmatch(r'[1-9][0-9]{0,17}', str(value)):
        return int(value)
    return None


def money(value):
    try:
        value = Decimal(str(value))
        if value.is_finite() and 0 < value <= Decimal('99999999.99') and value == value.quantize(Decimal('.01')):
            return value
    except InvalidOperation:
        pass
    return None


def pictures(values):
    return [url for value in (values if isinstance(values, list) else [])
            for url in [value.get('url') if isinstance(value, dict) else value]
            if isinstance(url, str) and re.fullmatch(r'https://[^\s]+', url)]


def account_ids(name):
    values = os.getenv(name, '').split(',')
    if any(value.strip() and not numeric_id(value.strip()) for value in values):
        raise ValueError('Invalid marketplace account selection')
    return list(dict.fromkeys(numeric_id(value.strip()) for value in values if value.strip()))


class OLX:
    channel = 'olx'
    label = 'OLX'
    site = 'olx.ua'

    def __init__(self, factory, account, token, direct=False):
        self.factory, self.account, self.token, self.direct = factory, account, token, direct

    def api(self, path, payload=None):
        response = olx_api.request_json(olx_api.BASE + '/api/partner' + path,
                                        'POST' if payload is not None else 'GET', payload, self.token)
        return response.get('data', response) if isinstance(response, dict) else response

    def threads(self):
        for offset in (0, 20):
            page = self.api('/threads?' + urlencode({'limit': 20, 'offset': offset}))
            if not isinstance(page, list):
                raise ValueError('Invalid OLX threads')
            for thread in page:
                try:
                    room_id = str(UUID(thread['uuid']))
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
                yield {'id': room_id, 'product_id': numeric_id(thread.get('advert_id')),
                       'order_id': None, 'unread': thread.get('unread_count')}
            if len(page) < 20:
                break

    def history(self, thread):
        rows = self.api('/threads/' + thread['id'] + '/messages')
        if not isinstance(rows, list):
            raise ValueError('Invalid OLX message history')
        result = []
        for row in rows:
            try:
                key = str(UUID(row['uuid']))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            at = timestamp(row.get('created_at'))
            if at and row.get('type') in ('sent', 'received'):
                result.append(dict(key=key, at=at, customer=row['type']=='received',
                                   body=str(row.get('text') or ''), seq=numeric_id(row.get('id')) or 0))
        return result

    def product(self, thread):
        advert = thread['product_id']
        if not advert:
            return None
        remote = self.api(f'/adverts/{advert}')
        if not isinstance(remote, dict) or numeric_id(remote.get('id')) != advert:
            return None
        with closing(self.factory()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""SELECT p.sku,p.brand,p.attributes,p.quantity,p.available,p.images,
                CASE WHEN p.supplier_id IS NULL THEN p.updated_at
                     ELSE s.last_sync_at END > now()-interval '2 hours' AS fresh
                FROM public.publications b JOIN public.products p ON p.id=b.product_id
                LEFT JOIN public.suppliers s ON s.id=p.supplier_id
                WHERE b.account_id=%s AND b.olx_ad_id=%s LIMIT 2""", (self.account, str(advert)))
            linked = cur.fetchall()
        local = linked[0] if len(linked) == 1 else {}
        price = remote.get('price') or {}
        active = remote.get('status') == 'active'
        known = local.get('fresh') is True
        if not active:
            available = False
        elif known:
            available = local.get('available') if local.get('quantity') != 0 else False
        else:
            available = None
        quantity = local.get('quantity') if known and local.get('available') is True else None
        return dict(remote_id=advert, sku=local.get('sku'), title=str(remote.get('title') or ''),
                    brand=local.get('brand'), description=str(remote.get('description') or '')[:2000],
                    attributes=local.get('attributes') or {}, images=pictures(local.get('images')) or pictures(remote.get('images')),
                    price=money(price.get('value')) if price.get('currency')=='UAH' else None,
                    quantity=quantity, available=available)

    def send(self, thread, text, photo=None):
        payload = {'text': text[:1400]}
        if photo:
            payload['attachments'] = [{'url': photo}]
        self.api('/threads/' + thread['id'] + '/messages', payload)


class Rozetka:
    channel = 'rozetka'
    label = 'ROZETKA'
    site = 'rozetka.com.ua'
    direct = False

    def __init__(self, token, account):
        self.token, self.account = token, account

    def api(self, path, payload=None, file=None):
        headers = {'Accept': 'application/json', 'Content-Language': 'uk'}
        if self.token:
            headers['Authorization'] = 'Bearer ' + self.token
        data = None
        if file is not None:
            boundary = token_hex(16)
            parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
                     for key, value in payload.items()]
            parts.extend((f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="photo.jpg"\r\nContent-Type: image/jpeg\r\n\r\n'.encode(),
                          file, f'\r\n--{boundary}--\r\n'.encode()))
            data = b''.join(parts)
            headers['Content-Type'] = f'multipart/form-data; boundary={boundary}'
        elif payload is not None:
            data = json.dumps(payload).encode()
            headers['Content-Type'] = 'application/json'
        req = Request(RZ + path, data=data, headers=headers)
        with build_opener(NoRedirect).open(req, timeout=12) as response:
            raw = response.read(2_097_153)
        if len(raw) > 2_097_152:
            raise ValueError('ROZETKA response exceeds size limit')
        document = json.loads(raw)
        if not isinstance(document, dict) or document.get('success') is not True:
            raise ValueError('ROZETKA did not confirm request')
        return document.get('content')

    def threads(self):
        since = recent().astimezone(ZoneInfo('Europe/Kyiv')).strftime('%Y-%m-%d %H:%M:%S')
        for kind in ('items', 'orders'):
            result = self.api('/messages/search?' + urlencode(
                {'msgType': kind, 'updated_from': since, 'sort': '-updated', 'expand': 'messages', 'page': 1}))
            if not isinstance(result, dict) or not isinstance(result.get('chats'), list):
                raise ValueError('Invalid ROZETKA chat list')
            for row in result['chats']:
                room_id, buyer = numeric_id(row.get('id')), numeric_id(row.get('user_id'))
                if room_id and buyer and isinstance(row.get('messages'), list):
                    yield dict(id=str(room_id), receiver=buyer, product_id=numeric_id(row.get('item_id')),
                               order_id=numeric_id(row.get('order_id')), messages=row['messages'])

    def history(self, thread):
        messages = []
        for row in thread['messages']:
            key = numeric_id(row.get('id'))
            at = timestamp(row.get('created'), ZoneInfo('Europe/Kyiv'))
            if key and at and row.get('sender') in (2, 3):
                messages.append(dict(key=str(key), at=at, customer=row['sender']==3,
                                     body=str(row.get('body') or ''), seq=key))
        return messages

    def product(self, thread):
        item = thread['product_id']
        if not item:
            return None
        result = self.api('/goods/details?' + urlencode({'rz_item_id': item}))
        items = result.get('item') if isinstance(result, dict) else None
        if not isinstance(items, list):
            return None
        matches = [row for row in items if numeric_id(row.get('rz_item_id')) == item]
        if len(matches) != 1:
            return None
        row = matches[0]
        n = row.get('stock_quantity')
        qty = n if type(n) is int and n >= 0 else None
        return dict(remote_id=item, sku=row.get('article') or row.get('price_offer_id'),
                    title=str(row.get('name_ua') or row.get('name') or ''),
                    brand=(row.get('rz_producer') or {}).get('title'),
                    description=str(row.get('description_ua') or row.get('description') or '')[:2000],
                    attributes=row.get('attributes') if isinstance(row.get('attributes'), dict) else {},
                    images=pictures(row.get('photo')), quantity=qty, price=money(row.get('price_promo')) or money(row.get('price')),
                    available=row.get('available') == 1 and row.get('rz_sell_status') in (3, 4) and qty != 0)

    def send(self, thread, text, photo=None):
        payload = {'body': text[:1400], 'chat_id': int(thread['id']), 'receiver_id': thread['receiver']}
        if photo is None:
            self.api('/messages/create', payload)
        else:
            from prom_sales_agent import photo_file
            self.api('/messages/create', payload, file=photo_file(photo))


def olx_accounts(factory):
    ids = account_ids('OLX_SALES_ACCOUNT_IDS')
    if not ids:
        raise ValueError('Select OLX sales agent accounts')
    direct_ids = account_ids('OLX_SALES_DIRECT_ACCOUNT_IDS')
    if not set(direct_ids) <= set(ids):
        raise ValueError('Direct OLX accounts must be enabled for chat')
    olx_auth.refresh_pending(factory, chat_account_ids=ids)
    _, _, _, cipher = olx_auth.configuration()
    with closing(factory()) as conn, conn.cursor() as cur:
        cur.execute("""SELECT a.id,c.external_user_id,c.encrypted_tokens
          FROM public.olx_accounts a JOIN autopost_ai.olx_connections c ON c.account_id=a.id
          WHERE a.active IS TRUE AND a.status='connected' AND a.id=ANY(%s) AND c.expires_at>now()""", (ids,))
        rows = cur.fetchall()
    return [OLX(factory, account, olx_auth.unseal(cipher, value, account, user)['access_token'], account in direct_ids)
            for account, user, value in rows], sorted(set(ids) - {row[0] for row in rows})


def rozetka_account():
    token = os.getenv('ROZETKA_SALES_API_TOKEN', '').strip()
    shop_id = numeric_id(os.getenv('ROZETKA_SALES_SHOP_ID'))
    if not shop_id:
        raise ValueError('Set the ROZETKA seller shop ID')
    if not token:
        username = os.getenv('ROZETKA_SALES_USERNAME')
        password = os.getenv('ROZETKA_SALES_PASSWORD')
        if not username or not password:
            raise ValueError('Set ROZETKA seller credentials')
        result = Rozetka('', shop_id).api('/sites', {'username': username, 'password': b64encode(password.encode()).decode()})
        market = result.get('market') if isinstance(result, dict) else None
        token = result.get('access_token') if isinstance(result, dict) else None
        if not isinstance(market, dict) or numeric_id(market.get('id')) != shop_id:
            raise ValueError('ROZETKA credentials are for a different shop')
    if not isinstance(token, str) or not re.fullmatch(r'[!-~]{1,4096}', token):
        raise ValueError('Invalid ROZETKA seller token')
    return Rozetka(token, shop_id)
