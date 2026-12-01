"""Server-side OLX OAuth with encrypted tokens and one-time state."""
from contextlib import closing
from hashlib import sha256
import hmac
import json
import os
import re
import secrets

from cryptography.fernet import Fernet, InvalidToken
from flask import Blueprint, abort, flash, redirect, request, session, url_for
import psycopg2
import olx_api

bp = Blueprint('olx_auth', __name__)

def configuration():
    if not os.getenv('SECRET_KEY'):
        raise ValueError('Stable application secret required')
    if os.getenv('OLX_OAUTH_ENABLED') != '1':
        raise ValueError('OAuth disabled')
    client_id = os.environ.get('OLX_CLIENT_ID', '')
    secret = os.environ.get('OLX_CLIENT_SECRET', '')
    uri = olx_api.callback_uri(os.environ.get('OLX_REDIRECT_URI', ''))
    key = os.environ.get('OLX_TOKEN_KEY', '')
    if not all((client_id, secret, key)):
        raise ValueError('Incomplete OLX configuration')
    return client_id, secret, uri, Fernet(key.encode())

def configured():
    try:
        configuration()
        return True
    except (ValueError, TypeError):
        return False

def digest(state):
    return sha256(state.encode()).hexdigest()

def seal(cipher, account_id, external_id, tokens):
    return cipher.encrypt(json.dumps(dict(account_id=account_id, external_id=external_id,
                                          tokens=tokens), separators=(',', ':')).encode()).decode()

def unseal(cipher, encrypted, account_id, external_id):
    data = json.loads(cipher.decrypt(encrypted.encode()))
    if data['account_id'] != account_id or data['external_id'] != external_id:
        raise InvalidToken()
    return data['tokens']

def refresh_pending(get_db, limit=10, *, chat_account_ids=()):
    """Rotate expired tokens for publication work and opted-in chat accounts."""
    if not configured():
        return []
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError('Invalid refresh limit')
    client_id, secret, _, cipher = configuration()
    results = []
    for _ in range(limit):
        with closing(get_db()) as conn, conn, conn.cursor() as cur:
            cur.execute("""SELECT a.id,c.external_user_id,c.encrypted_tokens
                FROM public.olx_accounts a JOIN autopost_ai.olx_connections c ON c.account_id=a.id
                WHERE a.active IS TRUE AND a.status='connected'
                  AND c.expires_at <= now()+interval '2 minutes'
                  AND (a.id=ANY(%s) OR EXISTS (SELECT 1 FROM public.publications b
                    JOIN autopost_ai.olx_publish_jobs j ON j.publication_id=b.id
                    WHERE b.account_id=a.id AND j.state IN ('queued','submitted','sending','review')))
                ORDER BY c.expires_at,a.id LIMIT 1 FOR UPDATE OF a,c SKIP LOCKED""", (list(chat_account_ids),))
            row = cur.fetchone()
            if not row:
                break
            account_id, external_id, encrypted = row
            try:
                old = unseal(cipher,encrypted,account_id,external_id)
                tokens = olx_api.refresh(client_id,secret,old['refresh_token'])
                if str(olx_api.user_identity(tokens['access_token'])) != external_id:
                    raise ValueError('OLX identity changed')
                if tokens['expires_in'] <= 120:
                    raise ValueError('Refreshed token validity too short')
                cur.execute("""UPDATE autopost_ai.olx_connections SET encrypted_tokens=%s,
                    expires_at=now()+make_interval(secs=>%s),updated_at=now() WHERE account_id=%s""",
                    (seal(cipher,account_id,external_id,tokens),tokens['expires_in'],account_id))
                results.append(dict(account_id=account_id,status='refreshed'))
            except (ValueError,TypeError,KeyError,InvalidToken,olx_api.OLXError):
                # An ambiguous refresh may already have rotated the upstream token.
                cur.execute("UPDATE public.olx_accounts SET status='reauth_required' WHERE id=%s",(account_id,))
                results.append(dict(account_id=account_id,status='reauth_required'))
    return results

def register(app, get_db):
    def back():
        return redirect(url_for('operations.workspace', section='accounts'), code=303)

    @bp.post('/auth/olx/start/<int:account_id>')
    def start(account_id):
        try:
            client_id, _, uri, _ = configuration()
            state = secrets.token_urlsafe(32)
            hashed = digest(state)
            with closing(get_db()) as conn, conn, conn.cursor() as cur:
                cur.execute('SELECT id FROM public.olx_accounts WHERE id=%s AND active IS TRUE FOR UPDATE', (account_id,))
                if cur.fetchone() is None:
                    abort(404)
                cur.execute("""INSERT INTO autopost_ai.olx_oauth_pending (account_id,state_hash,expires_at)
                    VALUES (%s,%s,now()+interval '10 minutes')
                    ON CONFLICT (account_id) DO UPDATE SET state_hash=EXCLUDED.state_hash,
                    expires_at=EXCLUDED.expires_at""", (account_id, hashed))
            session['olx_pending'] = hashed
            return redirect(olx_api.authorization_url(client_id, uri, state), code=303)
        except (ValueError, TypeError, psycopg2.Error, RuntimeError):
            flash('Авторизація OLX недоступна. Перевірте серверні налаштування.', 'error')
            return back()

    @bp.get('/auth/olx/callback')
    def callback():
        state = request.args.get('state', '')
        pending = session.pop('olx_pending', '')
        if not re.fullmatch(r'[A-Za-z0-9_-]{32,128}', state) or not hmac.compare_digest(digest(state), pending):
            abort(400, description='Недійсний запит авторизації OLX.')
        try:
            client_id, secret, uri, cipher = configuration()
            # Consume before making a network call: parallel/repeated callbacks cannot reuse it.
            with closing(get_db()) as conn, conn, conn.cursor() as cur:
                cur.execute("""DELETE FROM autopost_ai.olx_oauth_pending
                    WHERE state_hash=%s AND expires_at>now() RETURNING account_id""", (pending,))
                row = cur.fetchone()
                if row is None:
                    abort(400, description='Запит OLX прострочений або вже використаний.')
                account_id = row[0]
            code = request.args.get('code', '')
            if request.args.get('error') or not code:
                flash('Авторизацію OLX не завершено.', 'error')
                return back()
            tokens = olx_api.exchange_code(client_id, secret, uri, code)
            external_id = str(olx_api.user_identity(tokens['access_token']))
            encrypted = seal(cipher, account_id, external_id, tokens)
            with closing(get_db()) as conn, conn, conn.cursor() as cur:
                cur.execute('SELECT external_user_id FROM public.olx_accounts WHERE id=%s AND active IS TRUE FOR UPDATE', (account_id,))
                row = cur.fetchone()
                if not row or row[0] not in (None, '', external_id):
                    raise ValueError('Account identity mismatch')
                cur.execute("""INSERT INTO autopost_ai.olx_connections
                    (account_id,external_user_id,encrypted_tokens,expires_at)
                    VALUES (%s,%s,%s,now()+make_interval(secs=>%s))
                    ON CONFLICT (account_id) DO UPDATE SET encrypted_tokens=EXCLUDED.encrypted_tokens,
                    expires_at=EXCLUDED.expires_at,updated_at=now()
                    WHERE olx_connections.external_user_id=EXCLUDED.external_user_id""",
                    (account_id, external_id, encrypted, tokens['expires_in']))
                if cur.rowcount != 1:
                    raise ValueError('Account identity mismatch')
                cur.execute("UPDATE public.olx_accounts SET external_user_id=%s,status='connected' WHERE id=%s", (external_id,account_id))
            flash('OLX-акаунт авторизовано.', 'ok')
        except (ValueError, TypeError, psycopg2.Error, RuntimeError, olx_api.OLXError):
            app.logger.warning('OLX authorization failed')
            flash('Не вдалося завершити авторизацію OLX. Повторіть підключення.', 'error')
        return back()

    app.register_blueprint(bp)
