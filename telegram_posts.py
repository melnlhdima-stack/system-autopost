"""Screenshot-to-channel posting for the Telegram store."""
import base64
from contextlib import closing
from io import BytesIO
from hashlib import sha256
import json
import os
import re
from secrets import token_hex

from flask import Blueprint, current_app, jsonify, render_template, request, session
import httpx
from itsdangerous import BadSignature, URLSafeTimedSerializer
from PIL import Image
import psycopg2
from psycopg2.extras import RealDictCursor

import ai_import
import marketplace_pricing
from publish_queue import amount, positive

MANAGER = 'https://t.me/mad3r_29'
PHOTO_LIMIT = 6


def destination():
    token = os.getenv('TELEGRAM_STORE_BOT_TOKEN', '').strip()
    channel = os.getenv('TELEGRAM_STORE_CHAT_ID', '').strip()
    if not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+', token):
        return None
    if not re.fullmatch(r'-100[0-9]+|@[A-Za-z0-9_]{5,}', channel) or channel.lower() == '@mad3r_29':
        return None
    return token, channel


def caption(sizes, price):
    return (f'Розміри: {sizes}\n\nЦіна: {price.normalize():f} грн\n\n'
            f'Писати до менеджера:\n@mad3r_29 ⚜️')


def quote(cur, form):
    supplier_id = positive(form.get('supplier_id'))
    group = form.get('pricing_group')
    if group not in marketplace_pricing.GROUPS:
        raise ValueError('Оберіть категорію для розрахунку ціни.')
    cost = amount(form.get('purchase_price'))
    config = marketplace_pricing.read(cur, 'telegram', supplier_id)
    if not config or group not in config['rules'].get('groups', {}):
        raise ValueError('Спочатку задайте чистий прибуток для цієї категорії в цінах Telegram.')
    return amount(marketplace_pricing.adjusted_price({
        'purchase_price': cost, 'sale_price': cost, 'pricing_group': group,
    }, config))


def send(destination_settings, images, message):
    token, channel = destination_settings
    files = {f'image{i}': (f'image{i}.jpg', data, 'image/jpeg') for i, data in enumerate(images)}
    media = [f'attach://{key}' for key in files]
    if len(media) == 1:
        method = 'sendPhoto'
        files = {'photo': files['image0']}
        data = {'chat_id': channel, 'caption': message}
    else:
        method = 'sendMediaGroup'
        album = [{'type': 'photo', 'media': value} for value in media]
        album[0]['caption'] = message
        data = {'chat_id': channel, 'media': json.dumps(album, ensure_ascii=False)}
    response = httpx.post(f'https://api.telegram.org/bot{token}/{method}', data=data, files=files, timeout=20)
    response.raise_for_status()
    if response.json().get('ok') is not True:
        raise ValueError('Telegram did not confirm delivery')


def crop_photos(images, boxes):
    crops = []
    seen = set()
    for box in boxes:
        index, left, top, right, bottom = (
            box[key] for key in ('image', 'left', 'top', 'right', 'bottom')
        )
        if not (0 <= index < len(images) and 0 <= left < right <= 1000 and 0 <= top < bottom <= 1000):
            continue
        with Image.open(BytesIO(images[index])) as image:
            width, height = image.size
            crop = image.crop((left * width // 1000, top * height // 1000,
                               right * width // 1000, bottom * height // 1000))
            if min(crop.size) < 80 or max(crop.size) > 20 * min(crop.size):
                continue
            data = BytesIO()
            crop.save(data, format='JPEG', quality=90)
        photo = data.getvalue()
        digest = sha256(photo).hexdigest()
        if digest not in seen:
            crops.append(photo)
            seen.add(digest)
        if len(crops) == PHOTO_LIMIT:
            break
    return crops


def serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt='telegram-store-screenshot')


def register(app, get_db):
    bp = Blueprint('telegram_posts', __name__)

    @bp.get('/telegram')
    def workspace():
        session.setdefault('csrf', token_hex(32))
        try:
            with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute('SELECT id,name FROM public.suppliers ORDER BY name,id')
                suppliers = cur.fetchall()
        except (psycopg2.Error, RuntimeError):
            return 'Не вдалося завантажити постачальників.', 503
        return render_template('index.html', page='telegram', csrf=session['csrf'], suppliers=suppliers,
                               groups=marketplace_pricing.GROUPS, connected=bool(destination()), manager=MANAGER)

    @bp.post('/telegram/sizes')
    def sizes():
        try:
            files = request.files.getlist('screenshots')
            if not 1 <= len(files) <= ai_import.SCREENSHOT_LIMIT:
                raise ValueError(f'Додайте від 1 до {ai_import.SCREENSHOT_LIMIT} скриншотів одного товару.')
            images = [ai_import.normalized_image(file) for file in files]
            result, _ = ai_import.analyze_images(images, telegram=True)
            photos = crop_photos(images, result['photos'])
            if not photos:
                raise ValueError('Фото товару не вдалося виділити. Спробуйте скриншот, де добре видно фото товару.')
            hashes = sorted({sha256(image).hexdigest() for image in images})
            fingerprint = sha256(''.join(hashes).encode()).hexdigest()
            source = serializer().dumps({'fingerprint': fingerprint,
                                         'photos': [sha256(photo).hexdigest() for photo in photos]})
            return jsonify(sizes=result['sizes'], purchase_price=result['purchase_price'], source=source,
                           photos=[base64.b64encode(photo).decode('ascii') for photo in photos])
        except (ValueError, ai_import.ImportErrorMessage) as error:
            return jsonify(error=str(error)), 400

    @bp.post('/telegram/post')
    def post():
        try:
            form = request.form
            sizes = ' '.join(form.get('sizes', '').split())
            if not sizes or len(sizes) > 200 or any(ord(char) < 32 for char in sizes):
                raise ValueError('Укажіть розміри товару, до 200 символів.')
            with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                price = quote(cur, form)
            message = caption(sizes, price)
            if form.get('confirm') != 'yes':
                return jsonify(caption=message, price=str(price))
            settings = destination()
            if not settings:
                return jsonify(error='Підключіть бота й канал магазину на сервері.'), 409
            if form.get('expected_caption') != message:
                return jsonify(error='Дані змінилися. Оновіть попередній перегляд і підтвердьте допис.'), 409
            try:
                source = serializer().loads(form.get('source', ''), max_age=7 * 24 * 3600)
            except BadSignature:
                raise ValueError('Спочатку розпізнайте розміри зі скриншота.') from None
            uploads = request.files.getlist('photos')
            if not isinstance(source, dict) or not 1 <= len(uploads) <= PHOTO_LIMIT:
                raise ValueError('Повторіть розпізнавання фото зі скриншота.')
            images = [upload.stream.read(ai_import.FILE_LIMIT + 1) for upload in uploads]
            if any(len(image) > ai_import.FILE_LIMIT for image in images) or [
                sha256(image).hexdigest() for image in images
            ] != source['photos']:
                raise ValueError('Фото змінилися. Повторіть розпізнавання зі скриншота.')
            post_id = sha256(f"{settings[1].lower()}:{source['fingerprint']}".encode()).hexdigest()
            with closing(get_db()) as conn, conn:
                with conn.cursor() as cur:
                    cur.execute("""INSERT INTO autopost_ai.telegram_posts (id,status) VALUES (%s,'sending')
                                   ON CONFLICT DO NOTHING RETURNING id""", (post_id,))
                    if not cur.fetchone():
                        cur.execute('SELECT status FROM autopost_ai.telegram_posts WHERE id=%s', (post_id,))
                        if cur.fetchone()[0] == 'published':
                            return jsonify(message='Цей допис уже опубліковано.')
                        return jsonify(error='Допис уже відправляється або потребує перевірки в каналі.'), 409
                conn.commit()
                try:
                    send(settings, images, message)
                    status = 'published'
                except httpx.HTTPStatusError as error:
                    if 400 <= error.response.status_code < 500:
                        with conn.cursor() as cur:
                            cur.execute('DELETE FROM autopost_ai.telegram_posts WHERE id=%s', (post_id,))
                        return jsonify(error='Telegram відхилив допис. Перевірте права бота та фото й повторіть.'), 502
                    status = 'review'
                except (httpx.RequestError, ValueError):
                    status = 'review'
                with conn.cursor() as cur:
                    cur.execute('UPDATE autopost_ai.telegram_posts SET status=%s WHERE id=%s', (status, post_id))
            if status == 'review':
                return jsonify(error='Telegram не підтвердив доставку. Перевірте допис у каналі.'), 502
            return jsonify(message='Допис опубліковано в Telegram.')
        except (ValueError, ai_import.ImportErrorMessage) as error:
            return jsonify(error=str(error)), 400
        except (psycopg2.Error, RuntimeError):
            return jsonify(error='Не вдалося завершити операцію. Перед повтором перевірте канал.'), 503

    app.register_blueprint(bp)
