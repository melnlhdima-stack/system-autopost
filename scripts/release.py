"""Run an approved, commit-pinned release. Never prints provider response bodies."""
import base64
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

import psycopg2
from psycopg2.extensions import parse_dsn

ROOT = Path(__file__).resolve().parents[1]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_json(url, headers, body=None):
    request = Request(url, data=json.dumps(body).encode() if body is not None else None,
                      headers={'Accept': 'application/json', 'Content-Type': 'application/json', **headers})
    with build_opener(NoRedirect).open(request, timeout=12) as response:
        return json.load(response)


class ReleaseCheckError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise ReleaseCheckError(message)


def migrate(dsn, project_ref):
    params = parse_dsn(dsn)
    host = params.get('host', '')
    user = params.get('user', '')
    require(host == f'db.{project_ref}.supabase.co'
            or (host.endswith('.pooler.supabase.com') and user.endswith('.' + project_ref)),
            'Database DSN does not match the approved project')
    require(not params.get('hostaddr') and not params.get('service'), 'Unexpected database routing parameters')
    with closing(psycopg2.connect(dsn, sslmode='verify-full' if params.get('sslmode') == 'verify-full' else 'require', connect_timeout=10)) as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT EXISTS (
                    SELECT 1 FROM pg_attribute
                    WHERE attrelid = to_regclass('public.products') AND attname = 'supplier_id'
                      AND NOT attisdropped AND NOT attnotnull
                ) AND to_regclass('public.suppliers') IS NOT NULL
                  AND to_regclass('public.publications') IS NOT NULL
                  AND to_regclass('public.olx_accounts') IS NOT NULL
            """)
            require(cur.fetchone()[0], 'Catalog schema is incompatible; no migration applied')
            conn.rollback()
            cur.execute((ROOT / 'migrations/002_ai_analysis_usage.sql').read_text())
        conn.commit()


def verify(url, headers):
    require(request_json(url + '/health', {}).get('status') == 'ok', 'Health check failed')
    require(request_json(url + '/api/database', headers).get('status') == 'connected', 'Database check failed')
    status = request_json(url + '/api/status', headers)
    require(status.get('version') == '1.8' and status.get('statistics', {}).get('database_connected'),
            'Version or catalog statistics check failed')
    usage = request_json(url + '/ai-import/usage', headers)
    require(type(usage.get('attempts')) is int and type(usage.get('limit')) is int, 'AI accounting check failed')


def main():
    stage = 'configuration'
    try:
        sha = os.environ['RELEASE_SHA']
        service_id = os.environ['RENDER_SERVICE_ID']
        project_ref = os.environ['SUPABASE_PROJECT_REF']
        require(re.fullmatch(r'[0-9a-f]{40}', sha), 'A full commit SHA is required')
        require(re.fullmatch(r'srv-[a-z0-9]+', service_id), 'Invalid Render service ID')
        require(re.fullmatch(r'[a-z0-9]{20}', project_ref), 'Invalid Supabase project reference')
        if os.environ['RELEASE_TARGET'] == 'staging':
            production_service = os.environ['PRODUCTION_RENDER_SERVICE_ID']
            production_project = os.environ['PRODUCTION_SUPABASE_PROJECT_REF']
            require(re.fullmatch(r'srv-[a-z0-9]+', production_service)
                    and re.fullmatch(r'[a-z0-9]{20}', production_project)
                    and service_id != production_service and project_ref != production_project,
                    'Staging must use a separate Render service and Supabase project')
        dsn = os.environ['MIGRATION_DATABASE_URL']
        token = os.environ['RENDER_API_KEY']
        username, password = os.environ['SMOKE_USERNAME'], os.environ['SMOKE_PASSWORD']
        require(all((dsn, token, username, password)), 'Release credentials are missing')
        auth = {'Authorization': 'Basic ' + base64.b64encode(f'{username}:{password}'.encode()).decode()}
        render_auth = {'Authorization': 'Bearer ' + token}
        service_api = 'https://api.render.com/v1/services/' + service_id

        stage = 'Render preflight'
        service = request_json(service_api, render_auth)
        require(service.get('autoDeployTrigger') == 'off' or
                (service.get('autoDeployTrigger') is None and service.get('autoDeploy') == 'no'),
                'Set Render Auto-Deploy to Off before using this workflow')
        expected_repo = 'https://github.com/' + os.environ['GITHUB_REPOSITORY'].lower()
        require(service.get('repo', '').rstrip('/').removesuffix('.git').lower() == expected_repo,
                'Render service belongs to a different repository')
        url = service['serviceDetails']['url'].rstrip('/')
        require(re.fullmatch(r'https://[a-z0-9-]+\.onrender\.com', url), 'Unexpected Render service URL')

        stage = 'database migration'
        migrate(dsn, project_ref)
        print('Migration 002 verified and applied.', flush=True)
        stage = 'Render deploy'
        deploy = request_json(service_api + '/deploys', render_auth, {'commitId': sha})
        deploy_id = deploy.get('id', '')
        require(re.fullmatch(r'dep-[a-z0-9]+', deploy_id), 'Missing Render deploy identifier')
        print(f'Render deploy {deploy_id}', flush=True)
        for _ in range(80):
            deploy = request_json(f'{service_api}/deploys/{deploy_id}', render_auth)
            status = deploy.get('status')
            if status == 'live':
                break
            require(status in {'created', 'queued', 'build_in_progress', 'pre_deploy_in_progress',
                               'update_in_progress'}, 'Render marked the deploy unsuccessful')
            time.sleep(12)
        else:
            raise RuntimeError('Timed out waiting for Render')
        require(deploy.get('commit', {}).get('id') == sha, 'Render reported a different commit')

        stage = 'read-only smoke checks'
        for attempt in range(4):
            try:
                verify(url, auth)
                break
            except (HTTPError, OSError, RuntimeError):
                if attempt == 3:
                    raise
                time.sleep(5)
        print('Health, database, version, catalog and AI accounting checks passed.')
        return 0
    except Exception as error:
        print(f'Release failed at {stage} ({type(error).__name__}).', file=sys.stderr)
        if isinstance(error, ReleaseCheckError):
            print(str(error), file=sys.stderr)
        if isinstance(error, HTTPError):
            print(f'HTTP status {error.code}.', file=sys.stderr)
        # Suppress gateway bodies, database errors and configuration values.
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
