"""Separate CRM workspace using existing AutoPost credentials. No sales automation."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from threading import Lock
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import wraps
from pathlib import Path
import os
import re
import secrets
from urllib.parse import urlencode
from urllib.error import HTTPError, URLError
from base64 import b64encode
import socket
import time
from uuid import UUID

from flask import Blueprint, abort, jsonify, request, send_from_directory, session
from psycopg2.extras import RealDictCursor
import prom_store_api as prom
import crm_order_tools as ordertools
import crm_notifications
import prom_sales_agent as prom_chat
import olx_auth
from marketplace_sales_api import OLX, Rozetka, rozetka_account

bp = Blueprint('crm_workspace', __name__)
ASSETS = Path(__file__).resolve().parent / 'crm_ui'
LIMIT = 20

def checked_list(data, *keys):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in keys:
            if isinstance(data.get(key), list):
                return data[key]
    raise ValueError('Unexpected marketplace response')

def txt(value, maximum=300):
    if value is None or isinstance(value, (dict,list)):
        return ''
    return str(value)[:maximum]

def amount(value):
    try:
        s = str(value).replace(' ', '').replace('\u00a0', '').replace('грн', '').replace('₴','').replace(',', '.').strip()
        p = Decimal(s)
        if p.is_finite() and 0 <= p <= Decimal('999999999'):
            return str(p.quantize(Decimal('.01')))
    except (InvalidOperation, ValueError):
        pass
    return None

def normalize_order(row):
    if not isinstance(row, dict) or not txt(row.get('id') or row.get('order_id')):
        return None
    buyer = row.get('user') or row.get('buyer') or row.get('client') or {}
    if not isinstance(buyer, dict):
        buyer = {}
    delivery = row.get('delivery_provider_data') or row.get('delivery') or {}
    if not isinstance(delivery, dict):
        delivery = {}
    status = row.get('status_name') or row.get('status_title') or row.get('status') or row.get('status_id')
    if isinstance(status,dict):
        status = status.get('name') or status.get('title') or status.get('id')
    items = row.get('products') or row.get('purchases') or row.get('items') or []
    if isinstance(items, dict):
        items = list(items.values())
    products = []
    for p in items if isinstance(items,list) else []:
        if not isinstance(p, dict) or p.get('deleted') is True or p.get('is_deleted') is True:
            continue
        item = p.get('item') or p.get('product') or {}
        if not isinstance(item, dict): item = {}
        products.append({'name':txt(p.get('name') or p.get('name_ua') or p.get('title') or item.get('name') or item.get('name_ua') or item.get('title')), 'sku':txt(p.get('sku') or p.get('article') or item.get('article') or item.get('sku')), 'quantity':txt(p.get('quantity') or p.get('count')), 'price':amount(p.get('price'))})
    client = ' '.join(filter(None, [txt(row.get('client_first_name') or buyer.get('first_name') or buyer.get('name')),txt(row.get('client_last_name') or buyer.get('last_name') or buyer.get('surname'))])).strip()
    out = {'id':txt(row.get('id') or row.get('order_id'),80), 'date':txt(row.get('date_created') or row.get('created') or row.get('created_at') or row.get('date'),80),
            'status':txt(status,100), 'amount':amount(row.get('full_price') or row.get('total_price') or row.get('amount') or row.get('cost')),
            'client':client or txt(row.get('client_name')), 'phone':txt(row.get('phone') or row.get('client_phone') or buyer.get('phone'),100),
            'delivery':txt(row.get('delivery_address') or delivery.get('address') or delivery.get('city')), 'ttn':txt(row.get('declaration_number') or row.get('ttn') or row.get('tracking_number') or delivery.get('declaration_number') or delivery.get('ttn') or delivery.get('tracking_number')),
            'items':products[:100], 'comment':txt(row.get('client_notes') or row.get('comment') or row.get('notes'),1500)}

    return ordertools.enrich(row,out,txt,amount)

# Store-specific, short-lived in-memory cache; never store credentials or client details.
_client_name_cache = {}
_client_name_lock = Lock()

def prom_client_name(token, client_id):
    cid = txt(client_id, 32)
    if not re.fullmatch(r'[1-9][0-9]{0,18}',cid):
        return ''
    key = (sha256(token.encode()).digest(), cid)
    now = time.monotonic()
    with _client_name_lock:
        cached = _client_name_cache.get(key)
        if cached and cached[0] > now:
            return cached[1]
    name = ''
    try:
        data = prom.request_json('GET', prom.BASE+'/clients/'+cid, token, None, timeout=4)
        client = data.get('client') if isinstance(data,dict) else None
        if isinstance(client,dict) and txt(client.get('id')) == cid:
            name = txt(client.get('client_full_name')).strip()
    except (OSError, ValueError):
        pass
    with _client_name_lock:
        if len(_client_name_cache) >= 3000:
            _client_name_cache.clear()
        _client_name_cache[key] = (now + (1800 if name else 90), name)
    return name

def normalize_prom_room(r, names=None):
    ident = txt(r.get('ident'), 200)
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,200}',ident): return None
    last = r.get('last_message') or {}
    if not isinstance(last,dict): last = {}
    cid = txt(r.get('buyer_client_id'),32)
    user = re.fullmatch(r'([0-9]+)_[0-9]+_buyer',ident)
    user_id = user.group(1) if user else ident
    name = (names or {}).get(cid) or txt(r.get('client_name') or r.get('interlocutor_name') or r.get('name') or r.get('title')).strip()
    return {'id':ident,'label':name or 'Клієнт №'+user_id,'name_known':bool(name),
            'preview':txt(last.get('body') or r.get('last_message_body'),500),
            'date':txt(last.get('date_sent') or r.get('date_sent') or r.get('updated_at') or r.get('date_updated'),80),
            'unread':r.get('unread_count') if type(r.get('unread_count')) is int else None}

def prom_rooms(token, pending_names=None):
    """Return the inbox immediately; resolve missing customer names separately."""
    raw = prom_chat.chat(token,'rooms?limit=20&sort=desc&project=promua')
    rows = [r for r in checked_list(raw,'rooms') if isinstance(r,dict)]
    ids = list(dict.fromkeys(txt(r.get('buyer_client_id'),32) for r in rows if r.get('buyer_client_id')))[:20]
    names, missing = {}, set()
    digest, now = sha256(token.encode()).digest(), time.monotonic()
    with _client_name_lock:
        for cid in ids:
            if not re.fullmatch(r'[1-9][0-9]{0,18}',cid):continue
            cached=_client_name_cache.get((digest,cid))
            if cached and cached[0]>now:names[cid]=cached[1]
            else:missing.add(cid)
    out=[]
    targets={}
    for r in rows:
        v=normalize_prom_room(r,names)
        if not v:continue
        out.append(v)
        cid=txt(r.get('buyer_client_id'),32)
        if not v['name_known'] and cid in missing:
            targets.setdefault(cid,[]).append(v['id'])
    if pending_names is not None and targets:
        pending_names.append((token,targets))
    return out

def messages_prom(token, ident):
    p=urlencode({'room_ident':ident,'limit':50,'sort':'desc','project':'promua'})
    rows=checked_list(prom_chat.chat(token,'messages_history?'+p),'messages')
    return [{'id':txt(r.get('id')),'date':txt(r.get('date_sent')),'outgoing':r.get('is_sender') is True,
             'sender_name':txt(r.get('user_name')).strip() if r.get('is_sender') is False else '',
             'text':txt(r.get('body'),5000)} for r in sorted((x for x in rows if isinstance(x,dict)), key=lambda x: x.get('id') if type(x.get('id')) is int else 0)]

def olx_client(factory, account):
    olx_auth.refresh_pending(factory,chat_account_ids=[account])
    _,_,_,cipher=olx_auth.configuration()
    with closing(factory()) as conn,conn.cursor() as cur:
        cur.execute("""SELECT c.external_user_id,c.encrypted_tokens FROM public.olx_accounts a
            JOIN autopost_ai.olx_connections c ON c.account_id=a.id WHERE a.id=%s AND a.active IS TRUE
            AND a.status='connected' AND c.expires_at>now()""",(account,))
        row=cur.fetchone()
    if not row: raise ValueError('OLX account needs authorization')
    return OLX(factory,account,olx_auth.unseal(cipher,row[1],account,row[0])['access_token'])

def prom_token(factory, account):
    with closing(factory()) as conn,conn.cursor() as cur:
        cur.execute('SELECT prom_api_token FROM autopost_ai.stores WHERE id=%s AND is_active IS TRUE',(account,))
        row=cur.fetchone()
    if not row: raise ValueError('Store inactive')
    return prom.token_for(row[0])

def rz_configs():
    configs=[]
    seen=set()
    for slot,suffix in [(1,''),(2,'_2')]:
        prefix='ROZETKA_SALES_'
        sid=os.getenv(prefix+'SHOP_ID'+suffix,'').strip()
        ident=int(sid) if re.fullmatch(r'[1-9][0-9]{0,17}',sid) else 0
        token=os.getenv(prefix+'API_TOKEN'+suffix,'').strip()
        username=os.getenv(prefix+'USERNAME'+suffix,'').strip()
        password=os.getenv(prefix+'PASSWORD'+suffix,'')
        ready=bool(ident and (token or (username and password)) and ident not in seen)
        if ident:seen.add(ident)
        configs.append(dict(slot=slot,id=ident if ready else -slot,shop_id=ident,ready=ready,token=token,username=username,password=password))
    return configs

def rz_client(account):
    config=next((c for c in rz_configs() if c['ready'] and c['shop_id']==account),None)
    if not config:raise ValueError('ROZETKA account not configured')
    if config['slot']==1:return rozetka_account()
    token=config['token']
    if not token:
        result=Rozetka('',account).api('/sites',{'username':config['username'],'password':b64encode(config['password'].encode()).decode()})
        market=result.get('market') if isinstance(result,dict) else None
        if not isinstance(market,dict) or str(market.get('id'))!=str(account):raise ValueError('ROZETKA identity mismatch')
        token=result.get('access_token','')
    if not isinstance(token,str) or not re.fullmatch(r'[!-~]{1,4096}',token):raise ValueError('Invalid ROZETKA token')
    return Rozetka(token,account)

def connection_error(e):
    if isinstance(e,HTTPError):
        code=e.code
        if code in (401,403):message='API відхилив доступ (HTTP %d). Перевірте термін дії токена та права на замовлення/чати.'%code
        elif code==429:message='API обмежив частоту запитів (HTTP 429). Повторіть пізніше.'
        elif code>=500:message='Маркетплейс тимчасово недоступний (HTTP %d).'%code
        else:message='API повернув HTTP %d. Перевірте налаштування.'%code
        return message,code
    if isinstance(e,(TimeoutError,socket.timeout,URLError)):return 'Тайм-аут або мережевий збій. Повторіть перевірку.',None
    if isinstance(e,ValueError) and str(e) in ('OLX account needs authorization','Store inactive','ROZETKA account not configured'):
        return 'Потрібна повторна авторизація або активне підключення магазину.',None
    return 'API не підтвердив відповідь. Перевірте права або повторіть пізніше.',None

def prom_orders_read(token,params):
    # Smaller pages avoid oversized payloads and reduce pressure on marketplace APIs.
    # An authorization error must never be retried with guessed credentials.
    return prom.call(token,'/orders/list?'+urlencode(params))

def check_room(channel, value):
    if channel=='olx':return str(UUID(value))
    if channel=='prom' and re.fullmatch(r'[a-zA-Z0-9_-]{1,200}',value):return value
    if channel=='rozetka' and re.fullmatch(r'[1-9][0-9]{0,17}',value):return value
    raise ValueError('Invalid room')

def rz_threads(api, kind, page=1):
    raw=api.api('/messages/search?'+urlencode({'msgType':kind,'sort':'-updated','expand':'messages','page':page}))
    return checked_list(raw,'chats')

def rz_room(api, ident):
    # Only use an authenticated, seller-owned chat returned by the marketplace.
    for kind in ('items','orders'):
        for page in range(1,6):
            rows=rz_threads(api,kind,page)
            for r in rows:
                if str(r.get('id'))==ident and r.get('user_id'):
                    return r
            if not rows:break
    raise ValueError('Chat not found in recent pages')

def register(app, factory):
    @bp.get('/crm')
    @bp.get('/crm/')
    def workspace():
        session.setdefault('csrf',secrets.token_hex(32))
        return send_from_directory(ASSETS,'index.html')

    @bp.get('/crm/assets/<path:name>')
    def assets(name):
        return send_from_directory(ASSETS,name)

    @bp.get('/crm/manifest.webmanifest')
    def manifest():
        return send_from_directory(ASSETS,'manifest.webmanifest',mimetype='application/manifest+json')

    @bp.get('/crm/sw.js')
    def service_worker():
        response = send_from_directory(ASSETS,'sw.js',mimetype='application/javascript',max_age=0)
        response.headers['Cache-Control'] = 'no-store'
        return response

    def read_accounts():
        with closing(factory()) as conn,conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT id,name,is_active,connection_status,prom_api_token IS NOT NULL AS has_token FROM autopost_ai.stores ORDER BY name,id')
            data=[{'channel':'prom','id':r['id'],'name':r['name'],'active':bool(r['is_active'] and r['has_token']),'state':('Токен збережено, перевірте доступ' if r['has_token'] else 'Потрібен API-токен')} for r in cur.fetchall()]
            cur.execute('SELECT a.id,a.name,a.active,a.status,c.expires_at FROM public.olx_accounts a LEFT JOIN autopost_ai.olx_connections c ON c.account_id=a.id ORDER BY a.name,a.id')
            data.extend({'channel':'olx','id':r['id'],'name':r['name'],'active':r['active'],'state':('Потрібне оновлення OAuth' if r['status']=='connected' and r['expires_at'] and r['expires_at']<=datetime.now(timezone.utc) else ('Повторно авторизуйте OLX' if r['status']=='reauth_required' else r['status']))} for r in cur.fetchall())
        for cfg in rz_configs():
            data.append({'channel':'rozetka','id':cfg['id'],'name':'ROZETKA '+str(cfg['slot']), 'active':cfg['ready'],'state':'Потрібна перевірка API' if cfg['ready'] else 'Потрібні дані API'})
        try:
            with closing(factory()) as conn,conn.cursor() as cur:
                cur.execute('SELECT EXISTS(SELECT 1 FROM autopost_ai.kasta_api_credentials WHERE id=1)')
                kasta_ready=bool(cur.fetchone()[0])
        except Exception: kasta_ready=False
        data.extend([{'channel':'epicentr','id':1,'name':'Епіцентр','active':bool(ordertools.epic_token()),'state':'API налаштовано' if ordertools.epic_token() else 'Потрібен API-токен'},
                     {'channel':'kasta','id':1,'name':'Kasta','active':kasta_ready,'state':'Токен збережено' if kasta_ready else 'Потрібен API-токен'}])
        return data


    accounts_cache={'at':-1000000,'rows':[]}
    accounts_lock=Lock()
    def cached_accounts(force=False):
        with accounts_lock:
            if not force and time.monotonic()-accounts_cache['at']<15:
                return accounts_cache['rows']
            rows=read_accounts()
            accounts_cache.update(at=time.monotonic(),rows=rows)
            return rows

    @bp.get('/crm/api/accounts')
    def accounts():
        try:
            return jsonify(accounts=cached_accounts(True),csrf=session.setdefault('csrf',secrets.token_hex(32)))
        except Exception:
            return jsonify(error='Не вдалося прочитати підключення AutoPost'),502

    def api_guard(f):
        @wraps(f)
        def wrapped(channel,account,*args,**kwargs):
            if channel not in ('prom','olx','rozetka','epicentr','kasta') or account<=0:return jsonify(error='Неприпустимий магазин'),400
            if channel in ('epicentr','kasta') and account!=1:return jsonify(error='Неприпустимий магазин'),400
            if channel=='rozetka' and not any(c['ready'] and c['shop_id']==account for c in rz_configs()):return jsonify(error='ROZETKA не налаштовано'),400
            try:return f(channel,account,*args,**kwargs)
            except Exception as e:
                # Never expose upstream bodies, tokens, or customer data in errors/logs.
                message,code=connection_error(e)
                app.logger.warning('CRM %s account=%s %s: %s HTTP=%s',channel,account,f.__name__,type(e).__name__,code)
                return jsonify(error=message,upstream_status=code),502
        return wrapped

    @bp.post('/crm/api/<channel>/<int:account>/check')
    @api_guard
    def check_connection(channel,account):
        def run(fn):
            try:
                fn()
                return {'ok':True,'message':'Доступ підтверджено'}
            except Exception as e:
                message,code=connection_error(e)
                app.logger.warning('CRM check channel=%s account=%s HTTP=%s %s',channel,account,code,type(e).__name__)
                return {'ok':False,'message':message,'http':code}
        if channel=='prom':
            token=prom_token(factory,account)
            orders=run(lambda:checked_list(prom_orders_read(token,{'limit':1}),'orders'))
            chats=run(lambda:checked_list(prom_chat.chat(token,'rooms?limit=1&sort=desc&project=promua'),'rooms'))
        elif channel=='olx':
            chats=run(lambda:checked_list(olx_client(factory,account).api('/threads?limit=1&offset=0')))
            orders={'ok':None,'message':'Нативні замовлення OLX Доставка не підключені'}
        elif channel=='rozetka':
            api=rz_client(account)
            orders=run(lambda:checked_list(api.api('/orders/search?page=1&sort=-id'),'orders','items'))
            chats=run(lambda:rz_threads(api,'orders'))
        else:
            orders=run(lambda:ordertools.marketplace_orders(channel,factory,''))
            chats={'ok':None,'message':'API клієнтських чатів не підтверджено'}
        app.logger.info('CRM check %s account=%s orders=%s chats=%s',channel,account,orders['ok'],chats['ok'])
        return jsonify(orders=orders,chats=chats,checked_at=datetime.now(timezone.utc).isoformat())

    def read_orders(channel,account,cursor=''):
        if channel=='prom':
            token=prom_token(factory,account)
            params={'limit':LIMIT}
            if re.fullmatch(r'[1-9][0-9]{0,17}',cursor):params['last_id']=cursor
            raw=prom_orders_read(token,params)
            rows=checked_list(raw,'orders')
            next_cursor=str(rows[-1].get('id')) if len(rows)>=LIMIT and rows else None
        elif channel=='rozetka':
            page=max(1,min(1000,int(cursor) if str(cursor).isdigit() else 1))
            raw=rz_client(account).api('/orders/search?'+urlencode({'page':page,'expand':'purchases,delivery,user,status_data,payment_method_id,status_payment','sort':'-id'}))
            rows=checked_list(raw,'orders','items')
            next_cursor=str(page+1) if rows else None
        elif channel in ('epicentr','kasta'):
            rows,next_cursor=ordertools.marketplace_orders(channel,factory,cursor)
        else:
            # The existing integration has records of OLX orders created through the prior
            # sales agent; native OLX delivery order API is not assumed to be available.
            with closing(factory()) as conn,conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""SELECT external_id AS id,status,updated_at AS created_at,crm_order_id
                    FROM autopost_ai.marketplace_sales_orders WHERE channel='olx' AND account_id=%s
                    ORDER BY updated_at DESC LIMIT 100""",(account,))
                rows=cur.fetchall()
            return dict(orders=[{'id':txt(r['id']),'status':txt(r['status']),'date':txt(r['created_at']),
                'client':'','amount':None,'items':[],'comment':'SalesDrive №'+txt(r['crm_order_id']) if r['crm_order_id'] else ''} for r in rows],
                next=None, limitation='OLX: показано замовлення, які були оформлені агентом AutoPost. Нативні замовлення OLX Доставка ще не підключені.')
        return dict(orders=[v for row in rows if (v:=normalize_order(row))],next=next_cursor)

    @bp.get('/crm/api/<channel>/<int:account>/orders')
    @api_guard
    def orders(channel,account):
        return jsonify(read_orders(channel,account,request.args.get('cursor','')))

    @bp.get('/crm/api/<channel>/<int:account>/order/<ident>')
    @api_guard
    def order_detail(channel,account,ident):
        if channel in ('prom','rozetka'):
            if not re.fullmatch(r'[1-9][0-9]{0,17}',ident):return jsonify(error='Неприпустимий номер'),400
            if channel=='prom':
                raw=prom.call(prom_token(factory,account),'/orders/'+ident).get('order')
                options=ordertools.PROM_OPTIONS
            else:
                api=rz_client(account)
                raw=ordertools.rz_detail(api,ident)
                options=ordertools.rz_options(raw,api)
        elif channel=='epicentr':
            ident=str(UUID(ident))
            raw=ordertools.remote_json('https://merchant-api.epicentrm.com.ua','/v7/oms/orders/'+ident,ordertools.epic_token())
            options=[]
        else:return jsonify(error='Деталі доступні зі списку замовлень'),400
        order=normalize_order(raw)
        if not order or order['id']!=ident:raise ValueError('Order mismatch')
        return jsonify(order=order,options=options)

    @bp.post('/crm/api/<channel>/<int:account>/order/<ident>/status')
    @api_guard
    def set_order_status(channel,account,ident):
        if channel not in ('prom','rozetka') or not re.fullmatch(r'[1-9][0-9]{0,17}',ident):return jsonify(error='Зміна статусу недоступна'),400
        target=request.form.get('status','');expected=request.form.get('expected','')
        reason=request.form.get('reason','');comment=request.form.get('comment','').strip()[:500]
        if not expected:return jsonify(error='Оновіть деталі замовлення'),409
        if channel=='prom':
            token=prom_token(factory,account)
            raw=prom.call(token,'/orders/'+ident).get('order')
            if not isinstance(raw,dict) or str(raw.get('id'))!=ident or str(raw.get('status'))!=expected:return jsonify(error='Статус вже змінився. Оновіть замовлення.'),409
            if target not in {x['value'] for x in ordertools.PROM_OPTIONS}:return jsonify(error='Неприпустимий статус'),400
            if raw.get('status') in ('delivered','canceled','cancelled'):return jsonify(error='Замовлення вже має кінцевий статус'),409
            body={'status':target,'ids':[int(ident)]}
            if target=='canceled':
                if reason not in ordertools.PROM_REASONS or (reason=='another' and not comment):return jsonify(error='Вкажіть справжню причину скасування'),400
                body['cancellation_reason']=reason
                if comment:body['cancellation_text']=comment
            result=prom.call(token,'/orders/set_status',body)
            if not isinstance(result,dict) or ident not in [str(x) for x in result.get('processed_ids',[])]:raise ValueError('Status not confirmed')
            raw=prom.call(token,'/orders/'+ident).get('order')
            if str(raw.get('status')).replace('cancelled','canceled')!=target:raise ValueError('Status not confirmed by readback')
            options=ordertools.PROM_OPTIONS
        else:
            api=rz_client(account)
            current=ordertools.rz_detail(api,ident)
            if str(current.get('id'))!=ident or str(current.get('status'))!=expected:return jsonify(error='Статус вже змінився. Оновіть замовлення.'),409
            raw=ordertools.rz_status(api,ident,target,comment,request.form.get('ttn','').strip()[:40],request.form.get('duplicate','').strip())
            options=ordertools.rz_options(raw,api)
        order=normalize_order(raw)
        if not order or order['id']!=ident:raise ValueError('Order mismatch')
        invalidate_snapshot(channel,account,'orders')
        return jsonify(order=order,options=options,confirmed=True)

    def read_threads(channel,account,pending_names=None):
        if channel in ('epicentr','kasta'):return dict(threads=[],limitation='API клієнтських чатів цього майданчика не підтверджено. Переписки доступні в кабінеті продавця.')
        if channel=='prom':
            return dict(threads=prom_rooms(prom_token(factory,account),pending_names))
        if channel=='olx':
            api=olx_client(factory,account)
            raw=api.api('/threads?limit=50&offset=0')
            rows=checked_list(raw)
            out=[]
            for row in rows:
                try:ident=str(UUID(row['uuid']))
                except (ValueError,KeyError,TypeError,AttributeError):continue
                out.append({'id':ident,'label':txt(row.get('advert_title')) or 'Оголошення №'+txt(row.get('advert_id')),'preview':'','date':txt(row.get('updated_at') or row.get('created_at')),'unread':row.get('unread_count')})
            return dict(threads=out)
        api=rz_client(account)
        out=[]
        for kind in ('items','orders'):
            for row in rz_threads(api,kind):
                if not row.get('id'):continue
                last=(row.get('messages') or [{}])[-1]
                out.append({'id':str(row['id']),'label':txt(row.get('item_name') or row.get('name')) or ('Замовлення №'+txt(row.get('order_id')) if row.get('order_id') else 'Діалог №'+str(row['id'])),'preview':txt(last.get('body')),'date':txt(row.get('updated') or last.get('created')),'unread':row.get('unread_count')})
        return dict(threads=list({r['id']:r for r in out}.values()))

    @bp.get('/crm/api/<channel>/<int:account>/threads')
    @api_guard
    def threads(channel,account):
        return jsonify(read_threads(channel,account))

    # One shared, bounded pool per Gunicorn worker. Reads only; never send or
    # change orders automatically. Customer payloads remain in process memory.
    snapshots={}
    snapshot_lock=Lock()
    snapshot_pools={'orders':ThreadPoolExecutor(max_workers=3,thread_name_prefix='crm-orders'),
                    'chats':ThreadPoolExecutor(max_workers=3,thread_name_prefix='crm-chats')}
    name_pool=ThreadPoolExecutor(max_workers=4,thread_name_prefix='crm-names')
    FRESH_SECONDS={'orders':60,'chats':45}
    RETAIN_SECONDS=600

    def invalidate_snapshot(channel,account,view):
        with snapshot_lock:
            snapshots.pop((channel,account,view),None)

    def enrich_snapshot_names(k,entry,token,targets):
        try:
            for cid,idents in targets.items():
                with snapshot_lock:
                    if snapshots.get(k) is not entry:return
                try:name=prom_client_name(token,cid)
                except Exception:continue
                if not name:continue
                with snapshot_lock:
                    if snapshots.get(k) is not entry:return
                    data=entry.get('data') or {}
                    rows=data.get('threads',[])
                    entry['data']={**data,'threads':[dict(r,label=name,name_known=True) if r['id'] in idents and not r.get('name_known') else r for r in rows]}
                    entry['updated_at']=datetime.now(timezone.utc).isoformat()
        finally:
            with snapshot_lock:
                if snapshots.get(k) is entry:entry['enriching']=False

    def refresh_snapshot(k,entry):
        channel,account,view=k
        pending_names=[]
        try:
            data=read_orders(channel,account) if view=='orders' else read_threads(channel,account,pending_names)
            error=None
        except Exception as exc:
            data=None
            error,code=connection_error(exc)
            app.logger.warning('CRM background %s account=%s %s HTTP=%s',channel,account,view,code)
        with snapshot_lock:
            if snapshots.get(k) is not entry:
                return
            entry.update(pending=False,error=error,attempted=time.monotonic())
            if data is not None:
                entry.update(data=data,at=time.monotonic(),updated_at=datetime.now(timezone.utc).isoformat(),enriching=bool(pending_names))
                if pending_names:
                    token,targets=pending_names[0]
                    name_pool.submit(enrich_snapshot_names,k,entry,token,targets)

    @bp.get('/crm/api/snapshot')
    def snapshot():
        view=request.args.get('view','orders')
        if view not in FRESH_SECONDS:
            return jsonify(error='Неприпустимий розділ'),400
        force=request.args.get('refresh')=='1'
        poll=request.args.get('poll')=='1'
        try:
            accounts=cached_accounts(force)
        except Exception:
            return jsonify(error='Не вдалося прочитати підключення AutoPost'),502
        only=request.args.get('store','')
        active=[a for a in accounts if a['active']]
        allowed={(a['channel'],a['id']) for a in active}
        clock=time.monotonic()
        result=[]
        with snapshot_lock:
            # Drop inactive accounts immediately; expire private data after 10 min.
            for k,e in list(snapshots.items()):
                if k[:2] not in allowed or (not e.get('pending') and clock-e.get('attempted',0)>RETAIN_SECONDS):
                    snapshots.pop(k,None)
            for a in active:
                if only and only!=f"{a['channel']}:{a['id']}":
                    continue
                k=(a['channel'],a['id'],view)
                e=snapshots.setdefault(k,{'pending':False,'attempted':-1000000})
                age=clock-e.get('at',-1000000)
                if age>RETAIN_SECONDS:
                    e.pop('data',None)
                    e.pop('updated_at',None)
                wait=clock-e.get('attempted',0)
                due=(age>=FRESH_SECONDS[view] or force)
                backoff=60 if e.get('error') else 10
                if due and not e['pending'] and not e.get('enriching') and wait>=backoff and (not poll or e['attempted']==-1000000):
                    e.update(pending=True,attempted=clock)
                    snapshot_pools[view].submit(refresh_snapshot,k,e)
                result.append({'channel':a['channel'],'id':a['id'],'data':e.get('data'),'pending':e['pending'],
                               'enriching':bool(e.get('enriching')),'error':e.get('error'),'updated_at':e.get('updated_at'),'stale':age>=FRESH_SECONDS[view]})
        return jsonify(accounts=accounts,csrf=session.setdefault('csrf',secrets.token_hex(32)),stores=result,
                       pending=any(r['pending'] for r in result),enriching=any(r['enriching'] for r in result))

    @bp.get('/crm/api/<channel>/<int:account>/messages/<ident>')
    @api_guard
    def messages(channel,account,ident):
        ident=check_room(channel,ident)
        if channel=='prom':return jsonify(messages=messages_prom(prom_token(factory,account),ident))
        if channel=='olx':
            hist=olx_client(factory,account).history({'id':ident})
        else:
            api=rz_client(account)
            hist=api.history(rz_room(api,ident))
        return jsonify(messages=[{'id':m['key'],'date':m['at'].isoformat(),'text':txt(m['body'],5000),'outgoing':not m['customer']} for m in sorted(hist,key=lambda m:(m['at'],m['seq']))])

    @bp.post('/crm/api/<channel>/<int:account>/messages/<ident>')
    @api_guard
    def send(channel,account,ident):
        ident=check_room(channel,ident)
        message=request.form.get('message','').strip()
        if not message or len(message)>1400:return jsonify(error='Введіть текст до 1400 символів'),400
        # Existing global Basic authentication + CSRF middleware applies to every endpoint.
        if channel=='prom':prom_chat.send(prom_token(factory,account),ident,message)
        elif channel=='olx':olx_client(factory,account).send({'id':ident},message)
        else:
            api=rz_client(account)
            room=rz_room(api,ident)
            api.send({'id':ident,'receiver':int(room['user_id'])},message)
        invalidate_snapshot(channel,account,'chats')
        return jsonify(sent=True)

    crm_notifications.register(bp,app,factory,cached_accounts,read_orders)
    app.register_blueprint(bp)

