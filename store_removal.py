"""Explicit bulk removal from connected seller accounts."""
from contextlib import closing
from secrets import token_hex

from cryptography.fernet import InvalidToken
from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for
from itsdangerous import BadSignature, URLSafeTimedSerializer
import psycopg2
from psycopg2.extras import RealDictCursor

import olx_api
import olx_auth
import olx_maintenance
import prom_store_api
import prom_catalog_removal
from publish_queue import BASE, positive

LIMIT = 100


def targets(cur, market, account, ids):
    if market == 'prom':
        cur.execute('SELECT name FROM autopost_ai.stores WHERE id=%s AND is_active', (account,))
    elif market == 'olx':
        cur.execute("SELECT name FROM public.olx_accounts WHERE id=%s AND active AND status='connected'", (account,))
    else:
        raise ValueError('Оберіть майданчик.')
    row = cur.fetchone()
    if not row:
        raise ValueError('Оберіть активний підключений магазин.')
    if market == 'prom':
        return row['name'], [{'id': item} for item in ids]
    cur.execute("""SELECT b.id,b.olx_ad_id,p.title FROM public.publications b
        JOIN public.products p ON p.id=b.product_id
        JOIN autopost_ai.olx_publish_jobs j ON j.publication_id=b.id
        WHERE b.account_id=%s AND b.id=ANY(%s) AND b.olx_ad_id=j.remote_id AND j.state='submitted'
        ORDER BY b.id""", (account, ids))
    matches = cur.fetchall()
    if len(matches) != len(ids):
        raise ValueError('Деякі публікації вже видалені або не належать вибраному OLX-акаунту.')
    return row['name'], [dict(item, olx_ad_id=str(item['olx_ad_id'])) for item in matches]


def register(app, get_db):
    bp = Blueprint('store_removal', __name__)

    @bp.route('/store-removal', methods=['GET', 'POST'])
    def workspace():
        session.setdefault('csrf', token_hex(32))
        signer = URLSafeTimedSerializer(current_app.secret_key, salt='store-removal')
        preview = None
        stores = accounts = jobs = catalog_jobs = []
        try:
            with closing(get_db()) as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                if request.method == 'POST':
                    action = request.form.get('action')
                    if action in ('catalog_scan', 'catalog_confirm', 'catalog_cancel', 'catalog_resume'):
                        flash(prom_catalog_removal.change(cur, action, request.form), 'ok')
                        return redirect(url_for('.workspace'), code=303)
                    signed = request.form.get('preview')
                    if signed:
                        if request.form.get('confirm') != 'yes':
                            raise ValueError('Підтвердьте видалення вибраних товарів.')
                        market, account, rows = signer.loads(signed, max_age=900)
                        _, latest = targets(cur, market, account, [row['id'] for row in rows])
                        if latest != rows:
                            raise ValueError('Перелік змінився. Оновіть попередній перегляд.')
                        for row in rows:
                            cur.execute("""INSERT INTO autopost_ai.store_removals
                                (market,account_id,item_id,remote_id) VALUES (%s,%s,%s,%s)
                                ON CONFLICT (market,account_id,item_id) DO UPDATE
                                SET state='queued',updated_at=now()
                                WHERE store_removals.state='review' AND store_removals.remote_id=EXCLUDED.remote_id""",
                                (market, account, row['id'], row.get('olx_ad_id', str(row['id']))))
                        flash('Вибрані позиції передано в чергу. Результати з’являться в журналі.', 'ok')
                        return redirect(url_for('.workspace'), code=303)
                    market = request.form.get('market')
                    account = positive(request.form.get(f'{market}_account'))
                    ids = sorted({positive(value) for value in request.form.get('ids', '').replace(',', ' ').split()})
                    if not 1 <= len(ids) <= LIMIT:
                        raise ValueError(f'Вкажіть від 1 до {LIMIT} ID.')
                    name, rows = targets(cur, market, account, ids)
                    preview = dict(name=name, rows=rows, signed=signer.dumps([market, account, rows]))
                cur.execute('SELECT id,name FROM autopost_ai.stores WHERE is_active ORDER BY name,id')
                stores = cur.fetchall()
                cur.execute("SELECT id,name FROM public.olx_accounts WHERE active AND status='connected' ORDER BY name,id")
                accounts = cur.fetchall()
                cur.execute("""SELECT q.*,COALESCE(s.name,a.name) AS account_name
                    FROM autopost_ai.store_removals q
                    LEFT JOIN autopost_ai.stores s ON q.market='prom' AND s.id=q.account_id
                    LEFT JOIN public.olx_accounts a ON q.market='olx' AND a.id=q.account_id
                    ORDER BY q.updated_at DESC,q.account_id,q.item_id LIMIT 100""")
                jobs = cur.fetchall()
                cur.execute("""SELECT id,store_name,state,processed,last_id,last_error,cardinality(product_ids) AS total
                    FROM autopost_ai.prom_catalog_removals ORDER BY updated_at DESC,id DESC LIMIT 100""")
                catalog_jobs = cur.fetchall()
        except BadSignature:
            flash('Попередній перегляд застарів. Створіть його ще раз.', 'error')
        except ValueError as error:
            flash(str(error), 'error')
        except psycopg2.Error:
            flash('Не вдалося прочитати або зберегти чергу видалення.', 'error')
        if request.method == 'POST' and preview is None:
            return redirect(url_for('.workspace'), code=303)
        return render_template('index.html', page='store-removal', csrf=session['csrf'],
                               stores=stores, accounts=accounts, jobs=jobs, catalog_jobs=catalog_jobs, preview=preview, limit=LIMIT)

    app.register_blueprint(bp)


def remove_prom(cur, row):
    cur.execute('SELECT prom_api_token FROM autopost_ai.stores WHERE id=%s AND is_active FOR SHARE',
                (row['account_id'],))
    store = cur.fetchone()
    if not store:
        raise ValueError('Store disconnected')
    token = prom_store_api.token_for(store['prom_api_token'])
    result = prom_store_api.call(token, '/products/edit', [{'id': row['item_id'], 'status': 'deleted'}])
    if (not isinstance(result, dict) or result.get('errors')
            or row['item_id'] not in (result.get('processed_ids') or [])):
        raise ValueError('Prom did not confirm deletion')


def remove_olx(cur, row):
    cur.execute("""SELECT c.encrypted_tokens,c.external_user_id,j.external_id
        FROM autopost_ai.olx_publish_jobs j
        JOIN public.publications b ON b.id=j.publication_id
        JOIN public.olx_accounts a ON a.id=b.account_id
        JOIN autopost_ai.olx_connections c ON c.account_id=a.id
        WHERE b.id=%s AND b.account_id=%s AND b.olx_ad_id=j.remote_id
        AND j.remote_id::text=%s AND j.state='submitted'
        AND a.active AND a.status='connected' AND c.expires_at>now()
        FOR UPDATE OF j,b,c""", (row['item_id'], row['account_id'], row['remote_id']))
    link = cur.fetchone()
    if not link:
        raise ValueError('OLX target or connection changed')
    olx_maintenance.set_enabled(cur, row['item_id'], False)
    _, _, _, cipher = olx_auth.configuration()
    token = olx_auth.unseal(cipher, link['encrypted_tokens'], row['account_id'], link['external_user_id'])['access_token']
    url = f"{BASE}/{positive(row['remote_id'])}"
    item = olx_maintenance.read_ad(url, token, row['remote_id'], link['external_id'])
    if item['status'] == 'active':
        olx_api.request_json(url + '/commands', 'POST', {'command': 'deactivate', 'is_success': False}, token)
    if olx_api.request_json(url, 'DELETE', token=token) != {}:
        raise ValueError('OLX did not confirm deletion')
    cur.execute("UPDATE public.publications SET status='inactive' WHERE id=%s", (row['item_id'],))
    cur.execute("""UPDATE autopost_ai.olx_publish_jobs SET state='cancelled',remote_status='deleted',updated_at=now()
        WHERE publication_id=%s""", (row['item_id'],))


def run_due(get_db):
    results = []
    for _ in range(50):
        with closing(get_db()) as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""SELECT * FROM autopost_ai.store_removals WHERE state='queued'
                ORDER BY updated_at,market,account_id,item_id LIMIT 1 FOR UPDATE SKIP LOCKED""")
            row = cur.fetchone()
            if not row:
                break
            cur.execute("SET LOCAL lock_timeout = '3s'")
            cur.execute('SAVEPOINT removal')
            try:
                if row['market'] == 'prom':
                    remove_prom(cur, row)
                else:
                    remove_olx(cur, row)
                state = 'done'
            except (ValueError, OSError, InvalidToken, olx_api.OLXError, psycopg2.errors.LockNotAvailable):
                cur.execute('ROLLBACK TO SAVEPOINT removal')
                state = 'review'
            cur.execute("""UPDATE autopost_ai.store_removals SET state=%s,updated_at=now()
                WHERE market=%s AND account_id=%s AND item_id=%s""",
                (state, row['market'], row['account_id'], row['item_id']))
            results.append({"market": row["market"], "item_id": row["item_id"], "state": state})
    return results
