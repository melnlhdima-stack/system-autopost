"""Private Telegram intake for the existing OLX publication queue."""
from contextlib import closing
from decimal import Decimal, ROUND_CEILING
from hashlib import sha256
import hmac
from io import BytesIO
import os
import re
from unicodedata import normalize
from secrets import compare_digest, token_hex

from flask import Blueprint, abort, render_template, request, session
import httpx
from itsdangerous import BadSignature, URLSafeSerializer
import psycopg2
from psycopg2.extras import Json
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
    'Скриншот: так і чисте фото через поле Фото. У групі OLX можна відповісти на допис товару «Націнка: 250 грн». '
    'Якщо ціна постачальника неоднозначна, вкажіть «Закупівля» у дописі.'
)
LABELS = {
    'місто': 'city', 'район': 'district', 'назва': 'title', 'бренд': 'brand', 'артикул': 'sku', 'кількість': 'quantity', 'опис': 'description', 'розмір': 'size', 'стан': 'condition',
    'ціна': 'retail', 'закупівля': 'cost', 'націнка': 'markup', 'наявність': 'available',
    'категорія': 'category_id', 'фото': 'photo_urls', 'скриншот': 'screenshot',
}
SUPPLIER_CLOTHING = {
    'шапка': ('HATS', 'Шапка'),
    'джинси': ('JEANS', 'Джинси'),
    'джинсы': ('JEANS', 'Джинси'),
    'костюм': ('SUITS', 'Костюм'),
    'спортивний костюм': ('SUITS', 'Спортивний костюм'),
    'куртка': ('JACKETS', 'Куртка'),
}
SUPPLIER_CATEGORIES = {'SUITS': '2756', 'JEANS': '2823', 'JACKETS': '2821'}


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


def net_sale_price(market, cost, markup):
    commission = {'prom': Decimal('0.19'), 'rozetka': Decimal('0.21')}[market]
    return publish_queue.amount(
        ((Decimal(cost) + Decimal(markup)) / (1 - commission)).quantize(
            Decimal('0.01'), rounding=ROUND_CEILING
        )
    )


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


def remember_product(get_db, message):
    product = {key: message[key] for key in ('message_id', 'caption', 'photo', 'media_group_id')
               if key in message}
    product['chat'] = {'id': message['chat']['id']}
    with closing(get_db()) as conn, conn, conn.cursor() as cur:
        cur.execute("""DELETE FROM autopost_ai.telegram_olx_batch_context
                       WHERE chat_id=%s AND saved_at <= now()-interval '7 days'""",
                    (message['chat']['id'],))
        cur.execute("""INSERT INTO autopost_ai.telegram_olx_batch_context(chat_id,message_id,product)
                       VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""",
                    (message['chat']['id'], message['message_id'], Json(product)))


def last_product(get_db, message, album_id=None):
    with closing(get_db()) as conn, conn.cursor() as cur:
        cur.execute("""SELECT product FROM autopost_ai.telegram_olx_batch_context
                       WHERE chat_id=%s AND message_id<%s
                       AND ((%s::text IS NULL AND saved_at>now()-interval '30 minutes')
                            OR (%s::text IS NOT NULL AND product->>'media_group_id'=%s
                                AND saved_at>now()-interval '7 days'))
                       ORDER BY message_id DESC LIMIT 1""",
                    (message['chat']['id'], message['message_id'], album_id, album_id, album_id))
        row = cur.fetchone()
    return row[0] if row else None


def olx_markup_reply(message, get_db=None, *, photo_reply_markup=''):
    original = message.get('reply_to_message')
    first_line = (message.get('text') or '').strip().partition('\n')[0]
    markup_line = re.fullmatch(r'націнка(?:\s*:\s*|\s+)(.+)', normalize('NFKC', first_line), re.IGNORECASE)
    photo_reply = (photo_reply_markup and isinstance(original, dict) and message.get('photo')
                   and not message.get('caption') and not message.get('media_group_id'))
    if photo_reply:
        markup = uah_amount(photo_reply_markup)
    elif markup_line:
        markup = uah_amount(markup_line[1])
    else:
        return None
    if get_db is not None:
        if not isinstance(original, dict):
            original = last_product(get_db, message)
        elif original.get('media_group_id') and not original.get('caption'):
            saved = last_product(get_db, message, original['media_group_id'])
            if saved and saved.get('media_group_id') == original['media_group_id']:
                original = saved
    if not isinstance(original, dict):
        raise ValueError('Спочатку перешліть допис із фото та підписом у цю групу, потім вкажіть націнку.')
    current_chat = (message.get('chat') or {}).get('id')
    original_chat = (original.get('chat') or {}).get('id')
    if not current_chat or current_chat != original_chat or not original.get('message_id'):
        raise ValueError('Відповідайте на допис товару в цій самій групі.')
    if photo_reply:
        if not (original.get('caption') or original.get('text')):
            raise ValueError('Надішліть фото у відповідь на повідомлення з описом товару.')
        original = {**original, 'photo': message['photo']}
    if not original.get('photo') and not original.get('caption') and not original.get('text'):
        raise ValueError('У дописі товару потрібні фото або опис.')
    return original, markup


def supplier_drop_cost(caption):
    # For a complete outfit, ignore the separate prices for its pieces.
    caption = re.split(r'(?im)^[^\w\n]*ціни\s+якщо\s+купляти\s+окремо\b', caption, maxsplit=1)[0]
    prices = re.findall(
        r'(?im)^[^\w\n]*дроп(?:[. \t-]*ціна)?[ \t]*:[ \t]*'
        r'([0-9][0-9 \t\u00a0]*(?:[.,][0-9]{1,2})?)'
        r'[ \t]*(?:грн\.?|₴|uah)?[^\w\n]*$',
        caption,
    )
    amounts = {uah_amount(price) for price in prices}
    if len(amounts) > 1:
        raise ValueError('У дописі кілька дроп-цін. Уточніть закупівельну ціну.')
    return next(iter(amounts), '')


def supplier_listing_fields(caption):
    lines = [re.sub(r'^[^\w]+|[^\w)]+$', '', line.strip()) for line in caption.splitlines()]
    product_type = None
    for index, line in enumerate(lines):
        match = re.fullmatch(r'([\w]+(?:[ \t]+костюм)?)\s+([^:]{2,125})', line, re.IGNORECASE)
        if match and (clothing := SUPPLIER_CLOTHING.get(match[1].casefold())):
            product_type, label = clothing
            model = re.sub(r'\bфлис\b', 'на флісі', match[2], flags=re.IGNORECASE)
            title = f'{label} {model}'
            if len(title) < 16:
                adjective = 'Чоловіча' if product_type == 'JACKETS' else 'Чоловічі' if product_type == 'JEANS' else 'Чоловічий'
                title = f'{adjective} {title[0].lower()}{title[1:]}'
            break
    if product_type is None:
        return {}
    details = []
    size = ''
    for line in lines[index + 1:]:
        if re.match(r'(?i)^ціни\s+якщо\s+купляти\s+окремо\b', line):
            break
        label, separator, value = line.partition(':')
        if separator and label.strip().casefold() in {'артикул', 'колір', 'кольори', 'виробник', 'матеріал', 'склад'}:
            details.append(line)
        elif match := re.fullmatch(r'розміри?\b[: \t]+([a-zа-яіїє0-9, /–-]{1,60})', line, re.IGNORECASE):
            size = match[1].strip()
        elif match := re.fullmatch(r'арт(?:икул)?[. ]+([a-z0-9-]{2,40})', line, re.IGNORECASE):
            details.append(f'Артикул: {match[1]}')
    description = '\n'.join([title, *details, 'Напишіть, щоб уточнити деталі та наявність потрібного варіанта.'])
    return {'title': title, 'description': description, 'condition': 'новий',
            'sizes': size, 'supplier_product_type': product_type}


def listing_location(fields):
    city = fields.get('city', '').casefold() or 'київ'
    cities = {'київ': 'KYIV', 'харків': 'KHARKIV'}
    if city not in cities:
        raise ValueError('Вкажіть «Місто: Київ» або «Місто: Харків».')
    city_key = f'TELEGRAM_OLX_{cities[city]}'
    city_id = os.getenv(f'{city_key}_CITY_ID', '')
    if not city_id:
        raise ValueError(f'Налаштуйте ID міста OLX для {city}.')
    district_id = fields.get('district') or os.getenv(f'{city_key}_DISTRICT_ID', '')
    if district_id:
        try:
            publish_queue.positive(district_id)
        except ValueError:
            raise ValueError('У полі «Район» вкажіть числовий ID району OLX для вибраного міста.') from None
    return {'city_id': city_id, 'district_id': district_id}


def normalize_listing_case(value):
    # Keep mixed-case names and alphanumeric model codes from the source.
    return re.sub(r'https?://\S+|\b[^\W\d_]{2,}\b', lambda match: (
        match[0].capitalize() if match[0].isupper() else match[0]
    ), value)


def listing_form(fields, draft, identity, target):
    price, wholesale = price_fields(fields)
    if fields.get('available', '').casefold() not in ('так', 'yes', 'в наявності'):
        raise ValueError('Підтвердьте залишок рядком «Наявність: так».')
    raw_title = draft.get('title') or fields.get('title', '')
    title = publish_queue.listing_title(normalize_listing_case(raw_title), limit=140)
    size = fields.get('size') or draft.get('sizes', '')
    condition = fields.get('condition') or draft.get('condition', '')
    if not (title and condition):
        raise ValueError('Укажіть назву і стан товару.')
    description = draft.get('description') or fields.get('description', '')
    description = '\n'.join(filter(None, (description, f'Розмір: {size}' if size else '', f'Стан: {condition}')))
    if len(description) < 80:
        raise ValueError('Додайте деталі одягу в полі «Опис» або надішліть фото для розпізнавання.')
    product_type = draft.get('supplier_product_type')
    category = fields.get('category_id')
    if not category and product_type in SUPPLIER_CATEGORIES:
        default_category = SUPPLIER_CATEGORIES[product_type]
        category = os.getenv(f'TELEGRAM_{target.upper()}_{product_type}_CATEGORY_ID') or default_category
    if not category:
        category = os.getenv(f'TELEGRAM_{target.upper()}_CATEGORY_ID', '')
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
        'title': title, 'description': normalize_listing_case(description),
        'available': 'yes', 'sizes': size, 'quantity': '1',
        'brand': fields.get('brand') or draft.get('brand', ''),
        'condition': condition,
        'olx_attributes': os.getenv('TELEGRAM_OLX_ATTRIBUTES', '[]'),
        'purchase_price': price if wholesale else '', 'olx_retail_price': '' if wholesale else price,
        'markup_uah': (markup or '0') if wholesale else '0',
        'supplier_id': supplier if wholesale else '',
        'olx_account_id': os.getenv(f'TELEGRAM_{target.upper()}_ACCOUNT_ID', ''),
        'olx_category_id': category,
        **listing_location(fields),
        **{field: os.getenv(f'TELEGRAM_{target.upper()}_{field.upper()}')
                  or os.getenv(f'TELEGRAM_OLX_{field.upper()}', '')
           for field in ('contact_name', 'phone')},
        'photo_urls': fields.get('photo_urls', ''),
    }


def register(app, get_db, analyze, save):
    status_token = URLSafeSerializer(app.secret_key, salt='telegram-olx-status')

    def webhook_secret():
        explicit = os.getenv('TELEGRAM_OLX_WEBHOOK_SECRET', '')
        app_key = app.secret_key
        if explicit or not app_key:
            return explicit
        key = app_key.encode() if isinstance(app_key, str) else app_key
        return hmac.new(key, b'telegram-olx-webhook-v1', sha256).hexdigest()

    @bp.route('/integrations/telegram/setup', methods=['GET', 'POST'])
    def setup():
        csrf = session.setdefault('csrf', token_hex(32))
        pairs = {}
        note = ''
        if request.method == 'POST':
            token = os.getenv('TELEGRAM_OLX_BOT_TOKEN', '')
            if not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+', token):
                abort(503, description='Збережіть токен окремого бота в Render.')
            try:
                with httpx.Client(timeout=8, follow_redirects=False) as client:
                    bot = telegram_json(client, token, 'getMe')
                    username = bot['username']
                    if username.casefold() != 'melnuchyk_market_autopost_bot':
                        raise ValueError('У Render збережено токен іншого бота.')
                    if request.form.get('action') == 'register':
                        keys = dict(olx='OLX', olx2='OLX2', prom='PROM', rozetka='ROZETKA')
                        ids = [os.getenv(f'TELEGRAM_{name}_CHAT_ID', '') for name in keys.values()]
                        owner = os.getenv('TELEGRAM_OLX_USER_ID', '')
                        if (len(set(ids)) != 4 or not all(re.fullmatch(r'-[0-9]+', value) for value in ids)
                                or not re.fullmatch(r'[0-9]+', owner) or not webhook_secret()):
                            raise ValueError('Спочатку збережіть у Render чотири ID груп і ID власника.')
                        telegram_json(client, token, 'setWebhook',
                                      url='https://system-autopost.onrender.com/integrations/telegram/olx',
                                      secret_token=webhook_secret(), allowed_updates=['message'])
                        note = 'Telegram підтвердив підключення webhook.'
                    else:
                        info = telegram_json(client, token, 'getWebhookInfo')
                        if info.get('url'):
                            raise ValueError('Webhook уже підключений. Використайте раніше збережені ID груп.')
                        updates = telegram_json(client, token, 'getUpdates', limit=100, allowed_updates=['message'])
                        for update in updates:
                            message = update.get('message') or {}
                            chat = message.get('chat') or {}
                            sender = message.get('from') or {}
                            command = re.fullmatch(r'/bind_(olx|olx2|prom|rozetka)@' + re.escape(username),
                                                   message.get('text', ''), flags=re.IGNORECASE)
                            if (command and chat.get('type') in ('group', 'supergroup')
                                    and type(chat.get('id')) is int and type(sender.get('id')) is int):
                                pairs[command[1].lower()] = (chat['id'], sender['id'])
                        note = 'Знайдено групи.' if pairs else 'Команди прив’язки ще не отримано.'
            except (httpx.HTTPError, KeyError):
                note = 'Не вдалося отримати підтвердження Telegram. Перевірте токен і повторіть.'
            except ValueError as error:
                note = str(error)
        return render_template('telegram_setup.html', csrf=csrf, pairs=pairs, note=note)

    @bp.post('/integrations/telegram/olx')
    def receive():
        token = os.getenv('TELEGRAM_OLX_BOT_TOKEN', '')
        secret = webhook_secret()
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
            target = 'olx'
        elif chat.get('type') in ('group', 'supergroup'):
            markets = [name for name in ('olx', 'olx2', 'prom', 'rozetka')
                       if chat_id == os.getenv(f'TELEGRAM_{name.upper()}_CHAT_ID')]
            if len(markets) != 1:
                return '', 204
            target = markets[0]
        else:
            return '', 204
        market = 'olx' if target == 'olx2' else target
        raw = message.get('text', '').strip()
        try:
            with httpx.Client(timeout=12, follow_redirects=False) as client:
                try:
                    if raw.startswith('/retry ') and market == 'olx':
                        publication_id = status_token.loads(raw.partition(' ')[2])
                        account_id = publish_queue.positive(os.getenv(f'TELEGRAM_{target.upper()}_ACCOUNT_ID', ''))
                        outcome = publish_queue.retry_review(get_db, publication_id, account_id)
                        state = outcome[0]['state'] if outcome else 'queued'
                        reply = {
                            'submitted': f'Оголошення №{publication_id} знайдено або передано в OLX.',
                            'review': f'Оголошення №{publication_id} потребує перевірки в AutoPost.',
                            'queued': f'Оголошення №{publication_id} поставлено в чергу.',
                        }[state]
                    elif raw.startswith('/status '):
                        publication_id = status_token.loads(raw.partition(' ')[2])
                        with closing(get_db()) as conn, conn.cursor() as cur:
                            cur.execute('SELECT status,olx_ad_id FROM public.publications WHERE id=%s', (publication_id,))
                            row = cur.fetchone()
                        reply = f'Статус OLX: {row[0]}.' if row else 'Публікацію не знайдено.'
                        if row and row[1]:
                            reply += f' ID оголошення OLX: {row[1]}.'
                    elif raw in ('/start', '/help'):
                        reply = HELP
                    elif market == 'olx' and message.get('media_group_id') and not message.get('caption'):
                        return '', 204
                    elif (market == 'olx' and chat.get('type') != 'private' and message.get('photo')
                          and message.get('caption') and not message['caption'].lstrip().startswith('/publish')):
                        remember_product(get_db, message)
                        reply = 'Товар отримано. Відповідайте на цей допис або одразу надішліть «Націнка: 390 грн».'
                    else:
                        product = message
                        markup_reply = None
                        if market == 'olx':
                            photo_reply_markup = ''
                            if target == 'olx' and chat.get('type') != 'private':
                                photo_reply_markup = os.getenv('TELEGRAM_OLX_PHOTO_REPLY_MARKUP_UAH', '')
                            markup_reply = olx_markup_reply(message, get_db, photo_reply_markup=photo_reply_markup)
                        if markup_reply:
                            product, markup = markup_reply
                        fields, explicit = fields_from_message(product)
                        reply_fields = {}
                        if markup_reply:
                            reply_details = message.get('text', '').partition('\n')[2]
                            if reply_details:
                                reply_fields, _ = fields_from_message({'text': reply_details})
                                fields.update({key: reply_fields[key]
                                               for key in ('title', 'description', 'brand', 'category_id')
                                               if reply_fields.get(key)})
                            fields['markup'] = markup
                            explicit = True
                            if not fields.get('cost') and not fields.get('retail'):
                                cost = supplier_drop_cost(product.get('caption') or product.get('text') or '')
                                if cost:
                                    fields['cost'] = cost
                            # A markup reply is the seller's instruction to list this item.
                            fields.setdefault('available', 'так')
                            if fields.get('retail') and not fields.get('cost'):
                                raise ValueError('Позначте закупівельну ціну рядком «Закупівля», щоб додати до неї націнку.')
                        if not explicit and os.getenv(f'TELEGRAM_{target.upper()}_AUTO_PUBLISH') != '1':
                            raise ValueError(HELP)
                        if market == 'olx' and not publish_queue.enabled():
                            raise ValueError('Надсилання OLX ще не активоване в AutoPost.')
                        if chat.get('type') != 'private' and 'markup' not in fields:
                            raise ValueError('Додайте рядок «Націнка: 250 грн» до цього товару.')
                        if product.get('media_group_id'):
                            if not markup_reply:
                                raise ValueError('Відповідайте «Націнка: 250 грн» на фото альбому з підписом.')
                            if not product.get('caption'):
                                raise ValueError('Відповідайте на фото альбому, під яким є опис товару.')
                        photos = product.get('photo') or []
                        screenshot = fields.get('screenshot', '').casefold() == 'так'
                        read_purchase_price = ((screenshot or markup_reply) and 'markup' in fields
                                                 and not fields.get('retail') and not fields.get('cost'))
                        if read_purchase_price:
                            uah_amount(fields['markup'])
                            if not photos:
                                raise ValueError('Додайте фото або скриншот із закупівельною ціною.')
                        else:
                            price_fields(fields)
                        if (screenshot or not photos) and not fields.get('photo_urls'):
                            raise ValueError('Додайте чисте фото товару або поле «Фото» з HTTPS-посиланням.')
                        upload = get_photo(client, token, photos) if photos else None
                        draft = {}
                        if upload and market == 'olx' and not screenshot and not read_purchase_price:
                            caption = product.get('caption') or product.get('text') or ''
                            if markup_reply and supplier_drop_cost(caption):
                                supplier_fields = supplier_listing_fields(caption)
                                if supplier_fields:
                                    draft = {**supplier_fields, 'title': fields.get('title') or supplier_fields['title']}
                                    if reply_fields.get('description'):
                                        draft['description'] = reply_fields['description']
                            if not draft and fields.get('title') and fields.get('condition') and len(fields.get('description', '')) >= 80:
                                draft = {key: fields[key] for key in ('title', 'description', 'condition')}
                        if upload and not draft:
                            image = ai_import.normalized_image(upload)
                            upload.stream.seek(0)
                            options = {'telegram_market': market, 'telegram_product_text': '\n'.join(
                                f'{label}: {fields[key]}' for label, key in LABELS.items()
                                if key in ('title', 'description', 'size', 'condition', 'brand', 'sku') and fields.get(key)
                            )}
                            if read_purchase_price:
                                options['olx_supplier_prices'] = 'yes'
                            draft = response_data(analyze([image], options))['draft']
                            if read_purchase_price:
                                fields['cost'] = draft.get('purchase_price', '')
                                if not fields['cost']:
                                    raise ValueError('Закупівельну ціну не визначено. Додайте рядок «Закупівля».')
                        product_id = product.get('media_group_id') or product['message_id']
                        source = f'telegram:{target}:{chat_id}:{product_id}'
                        identity = sha256(source.encode()).hexdigest()
                        photos_to_save = [upload] if upload and not screenshot else []
                        if target == 'olx2' and os.getenv('TELEGRAM_OLX2_ACCOUNT_ID') == os.getenv('TELEGRAM_OLX_ACCOUNT_ID'):
                            raise ValueError('Для другої групи OLX підключіть інший акаунт.')
                        if market == 'olx':
                            form = listing_form(fields, draft, identity, target)
                            saved = response_data(save(form, photos_to_save))
                            publication_id = saved['publication_id']
                            reference = status_token.dumps(publication_id)
                            reply = f'Завдання OLX №{publication_id} збережено.'
                            if not saved.get('duplicate'):
                                results = publish_queue.run_due(get_db, limit=1, publication_id=publication_id)
                                if results and results[0]['state'] == 'submitted':
                                    reply = f'Оголошення №{publication_id} передано в OLX.'
                                elif results and results[0]['state'] == 'review':
                                    reply = f'Оголошення №{publication_id} потребує перевірки в AutoPost.'
                            if not saved.get('duplicate') and 'markup' in fields:
                                total = Decimal(form['purchase_price']) + Decimal(form['markup_uah'])
                                reply += f' Ціна продажу: {total:.2f} грн.'
                            reply += f' Перевірити статус:\n/status {reference}'
                        else:
                            price, wholesale = price_fields(fields)
                            markup = uah_amount(fields.get('markup', ''))
                            if not wholesale or fields.get('available', '').casefold() not in ('так', 'yes', 'в наявності'):
                                raise ValueError('Вкажіть «Закупівля» і «Наявність: так».')
                            total = net_sale_price(market, price, markup)
                            if market == 'rozetka':
                                raise ValueError(
                                    f'Ціна з комісією ROZETKA 21%: {total:.2f} грн. '
                                    'Для подачі картки у вкладку модерації потрібно підключити API створення товарів.'
                                )
                            category = fields.get('category_id') or os.getenv(f'TELEGRAM_{market.upper()}_CATEGORY_ID', '')
                            publish_queue.positive(category)
                            form = {
                                **draft, **{key: fields[key] for key in ('title', 'description', 'brand', 'sku', 'photo_urls') if fields.get(key)},
                                'confirm': 'yes', 'draft_id': identity[:32], 'available': 'yes', 'quantity': '1',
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
