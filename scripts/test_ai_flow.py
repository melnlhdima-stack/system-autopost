"""Integration test using only a disposable PostgreSQL server on loopback."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import io
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from datetime import datetime, timezone
from urllib.parse import urlsplit, parse_qs
from cryptography.fernet import Fernet
from decimal import Decimal
from email import policy
from email.parser import BytesParser
import os
from pathlib import Path
import sys
from xml.etree.ElementTree import fromstring
from threading import Event, Thread
from unittest.mock import patch

from PIL import Image
import psycopg2
from psycopg2.extras import RealDictCursor

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.update(ADMIN_USERNAME='test', ADMIN_PASSWORD='test', SECRET_KEY='test',
                  OPENAI_API_KEY='fixture', OPENAI_MODEL='gpt-6-luna', AI_DAILY_LIMIT='2')
import app
import publish_queue
import scheduler
import olx_maintenance
import prom_import_builder
import prom_store_api
import prom_store_jobs
import prom_store_pricing
from scripts.release import NoRedirect, ReleaseCheckError, apply_migrations
from scripts.release_checks import catalog_smoke
from werkzeug.serving import make_server


def verify_olx_screenshot_batch(factory, client, headers, account_id, config):
    base = 'https://localhost'
    csrf = {'csrf': 'fixture-csrf'}
    c = client()
    draft = {'title': 'Зручна жіноча демісезонна куртка', 'purchase_price': '300.15',
             'description': 'Легка куртка на блискавці з двома бічними кишенями.',
             'available': 'yes', 'color': 'Чорний'}
    with patch.object(app, 'get_db', factory), patch.dict(os.environ, dict(config, AI_DAILY_LIMIT='100')), \
            patch('ai_import.analyze_images', return_value=(draft, None)) as model:
        page = c.get('/ai-import/olx', base_url=base, headers=headers)
        assert page.status_code == 200 and b'data-batch-limit="50"' in page.data
        with patch('olx_api.categories', return_value={'data': [{'id': 100, 'name': 'Куртки'}]}):
            categories = c.get('/ai-import/olx/categories', query_string={'account_id': account_id},
                               base_url=base, headers=headers)
        assert categories.json == {'entries': [{'id': '100', 'name': 'Куртки'}]}

        def recognize(i, supplier_prices=True):
            screenshot = io.BytesIO()
            Image.new('RGB', (25 + i, 40), (190, i, 40)).save(screenshot, 'PNG')
            screenshot.seek(0)
            form = csrf | {'olx_batch': 'yes', 'screenshots': (screenshot, f'item-{i}.png')}
            if supplier_prices:
                form['olx_supplier_prices'] = 'yes'
            response = client().post('/ai-import/analyze', base_url=base, headers=headers, data=form)
            assert response.status_code == 200, response.json
            return response.json

        with ThreadPoolExecutor(max_workers=3) as pool:
            previews = list(pool.map(recognize, range(50)))
        assert model.call_count == 50 and model.call_args.kwargs == {'supplier_prices': True}
        assert len({preview['analysis_token'] for preview in previews}) == 50
        assert recognize(0)['cached'] is True
        alternate = recognize(0, supplier_prices=False)
        data = csrf | {'olx_batch': 'yes', 'olx_account_id': account_id, 'olx_category_id': '100',
                       'photo_urls': 'https://example.org/olx-clean.jpg', 'city_id': '1',
                       'contact_name': 'Fixture', 'phone': '+380000000000', 'available': 'yes',
                       'title': draft['title'], 'description': draft['description'],
                       'purchase_price': '300.15', 'markup_uah': '90.85', 'confirm': 'yes'}

        def submit_preview(preview, **overrides):
            return client().post('/ai-import/save', base_url=base, headers=headers,
                                 data=data | {'analysis_token': preview['analysis_token']} | overrides)

        assert submit_preview(previews[0], confirm='').status_code == 400
        assert submit_preview(previews[3], phone='invalid').status_code == 400
        assert submit_preview(previews[3], markup_uah='-1').status_code == 400
        with ThreadPoolExecutor(max_workers=2) as pool:
            submitted = list(pool.map(submit_preview, [previews[0], alternate]))
        assert [result.status_code for result in submitted] == [200, 200]
        assert sum(bool(result.json.get('duplicate')) for result in submitted) == 1
        first = submitted[0].json['publication_id']
        assert submitted[1].json['publication_id'] == first
        second = submit_preview(previews[1], markup_uah='25', olx_category_id='101').json['publication_id']
        with closing(factory()) as conn, conn.cursor() as cur:
            cur.execute('''SELECT b.status,b.olx_category_id,p.sale_price,j.payload
                FROM public.publications b JOIN public.products p ON p.id=b.product_id
                JOIN autopost_ai.olx_publish_jobs j ON j.publication_id=b.id
                WHERE b.id=ANY(%s) ORDER BY b.id''', ([first, second],))
            rows = cur.fetchall()
        assert [(state, cid, price) for state, cid, price, _ in rows] == [
            ('queued', '100', Decimal('391.00')), ('queued', '101', Decimal('325.15'))]
        assert all(payload['description'].startswith(publish_queue.SHIPPING_INTRO) for *_, payload in rows)

        with patch('olx_api.validate_category'), patch('olx_api.request_json', side_effect=[
            {'data': []}, {'data': {'id': 9910, 'status': 'active'}},
            {'data': []}, {'data': {'id': 9911, 'status': 'new'}},
        ]) as remote:
            assert publish_queue.run_due(factory) == [dict(id=pid, state='submitted') for pid in (first, second)]
            assert [call.args[2]['price']['value'] for call in remote.call_args_list if len(call.args) > 2] == [391, 325.15]


def verify_prom_multistore(factory, client, credentials):
    headers = credentials
    csrf = {'csrf': 'fixture-csrf'}
    base = 'https://localhost'
    c = client()
    tokens = {'first': 'secret-first', 'second': 'secret-second'}
    photos = ['https://media.example.com/one.jpg', 'https://media.example.com/two.jpg']
    with patch.dict(os.environ, {'PROM_STORE_TOKEN_KEY': Fernet.generate_key().decode()}):
        for shop, token in tokens.items():
            response = c.post('/prom/stores', base_url=base, headers=headers,
                              data=csrf | {'name': shop, 'prom_api_token': token, 'is_active': 'yes'})
            assert response.status_code == 303
        with closing(factory()) as conn, conn, conn.cursor() as cur:
            cur.execute('SELECT id,prom_api_token FROM autopost_ai.stores ORDER BY id')
            stores = cur.fetchall()
            assert [prom_store_api.token_for(value) for _, value in stores] == list(tokens.values())
            assert all(not bytes(value).startswith(b'secret-') for _, value in stores)
            store_ids = [row[0] for row in stores]
            cur.execute("""INSERT INTO public.products (supplier_id,external_id,sku,title,purchase_price,available,quantity)
                VALUES (1,'fixt-prom-stock','PROM-TEST-SKU','Supplier original',250,true,4) RETURNING id""")
            supplier_product = cur.fetchone()[0]
        with patch.object(prom_store_api, 'call', return_value={'groups': []}) as check:
            assert c.post('/prom/stores', base_url=base, headers=headers, data=csrf | {
                'id': str(store_ids[0]), 'action': 'check'}).status_code == 303
            check.assert_called_once_with(tokens['first'], '/groups/list?limit=1')
        assert b'secret-first' not in c.get('/prom/stores', base_url=base, headers=headers).data
        assert c.get('/ai-import?prom=1', base_url=base, headers=headers).status_code == 200
        rule = {'min_price': '0', 'commission_percent': '10', 'fixed_overhead': '5', 'round_to': '5'}
        for scope in ({'mode': 'percent', 'margin': '10'}, {'mode': 'fixed_net', 'margin': '50', 'supplier_id': '1'},
                      {'mode': 'percent', 'margin': '30', 'store_id': str(store_ids[0])},
                      {'mode': 'fixed_net', 'margin': '60', 'supplier_id': '1', 'store_id': str(store_ids[0])}):
            assert c.post('/prom/store-pricing', base_url=base, headers=headers, data=csrf | rule | scope).status_code == 303
        with closing(factory()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT * FROM autopost_ai.pricing_rules')
            rules = cur.fetchall()
            assert [prom_store_pricing.price_for('250', rules, *scope) for scope in (
                (store_ids[0], 1), (store_ids[1], 1), (store_ids[0], None), (store_ids[1], None),
            )] == [350, 340, 370, 315]
        data = csrf | {'prom': 'yes', 'store_id': [str(i) for i in store_ids], 'supplier_id': '1',
                       'title': 'Тестова куртка', 'sku': 'PROM-TEST-SKU', 'category': 'Куртки', 'sizes': 'L',
                       'purchase_price': '235', 'photo_urls': '\n'.join(photos),
                       'draft_id': '1' * 32, 'confirm': 'yes'}
        response = c.post('/ai-import/save', base_url=base, headers=headers, data=data)
        assert response.status_code == 200, response.json
        url = response.json['url']
        assert url.startswith('/prom/store-cards/')
        assert c.post('/ai-import/save', base_url=base, headers=headers, data=data).json['url'] == url

        async def copy_for_store(raw, settings):
            key = settings['store_id']
            return {'brand': 'Test', 'characteristics': {'Колір': 'Чорний'},
                    'seo_title': 'Куртка ' + key, 'seo_title_ru': 'Куртка ' + key,
                    'keywords': 'куртка, верхній одяг', 'keywords_ru': 'куртка, верхняя одежда',
                    'description_html': '<p>Застібка ' + key + '</p>',
                    'description_html_ru': '<p>Застёжка ' + key + '</p>'}

        with patch.object(prom_store_jobs, 'enrich_product_with_ai', side_effect=copy_for_store) as model, \
                patch.object(prom_store_api, 'request_json') as provider:
            assert prom_store_jobs.run_pending(factory)[0]['preparations'] == 2
            assert model.await_count == 2
            provider.assert_not_called()
        page = c.get(url, base_url=base, headers=headers)
        assert page.status_code == 200 and photos[0].encode() in page.data
        with closing(factory()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT * FROM autopost_ai.prom_listings ORDER BY id')
            listings = cur.fetchall()
        fields = {'listing_id': [str(row['id']) for row in listings]}
        for row in listings:
            fields.update({f"{key}_{row['id']}": value for key, value in row['card'].items() if isinstance(value, str)})
            fields[f"price_{row['id']}"] = str(row['price'])
            fields[f"portal_category_id_{row['id']}"] = '123'
        assert [row['price'] for row in listings] == [Decimal('350'), Decimal('340')]
        assert c.post(url, base_url=base, headers=headers, data=csrf | fields).status_code == 303
        assert not prom_store_jobs.get_rows(factory, ['queued'], 10)
        assert c.post(url, base_url=base, headers=headers, data=csrf | fields | {'confirm': 'yes'}).status_code == 303

        external_ids = {}
        stock_updates = []
        def prom_http(method, url, token, body, **kwargs):
            if url.endswith('/import_file'):
                assert method == 'POST'
                multipart = BytesParser(policy=policy.default).parsebytes(
                    f"Content-Type: {kwargs['content_type']}\r\n\r\n".encode() + body)
                options, file = multipart.iter_parts()
                assert json.loads(options.get_payload(decode=True))['mark_missing_product_as'] == 'none'
                offer = fromstring(file.get_payload(decode=True)).find('./shop/offers/offer')
                external_ids[token] = offer.get('id')
                assert offer.findtext('vendorCode') == offer.get('id')
                assert offer.findtext('portal_category_id') == '123' and offer.findtext('quantity_in_stock') == '4'
                assert offer.findtext('picture') == photos[list(tokens.values()).index(token)]
                assert offer.find("param[@name='Розмір']").text == 'L'
                assert offer.findtext('description_ua').startswith('<p>')
                return {'status': 'success', 'id': '100'}
            if url.endswith('/import/status/100'):
                return {'status': 'SUCCESS'}
            remote_id = 900 + list(tokens.values()).index(token)
            if url.endswith('/by_external_id/' + external_ids[token]):
                return {'product': {'id': remote_id, 'external_id': external_ids[token]}}
            assert url.endswith('/edit_by_external_id')
            stock_updates.extend(json.loads(body))
            return {'processed_ids': [remote_id], 'errors': {}}

        def make_due():
            with closing(factory()) as conn, conn, conn.cursor() as cur:
                cur.execute('UPDATE autopost_ai.prom_listings SET next_check_at=now()')
        with patch.object(prom_store_api, 'request_json', side_effect=prom_http):
            prom_store_jobs.run_pending(factory)
            assert len(set(external_ids.values())) == 2
            make_due()
            prom_store_jobs.run_pending(factory)
            assert 'Підтверджено в Prom.ua' in c.get(url, base_url=base, headers=headers).data.decode()
            with closing(factory()) as conn, conn, conn.cursor() as cur:
                cur.execute('UPDATE public.products SET purchase_price=260, quantity=0, available=false WHERE id=%s',
                            (supplier_product,))
            make_due()
            prom_store_jobs.run_pending(factory)
            assert sorted(item['price'] for item in stock_updates) == [350, 365]
            assert all(item['quantity_in_stock'] == 0 for item in stock_updates)
            make_due()
            prom_store_jobs.run_pending(factory)
            assert len(stock_updates) == 2


def main():
    db = dict(host='127.0.0.1', port=int(os.environ['AI_TEST_PORT']),
              dbname='autopost_ci', user='postgres', password='test-only', connect_timeout=5)
    with closing(psycopg2.connect(**db)) as conn, conn.cursor() as cur:
        cur.execute("""
            CREATE ROLE anon;
            CREATE ROLE authenticated;
            CREATE TABLE suppliers (
                id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, name text NOT NULL,
                feed_url text, source_type text, active boolean, sync_interval integer,
                markup_percent numeric, markup_fixed numeric, markup_type text,
                auto_sync boolean, notes text, last_sync_at timestamptz, updated_at timestamptz
            );
            CREATE TABLE products (
                id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                supplier_id bigint NOT NULL REFERENCES suppliers(id),
                external_id text, title text NOT NULL, sku text, category text, brand text,
                description text, purchase_price numeric(12,2), sale_price numeric(12,2),
                currency text, quantity integer, available boolean, images jsonb,
                attributes jsonb, source_url text, updated_at timestamptz
            );
            CREATE TABLE publications (id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, product_id bigint REFERENCES products(id), account_id bigint, olx_category_id text, olx_ad_id text, status text);
            CREATE TABLE olx_accounts (id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, name text, active boolean, status text, external_user_id text);
            CREATE TABLE pricing_rules (id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, supplier_id bigint REFERENCES suppliers(id), name text, min_price numeric, max_price numeric, markup_percent numeric, markup_fixed numeric, active boolean);
            ALTER TABLE pricing_rules ENABLE ROW LEVEL SECURITY;
            CREATE TABLE error_logs (product_id bigint REFERENCES products(id));
            CREATE TABLE sync_logs (supplier_id bigint REFERENCES suppliers(id), status text,
                total_products integer, added_products integer, updated_products integer,
                error_count integer, finished_at timestamptz);
            ALTER TABLE products ENABLE ROW LEVEL SECURITY;
            ALTER TABLE suppliers ENABLE ROW LEVEL SECURITY;
            ALTER TABLE publications ENABLE ROW LEVEL SECURITY;
            ALTER TABLE olx_accounts ENABLE ROW LEVEL SECURITY;
            INSERT INTO suppliers (name) VALUES ('fixture');
            INSERT INTO products (supplier_id, title) VALUES (1, 'retained');
            INSERT INTO error_logs (product_id) VALUES (1);
        """)
        conn.commit()
        try:
            apply_migrations(conn, staging=False)
        except ReleaseCheckError:
            conn.rollback()
        else:
            raise AssertionError('Production should require supplier_id to already allow NULL')
        cur.execute("SELECT to_regclass('autopost_ai.analysis_attempts')")
        assert cur.fetchone() == (None,)
        conn.rollback()
        apply_migrations(conn, staging=True)
        apply_migrations(conn, staging=True)
        cur.execute("SELECT has_schema_privilege('anon', 'autopost_ai', 'USAGE')")
        assert cur.fetchone() == (False,)
        cur.execute('SELECT p.title, p.supplier_id, e.product_id FROM products p JOIN error_logs e ON e.product_id = p.id')
        assert cur.fetchone() == ('retained', 1, 1)
        cur.execute("INSERT INTO products (title) VALUES ('manual')")
        conn.rollback()

    def client():
        result = app.app.test_client()
        with result.session_transaction() as session:
            session['csrf'] = 'fixture-csrf'
        return result

    credentials = {'Authorization': 'Basic dGVzdDp0ZXN0'}

    def post(color='blue', auth=credentials, **fields):
        image = io.BytesIO()
        Image.new('RGB', (20, 20), color).save(image, 'PNG')
        image.seek(0)
        return client().post('/ai-import/analyze', base_url='https://localhost', headers=auth,
                             data={'csrf': 'fixture-csrf', 'screenshots': (image, 'fixture.png'), **fields})

    def submit(color='blue', **fields):
        return post(color, **fields)

    started, complete = Event(), Event()

    def model(_images, _model):
        started.set()
        assert complete.wait(6)
        return {'title': 'Тест'}, {'input_tokens': 1000, 'output_tokens': 100}

    with patch.object(app, 'get_db', side_effect=lambda: psycopg2.connect(**db)), \
            patch.object(app.ai_import, 'analyze_images', side_effect=model) as upstream, \
            ThreadPoolExecutor(2) as pool:
        assert post(auth={}).status_code == 401
        assert post(csrf='wrong').status_code == 403
        first = pool.submit(submit)
        try:
            assert started.wait(6)
            assert submit().status_code == 409
        finally:
            complete.set()
        assert first.result(6).status_code == 200
        cached = submit()
        assert cached.json['cached']
        predecessor = cached.json['repeat_from']
        assert submit(repeat_from=predecessor).status_code == 400
        assert not submit(repeat_from=predecessor, confirm_repeat='yes').json['cached']
        assert submit(repeat_from=predecessor, confirm_repeat='yes').json['cached']
        assert submit('red').status_code == 429
        assert upstream.call_count == 2
        usage = client().get('/ai-import/usage', base_url='https://localhost', headers=credentials)
        assert usage.json['attempts'] == 2
        assert usage.json['estimated_usd'] == '0.00030000'
    with patch.object(app, 'get_db', side_effect=lambda: psycopg2.connect(**db)), \
            patch.dict(app.app.config, {'SESSION_COOKIE_SECURE': False}), \
            patch.dict(os.environ, {'GITHUB_RUN_ID': '1234'}):
        server = make_server('127.0.0.1', 0, app.app)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            url = f'http://127.0.0.1:{server.server_port}'
            catalog_smoke(url, credentials, NoRedirect())
            catalog_smoke(url, credentials, NoRedirect())
            with closing(psycopg2.connect(**db)) as conn, conn.cursor() as cur:
                cur.execute("SELECT title FROM products WHERE sku = 'STAGING-SMOKE-1234'")
                assert cur.fetchall() == [('STAGING-SMOKE-1234 - edited',)]
        finally:
            server.shutdown()
            worker.join(5)
            server.server_close()
    with patch.object(app, 'get_db', side_effect=lambda: psycopg2.connect(**db)):
        c = client()
        def get(section, auth=credentials):
            return c.get('/operations/' + section, base_url='https://localhost', headers=auth)
        def op(section, action, **fields):
            return c.post('/operations/' + section, base_url='https://localhost', headers=credentials,
                          data=dict(csrf='fixture-csrf', action=action, **fields), follow_redirects=True)
        assert get('accounts', {}).status_code == 401
        for section in ('accounts', 'pricing', 'publications', 'sync', 'queue'):
            assert get(section).status_code == 200, section
        assert c.post('/operations/accounts', base_url='https://localhost', headers=credentials,
                      data={'action':'add','name':'bad'}).status_code == 403
        assert op('accounts','add',name='fixture store').status_code == 200
        with closing(psycopg2.connect(**db)) as conn, conn, conn.cursor() as cur:
            cur.execute("UPDATE products SET purchase_price=100,sale_price=120,currency='UAH',available=true WHERE id=1")
            cur.execute("SELECT id FROM olx_accounts WHERE name='fixture store' AND status='disconnected'")
            aid = str(cur.fetchone()[0])
        rule = dict(name='fixture rule', min_price='0', max_price='', markup_percent='25', markup_fixed='10')
        assert op('pricing','add',**rule).status_code == 200
        assert op('pricing','add',**rule).status_code == 200
        preview = op('pricing','preview',product_id='1')
        assert preview.status_code == 200 and b'135.00' in preview.data
        assert op('pricing','apply',product_id='1',expected_price='135',expected_cost='100',confirm='yes').status_code == 200
        for _ in range(2):
            assert op('publications','draft',product_id='1',account_id=aid,category_id='100').status_code == 200
        with closing(psycopg2.connect(**db)) as conn, conn.cursor() as cur:
            cur.execute('SELECT sale_price FROM products WHERE id=1')
            assert cur.fetchone()[0] == 135
            cur.execute('SELECT COUNT(*) FROM pricing_rules')
            assert cur.fetchone()[0] == 1
            cur.execute('SELECT COUNT(*) FROM publications WHERE product_id=1 AND status=%s AND olx_ad_id IS NULL', ('draft',))
            assert cur.fetchone()[0] == 1
        assert b'fixture store' in get('queue').data
    key = Fernet.generate_key().decode()
    tokens = dict(access_token='fixture-access', refresh_token='fixture-refresh',
                  expires_in=3600, scope='v2 read write')
    with patch.object(app, 'get_db', side_effect=lambda: psycopg2.connect(**db)), \
            patch.dict(os.environ, dict(OLX_OAUTH_ENABLED='1', OLX_CLIENT_ID='fixture',
                OLX_CLIENT_SECRET='fixture', OLX_REDIRECT_URI='https://localhost/auth/olx/callback',
                OLX_TOKEN_KEY=key, SECRET_KEY='fixture')), \
            patch('olx_api.exchange_code', return_value=tokens) as exchange, \
            patch('olx_api.user_identity', return_value=12345):
        c = client()
        route = '/auth/olx/start/' + aid
        base = 'https://localhost'
        assert c.post(route, base_url=base, headers=credentials).status_code == 403
        start = c.post(route, base_url=base, headers=credentials, data={'csrf':'fixture-csrf'})
        assert start.status_code == 303
        state = parse_qs(urlsplit(start.location).query)['state'][0]
        callback = '/auth/olx/callback?state=' + state + '&code=fixture-code'
        result = c.get(callback, base_url=base, headers=credentials)
        assert result.status_code == 303
        assert c.get(callback, base_url=base, headers=credentials).status_code == 400
        assert exchange.call_count == 1
        with closing(psycopg2.connect(**db)) as conn, conn.cursor() as cur:
            cur.execute('SELECT status,external_user_id FROM olx_accounts WHERE id=%s',(aid,))
            assert cur.fetchone() == ('connected','12345')
            cur.execute('SELECT encrypted_tokens FROM autopost_ai.olx_connections WHERE account_id=%s',(aid,))
            encrypted = cur.fetchone()[0]
            assert 'fixture-access' not in encrypted
            assert app.olx_auth.unseal(Fernet(key.encode()),encrypted,int(aid),'12345') == tokens
            cur.execute("SELECT has_table_privilege('anon','autopost_ai.olx_connections','SELECT')")
            assert cur.fetchone() == (False,)
            cur.execute('SELECT id FROM publications WHERE product_id=1')
            category_path = f'/operations/drafts/{cur.fetchone()[0]}/category'
        category = {'id': 101, 'name': 'Тестова категорія', 'is_leaf': True}
        attributes = [{'code': 'condition', 'validation': {'required': True},
                       'values': [{'code': 'new', 'label': 'Новий'}]}]
        with patch('olx_api.categories', return_value={'data': [category]}), \
                patch('olx_api.category_attributes', return_value={'data': attributes}) as check_attributes:
            assert c.get('/operations/olx/check').status_code == 401
            assert c.get('/operations/olx/check', headers=credentials).json == {'status': 'ok', 'category_id': 101}
            check_attributes.assert_called_once_with('fixture-access', 101)
        with patch('olx_api.categories', return_value={'data': [category]}) as categories, \
                patch('olx_api.category', return_value=category) as detail, \
                patch('olx_api.category_attributes', return_value={'data': attributes}):
            assert 'Тестова категорія' in c.get(category_path, headers=credentials).get_data(as_text=True)
            categories.assert_called_once_with('fixture-access', None)
            page = c.get(category_path + '?category_id=101', headers=credentials).get_data(as_text=True)
            assert 'Обов’язковий' in page and 'Новий' in page
            assert c.post(category_path, headers=credentials, data={'category_id': '101'}).status_code == 403
            response = c.post(category_path, headers=credentials,
                              data={'category_id': '101', 'csrf': 'fixture-csrf'})
            assert response.status_code == 303
            assert detail.call_count == 2
        with closing(psycopg2.connect(**db)) as conn, conn.cursor() as cur:
            cur.execute('SELECT olx_category_id FROM publications WHERE product_id=1')
            assert cur.fetchone() == ('101',)
            cur.execute("UPDATE publications SET olx_category_id='100' WHERE product_id=1")
            conn.commit()
    fixture_feed = b'<yml_catalog><shop><offers><offer id="feed-1" available="true"><name>Feed item</name><picture>https://example.org/supplier.png</picture><price>100</price><currencyId>UAH</currencyId></offer></offers></shop></yml_catalog>'
    updated_feed = fixture_feed.replace(b'>100<', b'>200<').replace(b'available="true"', b'available="false"')
    with closing(psycopg2.connect(**db)) as conn, conn, conn.cursor() as cur:
        cur.execute("""INSERT INTO suppliers (name,feed_url,source_type,active,auto_sync,sync_interval,markup_type,markup_percent)
            VALUES ('sync fixture','https://example.org/feed.xml','xml',true,true,240,'percent',25) RETURNING id""")
        sid = cur.fetchone()[0]
    factory = lambda: psycopg2.connect(**db)
    result = app.supplier_sync.sync_one(factory, lambda _: fixture_feed, app.parse_feed, sid)
    assert result == dict(status='success', added=1, updated=0)
    with closing(factory()) as conn, conn, conn.cursor() as cur:
        cur.execute("UPDATE products SET title='Local SEO' WHERE supplier_id=%s", (sid,))
        cur.execute("UPDATE suppliers SET last_sync_at=now()-interval '5 hours' WHERE id=%s", (sid,))
    with patch.dict(os.environ, {'SUPPLIER_AUTO_SYNC_ENABLED':'0'}):
        assert app.supplier_sync.run_due(factory, lambda _: updated_feed, app.parse_feed) == []
    with patch.dict(os.environ, {'SUPPLIER_AUTO_SYNC_ENABLED':'1'}):
        result = app.supplier_sync.run_due(factory, lambda _: updated_feed, app.parse_feed)
        assert result == [dict(supplier_id=sid,status='success',added=0,updated=1)]
        assert app.supplier_sync.run_due(factory, lambda _: updated_feed, app.parse_feed) == []
    try:
        app.supplier_sync.sync_one(factory, lambda _: b'<invalid>', app.parse_feed, sid)
    except Exception:
        pass
    else:
        raise AssertionError('Invalid XML must fail')
    with closing(factory()) as conn, conn.cursor() as cur:
        cur.execute("SELECT title,purchase_price,sale_price,available,quantity FROM products WHERE supplier_id=%s", (sid,))
        assert cur.fetchall() == [('Local SEO',200,260,False,None)]
        cur.execute("SELECT status,count(*) FROM sync_logs WHERE supplier_id=%s GROUP BY status ORDER BY status", (sid,))
        assert cur.fetchall() == [('error',1),('success',2)]
    with closing(factory()) as conn, conn, conn.cursor() as cur:
        cur.execute("UPDATE products SET title='Fixture product title', description='Fixture description for a product with enough text to satisfy the documented OLX minimum length.', images='[\"https://example.org/photo.jpg\"]'::jsonb WHERE id=1")
        cur.execute("SELECT id FROM publications WHERE product_id=1")
        pub = cur.fetchone()[0]
    fields = dict(confirm='yes', city_id='1',contact_name='Fixture',phone='+380000000000',
                  attributes='[]',scheduled_at=datetime.now(timezone.utc).isoformat())
    with closing(factory()) as conn, conn, conn.cursor(cursor_factory=app.RealDictCursor) as cur:
        publish_queue.enqueue(cur,pub,fields)
    with closing(factory()) as conn, conn, conn.cursor(cursor_factory=app.RealDictCursor) as cur:
        publish_queue.cancel(cur,pub)
        cur.execute('SELECT state,external_id FROM autopost_ai.olx_publish_jobs WHERE publication_id=%s',(pub,))
        cancelled=cur.fetchone()
        assert cancelled['state']=='cancelled'
        publish_queue.enqueue(cur,pub,fields)
        cur.execute('SELECT state,external_id FROM autopost_ai.olx_publish_jobs WHERE publication_id=%s',(pub,))
        requeued=cur.fetchone()
        assert requeued['state']=='queued' and requeued['external_id']==cancelled['external_id']
    with patch.dict(os.environ, {'OLX_PUBLISH_ENABLED':'0'}), patch('olx_api.request_json') as remote:
        assert publish_queue.run_due(factory)==[]
        remote.assert_not_called()
    settings = dict(OLX_PUBLISH_ENABLED='1',OLX_OAUTH_ENABLED='1',OLX_CLIENT_ID='fixture',
                    OLX_CLIENT_SECRET='fixture',OLX_REDIRECT_URI='https://localhost/auth/olx/callback',
                    OLX_TOKEN_KEY=key,SECRET_KEY='fixture')
    with closing(factory()) as conn, conn, conn.cursor() as cur:
        cur.execute("UPDATE autopost_ai.olx_connections SET expires_at=now()-interval '1 minute' WHERE account_id=%s",(aid,))
    refreshed=dict(access_token='refreshed-access',refresh_token='refreshed-refresh',expires_in=3600,scope='v2 read write')
    with patch.dict(os.environ,settings), patch('olx_api.refresh',return_value=refreshed) as refresh, patch('olx_api.user_identity',return_value=12345):
        assert app.olx_auth.refresh_pending(factory)==[dict(account_id=int(aid),status='refreshed')]
        refresh.assert_called_once()
        assert app.olx_auth.refresh_pending(factory)==[]
    with closing(factory()) as conn, conn.cursor() as cur:
        cur.execute('SELECT encrypted_tokens FROM autopost_ai.olx_connections WHERE account_id=%s',(aid,))
        assert app.olx_auth.unseal(Fernet(key.encode()),cur.fetchone()[0],int(aid),'12345')==refreshed
    with patch.dict(os.environ,settings), patch('olx_api.validate_category'), patch('olx_api.request_json',side_effect=[
        {'data':[]},{'data':{'id':1001,'status':'active'}}]) as remote:
        assert publish_queue.run_due(factory)==[dict(id=pub,state='submitted')]
        assert publish_queue.run_due(factory)==[]
        assert remote.call_count==2
        assert remote.call_args_list[1].args[1]=='POST'
        assert remote.call_args_list[1].args[2]['auto_extend_enabled'] is False
    with closing(factory()) as conn, conn, conn.cursor() as cur:
        cur.execute('SELECT status,olx_ad_id FROM publications WHERE id=%s',(pub,))
        assert cur.fetchone()==('published','1001')
        cur.execute("INSERT INTO products (title,description,images,sale_price,currency,available) VALUES ('Other fixture product','Fixture description for a product with enough text to satisfy the documented OLX minimum length.','[\"https://example.org/photo.jpg\"]',200,'UAH',true) RETURNING id")
        other=cur.fetchone()[0]
        cur.execute("INSERT INTO publications (product_id,account_id,olx_category_id,status) VALUES (%s,%s,'100','draft') RETURNING id",(other,aid))
        other_pub=cur.fetchone()[0]
    with closing(factory()) as conn, conn, conn.cursor(cursor_factory=app.RealDictCursor) as cur:
        publish_queue.enqueue(cur,other_pub,fields)
    with patch.dict(os.environ,settings), patch('olx_api.validate_category'), patch('olx_api.request_json',side_effect=[
        {'data':[]},app.olx_auth.olx_api.OLXError('fixture lost response')]) as remote:
        assert publish_queue.run_due(factory)==[dict(id=other_pub,state='review')]
        assert publish_queue.run_due(factory)==[]
        assert remote.call_count==2
    with closing(factory()) as conn, conn, conn.cursor() as cur:
        cur.execute("UPDATE autopost_ai.olx_publish_jobs SET updated_at=now()-interval '6 minutes'")
        cur.execute("SELECT publication_id,external_id FROM autopost_ai.olx_publish_jobs")
        external=dict(cur.fetchall())
    with patch.dict(os.environ,dict(settings,OLX_STATUS_SYNC_ENABLED='0')), patch('olx_api.request_json') as remote:
        assert publish_queue.reconcile_due(factory)==[]
        remote.assert_not_called()
    def status_response(url, method='GET', payload=None, token=None):
        assert method=='GET' and payload is None
        if url.endswith('/1001'):
            return {'data':{'id':1001,'status':'outdated','external_id':external[pub]}}
        return {'data':[{'id':1002,'status':'limited','external_id':external[other_pub]}]}
    with patch.dict(os.environ,dict(settings,OLX_STATUS_SYNC_ENABLED='1')), patch('olx_api.request_json',side_effect=status_response) as remote:
        outcome=publish_queue.reconcile_due(factory)
        assert {r['id']:r['state'] for r in outcome}=={pub:'inactive',other_pub:'payment_required'}
        assert publish_queue.reconcile_due(factory)==[]
        assert remote.call_count==2
    with closing(factory()) as conn, conn.cursor() as cur:
        cur.execute('SELECT id,status,olx_ad_id FROM publications WHERE id IN (%s,%s)',(pub,other_pub))
        assert {r[0]:(r[1],r[2]) for r in cur.fetchall()}=={pub:('inactive','1001'),other_pub:('payment_required','1002')}
    with closing(factory()) as conn, conn, conn.cursor() as cur:
        olx_maintenance.set_enabled(cur,pub,True)
        cur.execute("UPDATE products SET available=true,sale_price=210 WHERE id=1")
        cur.execute("SELECT payload FROM autopost_ai.olx_publish_jobs WHERE publication_id=%s",(pub,))
        upstream=cur.fetchone()[0]
    upstream.update(id=1001,status='active')
    upstream['price']['value']=135
    def maintenance_remote(url,method='GET',payload=None,token=None):
        assert url.endswith('/1001') or url.endswith('/1001/commands')
        if method=='PUT':
            assert payload['price']['value']==210
            assert payload['title']==upstream['title']
            upstream['price']=payload['price']
        elif method=='POST':
            assert url.endswith('/commands') and payload=={'command':'deactivate','is_success':False}
            upstream['status']='removed_by_user'
            return {}
        return {'data':upstream.copy()}
    with patch.dict(os.environ,dict(settings,OLX_MAINTENANCE_ENABLED='0')), patch('olx_api.request_json') as remote:
        assert olx_maintenance.run_due(factory)==[]
        remote.assert_not_called()
    with patch.dict(os.environ,dict(settings,OLX_MAINTENANCE_ENABLED='1')), patch('olx_api.request_json',side_effect=maintenance_remote) as remote:
        assert olx_maintenance.run_due(factory)==[dict(id=pub,action='price',state='confirmed')]
        assert olx_maintenance.run_due(factory)==[]
        assert remote.call_count==3
    with closing(factory()) as conn, conn, conn.cursor() as cur:
        cur.execute("UPDATE products SET available=false WHERE id=1")
        cur.execute("UPDATE autopost_ai.olx_maintenance SET updated_at=now()-interval '6 minutes' WHERE publication_id=%s",(pub,))
    with patch.dict(os.environ,dict(settings,OLX_MAINTENANCE_ENABLED='1')), patch('olx_api.request_json',side_effect=maintenance_remote) as remote:
        assert olx_maintenance.run_due(factory)==[dict(id=pub,action='deactivate',state='confirmed')]
        assert remote.call_count==3
    with closing(factory()) as conn, conn, conn.cursor() as cur:
        cur.execute("SELECT status FROM publications WHERE id=%s",(pub,))
        assert cur.fetchone()==('inactive',)
        cur.execute("UPDATE products SET available=true WHERE id=1")
        cur.execute("UPDATE autopost_ai.olx_maintenance SET updated_at=now()-interval '6 minutes' WHERE publication_id=%s",(pub,))
    with patch.dict(os.environ,dict(settings,OLX_MAINTENANCE_ENABLED='1')), patch('olx_api.request_json',side_effect=maintenance_remote) as remote:
        assert olx_maintenance.run_due(factory)==[dict(id=pub,action='inspect',state='confirmed')]
        assert remote.call_count==1
    with closing(factory()) as conn, conn, conn.cursor() as cur:
        cur.execute("UPDATE autopost_ai.olx_maintenance SET updated_at=now()-interval '6 minutes' WHERE publication_id=%s",(pub,))
    upstream['status']='active'
    upstream['price']['value']=135
    with patch.dict(os.environ,dict(settings,OLX_MAINTENANCE_ENABLED='1')), patch('olx_api.request_json',side_effect=[{'data':upstream},app.olx_auth.olx_api.OLXError('lost response')]) as remote:
        assert olx_maintenance.run_due(factory)==[dict(id=pub,action='price',state='review')]
        assert olx_maintenance.run_due(factory)==[]
        assert remote.call_count==2
    with patch.dict(os.environ, {'AUTOPOST_SCHEDULER_ENABLED':'0'}):
        assert scheduler.run_cycle(factory)=={'status':'disabled'}
    with patch.dict(os.environ, {'AUTOPOST_SCHEDULER_ENABLED':'1'}), patch('supplier_sync.run_due',return_value=[]), patch('publish_queue.run_due',return_value=[]), patch('olx_maintenance.run_due',return_value=[]), patch('publish_queue.reconcile_due',return_value=[]):
        assert scheduler.run_cycle(factory)['status']=='success'
        with closing(factory()) as lock, lock.cursor() as cur:
            cur.execute("SELECT pg_advisory_lock(hashtextextended('system-autopost:cycle',0))")
            assert scheduler.run_cycle(factory)=={'status':'busy'}
    with patch.object(app, 'get_db', side_effect=factory):
        c = client()
        assert c.get('/prom').status_code == 401
        workspace = c.get('/prom', headers=credentials)
        assert workspace.status_code == 200
        for path in (b'/suppliers', b'/ai-import', b'/products'):
            assert b'href="' + path + b'"' in workspace.data
        assert c.get('/products/prom.xml').status_code == 401
        response = c.get(f'/products/prom.xml?supplier={sid}', headers=credentials)
        assert response.status_code == 200 and response.mimetype == 'application/xml'
        offer = fromstring(response.data).find('./shop/offers/offer')
        assert offer.attrib['available'] == 'false' and offer.findtext('price') == '260.00'
        assert offer.findtext('name').startswith('Local SEO')
        assert len(offer.findtext('name')) == 130
        response = c.get('/products/1/prom.xml?portal_category_id=123', headers=credentials)
        assert b'<!DOCTYPE yml_catalog SYSTEM' in response.data
        offer = fromstring(response.data).find('./shop/offers/offer')
        assert offer.attrib['id'] == '1' and offer.findtext('picture') == 'https://example.org/photo.jpg'
        assert offer.findtext('portal_category_id') == '123'
        assert c.get('/products/1/prom.xml?portal_category_id=-1', headers=credentials).status_code == 422
        assert c.get('/products/999999/prom.xml', headers=credentials).status_code == 404
    async def verify_prom_enrichment():
        with patch.object(app, 'get_db', side_effect=factory), app.app.test_request_context():
            product = app.read_product(1)
        image_url = 'https://example.com/product.jpg'
        product.update(sku='AI-PROM-TEST', size='M', images=[image_url])
        result = dict(brand='', seo_title='Куртка зимова', keywords=', '.join(f'куртка {n}' for n in range(30)),
                      description_html='<p onclick="bad()">Тепла &amp; легка</p>',
                      characteristics={'Сезон': 'Зима', 'Матеріал': None})
        result.update(seo_title_ru='Зимняя куртка',
                      keywords_ru=', '.join(f'куртка утеплённая {n}' for n in range(30)),
                      description_html_ru='<p onclick="bad()">Тёплая &amp; лёгкая</p>')
        message = SimpleNamespace(content=json.dumps(result), refusal=None)
        create = AsyncMock(return_value=SimpleNamespace(choices=[
            SimpleNamespace(finish_reason='stop', message=message),
        ]))
        config = dict(store_id='store-a', default_brand='Україна', get_db=factory,
                      semaphore=asyncio.Semaphore(10),
                      client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
        first, second = await asyncio.gather(
            prom_import_builder.enrich_product_with_ai(product, config),
            prom_import_builder.enrich_product_with_ai(product, config),
        )
        assert first == second and create.await_count == 1
        assert create.await_args.kwargs['response_format']['type'] == 'json_schema'
        image_part = create.await_args.kwargs['messages'][-1]['content'][1]
        assert image_part['type'] == 'image_url' and image_part['image_url']['url'] == image_url
        refreshed = {**product, 'quantity': 3, 'available': True}
        payload = await prom_import_builder.build_import([refreshed], config)
        assert create.await_count == 1 and b'<![CDATA[<p>' in payload and b'onclick' not in payload
        offer = fromstring(payload).find('./shop/offers/offer')
        assert offer.findtext('vendor') == 'Україна' and offer.findtext('quantity_in_stock') == '3'
        assert offer.findtext('name').startswith(result['seo_title_ru'])
        assert len(offer.findtext('name')) == 130
        assert offer.findtext('keywords') == result['keywords_ru']
        assert offer.findtext('keywords_ua') == result['keywords']
        assert offer.findtext('name_ua').startswith(result['seo_title'])
        assert len(offer.findtext('name_ua')) == 130
        assert offer.findtext('description_ua').startswith('<p>Тепла &amp; легка</p>')
        assert 'Як підібрати розмір' in offer.findtext('description_ua')
        assert len(offer.findall('description')) == 1
        assert offer.findtext('description').startswith('<p>Тёплая &amp; лёгкая</p>')
        assert 'Как подобрать размер' in offer.findtext('description')
        assert offer.findtext("param[@name='Розмір']") == 'M'
        assert offer.findtext("param[@name='Сезон']") == 'Зима'
        await prom_import_builder.enrich_product_with_ai(product, {**config, 'store_id': 'store-b'})
        assert create.await_count == 2

        with patch.object(app, 'get_db', side_effect=factory):
            c = client()
            form = dict(csrf='fixture-csrf', supplier_id=str(sid), default_brand='Україна', full_snapshot='yes')
            assert c.post('/prom', headers=credentials, data=form).status_code == 303
            with closing(factory()) as conn, conn.cursor(cursor_factory=app.RealDictCursor) as cur:
                cur.execute('SELECT token FROM autopost_ai.prom_supplier_feeds WHERE supplier_id=%s', (sid,))
                token = cur.fetchone()['token']
                cur.execute('SELECT * FROM public.products WHERE supplier_id=%s', (sid,))
                supplied = cur.fetchone()
            path = f'/prom/feeds/{token}.xml'
            assert c.get(path).status_code == 503
            assert c.get('/prom/feeds/' + 'x' * 43 + '.xml').status_code == 404
            pending = await app.prom_supplier_feeds.enrich_pending(factory, [{**supplied, 'default_brand': 'Україна'}], config['client'])
            assert pending[0]['enriched'] == 1 and create.await_count == 3
            offer = fromstring(c.get(path).data).find('./shop/offers/offer')
            assert offer.findtext('name').startswith(result['seo_title_ru'])
            assert len(offer.findtext('name')) == 130 and offer.get('available') == 'false'
            original_photos = [item.text for item in offer.findall('picture')]
            assert original_photos and original_photos[0].startswith('https://')
            framed = dict(form, photo_frame='purple', photo_badges=['dispatch', 'payment'])
            assert c.post('/prom', headers=credentials, data=framed).status_code == 303
            offer = fromstring(c.get(path).data).find('./shop/offers/offer')
            photos = [item.text for item in offer.findall('picture')]
            assert photos[1:] == original_photos
            cover_path = photos[0].split('/prom/', 1)[1]
            photo = io.BytesIO()
            Image.new('RGB', (100, 160), 'orange').save(photo, 'PNG')
            with patch.object(app, 'download_feed', return_value=photo.getvalue()) as fetch:
                cover = c.get('/prom/' + cover_path)
                assert cover.status_code == 200 and cover.mimetype == 'image/jpeg'
                assert Image.open(io.BytesIO(cover.data)).size == (1200, 1200)
                fetch.assert_called_once()
                assert c.get('/prom/' + cover_path.replace(token, 'x' * 43)).status_code == 404
            assert c.post('/prom', headers=credentials, data=form).status_code == 303
            offer = fromstring(c.get(path).data).find('./shop/offers/offer')
            assert [item.text for item in offer.findall('picture')] == original_photos
            replacement = fixture_feed.replace(b'feed-1', b'feed-2')
            app.supplier_sync.sync_one(factory, lambda _: replacement, app.parse_feed, sid)
            offers = fromstring(c.get(path).data).findall('./shop/offers/offer')
            assert len(offers) == 1 and offers[0].findtext('quantity_in_stock') == '0'
            with closing(factory()) as conn, conn.cursor(cursor_factory=app.RealDictCursor) as cur:
                cur.execute(app.prom_supplier_feeds.PRODUCTS + ' AND c.payload IS NULL AND f.supplier_id=%s', (sid,))
                new_products = cur.fetchall()
            pending = await app.prom_supplier_feeds.enrich_pending(factory, new_products, config['client'])
            assert pending[0]['enriched'] == 1
            offers = fromstring(c.get(path).data).findall('./shop/offers/offer')
            assert len(offers) == 2 and offers[1].findtext('name').startswith(result['seo_title_ru'])
            assert len(offers[1].findtext('name')) == 130
            with closing(factory()) as conn, conn, conn.cursor() as cur:
                cur.execute('UPDATE suppliers SET last_sync_at=NULL WHERE id=%s', (sid,))
            app.supplier_sync.sync_one(factory, lambda _: fixture_feed, app.parse_feed, sid, automatic=True)
            offer = fromstring(c.get(path).data).find('./shop/offers/offer')
            assert offer.get('available') == 'true' and offer.find('quantity_in_stock') is None
            assert c.post('/prom', headers=credentials, data=dict(
                csrf='fixture-csrf', supplier_name='Direct feed', source_url='https://example.org/feed.yml',
                default_brand='Україна', sync_interval='15',
            )).status_code == 303
            assert b'Direct feed' in c.get('/prom', headers=credentials).data
            assert c.post('/prom', headers=credentials, data=form).status_code == 303
            assert c.get(path).status_code == 200 and create.await_count == 4
            prices_path = f'/prom/feeds/{sid}/prices'
            assert c.get(prices_path).status_code == 401
            assert c.get(prices_path, headers=credentials).status_code == 200
            profile = dict(csrf='fixture-csrf', action='create_store_feed', store_name='Shop B',
                           store_style='type', intro_ua='Інший вступ')
            assert c.post(prices_path, headers=credentials, data=profile).status_code == 303
            assert b'Shop B' in c.get(prices_path, headers=credentials).data
            with closing(factory()) as conn, conn.cursor() as cur:
                cur.execute('SELECT token FROM autopost_ai.prom_store_feed_links WHERE supplier_id=%s', (sid,))
                profile_token = cur.fetchone()[0]
            profile_xml = fromstring(c.get(f'/prom/feeds/{profile_token}.xml').data)
            base_xml = fromstring(c.get(path).data)
            assert [node.get('id') for node in profile_xml.findall('.//offer')] == [
                node.get('id') for node in base_xml.findall('.//offer')]
            assert 'Інший вступ' in profile_xml.findtext('.//description_ua')
            assert 'Інший вступ' not in base_xml.findtext('.//description_ua')
            def set_price(action, **values):
                return c.post(prices_path, headers=credentials,
                              data=dict(csrf='fixture-csrf', action=action, **values))

            assert set_price('markup', markup_percent='25', markup_fixed='10').status_code == 303
            offer = fromstring(c.get(path).data).find('./shop/offers/offer')
            assert offer.findtext('price') == '135.00'
            from marketplace_pricing import catalog_rule_id
            pricing_path = f'/import-pricing/prom?supplier_id={sid}'
            category_key = catalog_rule_id(supplied['category'] or 'Товари')
            margin_field = f'catalog_margin_{category_key}'
            pricing_response = c.get(pricing_path, headers=credentials)
            assert pricing_response.status_code == 200 and margin_field.encode() in pricing_response.data
            pricing_form = dict(csrf='fixture-csrf', supplier_id=str(sid), commission='20')
            assert c.post(pricing_path, headers=credentials,
                          data={**pricing_form, margin_field: '60'}).status_code == 303
            for importer_path in (path, f'/prom/feeds/{profile_token}.xml'):
                first_offer = fromstring(c.get(importer_path).data).find('.//offer')
                assert first_offer.findtext('price') == '200.00'
            assert c.post(pricing_path, headers=credentials,
                          data={**pricing_form, margin_field: ''}).status_code == 303
            assert set_price('product', product_id=str(supplied['id']), price='199.99').status_code == 303
            replacement_price = fixture_feed.replace(b'>100<', b'>300<')
            app.supplier_sync.sync_one(factory, lambda _: replacement_price, app.parse_feed, sid)
            offer = fromstring(c.get(path).data).find('./shop/offers/offer')
            assert offer.findtext('price') == '199.99'
            with closing(factory()) as conn, conn, conn.cursor() as cur:
                cur.execute("""INSERT INTO public.products (title,external_id,currency,available,sale_price)
                           VALUES ('Товар зі скриншота','ai-prom-fixture','UAH',true,500) RETURNING id""")
                screenshot_id = cur.fetchone()[0]
            assert set_price('product', product_id=str(screenshot_id), price='550').status_code == 303
            with closing(factory()) as conn, conn.cursor(cursor_factory=app.RealDictCursor) as cur:
                cur.execute(app.prom_supplier_feeds.PRODUCTS + ' AND p.id=%s AND f.supplier_id=%s',
                            (screenshot_id, sid))
                screenshot = cur.fetchone()
            assert screenshot['sale_price'] == 550 and screenshot['prom_ai'] is None
            assert 'Пріоритет фіда'.encode() in c.get(prices_path, headers=credentials).data
            assert set_price('prioritize').status_code == 303
            assert 'Пріоритет увімкнено'.encode() in c.get(prices_path, headers=credentials).data
            assert set_price('cancel_priority').status_code == 303
            assert 'Пріоритет фіда'.encode() in c.get(prices_path, headers=credentials).data
            await app.prom_supplier_feeds.enrich_pending(factory, [screenshot], config['client'])
            offers = fromstring(c.get(path).data).findall('./shop/offers/offer')
            screenshot_offer = next(offer for offer in offers if offer.get('id') == str(screenshot_id))
            assert screenshot_offer.findtext('price') == '550.00'
            with closing(factory()) as conn, conn, conn.cursor() as cur:
                cur.execute('''UPDATE autopost_ai.ai_enriched_products
                               SET payload=(payload - 'content_version' - 'seo_title_ru' - 'keywords_ru' - 'description_html_ru') || '{"seo_title":"Стара картка"}'::jsonb
                               WHERE store_id=%s AND sku=%s''',
                            (f'prom-feed:{sid}', prom_import_builder.sku_for(screenshot)))
            def screenshot_from_feed():
                offers = fromstring(c.get(path).data).findall('./shop/offers/offer')
                return next(node for node in offers if node.get('id') == str(screenshot_id))

            assert screenshot_from_feed().findtext('name').startswith('Стара картка')
            await app.prom_supplier_feeds.enrich_pending(factory, [screenshot], config['client'])
            refreshed_offer = screenshot_from_feed()
            assert refreshed_offer.findtext('name_ua').startswith(result['seo_title'])
            assert len(refreshed_offer.findtext('name_ua')) == 130
            assert len(refreshed_offer.findtext('keywords_ua').split(', ')) == 30
            assert refreshed_offer.findtext('price') == '550.00'


    asyncio.run(verify_prom_enrichment())
    with patch.object(app, 'get_db', side_effect=factory):
        c = client()
        rozetka_path = f'/rozetka?supplier_id={sid}'
        assert c.get(rozetka_path, headers=credentials).status_code == 200
        options = dict(csrf='fixture-csrf', supplier_id=str(sid))
        assert c.post('/rozetka', headers=credentials,
                      data=dict(options, action='enable', full_snapshot='yes')).status_code == 303
        feed_data = fixture_feed.replace(
            b'<name>Feed item</name>',
            b'<name>Stock fixture</name><vendor>Fixture</vendor><description>Product description</description>'
            b'<categoryId>17</categoryId><stock_quantity>3</stock_quantity><param name="Color">Black</param>',
        )
        app.supplier_sync.sync_one(factory, lambda _: feed_data, app.parse_feed, sid)
        with closing(factory()) as conn, conn.cursor() as cur:
            cur.execute('SELECT token FROM autopost_ai.rozetka_feeds WHERE supplier_id=%s', (sid,))
            rozetka_token = cur.fetchone()[0]
        xml_path = f'/rozetka/feeds/{rozetka_token}.xml'
        assert c.get(xml_path).status_code == 503
        assert c.post('/rozetka', headers=credentials, data=dict(
            options, action='directory',
            directory=(io.BytesIO(b'id\tname\n391\t17\n'), 'categories.tsv'),
        )).status_code == 303
        root = fromstring(c.get(xml_path).data)
        assert root.find('.//category').get('rz_id') == '391'
        offer = root.find('.//offer')
        assert offer.get('available') == 'true' and offer.findtext('stock_quantity') == '3'
        with closing(factory()) as conn, conn, conn.cursor() as cur:
            cur.execute('UPDATE suppliers SET last_sync_at=NULL WHERE id=%s', (sid,))
        changed = feed_data.replace(b'<stock_quantity>3', b'<stock_quantity>0')
        app.supplier_sync.sync_one(factory, lambda _: changed, app.parse_feed, sid, automatic=True)
        updated = fromstring(c.get(xml_path).data).find('.//offer')
        assert updated.get('id') == offer.get('id')
        assert updated.get('available') == 'false' and updated.findtext('stock_quantity') == '0'
    import epicentr
    import epicentr_pim
    with patch.object(app, 'get_db', side_effect=factory):
        c = client()
        workspace = f'/epicentr?supplier_id={sid}'
        assert c.get(workspace).status_code == 401
        assert c.get(workspace, headers=credentials).status_code == 200
        assert c.post('/epicentr', headers=credentials,
                      data=dict(options, action='enable')).status_code == 303
        with closing(factory()) as conn, conn, conn.cursor() as cur:
            cur.execute('SELECT token FROM autopost_ai.epicentr_feeds WHERE supplier_id=%s', (sid,))
            token = cur.fetchone()[0]
            cur.execute("""UPDATE public.products
                SET attributes=attributes || '{"Країна виробник":"Україна"}'::jsonb
                WHERE supplier_id=%s AND category='17'""", (sid,))
        path = f'/epicentr/feeds/{token}.xml'
        assert c.get(path).status_code == 503
        assert c.get('/epicentr/feeds/' + 'x' * 43 + '.xml').status_code == 404
        def translation(title):
            return [{'title': title, 'languageCode': 'ukr'}]

        dictionary = {
            'categories': [
                {'code': '3343', 'hasChild': False, 'translations': translation('17'),
                 'attributeSets': [{'code': '6406'}]},
                {'code': '9999', 'hasChild': True, 'translations': translation('17'),
                 'attributeSets': [{'code': '6406'}]},
            ],
            'attribute-sets': [
                {'code': '6406', 'translations': translation('Верхній одяг'), 'attributes': [
                    {'code': 'brand', 'translations': translation('Бренд'), 'type': 'select'},
                    {'code': 'country_of_origin', 'translations': translation('Країна-виробник'),
                     'type': 'select'},
                    {'code': '123', 'translations': translation('Color'), 'type': 'select',
                     'isRequired': True},
                ]},
            ],
            'attribute-sets/6406/attributes/brand/options': [
                {'code': 'fixturecode', 'translations': translation('Fixture')},
            ],
            'attribute-sets/6406/attributes/country_of_origin/options': [
                {'code': 'ukr', 'translations': translation('Україна')},
            ],
            'attribute-sets/6406/attributes/123/options': [
                {'code': 'blackcode', 'translations': translation('black')},
            ],
        }
        with patch.dict(os.environ, {'EPICENTR_API_TOKEN': 'fixture'}), patch(
            'epicentr_pim.pages', side_effect=lambda token, path, **filters: dictionary[path],
        ):
            result = epicentr_pim.update_categories(factory)
            assert result[0]['mapped'] == 1
        assert c.get(workspace, headers=credentials).status_code == 200
        model_response = SimpleNamespace(choices=[SimpleNamespace(finish_reason='stop', message=SimpleNamespace(
            refusal=None, content=json.dumps({'title': 'Куртка жіноча ' + 'чорна ' * 30,
                                               'description': '<p>Флісова підкладка &amp; дві кишені</p>'}),
        ))])
        create = AsyncMock(return_value=model_response)
        fake_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        class EpicentrClient:
            async def __aenter__(self):
                return fake_client
            async def __aexit__(self, *exc):
                pass
        with patch('epicentr.AsyncOpenAI', return_value=EpicentrClient()):
            result = epicentr.run_pending(factory)
            assert result == [dict(status='success', enriched=1, failed=0)]
            assert epicentr.run_pending(factory) == []
        assert create.await_count == 1
        response = c.get(path)
        assert response.status_code == 200 and b'<![CDATA[' in response.data
        offer = fromstring(response.data).find('./offers/offer')
        assert offer.get('id').startswith('SAP') and offer.get('available') == 'false'
        assert offer.find('category').get('code') == '3343'
        assert offer.find('attribute_set').get('code') == '6406'
        assert len(offer.findtext('name')) <= 150 and offer.find('name').get('lang') == 'ua'
        assert offer.find("param[@paramcode='123']").get('valuecode') == 'blackcode'
        assert '<p>Флісова підкладка &amp; дві кишені</p>' == offer.findtext('description')
        stock_path = f'/epicentr/feeds/{token}/stock.xml'
        workspace_page = c.get(workspace, headers=credentials).data.decode()
        assert 'Автосинхронізація та публікація ще не реалізовані' not in workspace_page
        assert stock_path in workspace_page
        stock_offer = fromstring(c.get(stock_path).data).find('./offers/offer')
        assert stock_offer.attrib == offer.attrib
        assert [field.tag for field in stock_offer] == ['price', 'availability']
        with closing(factory()) as conn, conn, conn.cursor() as cur:
            cur.execute("""UPDATE public.products SET sale_price=355, available=true, quantity=1
                WHERE supplier_id=%s AND category='17'""", (sid,))
        stock_offer = fromstring(c.get(stock_path).data).find('./offers/offer')
        assert stock_offer.get('id') == offer.get('id')
        assert stock_offer.findtext('price') == '355.00'
        assert stock_offer.findtext('availability') == 'in_stock'
    with patch.object(app, 'get_db', factory):
        verify_prom_multistore(factory, client, credentials)
    verify_olx_screenshot_batch(factory, client, credentials, aid, settings)
    print('OLX screenshot batch passed: 50 analyses, price overrides, atomic queue and deduplicated posts')
    print('Prom multistore integration passed: encrypted tokens, pricing, review, import and stock sync')
    print('Epicentr XML integration passed: category, AI content, attribute codes and availability')
    print('ROZETKA XML integration passed: mapping and stock updates')
    print('Prom XML integration passed: authentication, supplier filtering, product download and stock')
    print('Scheduler integration passed: disabled, bounded execution, overlap guard')
    print('OLX maintenance integration passed: price, deactivate, no reactivation, disabled mode, ambiguous write')
    print('OLX status reconciliation passed: read-only payment/expiry and ambiguous submission recovery')
    print('Publication integration passed: queue, disabled mode, submission, ambiguous response and no duplicate retry')
    print('Supplier sync integration passed: scheduling, rollback, pricing and local content preservation')
    print('OLX OAuth integration passed with mocked upstream and disposable PostgreSQL')
    print('Operations integration passed: authorization, CSRF, pricing, drafts, duplicate prevention, navigation')
    print('AI integration passed: authentication, CSRF, migration, concurrency, cache, quota and usage')


if __name__ == '__main__':
    main()
