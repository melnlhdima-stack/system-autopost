"""Run an approved, commit-pinned release. Never prints provider response bodies."""
import base64
from contextlib import closing
import json
import os
from pathlib import Path
import re
import socket
import sys
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

import psycopg2
if __package__:
    from .release_checks import backup_checksum, backup_database, catalog_smoke
else:
    from release_checks import backup_checksum, backup_database, catalog_smoke

ROOT = Path(__file__).resolve().parents[1]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(url, headers, body=None):
    message = Request(url, data=json.dumps(body).encode() if body is not None else None,
                      headers={'Content-Type': 'application/json', **headers})
    return build_opener(NoRedirect).open(message, timeout=12)


def request_json(url, headers, body=None):
    with request(url, {'Accept': 'application/json', **headers}, body) as response:
        return json.load(response)


class ReleaseCheckError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise ReleaseCheckError(message)


CATALOG_COLUMNS = {
    'products': ('id', 'supplier_id', 'external_id', 'title', 'sku', 'category', 'brand',
                 'description', 'purchase_price', 'sale_price', 'currency', 'quantity',
                 'available', 'images', 'attributes', 'source_url', 'updated_at'),
    'suppliers': ('id', 'name', 'feed_url', 'source_type', 'active', 'sync_interval',
                  'markup_percent', 'markup_fixed', 'markup_type', 'auto_sync', 'notes',
                  'last_sync_at', 'updated_at'),
    'publications': ('product_id', 'status'),
    'olx_accounts': ('id',),
}


def check_catalog(cur, staging):
    cur.execute("""
        SELECT c.relname, a.attname, a.attnotnull, a.atttypid::regtype::text
        FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid
        WHERE n.nspname = 'public' AND c.relname = ANY(%s)
          AND c.relkind IN ('r', 'p') AND a.attnum > 0 AND NOT a.attisdropped
    """, (list(CATALOG_COLUMNS),))
    columns = {(table, column): (required, type_name) for table, column, required, type_name in cur}
    for table, names in CATALOG_COLUMNS.items():
        for name in names:
            require((table, name) in columns, f'Missing catalog column: {table}.{name}')
    for name, expected in {
        'images': 'jsonb', 'attributes': 'jsonb', 'purchase_price': 'numeric',
        'sale_price': 'numeric', 'quantity': 'integer', 'available': 'boolean',
    }.items():
        required, type_name = columns['products', name]
        require(type_name == expected, f'Incompatible type: products.{name}')
        if name not in ('images', 'attributes'):
            require(not required, f'Column must allow NULL for AI drafts: products.{name}')
    if not staging:
        require(not columns['products', 'supplier_id'][0], 'Production supplier_id must already allow NULL')


def apply_migrations(conn, staging):
    with conn.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout = '10s'")
        check_catalog(cur, staging)
    conn.rollback()
    filenames = ['002_ai_analysis_usage.sql', '003_olx_connections.sql', '004_olx_publish_jobs.sql', '005_olx_maintenance.sql', '006_prom_ai_enrichment.sql', '007_prom_supplier_feeds.sql', '008_prom_feed_prices.sql', '009_prom_photo_frames.sql', '010_rozetka_feeds.sql', '011_rozetka_category_directory.sql', '012_epicentr_feeds.sql', '013_prom_multistore.sql', '014_prom_sales_agent.sql', '015_prom_sales_tools.sql', '016_marketplace_sales_agents.sql', '017_marketplace_import_pricing.sql', '018_prom_bulk_discounts.sql', '019_telegram_posts.sql', '020_store_removals.sql', '021_prom_catalog_removals.sql', '022_prom_catalog_scan_retry.sql', '023_prom_feed_categories.sql', '024_prom_feed_priority.sql', '025_prom_store_feed_links.sql', '026_prom_combined_feeds.sql', '027_prom_combined_feed_settings.sql', '028_prom_combined_feed_source_limit.sql', '029_prom_photo_frame_colors.sql', '030_prom_combined_stock.sql', '031_telegram_olx_product_context.sql', '032_telegram_olx_batch_context.sql']
    if staging:
        filenames.insert(0, '001_manual_catalog_products.sql')
    for filename in filenames:
        with conn.cursor() as cur:
            cur.execute((ROOT / 'migrations' / filename).read_text())
        conn.commit()
        print(f'Migration {filename} verified and applied.', flush=True)


def connection_error(error, host, port, route, tls):
    # Inspect libpq diagnostics locally. Never emit them, since they can contain routing data.
    message = str(error).lower()
    if any(term in message for term in (
        'password authentication failed', 'tenant or user not found', 'role does not exist',
        'no password supplied', 'client login', 'sasl authentication',
    )):
        reason = 'Authentication or pooler tenant rejected. Check the copied username and encoded password.'
    elif any(term in message for term in ('certificate', 'ssl', 'tls')):
        reason = 'TLS negotiation or certificate verification failed. Check the SSL mode and CA file.'
    elif 'could not translate host name' in message or 'name or service not known' in message:
        reason = 'The endpoint did not resolve in GitHub Actions. Copy the host from Supabase Connect.'
    elif 'database' in message and 'does not exist' in message:
        reason = 'The database name was rejected. Check the database path from Supabase Connect.'
    elif any(term in message for term in ('timeout', 'unreachable', 'refused', 'no route', 'timed out')):
        try:
            families = {entry[0] for entry in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
        except OSError:
            families = set()
        if families == {socket.AF_INET6}:
            reason = 'The endpoint resolves only to IPv6 and the connection failed. Use the IPv4 Session pooler.'
        elif not families:
            reason = 'DNS resolution failed while checking the endpoint.'
        else:
            reason = 'The database endpoint was not reachable. Check Network Restrictions and the Session pooler.'
    else:
        reason = 'The database connection failed. Check the Session pooler URI, credentials and Network Restrictions.'
    return ReleaseCheckError(f'Supabase connection ({route}, port {port}, sslmode={tls}): {reason}')


def database_route(params, project_ref):
    require(not params.get('hostaddr') and not params.get('service'), 'Unexpected database routing parameters')
    host = params.get('host', '').lower().removesuffix('.')
    direct = re.fullmatch(r'db\.([a-z0-9]{20})\.supabase\.co', host)
    if direct:
        require(direct[1] == project_ref, 'Direct database host project ref does not match SUPABASE_PROJECT_REF')
        return host, 'direct'
    if re.fullmatch(r'[a-z0-9-]+\.pooler\.supabase\.com', host):
        role, separator, tenant = params.get('user', '').rpartition('.')
        require(role and separator and re.fullmatch(r'[a-z0-9]{20}', tenant),
                'Session pooler username must end with .PROJECT_REF (for example postgres.PROJECT_REF)')
        require(tenant == project_ref,
                'Session pooler username project ref does not match SUPABASE_PROJECT_REF')
        return host, 'session pooler'
    require(host, 'Database URI has no explicit host. Copy the Session pooler URI from Supabase Connect.')
    require(',' not in host, 'Database URI must use one approved Supabase host.')
    raise ReleaseCheckError('Unrecognized Supabase host after parsing. Check the copied Session pooler host and that the password is URL-encoded.')


DB_FIELDS = {
    'DB_HOST': 'host',
    'DB_PORT': 'port',
    'DB_NAME': 'dbname',
    'DB_USER': 'user',
    'DB_PASSWORD': 'password',
}


def connection_options(params, project_ref):
    require(not os.getenv('PGHOSTADDR') and not os.getenv('PGSERVICE'), 'Unexpected libpq routing environment')
    host, route = database_route(params, project_ref)
    port = params.get('port') or '5432'
    require(port == '5432', 'Use Supabase Direct or Session pooler on port 5432 for migrations')
    tls = params.get('sslmode', 'require')
    require(tls in ('require', 'verify-ca', 'verify-full'), 'The database URI must require TLS')
    return (params | dict(host=host, sslmode=tls, connect_timeout=10, gssencmode='disable')), route


def migrate_database(params, project_ref, staging):
    options, route = connection_options(params, project_ref)
    print(f'Supabase route: {route}; port 5432; sslmode={options["sslmode"]}.', flush=True)
    try:
        conn = psycopg2.connect(**options)
    except psycopg2.OperationalError as error:
        raise connection_error(error, options['host'], '5432', route, options['sslmode']) from None
    with closing(conn):
        apply_migrations(conn, staging)


def verify(url, headers):
    require(request_json(url + '/health', {}).get('status') == 'ok', 'Health check failed')
    require(request_json(url + '/api/database', headers).get('status') == 'connected', 'Database check failed')
    status = request_json(url + '/api/status', headers)
    require(status.get('version') == '2.3' and status.get('statistics', {}).get('database_connected'),
            'Version or catalog statistics check failed')
    usage = request_json(url + '/ai-import/usage', headers)
    require(type(usage.get('attempts')) is int and type(usage.get('limit')) is int, 'AI accounting check failed')
    with request(url + '/ai-import', headers) as response:
        html = response.read(128 * 1024)
    require(b'id="screenshot-form"' in html and b'id="ai-draft"' in html
            and b'name="csrf"' in html, 'AI import form is unavailable')
    for section in ('accounts', 'pricing', 'publications', 'sync', 'queue'):
        with request(url + '/operations/' + section, headers) as response:
            body = response.read(512 * 1024)
        require(b'name="csrf"' in body or 'Записи'.encode('utf-8') in body, 'Operations page unavailable: ' + section)


def main(backup_only=False):
    stage = 'configuration'
    try:
        target = os.environ['RELEASE_TARGET']
        require(target in ('staging', 'production'), 'Unknown release target')
        staging = target == 'staging'
        require(not backup_only or not staging, 'Backups in this workflow are production-only')
        if not staging:
            require(os.environ.get('GITHUB_REF') == 'refs/heads/main', 'Production release requires main')
        required = (
            'RELEASE_SHA', 'RENDER_SERVICE_ID', 'SUPABASE_PROJECT_REF',
            'RENDER_API_KEY', 'SMOKE_USERNAME', 'SMOKE_PASSWORD',
        )
        required += ('PRODUCTION_RENDER_SERVICE_ID', 'PRODUCTION_SUPABASE_PROJECT_REF', *DB_FIELDS)
        if backup_only:
            required += ('PRODUCTION_BACKUP_PASSPHRASE',)
        if not staging:
            required += ('RUNNER_TEMP', 'GITHUB_RUN_ID', 'GITHUB_RUN_ATTEMPT')
        missing = [name for name in required if not os.getenv(name, '').strip()]
        require(not missing, 'Missing GitHub Actions configuration: ' + ', '.join(missing))
        sha = os.environ['RELEASE_SHA'].strip()
        service_id = os.environ['RENDER_SERVICE_ID'].strip()
        project_ref = os.environ['SUPABASE_PROJECT_REF'].strip()
        require(re.fullmatch(r'[0-9a-f]{40}', sha), 'A full commit SHA is required')
        require(re.fullmatch(r'srv-[a-z0-9]+', service_id), 'Invalid Render service ID')
        require(re.fullmatch(r'[a-z0-9]{20}', project_ref), 'Invalid Supabase project reference')
        production_service = os.environ['PRODUCTION_RENDER_SERVICE_ID'].strip()
        production_project = os.environ['PRODUCTION_SUPABASE_PROJECT_REF'].strip()
        require(re.fullmatch(r'srv-[a-z0-9]+', production_service)
                and re.fullmatch(r'[a-z0-9]{20}', production_project), 'Invalid production target references')
        if staging:
            require(service_id != production_service and project_ref != production_project,
                    'Staging must use a separate Render service and Supabase project')
        else:
            require(service_id == production_service and project_ref == production_project,
                    'Production targets must match the approved repository references')
        params = {
            parameter: os.environ[name] if name == 'DB_PASSWORD' else os.environ[name].strip()
            for name, parameter in DB_FIELDS.items()
        }
        token = os.environ['RENDER_API_KEY']
        username, password = os.environ['SMOKE_USERNAME'], os.environ['SMOKE_PASSWORD']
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

        if not staging:
            stage = 'production backup'
            run = os.environ['GITHUB_RUN_ID']
            attempt = os.environ['GITHUB_RUN_ATTEMPT']
            require(run.isdecimal() and attempt.isdecimal(), 'Invalid backup run identifier')
            path = Path(os.environ['RUNNER_TEMP']) / f'autopost-production-{run}-{attempt}.dump.gpg'
            marker = path.with_suffix('.sha256')
            prefix = f'{sha}:{project_ref}:{service_id}:'
            if backup_only:
                options, _ = connection_options(params, project_ref)
                backup_database(options, path, os.environ['PRODUCTION_BACKUP_PASSPHRASE'])
                marker.write_text(prefix + backup_checksum(path))
                print('Encrypted production catalog backup created and archive listing verified.')
                return 0
            require(path.is_file() and marker.is_file()
                    and marker.read_text() == prefix + backup_checksum(path),
                    'A verified backup for this production run is required')
        stage = 'database migration'
        migrate_database(params, project_ref, staging=staging)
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
        print('Health, database, version, catalog, AI accounting and import form checks passed.')
        if staging:
            stage = 'staging OLX read check'
            olx_status = request_json(url + '/operations/olx/check', auth).get('status')
            require(olx_status in {'ok', 'oauth_disabled', 'authorization_required'}, 'OLX read check failed')
            print('Staging OLX read check: ' + olx_status)
            stage = 'staging catalog write checks'
            catalog_smoke(url, auth, NoRedirect())
        return 0
    except Exception as error:
        print(f'Release failed at {stage} ({type(error).__name__}).', file=sys.stderr)
        if isinstance(error, ReleaseCheckError):
            print(str(error), file=sys.stderr)
        if isinstance(error, psycopg2.Error) and re.fullmatch(r'[0-9A-Z]{5}', error.pgcode or ''):
            print(f'PostgreSQL SQLSTATE: {error.pgcode}.', file=sys.stderr)
        if isinstance(error, HTTPError):
            print(f'HTTP status {error.code}.', file=sys.stderr)
        # Suppress gateway bodies, database errors and configuration values.
        return 1


if __name__ == '__main__':
    raise SystemExit(main(backup_only=sys.argv[1:] == ['--backup-only']))
