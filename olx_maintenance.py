"""Opt-in maintenance of ads created by this application. Never pays or reactivates."""
from contextlib import closing
from decimal import Decimal
import logging
import os
from psycopg2.extras import RealDictCursor
import olx_api
import olx_auth
from publish_queue import BASE, positive, amount, remote_record, local_status, apply_import_pricing

log = logging.getLogger(__name__)

def set_enabled(cur, pid, enabled):
    cur.execute("""SELECT j.publication_id FROM autopost_ai.olx_publish_jobs j
        JOIN public.publications b ON b.id=j.publication_id
        WHERE j.publication_id=%s AND j.state='submitted' AND j.remote_id=b.olx_ad_id
        AND j.remote_id IS NOT NULL FOR UPDATE OF j,b""",(pid,))
    if not cur.fetchone():
        raise ValueError('Потрібне підтверджене оголошення OLX.')
    cur.execute("""INSERT INTO autopost_ai.olx_maintenance (publication_id,enabled,updated_at)
        VALUES (%s,%s,now()-interval '6 minutes')
        ON CONFLICT (publication_id) DO UPDATE SET enabled=excluded.enabled,
        updated_at=excluded.updated_at WHERE autopost_ai.olx_maintenance.state='idle'""",(pid,enabled))
    if cur.rowcount != 1:
        raise ValueError('Завдання виконується або потребує ручної перевірки.')

def read_ad(url,token,remote_id,external_id):
    response=olx_api.request_json(url,token=token)
    item=response.get('data',response) if isinstance(response,dict) else None
    if not isinstance(item,dict) or item.get('external_id')!=external_id:
        raise olx_api.OLXError('Advert identity mismatch')
    record=remote_record(item)
    if record[0]!=remote_id:
        raise olx_api.OLXError('Remote ID mismatch')
    return item

def price_payload(item,price):
    # PUT requires the complete writable advert representation. Preserve current
    # upstream fields, not the possibly stale original local description.
    required=('title','description','category_id','advertiser_type','contact','location','attributes')
    if any(k not in item or item[k] is None for k in required):
        raise ValueError('Incomplete upstream advert')
    current=item.get('price')
    if not isinstance(current,dict) or current.get('currency')!='UAH' or current.get('value') is None:
        raise ValueError('Unsupported price')
    if not isinstance(item.get('images'),list) or not item['images']:
        raise ValueError('Missing current photos')
    if any(not isinstance(i,dict) or not isinstance(i.get('url'),str) for i in item['images']):
        raise ValueError('Invalid current photos')
    payload={k:item[k] for k in required}
    for k in ('external_id','external_url','salary','courier','product_safety_regulation','auto_extend_enabled'):
        if k in item:
            payload[k]=item[k]
    payload['images']=[{'url':i['url']} for i in item['images']]
    payload['price']={k:current[k] for k in ('currency','negotiable','trade','budget') if k in current}
    payload['price']['value']=float(amount(price))
    return payload

def claim(get_db):
    with closing(get_db()) as conn, conn, conn.cursor() as cur:
        cur.execute("""SELECT m.publication_id FROM autopost_ai.olx_maintenance m
            JOIN autopost_ai.olx_publish_jobs j ON j.publication_id=m.publication_id
            JOIN public.publications b ON b.id=j.publication_id
            JOIN public.olx_accounts a ON a.id=b.account_id
            JOIN autopost_ai.olx_connections c ON c.account_id=a.id
            WHERE m.enabled AND m.state='idle' AND m.updated_at<now()-interval '5 minutes'
            AND j.state='submitted' AND j.remote_id=b.olx_ad_id AND j.remote_id IS NOT NULL
            AND a.active IS TRUE AND a.status='connected' AND c.expires_at>now()+interval '2 minutes'
            ORDER BY m.updated_at,m.publication_id LIMIT 1 FOR UPDATE OF m SKIP LOCKED""")
        row=cur.fetchone()
        if not row:
            return None
        cur.execute("UPDATE autopost_ai.olx_maintenance SET state='sending',updated_at=now() WHERE publication_id=%s",(row[0],))
        return row[0]

def execute(get_db,pid,cipher):
    action='inspect'
    try:
        with closing(get_db()) as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""SELECT j.remote_id,j.external_id,b.account_id,p.available,p.sale_price,p.currency,
                p.supplier_id,p.external_id AS product_external_id,p.purchase_price,p.category,p.title,
                c.external_user_id,c.encrypted_tokens
                FROM autopost_ai.olx_maintenance m
                JOIN autopost_ai.olx_publish_jobs j ON j.publication_id=m.publication_id
                JOIN public.publications b ON b.id=j.publication_id
                JOIN public.products p ON p.id=b.product_id
                JOIN public.olx_accounts a ON a.id=b.account_id
                JOIN autopost_ai.olx_connections c ON c.account_id=a.id
                WHERE m.publication_id=%s AND m.enabled AND m.state='sending'
                AND j.state='submitted' AND j.remote_id=b.olx_ad_id AND a.active IS TRUE
                AND a.status='connected' AND c.expires_at>now()+interval '2 minutes'
                FOR UPDATE OF m,j,b,p,a,c""",(pid,))
            row=cur.fetchone()
            if not row:
                raise ValueError('Maintenance target changed')
            token=olx_auth.unseal(cipher,row['encrypted_tokens'],row['account_id'],row['external_user_id'])['access_token']
            url=BASE+'/'+str(positive(row['remote_id']))
            item=read_ad(url,token,row['remote_id'],row['external_id'])
            if item['status']=='active' and row['available'] is False:
                action='deactivate'
                olx_api.request_json(url+'/commands','POST',{'command':'deactivate','is_success':False},token)
                item=read_ad(url,token,row['remote_id'],row['external_id'])
                if item['status'] != 'removed_by_user':
                    raise olx_api.OLXError('Deactivation not confirmed')
            elif item['status']=='active' and row['available'] is True:
                if row['currency']!='UAH':
                    raise ValueError('Unsupported currency')
                price_row = dict(row, external_id=row.get('product_external_id'))
                apply_import_pricing(cur, price_row)
                price=amount(price_row['sale_price'])
                current=item.get('price')
                if not isinstance(current,dict) or current.get('currency')!='UAH':
                    raise ValueError('Unsupported current price')
                if amount(current.get('value'))!=price:
                    action='price'
                    olx_api.request_json(url,'PUT',price_payload(item,price),token)
                    item=read_ad(url,token,row['remote_id'],row['external_id'])
                    if item.get('price',{}).get('currency')!='UAH' or amount(item['price'].get('value'))!=price:
                        raise olx_api.OLXError('Price update not confirmed')
            # Unknown stock and non-active ads are never automatically activated.
            status=item['status']
            cur.execute("UPDATE autopost_ai.olx_publish_jobs SET remote_status=%s,updated_at=now() WHERE publication_id=%s",(status,pid))
            cur.execute("UPDATE public.publications SET status=%s WHERE id=%s",(local_status(status),pid))
            cur.execute("""UPDATE autopost_ai.olx_maintenance SET state='idle',last_action=%s,
                last_result='confirmed',updated_at=now() WHERE publication_id=%s""",(action,pid))
            return dict(id=pid,action=action,state='confirmed')
    except Exception as exc:
        log.warning('Maintenance %s requires review: %s',pid,type(exc).__name__)
        with closing(get_db()) as conn, conn, conn.cursor() as cur:
            cur.execute("""UPDATE autopost_ai.olx_maintenance SET state='review',last_action=%s,
                last_result='unconfirmed',updated_at=now() WHERE publication_id=%s AND state='sending'""",(action,pid))
        return dict(id=pid,action=action,state='review')

def run_due(get_db,limit=5):
    if os.getenv('OLX_MAINTENANCE_ENABLED')!='1' or not olx_auth.configured():
        return []
    if type(limit) is not int or not 1<=limit<=10:
        raise ValueError('Invalid maintenance limit')
    _,_,_,cipher=olx_auth.configuration()
    olx_auth.refresh_pending(get_db)
    results=[]
    for _ in range(limit):
        pid=claim(get_db)
        if pid is None:
            break
        results.append(execute(get_db,pid,cipher))
    return results
