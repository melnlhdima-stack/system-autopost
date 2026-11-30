"""Set up the production Prom scheduler without printing environment values."""
import os
import re
import sys
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit

if __package__:
    from .release import ReleaseCheckError, request_json, require
else:
    from release import ReleaseCheckError, request_json, require

API = 'https://api.render.com/v1'
REPO = 'https://github.com/melnlhdima-stack/system-autopost'
NAME = 'system-autopost-prom-scheduler'
KEYS = {'DB_HOST', 'DB_PORT', 'DB_NAME', 'DB_USER', 'DB_PASSWORD', 'OPENAI_API_KEY'}
FLAGS = {
    'AUTOPOST_SCHEDULER_ENABLED': '1',
    'SUPPLIER_AUTO_SYNC_ENABLED': '1',
    'SUPPLIER_AUTO_SYNC_PROM_ONLY': '1',
    'PROM_FEED_AI_ENABLED': '1',
    'OLX_PUBLISH_ENABLED': '0',
    'OLX_MAINTENANCE_ENABLED': '0',
    'OLX_STATUS_SYNC_ENABLED': '0',
}


def main():
    production = os.environ['PRODUCTION_RENDER_SERVICE_ID'].strip()
    key = (os.getenv('RENDER_CRON_SETUP_API_KEY') or os.environ['RENDER_API_KEY']).strip()
    require(re.fullmatch(r'srv-[a-z0-9]+', production) and key, 'Missing production Render configuration.')
    auth = {'Authorization': 'Bearer ' + key}
    source = request_json(f'{API}/services/{production}', auth)
    require(source.get('id') == production and source.get('type') == 'web_service'
            and source.get('repo', '').removesuffix('.git') == REPO and source.get('branch') == 'main',
            'Production Render service does not match the expected repository and branch.')
    owner = source.get('ownerId', '')
    region = source.get('serviceDetails', {}).get('region')
    require(re.fullmatch(r'(tea|usr)-[a-z0-9]+', owner) and region, 'Render workspace or region is unavailable.')

    query = urlencode({'ownerId': owner, 'name': NAME, 'limit': 20})
    for item in request_json(f'{API}/services?{query}', auth):
        existing = item.get('service', {})
        if existing.get('name') == NAME:
            require(existing.get('type') == 'cron_job' and existing.get('repo', '').removesuffix('.git') == REPO,
                    'An unrelated Render resource has the scheduler name.')
            print(f"Scheduler already exists: {existing['id']}.")
            return

    values = {}
    cursor = ''
    for _ in range(20):
        query = urlencode({'limit': 100, **({'cursor': cursor} if cursor else {})})
        page = request_json(f'{API}/services/{production}/env-vars?{query}', auth)
        for item in page:
            variable = item.get('envVar', {})
            if variable.get('key') in KEYS and variable.get('value'):
                values[variable['key']] = variable['value']
        if KEYS <= values.keys() or not page:
            break
        next_cursor = page[-1].get('cursor')
        if not next_cursor or next_cursor == cursor:
            break
        cursor = next_cursor
    missing = KEYS - values.keys()
    require(not missing, 'Missing Render service variables: ' + ', '.join(sorted(missing)))

    result = request_json(f'{API}/services', auth, {
        'ownerId': owner, 'name': NAME, 'type': 'cron_job', 'repo': REPO, 'branch': 'main',
        'autoDeployTrigger': 'off',
        'envVars': [{'key': name, 'value': value} for name, value in sorted((values | FLAGS).items())],
        'serviceDetails': {
            'runtime': 'python', 'region': region, 'plan': '0.5c-512mb', 'schedule': '*/15 * * * *',
            'envSpecificDetails': {
                'buildCommand': 'python -m pip install -r requirements.txt',
                'startCommand': 'python scheduler.py',
            },
        },
    })
    cron_id = (result.get('service') or result).get('id', '')
    require(re.fullmatch(r'crn-[a-z0-9]+', cron_id), 'Render did not return the cron identifier.')
    print(f'Created {NAME}: {cron_id}. Scheduled every 15 minutes.')


if __name__ == '__main__':
    try:
        main()
    except HTTPError as exc:
        path = urlsplit(exc.url).path
        if path.endswith('/env-vars'):
            operation = 'read production service environment variables'
        elif path.endswith('/services'):
            operation = 'list or create workspace services'
        else:
            operation = 'read production service'
        print(f'Render could not {operation}: HTTP {exc.code}.', file=sys.stderr)
        raise SystemExit(1)
    except (KeyError, OSError, RuntimeError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, ReleaseCheckError) else type(exc).__name__
        print(f'Render scheduler setup failed: {reason}', file=sys.stderr)
        raise SystemExit(1)
