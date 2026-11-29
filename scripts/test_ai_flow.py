"""Integration test using only a disposable PostgreSQL server on loopback."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import io
import os
from pathlib import Path
import sys
from threading import Event
from unittest.mock import patch

from PIL import Image
import psycopg2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.update(ADMIN_USERNAME='test', ADMIN_PASSWORD='test', SECRET_KEY='test',
                  OPENAI_API_KEY='fixture', OPENAI_MODEL='gpt-6-luna', AI_DAILY_LIMIT='2')
import app


def main():
    db = dict(host='127.0.0.1', port=int(os.environ['AI_TEST_PORT']),
              dbname='autopost_ci', user='postgres', password='test-only', connect_timeout=5)
    with closing(psycopg2.connect(**db)) as conn, conn.cursor() as cur:
        cur.execute('CREATE ROLE anon; CREATE ROLE authenticated')
        cursor_sql = (ROOT / 'migrations/002_ai_analysis_usage.sql').read_text()
        cur.execute(cursor_sql)
        cur.execute(cursor_sql)
        cur.execute("SELECT has_schema_privilege('anon', 'autopost_ai', 'USAGE')")
        assert cur.fetchone() == (False,)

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
    print('AI integration passed: authentication, CSRF, migration, concurrency, cache, quota and usage')


if __name__ == '__main__':
    main()
