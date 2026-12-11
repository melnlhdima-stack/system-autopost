"""Opt-in OLX publication queue. Ambiguous writes are never retried automatically."""
from contextlib import closing
from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit
import json
import os
import re
import secrets
import logging

from psycopg2.extras import Json, RealDictCursor
import olx_api
import olx_auth

log = logging.getLogger(__name__)
BASE = olx_api.BASE + '/api/partner/adverts'

def enabled():
    return os.getenv('OLX_PUBLISH_ENABLED') == '1' and olx_auth.configured()

def positive(value):
    if not re.fullmatch(r'[1-9][0-9]{0,18}', str(value)) or int(value) >= 2**63:
        raise ValueError('Некоректний ID.')
    return int(value)

def amount(value):
    try:
        d = Decimal(str(value))
        if d.is_finite() and 0 < d <= Decimal('99999999.99') and d == d.quantize(Decimal('.01')):
            return d
    except (InvalidOperation, ValueError):
        pass
    raise ValueError('Некоректна ціна.')

def photo(url):
    try:
        u = urlsplit(url)
        return (isinstance(url, str) and len(url) <= 2048 and u.scheme == 'https'
                and bool(u.hostname) and not u.username and not u.password
                and u.port in (None,443) and not any(c.isspace() for c in url))
    except (ValueError, TypeError, AttributeError):
        return False

SHIPPING_INTRO = (
    'Відправка новою поштою без передоплати, відправка в день замовлення'
)
DESCRIPTION_ATTRIBUTES = {
    'brand': 'Бренд', 'model': 'Модель', 'color': 'Колір', 'sizes': 'Розміри', 'season': 'Сезон',
    'material': 'Матеріал', 'characteristics': 'Характеристики',
    'condition': 'Стан', 'gender': 'Стать', 'fit': 'Крій', 'closure': 'Застібка',
    'pattern': 'Візерунок', 'country': 'Країна виробництва', 'lining': 'Підкладка',
    'insulation': 'Утеплювач', 'clothing_type': 'Вид одягу',
}


def listing_description(description, facts):
    body = (description or '').strip()
    if body.startswith(SHIPPING_INTRO):
        body = body[len(SHIPPING_INTRO):].strip()
    sections = [body] if body else []
    for key, label in DESCRIPTION_ATTRIBUTES.items():
        value = facts.get(key) or facts.get(label)
        if isinstance(value, str) and value.strip() and value.strip().casefold() not in body.casefold():
            sections.append(f'{label}: {value.strip()}')
    if not sections:
        raise ValueError('Додайте опис або характеристики товару.')
    return (SHIPPING_INTRO + '\n\n' + '\n'.join(sections))[:9000].rstrip()


def catalog_facts(row):
    attributes = row.get('product_attributes')
    facts = dict(attributes) if isinstance(attributes, dict) else {}
    if row.get('brand'):
        facts.setdefault('brand', row['brand'])
    return facts


def listing_title(raw, limit=150):
    title = (raw or '').strip()
    if len(title) <= limit:
        return title
    prefix = title[:limit]
    if not title[limit].isspace() and not prefix[-1].isspace() and ' ' in prefix:
        prefix = prefix.rsplit(' ', 1)[0]
    return prefix.rstrip()


def build_payload(row, form, external_id):
    if row['available'] is not True or row['currency'] != 'UAH':
        raise ValueError('Товар має бути в наявності та в UAH.')
    title = listing_title(row['title'])
    description = listing_description(row['description'], catalog_facts(row))
    if not 16 <= len(title) <= 150 or not 80 <= len(description) <= 9000:
        raise ValueError('OLX: назва 16–150 символів, опис 80–9000 символів.')
    for value in (title, description):
        if re.search(r'([!?.,\-=+#%&@*_><:()|])\1{2,}', value):
            raise ValueError('OLX: видаліть повторювані знаки пунктуації.')
        if sum(c.isupper() for c in value) * 2 > len(value):
            raise ValueError('OLX: забагато великих літер.')
        if re.search(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', value):
            raise ValueError('OLX: контактні дані вказуйте окремо.')
    contact = form.get('contact_name','').strip()
    phone = form.get('phone','').strip()
    if not 1 <= len(contact) <= 100 or not re.fullmatch(r'\+?[0-9 ()-]{7,30}', phone):
        raise ValueError('Перевірте контактні дані.')
    images = row['images']
    if not isinstance(images,list) or not 1 <= len(images) <= 8 or not all(photo(u) for u in images):
        raise ValueError('Потрібно від 1 до 8 HTTPS-фотографій.')
    try:
        attrs = json.loads(form.get('attributes','[]') or '[]')
    except ValueError:
        raise ValueError('Атрибути мають бути JSON-масивом.')
    if not isinstance(attrs,list) or len(attrs)>100:
        raise ValueError('Некоректні атрибути.')
    codes = set()
    for a in attrs:
        if (not isinstance(a,dict) or not set(a)<= {'code','value','values'}
            or not isinstance(a.get('code'),str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',a['code'])
            or a['code'] in codes):
            raise ValueError('Некоректний код атрибута або дубль.')
        if not ((isinstance(a.get('value'),str) and len(a['value'])<=500 and a.get('values') is None)
                or (a.get('value') is None and isinstance(a.get('values'),list) and
                    1<=len(a['values'])<=100 and all(isinstance(v,str) and len(v)<=500 for v in a['values']))):
            raise ValueError('Некоректне значення атрибута.')
        codes.add(a['code'])
    location = dict(city_id=positive(form.get('city_id')))
    if form.get('district_id','').strip():
        location['district_id'] = positive(form['district_id'])
    return dict(title=title, description=description, category_id=positive(row['olx_category_id']),
                advertiser_type='business', external_id=external_id,
                contact=dict(name=contact,phone=phone),location=location,
                images=[dict(url=u) for u in images],
                price=dict(value=float(amount(row['sale_price'])),currency='UAH',negotiable=False,trade=False,budget=False),
                attributes=attrs, auto_extend_enabled=False)

def apply_import_pricing(cur, row):
    if row.get('supplier_id') and row.get('external_id') and not row['external_id'].startswith('ai-'):
        from marketplace_pricing import adjusted_price, read
        row['sale_price'] = adjusted_price(row, read(cur, 'olx', row['supplier_id']))


def enqueue(cur, publication_id, form):
    if form.get('confirm')!='yes':
        raise ValueError('Підтвердьте зміст оголошення та право продавати товар.')
    cur.execute("""SELECT b.id,b.status,b.olx_ad_id,b.olx_category_id,p.title,p.description,p.images,
        p.sale_price,p.purchase_price,p.category,p.supplier_id,p.external_id,p.available,p.currency,p.brand,p.attributes AS product_attributes,a.active AS account_active,a.status AS account_status
        FROM public.publications b JOIN public.products p ON p.id=b.product_id
        JOIN public.olx_accounts a ON a.id=b.account_id
        WHERE b.id=%s FOR UPDATE OF b,p,a""",(publication_id,))
    row=cur.fetchone()
    if not row or row['status']!='draft' or row['olx_ad_id'] or not row['account_active'] or row['account_status']!='connected':
        raise ValueError('Потрібна чернетка та підключений активний магазин.')
    cur.execute('SELECT state,external_id FROM autopost_ai.olx_publish_jobs WHERE publication_id=%s FOR UPDATE',(publication_id,))
    existing = cur.fetchone()
    if existing and existing['state'] != 'cancelled':
        raise ValueError('Для цієї чернетки вже існує завдання.')
    try:
        due = datetime.fromisoformat(form.get('scheduled_at','').replace('Z','+00:00'))
        if due.tzinfo is None:
            raise ValueError()
        due = due.astimezone(timezone.utc)
        if not datetime.now(timezone.utc)-timedelta(minutes=5) <= due <= datetime.now(timezone.utc)+timedelta(days=90):
            raise ValueError()
    except ValueError:
        raise ValueError('Вкажіть час ISO 8601 з часовим поясом (до 90 днів).')
    external_id=existing['external_id'] if existing else 'autopost-'+secrets.token_hex(16)
    apply_import_pricing(cur, row)
    payload=build_payload(row,form,external_id)
    payload['_catalog_facts'] = catalog_facts(row)
    if existing:
        cur.execute("""UPDATE autopost_ai.olx_publish_jobs SET payload=%s,scheduled_at=%s,
            state='queued',updated_at=now() WHERE publication_id=%s AND state='cancelled'""",
            (Json(payload),due,publication_id))
    else:
        cur.execute("""INSERT INTO autopost_ai.olx_publish_jobs
            (publication_id,external_id,payload,scheduled_at) VALUES (%s,%s,%s,%s)""",
            (publication_id,external_id,Json(payload),due))
    cur.execute("UPDATE public.publications SET status='queued' WHERE id=%s",(publication_id,))

def cancel(cur, publication_id):
    """Cancel only jobs that have never been claimed or sent."""
    cur.execute("SELECT id FROM public.publications WHERE id=%s AND status='queued' FOR UPDATE",(publication_id,))
    if not cur.fetchone():
        raise ValueError('Завдання вже не в черзі.')
    cur.execute("""UPDATE autopost_ai.olx_publish_jobs SET state='cancelled',updated_at=now()
        WHERE publication_id=%s AND state='queued'""",(publication_id,))
    if cur.rowcount != 1:
        raise ValueError('Можна скасувати лише завдання, яке ще не надсилалося.')
    cur.execute("UPDATE public.publications SET status='draft' WHERE id=%s",(publication_id,))

def remote_record(response):
    item=response.get('data',response) if isinstance(response,dict) else None
    if not isinstance(item,dict) or type(item.get('id')) is not int or item['id']<=0:
        raise olx_api.OLXError('Invalid advert response')
    status=item.get('status')
    if not isinstance(status,str) or not re.fullmatch(r'[a-z_]{1,50}',status):
        raise olx_api.OLXError('Invalid advert status')
    return str(item['id']),status

def lookup(token, external_id):
    from urllib.parse import urlencode
    response=olx_api.request_json(BASE+'?'+urlencode(dict(external_id=external_id,limit=2)),token=token)
    items=response.get('data') if isinstance(response,dict) else None
    if not isinstance(items,list) or len(items)>1:
        raise olx_api.OLXError('Ambiguous advert lookup')
    if not items:
        return None
    if not isinstance(items[0],dict) or items[0].get('external_id')!=external_id:
        raise olx_api.OLXError('External ID mismatch')
    return remote_record(items[0])

def claim(get_db, publication_id=None):
    with closing(get_db()) as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""SELECT j.publication_id,j.payload,j.external_id,b.account_id,b.olx_ad_id,
            b.status,b.olx_category_id,p.title,p.description,p.images,p.available,p.currency,p.sale_price,
            p.brand,p.purchase_price,p.category,p.supplier_id,p.external_id AS product_external_id,p.attributes AS product_attributes,
            a.active,a.status AS account_status,c.external_user_id,c.encrypted_tokens
            FROM autopost_ai.olx_publish_jobs j JOIN public.publications b ON b.id=j.publication_id
            JOIN public.products p ON p.id=b.product_id JOIN public.olx_accounts a ON a.id=b.account_id
            JOIN autopost_ai.olx_connections c ON c.account_id=a.id
            WHERE j.state='queued' AND j.scheduled_at<=now() AND b.status='queued'
            AND (%s::bigint IS NULL OR j.publication_id=%s)
            AND a.active IS TRUE AND a.status='connected' AND c.expires_at>now()+interval '2 minutes'
            ORDER BY j.scheduled_at,j.publication_id LIMIT 1 FOR UPDATE OF j,b,p,a,c SKIP LOCKED""", (publication_id, publication_id))
        row=cur.fetchone()
        if not row:
            return None
        payload=row['payload']
        price_row = dict(row, external_id=row.get('product_external_id'))
        apply_import_pricing(cur, price_row)
        row['sale_price'] = price_row['sale_price']
        title = (row['title'] or '').strip()
        description = (row['description'] or '').strip()
        facts_match = True
        if '_catalog_facts' in payload:
            facts = catalog_facts(row)
            facts_match = payload['_catalog_facts'] == facts
            if facts_match:
                title = listing_title(title)
                try:
                    description = listing_description(description, facts)
                except ValueError:
                    facts_match = False
        valid=(facts_match and row['available'] is True and row['currency']=='UAH' and not row['olx_ad_id']
               and row['sale_price'] is not None and Decimal(str(payload['price']['value']))==row['sale_price']
               and payload['title']==title
               and payload['description']==description
               and payload['category_id']==int(row['olx_category_id'])
               and payload['images']==[dict(url=u) for u in (row['images'] or [])])
        state='sending' if valid else 'review'
        cur.execute('UPDATE autopost_ai.olx_publish_jobs SET state=%s,updated_at=now() WHERE publication_id=%s',(state,row['publication_id']))
        cur.execute('UPDATE public.publications SET status=%s WHERE id=%s',(state,row['publication_id']))
        return dict(row,valid=valid)

def local_status(status):
    if status == 'active':
        return 'published'
    if status in ('limited','unpaid'):
        return 'payment_required'
    if status in ('removed_by_user','outdated'):
        return 'inactive'
    if status in ('new','unconfirmed'):
        return 'submitted'
    return 'review'

def finish(get_db,pid,record=None):
    with closing(get_db()) as conn, conn, conn.cursor() as cur:
        if record is None:
            cur.execute("UPDATE autopost_ai.olx_publish_jobs SET state='review',updated_at=now() WHERE publication_id=%s AND state='sending'",(pid,))
            if cur.rowcount:
                cur.execute("UPDATE public.publications SET status='review' WHERE id=%s",(pid,))
        else:
            remote,status=record
            cur.execute("""UPDATE autopost_ai.olx_publish_jobs SET state='submitted',remote_id=%s,
                remote_status=%s,updated_at=now() WHERE publication_id=%s AND state='sending'""",(remote,status,pid))
            if cur.rowcount:
                cur.execute('UPDATE public.publications SET status=%s,olx_ad_id=%s WHERE id=%s',
                            (local_status(status),remote,pid))

def retry_review(get_db, publication_id, account_id):
    if not enabled():
        raise ValueError('Надсилання OLX ще не активоване в AutoPost.')
    with closing(get_db()) as conn, conn, conn.cursor() as cur:
        cur.execute("""SELECT j.publication_id FROM autopost_ai.olx_publish_jobs j
                       JOIN public.publications b ON b.id=j.publication_id
                       WHERE j.publication_id=%s AND b.account_id=%s
                         AND j.state='review' AND b.status='review'
                         AND j.remote_id IS NULL AND b.olx_ad_id IS NULL
                       FOR UPDATE OF j,b""", (publication_id, account_id))
        if cur.fetchone() is None:
            raise ValueError('Для цього магазину немає завдання, яке можна повторити.')
        cur.execute("""UPDATE autopost_ai.olx_publish_jobs
                       SET state='queued',scheduled_at=now(),updated_at=now()
                       WHERE publication_id=%s""", (publication_id,))
        cur.execute("UPDATE public.publications SET status='queued' WHERE id=%s", (publication_id,))
    return run_due(get_db, limit=1, publication_id=publication_id)


def run_due(get_db, limit=3, *, publication_id=None):
    if not enabled():
        return []
    if type(limit) is not int or not 1<=limit<=10:
        raise ValueError('Invalid publication limit')
    _,_,_,cipher=olx_auth.configuration()
    olx_auth.refresh_pending(get_db)
    results=[]
    for _ in range(limit):
        row=claim(get_db, publication_id)
        if row is None:
            break
        pid=row['publication_id']
        if not row['valid']:
            results.append(dict(id=pid,state='review'))
            continue
        stage = 'account authorization'
        try:
            tokens=olx_auth.unseal(cipher,row['encrypted_tokens'],row['account_id'],row['external_user_id'])
            token=tokens['access_token']
            stage = 'existing advert lookup'
            record=lookup(token,row['external_id'])
            if record is None:
                payload = dict(row['payload'])
                facts = payload.pop('_catalog_facts', {})
                if not payload['description'].startswith(SHIPPING_INTRO + '\n\n'):
                    payload['description'] = listing_description(payload['description'], {})
                stage = 'category validation'
                olx_api.validate_category(token, payload, catalog_facts=facts)
                stage = 'advert creation'
                record=remote_record(olx_api.request_json(BASE,'POST',payload,token))
            stage = 'local status update'
            finish(get_db,pid,record)
            results.append(dict(id=pid,state='submitted'))
        except Exception as exc:
            # OLXError messages are generated locally and exclude response bodies and tokens.
            detail = str(exc) if isinstance(exc, olx_api.OLXError) else type(exc).__name__
            log.warning('Publication %s needs review during %s: %s', pid, stage, detail)
            finish(get_db,pid)
            results.append(dict(id=pid,state='review'))
    return results


def reconcile_due(get_db, limit=10):
    """Read-only upstream status reconciliation. Never re-submit an advert."""
    if os.getenv('OLX_STATUS_SYNC_ENABLED') != '1' or not olx_auth.configured():
        return []
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError('Invalid reconciliation limit')
    _,_,_,cipher=olx_auth.configuration()
    olx_auth.refresh_pending(get_db)
    results=[]
    for _ in range(limit):
        with closing(get_db()) as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""SELECT j.publication_id,j.external_id,j.remote_id,j.state,
                b.account_id,c.external_user_id,c.encrypted_tokens
                FROM autopost_ai.olx_publish_jobs j
                JOIN public.publications b ON b.id=j.publication_id
                JOIN public.olx_accounts a ON a.id=b.account_id
                JOIN autopost_ai.olx_connections c ON c.account_id=a.id
                WHERE j.state IN ('submitted','review','sending')
                AND j.updated_at < now()-interval '5 minutes'
                AND a.active IS TRUE AND a.status='connected'
                AND c.expires_at > now()+interval '2 minutes'
                ORDER BY j.updated_at,j.publication_id LIMIT 1
                FOR UPDATE OF j,b,a,c SKIP LOCKED""")
            row=cur.fetchone()
            if row is None:
                break
            pid=row['publication_id']
            try:
                token=olx_auth.unseal(cipher,row['encrypted_tokens'],row['account_id'],row['external_user_id'])['access_token']
                if row['remote_id']:
                    response=olx_api.request_json(BASE+'/'+str(positive(row['remote_id'])),token=token)
                    item=response.get('data',response) if isinstance(response,dict) else None
                    if not isinstance(item,dict) or item.get('external_id')!=row['external_id']:
                        raise olx_api.OLXError('External ID mismatch')
                    record=remote_record(item)
                    if record[0]!=row['remote_id']:
                        raise olx_api.OLXError('Remote ID mismatch')
                else:
                    record=lookup(token,row['external_id'])
                if record:
                    remote,status=record
                    cur.execute("""UPDATE autopost_ai.olx_publish_jobs SET state='submitted',
                        remote_id=%s,remote_status=%s,updated_at=now() WHERE publication_id=%s""",(remote,status,pid))
                    cur.execute("UPDATE public.publications SET status=%s,olx_ad_id=%s WHERE id=%s",(local_status(status),remote,pid))
                    results.append(dict(id=pid,state=local_status(status)))
                else:
                    cur.execute("UPDATE autopost_ai.olx_publish_jobs SET state='review',updated_at=now() WHERE publication_id=%s",(pid,))
                    cur.execute("UPDATE public.publications SET status='review' WHERE id=%s",(pid,))
                    results.append(dict(id=pid,state='review'))
            except (olx_api.OLXError,ValueError,KeyError,TypeError,olx_auth.InvalidToken) as exc:
                log.warning('Publication %s status lookup failed: %s',pid,type(exc).__name__)
                cur.execute("UPDATE autopost_ai.olx_publish_jobs SET updated_at=now() WHERE publication_id=%s",(pid,))
                results.append(dict(id=pid,state='lookup_error'))
    return results
