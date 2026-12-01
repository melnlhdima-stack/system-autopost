"""Documented Prom seller API operations."""
import json
import os
import re
from secrets import token_hex
from urllib.error import HTTPError
from urllib.parse import quote

from cryptography.fernet import Fernet, InvalidToken

from ai_import import request_json

BASE = 'https://my.prom.ua/api/v1'
IMPORT_FIELDS = ['name', 'name_ua', 'sku', 'price', 'images_urls', 'presence',
                 'quantity_in_stock', 'description', 'description_ua', 'keywords',
                 'keywords_ua', 'attributes']


def cipher():
    try:
        return Fernet(os.getenv('PROM_STORE_TOKEN_KEY', '').encode())
    except ValueError:
        raise ValueError('У Render потрібно налаштувати PROM_STORE_TOKEN_KEY.') from None


def token_for(value):
    try:
        return cipher().decrypt(bytes(value)).decode()
    except (InvalidToken, UnicodeError):
        raise ValueError('Не вдалося розшифрувати токен магазину.') from None


def call(token, path, body=None):
    method = 'GET' if body is None else 'POST'
    return request_json(method, BASE + path, token,
                        None if body is None else json.dumps(body).encode(), timeout=20)


def import_file(token, xml):
    boundary = 'sap-' + token_hex(24)
    options = json.dumps({'only_update': False, 'mark_missing_product_as': 'none',
                          'updated_fields': IMPORT_FIELDS}).encode()
    body = b''.join((
        f'--{boundary}\r\nContent-Disposition: form-data; name="data"\r\n'
        'Content-Type: application/json\r\n\r\n'.encode(),
        options, b'\r\n',
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="product.xml"\r\n'
        'Content-Type: application/xml\r\n\r\n'.encode(),
        xml, f'\r\n--{boundary}--\r\n'.encode(),
    ))
    result = request_json('POST', BASE + '/products/import_file', token, body,
                          content_type=f'multipart/form-data; boundary={boundary}', timeout=30)
    if not isinstance(result, dict):
        raise ValueError('Invalid import response')
    import_id = str(result.get('id', ''))
    if result.get('status') == 'error':
        return None
    if result.get('status') != 'success' or not re.fullmatch(r'[0-9]{1,30}', import_id):
        raise ValueError('Invalid import response')
    return import_id


def remote_product(token, external_id):
    try:
        result = call(token, '/products/by_external_id/' + quote(external_id, safe=''))
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    product = result.get('product') if isinstance(result, dict) else None
    if (not isinstance(product, dict) or type(product.get('id')) is not int
            or product['id'] <= 0 or product.get('external_id', external_id) != external_id):
        raise ValueError('Invalid product response')
    return product


def error_label(error):
    return f'HTTP {error.code}' if isinstance(error, HTTPError) else type(error).__name__
