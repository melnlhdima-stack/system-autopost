"""Opt-in Web Push for authenticated CRM administrators."""
from contextlib import closing
from datetime import datetime, timezone, timedelta
from hashlib import sha256
from threading import Thread, Event
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
import base64
import json
import time
from flask import jsonify, request
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from py_vapid import Vapid
from pywebpush import webpush, WebPushException

SCHEMA = """
CREATE TABLE IF NOT EXISTS autopost_ai.crm_push_config (
 id integer PRIMARY KEY CHECK (id=1), private_pem text NOT NULL
);
CREATE TABLE IF NOT EXISTS autopost_ai.crm_push_subscription (
 id text PRIMARY KEY, subscription jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS autopost_ai.crm_push_scan (
 channel text NOT NULL, account bigint NOT NULL, since timestamptz NOT NULL,
 PRIMARY KEY(channel,account)
);
CREATE TABLE IF NOT EXISTS autopost_ai.crm_push_seen (
 channel text NOT NULL, account bigint NOT NULL, order_id text NOT NULL, seen_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(channel,account,order_id)
);
CREATE TABLE IF NOT EXISTS autopost_ai.crm_push_outbox (
 id bigserial PRIMARY KEY, subscription_id text NOT NULL REFERENCES autopost_ai.crm_push_subscription(id) ON DELETE CASCADE,
 payload jsonb NOT NULL, attempts integer NOT NULL DEFAULT 0, next_at timestamptz NOT NULL DEFAULT now(), created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE autopost_ai.crm_push_outbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE autopost_ai.crm_push_config ENABLE ROW LEVEL SECURITY;
ALTER TABLE autopost_ai.crm_push_subscription ENABLE ROW LEVEL SECURITY;
ALTER TABLE autopost_ai.crm_push_scan ENABLE ROW LEVEL SECURITY;
ALTER TABLE autopost_ai.crm_push_seen ENABLE ROW LEVEL SECURITY;
"""

def b64(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip('=')

def decode(s):
    return base64.urlsafe_b64decode(s+'='*(-len(s)%4))

def validate_subscription(value):
    if not isinstance(value,dict):raise ValueError()
    ep=value.get('endpoint','')
    if not isinstance(ep,str) or not 10<len(ep)<2048:raise ValueError()
    u=urlsplit(ep)
    host=u.hostname or ''
    allowed=(host=='fcm.googleapis.com' or host=='updates.push.services.mozilla.com' or host.endswith('.push.apple.com') or host.endswith('.notify.windows.com'))
    if not allowed or u.scheme!='https' or u.username or u.password or u.port not in (None,443) or u.fragment:raise ValueError()
    keys=value.get('keys',{})
    p,a=keys.get('p256dh',''),keys.get('auth','')
    if not isinstance(p,str) or not isinstance(a,str) or len(p)>100 or len(a)>30 or len(decode(p))!=65 or len(decode(a))!=16:raise ValueError()
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(),decode(p))
    return sha256(ep.encode()).hexdigest(),{'endpoint':ep,'keys':{'p256dh':p,'auth':a}}

def order_time(value):
    try:
        d=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return d.replace(tzinfo=ZoneInfo('Europe/Kyiv')) if not d.tzinfo else d
    except (ValueError,TypeError):return None

def register(bp,app,factory,read_accounts,read_orders):
    wake=Event()
    def get_key():
        with closing(factory()) as conn,conn,conn.cursor() as cur:
            cur.execute(SCHEMA)
            cur.execute('SELECT private_pem FROM autopost_ai.crm_push_config WHERE id=1')
            row=cur.fetchone()
            if not row:
                pem=ec.generate_private_key(ec.SECP256R1()).private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()).decode()
                cur.execute('INSERT INTO autopost_ai.crm_push_config(id,private_pem) VALUES(1,%s) ON CONFLICT DO NOTHING',(pem,))
                cur.execute('SELECT private_pem FROM autopost_ai.crm_push_config WHERE id=1')
                row=cur.fetchone()
            return row[0]

    def deliver(pem,sub,payload):
        v=Vapid()
        v.private_key=serialization.load_pem_private_key(pem.encode(),password=None)
        try:
            webpush(subscription_info=sub,data=json.dumps(payload,ensure_ascii=False),vapid_private_key=v,
                    vapid_claims={'sub':'https://system-autopost.onrender.com/crm/'},ttl=300,timeout=8)
            return True
        except WebPushException as exc:
            status=exc.response.status_code if exc.response is not None else None
            if status in (404,410):
                with closing(factory()) as conn,conn,conn.cursor() as cur:
                    cur.execute('DELETE FROM autopost_ai.crm_push_subscription WHERE id=%s',(sha256(sub['endpoint'].encode()).hexdigest(),))
            app.logger.warning('CRM push rejected HTTP=%s',status)
            return False
        except Exception as exc:
            app.logger.warning('CRM push delivery %s',type(exc).__name__)
            return False

    @bp.get('/crm/api/push/key')
    def push_key():
        try:
            pem=get_key()
            pub=serialization.load_pem_private_key(pem.encode(),None).public_key()
            return jsonify(public_key=b64(pub.public_bytes(serialization.Encoding.X962,serialization.PublicFormat.UncompressedPoint)))
        except Exception as exc:
            app.logger.warning('CRM push setup %s',type(exc).__name__)
            return jsonify(error='Не вдалося налаштувати сповіщення на сервері'),503

    @bp.post('/crm/api/push/subscribe')
    def push_subscribe():
        try:
            raw=request.form.get('subscription','')
            if len(raw)>4000:raise ValueError()
            ident,sub=validate_subscription(json.loads(raw))
            get_key()
            with closing(factory()) as conn,conn,conn.cursor() as cur:
                cur.execute('SELECT count(*) FROM autopost_ai.crm_push_subscription')
                if cur.fetchone()[0]==0:
                    cur.execute('DELETE FROM autopost_ai.crm_push_scan')
                    cur.execute('DELETE FROM autopost_ai.crm_push_seen')
                cur.execute('INSERT INTO autopost_ai.crm_push_subscription(id,subscription) VALUES(%s,%s::jsonb) ON CONFLICT(id) DO UPDATE SET subscription=excluded.subscription',(ident,json.dumps(sub)))
            wake.set()
            return jsonify(ok=True)
        except (ValueError,TypeError,AttributeError):return jsonify(error='Некоректна підписка'),400
        except Exception as exc:
            app.logger.warning('CRM push subscription %s',type(exc).__name__)
            return jsonify(error='Не вдалося зберегти підписку'),503

    @bp.post('/crm/api/push/unsubscribe')
    def push_unsubscribe():
        try:
            ident,sub=validate_subscription(json.loads(request.form.get('subscription','')))
            with closing(factory()) as conn,conn,conn.cursor() as cur:
                cur.execute('DELETE FROM autopost_ai.crm_push_subscription WHERE id=%s',(ident,))
            return jsonify(ok=True)
        except Exception:return jsonify(error='Не вдалося вимкнути підписку'),400

    @bp.post('/crm/api/push/test')
    def push_test():
        try:
            ident,sub=validate_subscription(json.loads(request.form.get('subscription','')))
            with closing(factory()) as conn,conn.cursor() as cur:
                cur.execute('SELECT subscription FROM autopost_ai.crm_push_subscription WHERE id=%s',(ident,))
                row=cur.fetchone()
            if not row:return jsonify(error='Спочатку увімкніть сповіщення'),400
            ok=deliver(get_key(),row[0],{'title':'System CRM','body':'Тестове сповіщення. Відкрийте реєстр замовлень.','tag':'crm-test'})
            return jsonify(ok=ok),200 if ok else 502
        except Exception:return jsonify(error='Не вдалося надіслати тест'),502

    def poll():
        # Cross-worker lock. Never notify historical orders on initial scan.
        with closing(factory()) as lock_conn:
            lock_conn.autocommit=False
            with lock_conn.cursor() as cur:
                cur.execute("SELECT to_regclass('autopost_ai.crm_push_subscription')")
                if not cur.fetchone()[0]:return
                cur.execute('SELECT pg_try_advisory_xact_lock(724321993)')
                if not cur.fetchone()[0]:return
                cur.execute('SELECT id FROM autopost_ai.crm_push_subscription')
                subs=[r[0] for r in cur.fetchall()]
                if not subs:return
                cur.execute('SELECT private_pem FROM autopost_ai.crm_push_config WHERE id=1')
                key=cur.fetchone()
            if not key:return
            for account in read_accounts():
                if not account.get('active') or account['channel']=='olx':continue
                ch,aid=account['channel'],account['id']
                scan_started=datetime.now(timezone.utc)
                try:
                    data=read_orders(ch,aid)
                    rows=data.get('orders',[])
                    new=[]
                    with closing(factory()) as conn,conn,conn.cursor() as cur:
                        cur.execute('SELECT since FROM autopost_ai.crm_push_scan WHERE channel=%s AND account=%s',(ch,aid))
                        baseline=cur.fetchone()
                        if not baseline:
                            cur.execute('INSERT INTO autopost_ai.crm_push_scan(channel,account,since) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING',(ch,aid,scan_started))
                        for order in rows:
                            ident=str(order.get('id') or '')[:80]
                            if not ident:continue
                            cur.execute('INSERT INTO autopost_ai.crm_push_seen(channel,account,order_id) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING RETURNING order_id',(ch,aid,ident))
                            inserted=cur.fetchone()
                            at=order_time(order.get('date'))
                            if inserted and baseline and at and at>=max(baseline[0],scan_started-timedelta(days=7)):new.append(ident)
                        if new:
                            body=(f"Нове замовлення №{new[0]} · {account['name']}" if len(new)==1 else f"{len(new)} нових замовлень · {account['name']}")
                            payload={'title':'System CRM — замовлення','body':body[:180],'tag':f'crm-{ch}-{aid}-{new[0]}'}
                            cur.execute('INSERT INTO autopost_ai.crm_push_outbox(subscription_id,payload) SELECT id,%s::jsonb FROM autopost_ai.crm_push_subscription',(json.dumps(payload),))
                except Exception as exc:
                    app.logger.warning('CRM push order scan %s account=%s %s',ch,aid,type(exc).__name__)
            with closing(factory()) as conn,conn.cursor() as cur:
                cur.execute('SELECT o.id,o.payload,s.subscription FROM autopost_ai.crm_push_outbox o JOIN autopost_ai.crm_push_subscription s ON s.id=o.subscription_id WHERE o.next_at<=now() AND o.attempts<6 ORDER BY o.id LIMIT 20')
                queued=cur.fetchall()
            for oid,payload,sub in queued:
                ok=deliver(key[0],sub,payload)
                with closing(factory()) as conn,conn,conn.cursor() as cur:
                    if ok:cur.execute('DELETE FROM autopost_ai.crm_push_outbox WHERE id=%s',(oid,))
                    else:cur.execute("UPDATE autopost_ai.crm_push_outbox SET attempts=attempts+1,next_at=now()+interval '2 minutes' WHERE id=%s",(oid,))
            with closing(factory()) as conn,conn,conn.cursor() as cur:
                cur.execute("DELETE FROM autopost_ai.crm_push_outbox WHERE created_at<now()-interval '24 hours' OR attempts>=6")
                cur.execute("DELETE FROM autopost_ai.crm_push_seen WHERE seen_at<now()-interval '90 days'")

    def loop():
        while True:
            wake.wait(75)
            wake.clear()
            try:poll()
            except Exception as exc:app.logger.warning('CRM push scan %s',type(exc).__name__)
    Thread(target=loop,daemon=True,name='crm-push').start()
