                cur.execute(query)
                stats[key] = cur.fetchone()[0]
            stats['database_connected'] = True
    except Exception as error:
        app.logger.error('Database query failed: %s', type(error).__name__)
    return stats

def olx_configured():
    return bool(os.getenv('OLX_CLIENT_ID') and os.getenv('OLX_CLIENT_SECRET'))

@app.before_request
def protect_application():
    if request.path == '/health':
        return None
    if not ADMIN_USERNAME or not ADMIN_PASSWORD:
        return Response('Admin credentials are not configured.', status=503)
    auth = request.authorization
    if not (auth and auth.type == 'basic' and hmac.compare_digest((auth.username or '').encode(), ADMIN_USERNAME.encode()) and hmac.compare_digest((auth.password or '').encode(), ADMIN_PASSWORD.encode())):
        return Response('Authorization required', status=401, headers={'WWW-Authenticate':'Basic realm="System AutoPost"'})
    if request.method == 'POST':
        token = session.get('csrf', '')
        if not token or not hmac.compare_digest(token, request.form.get('csrf', '')):
            abort(403)

@app.after_request
def security_headers(response):
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response

@app.route('/')
def index():
    return render_template('index.html', page='home', stats=get_statistics(), olx_configured=olx_configured())

@app.route('/suppliers', methods=['GET','POST'])
def suppliers():
    if request.method == 'POST':
        try:
            name = request.form.get('name','').strip()
            feed = request.form.get('feed_url','').strip()
            source = request.form.get('source_type','xml')
            kind = request.form.get('markup_type','percent')
            percent = Decimal(request.form.get('markup_percent','0') or '0')
            fixed = Decimal(request.form.get('markup_fixed','0') or '0')
            interval = int(request.form.get('sync_interval','240'))
            notes = request.form.get('notes','').strip()
            sid = request.form.get('id','').strip()
            if not name or len(name)>200 or source not in ('xml','yml','api','manual') or kind not in ('percent','fixed'):
                raise ValueError()
            if not percent.is_finite() or not fixed.is_finite() or not (0 <= percent <= 100000 and 0 <= fixed <= 1000000000 and 5 <= interval <= 10080):
                raise ValueError()
            if feed and (urlsplit(feed).scheme not in ('http','https') or not urlsplit(feed).hostname):
                raise ValueError()
            if source != 'manual' and not feed:
                raise ValueError()
            values = (name, feed or None, source, request.form.get('active')=='on', interval, percent, fixed, kind, request.form.get('auto_sync')=='on', notes)
            with closing(get_db()) as conn, conn:
                with conn.cursor() as cur:
                    if sid:
                        cur.execute('UPDATE public.suppliers SET name=%s, feed_url=%s, source_type=%s, active=%s, sync_interval=%s, markup_percent=%s, markup_fixed=%s, markup_type=%s, auto_sync=%s, notes=%s, updated_at=NOW() WHERE id=%s', values+(int(sid),))
                        if cur.rowcount != 1:
                            raise ValueError()
                    else:
                        cur.execute('INSERT INTO public.suppliers (name,feed_url,source_type,active,sync_interval,markup_percent,markup_fixed,markup_type,auto_sync,notes) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)', values)
            flash('Постачальника збережено.','ok')
        except (ValueError, InvalidOperation):
            flash('Перевірте назву, URL, націнку та інтервал.','error')
        except Exception as error:
            app.logger.error('Supplier save failed: %s', type(error).__name__)
            flash('Не вдалося зберегти постачальника.','error')
        return redirect(url_for('suppliers'))
    session.setdefault('csrf', secrets.token_hex(32))
    rows, selected, db_error = [], None, False
    try:
        with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT * FROM public.suppliers ORDER BY id DESC')
            rows = cur.fetchall()
            edit = request.args.get('edit', type=int)
            selected = next((r for r in rows if r['id']==edit), None)
    except Exception as error:
        app.logger.error('Supplier read failed: %s', type(error).__name__)
        db_error = True
    return render_template('index.html', page='suppliers', suppliers=rows, selected=selected, db_error=db_error, csrf=session['csrf'])

@app.route('/health')
def health():
    return jsonify(status='ok', service='System AutoPost')

@app.route('/api/database')
def database_status():
    try:
        socket.getaddrinfo(DB_HOST, int(DB_PORT), type=socket.SOCK_STREAM)
        with closing(get_db()) as conn, conn.cursor() as cur:
            cur.execute('SELECT 1')
            cur.fetchone()
        return jsonify(status='connected', database='Supabase PostgreSQL', dns='ok', version='1.5')
    except Exception as error:
        app.logger.error('Database connection failed: %s', type(error).__name__)
        return jsonify(status='error', database='not connected', version='1.5'), 503

@app.route('/auth/olx/callback')
def olx_callback():
    return 'System AutoPost: OLX authorization is not configured yet.', 200

@app.route('/api/status')
def api_status():
    return jsonify(application='System AutoPost', version='1.5', server='online', protected=True, database_configured=bool(DB_HOST and DB_USER and DB_PASSWORD), statistics=get_statistics(), olx_configured=olx_configured())

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.getenv('PORT',10000)), debug=False)
