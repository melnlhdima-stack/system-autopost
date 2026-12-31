"""Read and update marketplace orders using documented seller API endpoints."""
import json, re, os
from contextlib import closing
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener
from uuid import UUID
from ai_import import NoRedirect
import prom_store_api as prom
from marketplace_sales_api import RZ, rozetka_account

def obj(value): return value if isinstance(value,dict) else {}
def arr(value): return value if isinstance(value,list) else []
def pick(*values): return next((v for v in values if v is not None and v!='' and not isinstance(v,(dict,list))),None)
def name(v): return pick(v, obj(v).get('name_ua'),obj(v).get('name_uk'),obj(v).get('title'),obj(v).get('name'),obj(v).get('city_name'))
def person(v):
    v=obj(v)
    return v.get('full_name') or ' '.join(str(x) for x in [pick(v.get('last_name'),v.get('lastName')),pick(v.get('first_name'),v.get('firstName')),pick(v.get('second_name'),v.get('middle_name'),v.get('patronymic'))] if x)
def join(*values): return ', '.join(str(x) for x in values if x is not None and x!='' and not isinstance(x,(dict,list)))
def photo(*values):
    for v in values:
        if isinstance(v,list): v=v[0] if v else None
        if isinstance(v,dict): v=v.get('url')
        if isinstance(v,str) and len(v)<=2048:
            try:
                u=urlsplit(v)
                if u.scheme=='https' and u.hostname and not u.username and not u.password and not any(c.isspace() for c in v): return v
            except ValueError: pass
    return ''
def enrich(row,out,txt,amount):
    delivery=obj(row.get('delivery_provider_data') or row.get('delivery') or row.get('delivery_properties'))
    buyer=obj(row.get('user_title') or row.get('client') or row.get('user') or row.get('buyer'))
    address=obj(row.get('address'));ship=obj(address.get('shipment'));recipient=obj(address.get('recipient')) if address.get('isAlternateRecipient') else address
    payment=obj(row.get('payment') or row.get('payment_data'))
    images={str(p.get('id')):p for p in arr(row.get('items_photos')) if isinstance(p,dict)}
    items=row.get('products') or row.get('purchases') or row.get('ordered_items') or row.get('items') or row.get('items_photos') or []
    if isinstance(items,dict):items=list(items.values())
    products=[]
    for p in arr(items):
        if not isinstance(p,dict) or p.get('deleted') is True or p.get('is_deleted') is True:continue
        item=obj(p.get('item') or p.get('product'));ph=images.get(str(pick(p.get('item_id'),p.get('id'),item.get('id'))),{})
        products.append({'name':txt(pick(p.get('name'),p.get('name_ua'),p.get('title'),p.get('item_name'),p.get('kind'),item.get('title'),item.get('name'),ph.get('item_name'))),
          'sku':txt(pick(p.get('sku'),p.get('article'),p.get('supplier_code'),p.get('external_id'),item.get('article'),item.get('sku'),p.get('unique_sku_id'))),
          'quantity':txt(pick(p.get('quantity'),p.get('count'))),'price':amount(pick(p.get('price_with_discount'),p.get('price'),p.get('new_price'),ph.get('item_price'))),
          'image':photo(p.get('image'),p.get('photo_preview'),p.get('images_urls'),item.get('photo_preview'),item.get('image'),ph.get('url'),p.get('url') if p in images.values() else None),
          'variant':txt(join(p.get('color'),p.get('size')))})
    status_data=obj(row.get('status_data'));status_raw=pick(row.get('status'),row.get('statusCode'),row.get('status_id'))
    out.update(items=products[:100], number=txt(pick(row.get('number'),row.get('id'))),
        status_code=txt(status_raw),status=txt(pick(row.get('status_name'),status_data.get('name_uk'),status_data.get('name_ua'),status_data.get('title'),status_data.get('name'),row.get('statusCode'),out.get('status'))),
        date=txt(pick(row.get('date_created'),row.get('createdAt'),row.get('created'),row.get('created_at'),out.get('date'))),
        client=txt(pick(person(buyer),person(address),join(row.get('client_last_name'),row.get('client_first_name'),row.get('client_second_name')),out.get('client'))),
        phone=txt(pick(row.get('phone'),row.get('user_phone'),buyer.get('phone'),address.get('phone'),out.get('phone'))),
        recipient=txt(pick(name(delivery.get('recipient_title')),person(obj(delivery.get('recipient_title'))),join(delivery.get('recipient_last_name'),delivery.get('recipient_first_name'),delivery.get('recipient_second_name')),person(recipient),person(obj(row.get('recipient_title'))))),
        recipient_phone=txt(pick(delivery.get('recipient_phone'),recipient.get('phone'),row.get('recipient_phone'))),
        carrier=txt(pick(delivery.get('delivery_service_name'),delivery.get('provider'),ship.get('provider'),row.get('courier_type'),name(row.get('delivery_option')))),
        city=txt(pick(name(delivery.get('city')),name(row.get('settlement')),ship.get('settlementName'))),
        branch=txt(pick(delivery.get('place_number'),name(row.get('office')),ship.get('officeName'))),
        delivery=txt(pick(row.get('delivery_address'),row.get('shipping_address'),join(name(delivery.get('city')),delivery.get('place_street'),delivery.get('place_house'),delivery.get('place_flat'),delivery.get('place_number')),join(name(row.get('settlement')),name(row.get('office')),ship.get('street'),ship.get('house'),ship.get('apartment'),ship.get('comment')),out.get('delivery')),800),
        ttn=txt(pick(row.get('ttn'),delivery.get('declaration_number'),ship.get('number'),out.get('ttn'))),
        payment=txt(pick(name(row.get('payment_option')),payment.get('payment_method_name'),row.get('payment_type_name'),row.get('requested_payment_method'),ship.get('paymentProvider'))),
        payment_status=txt(pick(name(payment.get('payment_status')),payment.get('status'),row.get('payment_status'),row.get('card_payment_state'),ship.get('paymentStatus'),('Оплачено' if row.get('payed') is True else None))),
        cod=amount(pick(row.get('cod_amount'),row.get('cash_on_delivery'),row.get('postpay_amount'),payment.get('cod_amount'))),
        email=txt(pick(row.get('email'),delivery.get('email'),address.get('email'))),
        amount=amount(pick(row.get('full_price'),row.get('cost_with_discount'),row.get('subtotal'),row.get('amount'),row.get('price'),out.get('amount'))),
        comment=txt(pick(row.get('client_notes'),row.get('comment'),out.get('comment')),1500))
    if 'statuses' in row and isinstance(row['statuses'],list):
        history=[x for x in row['statuses'] if isinstance(x,dict)]
        created=next((x for x in history if x.get('type')=='Created'),{})
        latest=max(history,key=lambda x:str(x.get('created_at') or ''),default={})
        out['date']=txt(created.get('created_at'));out['status_code']=txt(latest.get('type') or latest.get('status'));out['status']=out['status_code']
        if row.get('dont_call_me') is True:out['comment']=join('Не передзвонювати',out.get('comment'))
        out['comment']=txt(join(out['comment'],*[txt(c) for c in arr(row.get('comments'))[:10]]),1500)
    return out

def remote_json(base,path,token,*,method='GET',payload=None,bearer=True):
    headers={'Accept':'application/json','Content-Language':'uk','Authorization':('Bearer ' if bearer else '')+token}
    data=None
    if payload is not None:headers['Content-Type']='application/json';data=json.dumps(payload).encode()
    req=Request(base+path,headers=headers,data=data,method=method)
    with build_opener(NoRedirect).open(req,timeout=15) as r: raw=r.read(8_388_609)
    if len(raw)>8_388_608:raise ValueError('Response too large')
    return json.loads(raw)

def kasta_token(factory):
    with closing(factory()) as conn,conn.cursor() as cur:
        cur.execute('SELECT encrypted_token FROM autopost_ai.kasta_api_credentials WHERE id=1');row=cur.fetchone()
    return prom.token_for(row[0]) if row else ''
def epic_token():return os.getenv('EPICENTR_API_TOKEN','').strip()
def marketplace_orders(channel,factory,cursor):
    params={'limit':50}
    if cursor and len(cursor)<=512:params['cursor']=cursor
    if channel=='epicentr':raw=remote_json('https://merchant-api.epicentrm.com.ua','/v4/oms/orders?'+urlencode(params),epic_token())
    else:raw=remote_json('https://hub.kasta.ua','/api/orders/list?'+urlencode(params),kasta_token(factory),bearer=False)
    if not isinstance(raw,dict) or not isinstance(raw.get('items'),list):raise ValueError('Unexpected order response')
    next_cursor=raw.get('next') if channel=='epicentr' else raw.get('cursor')
    return raw['items'],next_cursor if isinstance(next_cursor,str) and next_cursor!=cursor else None

PROM_OPTIONS=[{'value':'received','label':'Прийнято'},{'value':'delivered','label':'Виконано'},{'value':'canceled','label':'Скасовано'}]
PROM_REASONS={'not_available','buyers_request','duplicate','invalid_phone_number','another','payment_not_received','no_product_variants'}
def rz_detail(api,ident):
    return api.api('/orders/'+ident+'?expand=delivery,purchases,item_details,status_available,status_data,payment_type_name')
def rz_options(raw,api=None):
    options=[]
    for x in arr(raw.get('status_available_detailed')):
        if isinstance(x,dict) and type(x.get('child_id')) is int and isinstance(x.get('name'),str):
            options.append({'value':str(x['child_id']),'label':x['name'],'requires_ttn':x['child_id'] in (3,61),'requires_duplicate':x['child_id']==49})
    if not options and api is not None:
        ids={x.get('child_id') for x in arr(raw.get('status_available')) if isinstance(x,dict) and type(x.get('child_id')) is int}
        for page in range(1,6):
            if not ids:break
            data=api.api('/order-statuses/search?page='+str(page))
            for x in arr(obj(data).get('orderStatus')):
                if not isinstance(x,dict) or x.get('id') not in ids:continue
                label=pick(x.get('name_ua'),x.get('name_uk'),x.get('name'),x.get('title'))
                if label:options.append({'value':str(x['id']),'label':label,'requires_ttn':x['id'] in (3,61),'requires_duplicate':x['id']==49});ids.remove(x['id'])
            meta=obj(obj(data).get('_meta'))
            if page>=meta.get('pageCount',1):break
    return list({x['value']:x for x in options}.values())
def rz_status(api,ident,status,comment,ttn,duplicate):
    raw=rz_detail(api,ident);options=rz_options(raw,api)
    if status not in {x['value'] for x in options}:raise ValueError('Unavailable status')
    body={'status':int(status)}
    if comment:body['seller_comment']=comment
    if int(status) in (3,61):
        if not ttn:raise ValueError('TTN required')
        body['ttn']=ttn
    if int(status)==49:
        if not re.fullmatch(r'[1-9][0-9]{0,17}',duplicate):raise ValueError('Duplicate order ID required')
        body['duplicate_order_id']=int(duplicate)
    doc=remote_json(RZ,'/orders/'+ident,api.token,method='PUT',payload=body)
    if not isinstance(doc,dict) or doc.get('success') is not True:raise ValueError('Status not confirmed')
    real=rz_detail(api,ident)
    if str(real.get('status'))!=status:raise ValueError('Status not confirmed by readback')
    return real
