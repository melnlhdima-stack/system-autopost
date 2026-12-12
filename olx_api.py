"""OLX Ukraine Partner API transport; callers must securely store user tokens.

No paid features, advert writes, or automatic retries are provided here.
"""
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler

BASE = 'https://www.olx.ua'
TOKEN_URL = BASE + '/api/open/oauth/token'
AUTH_URL = BASE + '/oauth/authorize'
SCOPE = 'v2 read write'
MAX_RESPONSE = 2 * 1024 * 1024

class OLXError(Exception):
    pass

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def callback_uri(value):
    try:
        u = urlsplit(value)
        if (u.scheme == 'https' and u.hostname and u.username is None and u.password is None
                and u.port in (None, 443) and not u.query and not u.fragment
                and u.path == '/auth/olx/callback'):
            return value
    except ValueError:
        pass
    raise ValueError('Invalid configured OLX callback URI')

def authorization_url(client_id, redirect_uri, state):
    if not client_id or not re.fullmatch(r'[A-Za-z0-9_-]{32,128}', state):
        raise ValueError('Missing client ID or invalid OAuth state')
    return AUTH_URL + '?' + urlencode(dict(client_id=client_id, response_type='code',
        state=state, scope=SCOPE, redirect_uri=callback_uri(redirect_uri)))

def advert_error_detail(response, payload):
    """Report only known request field names, never values or API messages."""
    try:
        body = json.loads(response.read(16_384))
    except (ValueError, UnicodeError, OSError):
        return ''
    if not isinstance(body, dict):
        return ''
    error = body.get('error')
    if not isinstance(error, dict):
        error = body
    fields = set()
    attribute_codes = {attr['code'] for attr in payload.get('attributes', [])
                       if isinstance(attr, dict) and isinstance(attr.get('code'), str)}
    for key in ('validation', 'errors', 'details', 'violations'):
        items = error.get(key)
        if isinstance(items, dict):
            fields.update(items.keys() & payload.keys())
        elif isinstance(items, list):
            for item in items:
                if isinstance(item, dict):
                    for field_key in ('field', 'path', 'property', 'propertyPath'):
                        field = item.get(field_key)
                        if isinstance(field, str):
                            root = re.split(r'[.\[]', field, maxsplit=1)[0]
                            if root in payload:
                                fields.add(root)
                            elif field.startswith('params.') and field[7:] in attribute_codes:
                                fields.add(field)
    code = error.get('code')
    allowed_codes = ('validation_error', 'invalid_request', 'invalid_data', 'bad_request', 'validation_failed')
    parts = [code] if code in allowed_codes else []
    documented_details = {
        'Image error: Remote file not exists': 'OLX could not fetch an image',
        'Image error: Image limit exceeded': 'OLX image limit exceeded',
        'Invalid owner in token': 'OLX token has no advert owner',
        "Category with given ID doesn't exists": 'OLX category does not exist',
        'Partner is not allowed to use external URL': 'OLX rejected external URL',
    }
    detail = error.get('detail')
    if isinstance(detail, str) and detail in documented_details:
        parts.append(documented_details[detail])
    if fields:
        parts.append('fields: ' + ', '.join(sorted(fields)))
    return ' (' + '; '.join(parts) + ')' if parts else ''


def request_json(url, method='GET', payload=None, token=None):
    if urlsplit(url).netloc != 'www.olx.ua' or urlsplit(url).scheme != 'https':
        raise ValueError('Unexpected OLX API origin')
    headers = {'Accept': 'application/json', 'Version': '2.0'}
    if token:
        if not isinstance(token, str) or not re.fullmatch(r'[!-~]{1,4096}', token):
            raise ValueError('Invalid bearer token')
        headers['Authorization'] = 'Bearer ' + token
    body = None
    if payload is not None:
        headers['Content-Type'] = 'application/json'
        body = json.dumps(payload).encode()
    req = Request(url, data=body, headers=headers, method=method)
    try:
        with build_opener(NoRedirect()).open(req, timeout=15) as response:
            data = response.read(MAX_RESPONSE + 1)
            if response.status == 204 and not data:
                return {}
        if len(data) > MAX_RESPONSE:
            raise OLXError('OLX response exceeds size limit')
        return json.loads(data)
    except HTTPError as exc:
        code = exc.code
        try:
            detail = advert_error_detail(exc, payload) if (
                code == 400 and method == 'POST' and url == BASE + '/api/partner/adverts'
                and isinstance(payload, dict)
            ) else ''
        finally:
            exc.close()
        raise OLXError(f'OLX HTTP {code}{detail}') from None
    except (URLError, OSError, ValueError):
        raise OLXError('OLX connection or response failed') from None

def exchange_code(client_id, client_secret, redirect_uri, code):
    if not all((client_id, client_secret, code)) or len(code) > 4096:
        raise ValueError('Missing OAuth configuration or code')
    return validate_tokens(request_json(TOKEN_URL, 'POST', dict(
        grant_type='authorization_code', client_id=client_id,
        client_secret=client_secret, code=code, scope=SCOPE,
        redirect_uri=callback_uri(redirect_uri))))

def refresh(client_id, client_secret, refresh_token):
    if not all((client_id, client_secret, refresh_token)):
        raise ValueError('Missing refresh configuration')
    return validate_tokens(request_json(TOKEN_URL, 'POST', dict(
        grant_type='refresh_token', client_id=client_id,
        client_secret=client_secret, refresh_token=refresh_token)))

def validate_tokens(data):
    if not isinstance(data, dict):
        raise OLXError('Invalid OAuth response')
    if (str(data.get('token_type', '')).lower() != 'bearer'
            or not {'v2','read','write'} <= set(str(data.get('scope', '')).split())
            or type(data.get('expires_in')) is not int or not 0 < data['expires_in'] <= 2678400
            or any(not isinstance(data.get(k), str) or not re.fullmatch(r'[!-~]{1,4096}', data[k])
                   for k in ('access_token','refresh_token'))):
        raise OLXError('Invalid or insufficient OAuth response')
    return {k: data[k] for k in ('access_token','refresh_token','expires_in','scope')}

def user_identity(token):
    data = request_json(BASE + '/api/partner/users/me', token=token)
    if not isinstance(data, dict):
        raise OLXError('Invalid OLX identity')
    user = data.get('data', data)
    if not isinstance(user, dict) or type(user.get('id')) is not int or user['id'] <= 0:
        raise OLXError('Invalid OLX identity')
    return user['id']

def categories(token, parent_id=None):
    if parent_id is not None and (type(parent_id) is not int or parent_id <= 0):
        raise ValueError('Invalid category ID')
    query = '?' + urlencode({'parent_id': parent_id}) if parent_id is not None else ''
    return request_json(BASE + '/api/partner/categories' + query, token=token)

def category_attributes(token, category_id):
    if type(category_id) is not int or category_id <= 0:
        raise ValueError('Invalid category ID')
    return request_json(BASE + f'/api/partner/categories/{category_id}/attributes', token=token)


def category(token, category_id):
    if type(category_id) is not int or category_id <= 0:
        raise ValueError('Invalid category ID')
    raw = request_json(BASE + f'/api/partner/categories/{category_id}', token=token)
    result = raw.get('data', raw) if isinstance(raw, dict) else None
    if not isinstance(result, dict) or result.get('id') != category_id:
        raise OLXError('Invalid category response')
    return result


def check_category_read(token):
    """Read one leaf and its attribute definitions through the partner API."""
    parent = None
    seen = set()
    for _ in range(6):
        raw = categories(token, parent)
        entries = raw.get('data') if isinstance(raw, dict) else raw
        if not isinstance(entries, list):
            break
        nodes = [entry for entry in entries if isinstance(entry, dict)
                 and type(entry.get('id')) is int and entry['id'] > 0 and entry['id'] not in seen]
        if not nodes:
            break
        leaf = next((entry for entry in nodes if entry.get('is_leaf') is True), None)
        parent = (leaf or nodes[0])['id']
        seen.add(parent)
        if leaf:
            raw = category_attributes(token, parent)
            definitions = raw.get('data') if isinstance(raw, dict) else raw
            if isinstance(definitions, list) and all(isinstance(entry, dict) for entry in definitions):
                return parent
            break
    raise OLXError('Unable to verify OLX categories and attributes')


ATTRIBUTE_NAMES = {
    'бренд': ('brand', 'виробник'),
    'колір': ('color', 'цвет'),
    'розмір': ('size', 'sizes', 'розміри', 'размер'),
    'сезон': ('season',),
    'матеріал': ('material', 'материал'),
    'модель': ('model',),
    'стан': ('condition', 'state'), 'стать': ('gender', 'для кого'),
    'крій': ('fit', 'фасон'), 'застібка': ('closure', 'тип застібки'),
    'візерунок': ('pattern', 'принт'), 'країна виробництва': ('country', 'країна-виробник'),
    'підкладка': ('lining',), 'утеплювач': ('insulation', 'наповнювач'),
    'вид одягу': ('clothing_type', 'тип одягу'),
}


def matching_catalog_option(definition, facts):
    options = definition.get('values')
    if not isinstance(options, list):
        return None
    label = str(definition.get('label') or definition.get('name') or '').strip().casefold()
    code_name = definition['code'].casefold()
    names = {code_name, label}
    for canonical, aliases in ATTRIBUTE_NAMES.items():
        if label in (canonical, *aliases) or code_name in aliases:
            names.update((canonical, *aliases))
    candidates = {facts[name] for name in names if isinstance(facts.get(name), str) and facts[name]}
    if names.intersection(('стан', 'condition', 'state')):
        condition_values = {
            'новий': 'new', 'нова': 'new', 'нове': 'new', 'нові': 'new',
            'вживаний': 'used', 'вживана': 'used', 'вживане': 'used', 'вживані': 'used',
        }
        candidates.update(condition_values.get(value.strip().casefold(), value) for value in tuple(candidates))
    matches = set()
    for option in options:
        if not isinstance(option, dict) or not isinstance(option.get('code'), str):
            continue
        code = option['code']
        labels = {str(option.get(key) or '').strip().casefold() for key in ('code', 'label', 'name')}
        if code and any(value.strip().casefold() in labels for value in candidates):
            matches.add(code)
    return next(iter(matches)) if len(matches) == 1 else None


def validate_category(token, payload, catalog_facts=None):
    """Fail closed on non-leaf categories and missing mandatory attributes."""
    cid = payload['category_id']
    selected = category(token, cid)
    if selected.get('is_leaf') is not True:
        raise OLXError('Select a leaf category')
    limit = selected.get('photos_limit')
    if type(limit) is not int or limit < len(payload.get('images',[])):
        raise OLXError('Category photo limit exceeded')
    raw = category_attributes(token,cid)
    definitions = raw.get('data') if isinstance(raw,dict) else raw
    if not isinstance(definitions,list):
        raise OLXError('Invalid category attribute definitions')
    supplied = {a['code']:a for a in payload.get('attributes',[])}
    facts = {str(key).strip().casefold(): value for key, value in (catalog_facts or {}).items()}
    inferred = []
    known = set()
    for d in definitions:
        if not isinstance(d,dict) or not isinstance(d.get('code'),str) or not isinstance(d.get('validation'),dict):
            raise OLXError('Invalid category attribute definition')
        code,v = d['code'],d['validation']
        known.add(code)
        kind = v.get('type')
        if kind in ('price','salary'):
            if v.get('required') is True and not payload.get(kind):
                raise OLXError('Required price or salary missing')
            continue
        attr = supplied.get(code)
        if attr is None:
            option = matching_catalog_option(d, facts)
            if option is not None:
                attr = {'code': code, 'value': option}
                inferred.append(attr)
        if attr is None:
            if v.get('required') is True:
                raise OLXError(f'Required category attribute missing: {code}' if re.fullmatch(r'[A-Za-z0-9_-]{1,64}', code) else 'Required category attribute missing')
            continue
        values = attr.get('values') if 'values' in attr else [attr.get('value')]
        if not values or any(x is None or x=='' for x in values):
            raise OLXError('Empty category attribute')
        if len(values)>1 and v.get('allow_multiple_values') is not True:
            raise OLXError('Multiple values not permitted')
    if set(supplied)-known:
        raise OLXError('Unknown category attribute')
    if inferred:
        payload['attributes'] = [*payload.get('attributes', []), *inferred]
    return selected
