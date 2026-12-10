"""Private Telegram intake for the existing OLX publication queue."""
from contextlib import closing
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import os
import re
from secrets import compare_digest

from flask import Blueprint, abort, request
import httpx
from itsdangerous import BadSignature, URLSafeSerializer
import psycopg2
from werkzeug.datastructures import FileStorage

import ai_import
import olx_screenshots
import publish_queue


bp = Blueprint('telegram_olx', __name__)
API = 'https://api.telegram.org'
MAX_PHOTO = 8_000_000
HELP = (
    'Надішліть одне фото або скриншот одного товару з підписом. Приклад:\n'
    '/publish\nНазва: Чоловіча куртка Nike\nРозмір: L\nСтан: новий\n'
    'Ціна: 1490 грн\nНаявність: так\n\n'
    'Можна додати Опис, Категорія (ID OLX), Фото (HTTPS), '
    'або вказати «Закупівля: 800 грн» і «Націнка: 250 грн» замість «Ціна». Для скриншота додайте рядок '
    'Скриншот: так і чисте фото через поле Фото.'
)
LABELS = {
    'назва': 'title', 'бренд': 'brand', 'артикул': 'sku', 'кількість': 'quantity', 'опис': 'description', 'розмір': 'size', 'стан': 'condition',
    'ціна': 'retail', 'закупівля': 'cost', 'націнка': 'markup', 'наявність': 'available',
    'категорія': 'category_id', 'фото': 'photo_urls', 'скриншот': 'screenshot',
}


def fields_from_message(message):
    raw = message.get('caption') or message.get('text') or ''
    command, _, remainder = raw.partition('\n')
    if command.strip() == '/publish':
        raw = remainder
    fields = {}
    for line in raw.splitlines():
        label, separator, value = line.partition(':')
        field = LABELS.get(label.strip().casefold()) if separator else None
        if field:
            if field == 'photo_urls':
                fields[field] = '\n'.join(filter(None, (fields.get(field), value.strip())))
            elif field in fields:
                raise ValueError(f'Вкажіть «{label}» один раз.')
            else:
                fields[field] = value.strip()
        elif line.strip():
            fields['description'] = '\n'.join(filter(None, (fields.get('description'), line.strip())))
    return fields, command.strip() == '/publish'


def uah_amount(raw):
    value = re.sub(r'\s', '', raw.lower())
    value = re.sub(r'(?:грн\.?|₴|uah)$', '', value).replace(',', '.')
    if not re.fullmatch(r'[0-9]{1,8}(?:\.[0-9]{1,2})?', value):
        raise ValueError('Вкажіть точну суму у гривнях.')
    return value


def price_fields(fields):
    retail, cost = fields.get('retail'), fields.get('cost')
    if retail and 'markup' in fields:
        raise ValueError('Для націнки вкажіть «Закупівля». «Ціна» вже є кінцевою.')
    if bool(retail) == bool(cost):
        raise ValueError('Вкажіть одне поле «Ціна» або «Закупівля» у гривнях.')
    return str(publish_queue.amount(uah_amount(retail or cost))), bool(cost)


def telegram_json(client, token, method, **payload):
    response = client.post(f'{API}/bot{token}/{method}', json=payload)
    response.raise_for_status()
    result = response.json()
    if result.get('ok') is not True:
        raise ValueError('Telegram не підтвердив операцію.')
    return result['result']


def get_photo(client, token, photos):
    photo = photos[-1]
    if photo.get('file_size', 0) > MAX_PHOTO:
        raise ValueError('Фото перевищує 8 МБ.')
    path = telegram_json(client, token, 'getFile', file_id=photo['file_id']).get('file_path', '')
    if not re.fullmatch(r'photos/[A-Za-z0-9_.-]+', path):
        raise ValueError('Надішліть зображення як фото Telegram.')
    data = bytearray()
    with client.stream('GET', f'{API}/file/bot{token}/{path}') as response:
        response.raise_for_status()
        for chunk in response.iter_bytes():
            data.extend(chunk)
            if len(data) > MAX_PHOTO:
                raise ValueError('Фото перевищує 8 МБ.')
    return FileStorage(stream=BytesIO(data), filename='telegram.jpg')


def response_data(result):
    response, status = result if isinstance(result, tuple) else (result, 200)
    data = response.get_json()
    if status >= 400:
        raise ValueError(data['error'])
    return data


def listing_form(fields, draft, identity):
    price, wholesale = price_fields(fields)
    if fields.get('available', '').casefold() not in ('так', 'yes', 'в наявності'):
        raise ValueError('Підтвердьте залишок рядком «Наявність: так».')
    title = fields.get('title') or draft.get('title', '')
    size = fields.get('size') or draft.get('sizes', '')
    condition = fields.get('condition') or draft.get('condition', '')
    if not all((title, size, condition)):
        raise ValueError('Укажіть назву, розмір і стан товару.')
    description = fields.get('description') or draft.get('description', '')
    description = '\n'.join(filter(None, (description, f'Розмір: {size}', f'Стан: {condition}')))
    if len(description) < 80:
        raise ValueError('Додайте деталі одягу в полі «Опис» або надішліть фото для розпізнавання.')
    category = fields.get('category_id') or os.getenv('TELEGRAM_OLX_CATEGORY_ID', '')
    try:
        publish_queue.positive(category)
    except ValueError:
        raise ValueError('Укажіть «Категорія: ID» кінцевої категорії OLX.') from None
    markup = os.getenv('TELEGRAM_OLX_MARKUP_UAH', '')
    supplier = os.getenv('TELEGRAM_OLX_SUPPLIER_ID', '')
    if wholesale and 'markup' in fields:
        markup = uah_amount(fields['markup'])
        supplier = ''
    if wholesale and not (markup or supplier):
        raise ValueError('Для закупівельної ціни спочатку налаштуйте націнку OLX.')
    return {
        **draft, 'confirm': 'yes', 'olx_batch': 'yes',
        'analysis_token': olx_screenshots.analysis_token(identity),
        'title': title, 'description': description, 'available': 'yes', 'sizes': size,
        'olx_attributes': os.getenv('TELEGRAM_OLX_ATTRIBUTES', '[]'),
        'purchase_price': price if wholesale else '', 'olx_retail_price': '' if wholesale else price,
        'markup_uah': (markup or '0') if wholesale else '0',
        'supplier_id': supplier if wholesale else '',
        'olx_account_id': os.getenv('TELEGRAM_OLX_ACCOUNT_ID', ''),
        'olx_category_id': category,
        'city_id': os.getenv('TELEGRAM_OLX_CITY_ID', ''),
        'contact_name': os.getenv('TELEGRAM_OLX_CONTACT_NAME', ''),
        'phone': os.getenv('TELEGRAM_OLX_PHONE', ''),
        'photo_urls': fields.get('photo_urls', ''),
    }


def register(app, get_db, analyze, save):
    status_token = URLSafeSerializer(app.secret_key, salt='telegram-olx-status')

    @bp.post('/integrations/telegram/olx')
    def receive():
        token = os.getenv('TELEGRAM_OLX_BOT_TOKEN', '')
        secret = os.getenv('TELEGRAM_OLX_WEBHOOK_SECRET', '')
        owner = os.getenv('TELEGRAM_OLX_USER_ID', '')
        if not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+', token) or not secret or not owner:
            abort(404)
        if not compare_digest(request.headers.get('X-Telegram-Bot-Api-Secret-Token', '').encode(), secret.encode()):
            abort(403)
        request.max_content_length = 256_000
        update = request.get_json()
        message = update.get('message') if isinstance(update, dict) else None
        if not isinstance(message, dict):
            return '', 204
        chat = message.get('chat') or {}
        if str((message.get('from') or {}).get('id')) != owner:
            return '', 204
        chat_id = str(chat.get('id'))
        if chat.get('type') == 'private' and chat_id == owner:
            market = 'olx'
        elif chat.get('type') in ('group', 'supergroup'):
            markets = [name for name in ('olx', 'prom', 'rozetka')
                       if chat_id == os.getenv(f'TELEGRAM_{name.upper()}_CHAT_ID')]
            if len(markets) != 1:
                return '', 204
            market = markets[0]
        else:
            return '', 204
        raw = message.get('text', '').strip()
        try:
            with httpx.Client(timeout=12, follow_redirects=False) as client:
                try:
                    if raw.startswith('/status '):
                        publication_id = status_token.loads(raw.partition(' ')[2])
                        with closing(get_db()) as conn, conn.cursor() as cur:
                            cur.execute('SELECT status,olx_ad_id FROM public.publications WHERE id=%s', (publication_id,))
                            row = cur.fetchone()
                        reply = f'Статус OLX: {row[0]}.' if row else 'Публікацію не знайдено.'
                        if row and row[1]:
                            reply += f' ID оголошення OLX: {row[1]}.'
                    elif raw in ('/start', '/help'):
                        reply = HELP
                    else:
                        fields, explicit = fields_from_message(message)
                        if not explicit and os.getenv(f'TELEGRAM_{market.upper()}_AUTO_PUBLISH') != '1':
                            raise ValueError(HELP)
                        if market == 'olx' and not publish_queue.enabled():
                            raise ValueError('Надсилання OLX ще не активоване в AutoPost.')
                        if chat.get('type') != 'private' and 'markup' not in fields:
                            raise ValueError('Додайте рядок «Націнка: 250 грн» до цього товару.')
                        if message.get('media_group_id'):
                            raise ValueError('Надішліть одне фото з підписом. Додаткові фото можна додати HTTPS-посиланнями.')
                        photos = message.get('photo') or []
                        screenshot = fields.get('screenshot', '').casefold() == 'так'
                        read_screenshot_price = (screenshot and 'markup' in fields
                                                 and not fields.get('retail') and not fields.get('cost'))
                        if read_screenshot_price:
                            uah_amount(fields['markup'])
                            if not photos:
                                raise ValueError('Додайте скриншот із закупівельною ціною.')
                        else:
                            price_fields(fields)
                        if (screenshot or not photos) and not fields.get('photo_urls'):
                            raise ValueError('Додайте чисте фото товару або поле «Фото» з HTTPS-посиланням.')
                        upload = get_photo(client, token, photos) if photos else None
                        draft = {}
                        if upload and (screenshot or not all(fields.get(key) for key in ('title', 'size', 'condition', 'description'))):
                            image = ai_import.normalized_image(upload)
                            upload.stream.seek(0)
                            options = {'olx_supplier_prices': 'yes'} if read_screenshot_price else {}
                            draft = response_data(analyze([image], options))['draft']
                            if read_screenshot_price:
                                fields['cost'] = draft.get('purchase_price', '')
                                if not fields['cost']:
                                    raise ValueError('Ціну зі скриншота не визначено. Додайте рядок «Закупівля».')
                        source = f'telegram:{market}:{chat_id}:{message["message_id"]}'
                        identity = sha256(source.encode()).hexdigest()
                        photos_to_save = [upload] if upload and not screenshot else []
                        if market == 'olx':
                            form = listing_form(fields, draft, identity)
                            saved = response_data(save(form, photos_to_save))
                            reference = status_token.dumps(saved['publication_id'])
                            reply = f'Завдання OLX №{saved["publication_id"]} збережено.'
                            if not saved.get('duplicate') and 'markup' in fields:
                                total = Decimal(form['purchase_price']) + Decimal(form['markup_uah'])
                                reply += f' Ціна продажу: {total:.2f} грн.'
                            reply += f' Перевірити статус:\n/status {reference}'
                        else:
                            price, wholesale = price_fields(fields)
                            markup = uah_amount(fields.get('markup', ''))
                            if not wholesale or fields.get('available', '').casefold() not in ('так', 'yes', 'в наявності'):
                                raise ValueError('Вкажіть «Закупівля» і «Наявність: так».')
                            total = publish_queue.amount(Decimal(price) + Decimal(markup))
                            category = fields.get('category_id') or os.getenv(f'TELEGRAM_{market.upper()}_CATEGORY_ID', '')
                            publish_queue.positive(category)
                            form = {
                                **draft, **{key: fields[key] for key in ('title', 'description', 'brand', 'sku', 'quantity', 'photo_urls') if fields.get(key)},
                                'confirm': 'yes', 'draft_id': identity[:32], 'available': 'yes',
                                'purchase_price': price, 'sale_price': f'{total:.2f}',
                                'sizes': fields.get('size') or draft.get('sizes', ''),
                            }
                            if fields.get('condition'):
                                form['description'] = form.get('description', '') + '\nСтан: ' + fields['condition']
                            saved = response_data(save(form, photos_to_save, telegram_target=(market, category)))
                            target = 'Черга Prom' if market == 'prom' else 'Фід ROZETKA'
                            reply = f'{target}. Товар №{saved["product_id"]}, ціна продажу {saved["price"]} грн.'
                except (ValueError, BadSignature, ai_import.ImportErrorMessage) as error:
                    reply = str(error) if not isinstance(error, BadSignature) else 'Некоректний номер для перевірки статусу.'
                telegram_json(client, token, 'sendMessage', chat_id=chat['id'], text=reply[:4000])
        except (httpx.HTTPError, psycopg2.Error, RuntimeError, KeyError, ValueError) as error:
            app.logger.warning('Telegram OLX intake failed: %s', type(error).__name__)
            return '', 503
        return '', 204

    app.register_blueprint(bp)
