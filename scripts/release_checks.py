"""Encrypted release backup and staging-only catalog smoke test."""
from contextlib import closing
import hashlib
from http.cookiejar import CookieJar
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener


def backup_database(params, destination, passphrase):
    if len(passphrase) < 32 or '\n' in passphrase or '\r' in passphrase:
        raise ValueError('Backup passphrase must be a single line of at least 32 characters')
    dbenv = {**os.environ, 'PGHOST': params['host'], 'PGPORT': params['port'],
             'PGDATABASE': params['dbname'], 'PGUSER': params['user'],
             'PGPASSWORD': params['password'], 'PGSSLMODE': 'require',
             'PGCONNECT_TIMEOUT': '10', 'PGGSSENCMODE': 'disable'}
    container = ['docker', 'run', '--rm', '--network', 'host']
    for name in ('PGHOST', 'PGPORT', 'PGDATABASE', 'PGUSER', 'PGPASSWORD', 'PGSSLMODE',
                 'PGCONNECT_TIMEOUT', 'PGGSSENCMODE'):
        container += ['--env', name]
    with tempfile.TemporaryFile() as dump:
        subprocess.run(
            container + ['postgres:18', 'pg_dump', '--format=custom', '--schema=public', '--schema=autopost_ai'],
            env=dbenv, stdout=dump, stderr=subprocess.DEVNULL, check=True, timeout=360,
        )
        dump.seek(0)
        listing = subprocess.run(
            ['docker', 'run', '--rm', '-i', 'postgres:18', 'pg_restore', '--list'],
            stdin=dump, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=60,
        )
        if not re.search(rb'TABLE DATA public products\s', listing.stdout):
            raise ValueError('Backup does not contain the catalog data section')
        dump.seek(0)
        with tempfile.TemporaryDirectory() as keyring:
            # Pass the secret via stdin and the dump via a separate inherited descriptor.
            subprocess.run(
                ['gpg', '--homedir', keyring, '--batch', '--pinentry-mode', 'loopback',
                 '--passphrase-fd', '0', '--cipher-algo', 'AES256', '--s2k-digest-algo', 'SHA512',
                 '--output', str(destination), '--symmetric', f'/proc/self/fd/{dump.fileno()}'],
                input=passphrase.encode() + b'\n', pass_fds=(dump.fileno(),),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=120,
            )
    if not destination.is_file() or destination.stat().st_size == 0:
        raise ValueError('Encrypted backup is missing')


def catalog_smoke(url, headers, no_redirect):
    """Create one clearly marked staging record, edit it, and retain it for inspection."""
    opener = build_opener(no_redirect, HTTPCookieProcessor(CookieJar()))

    def read(path):
        with opener.open(Request(url + path, headers=headers), timeout=15) as response:
            return response.read(512 * 1024)

    def submit(path, fields):
        html = read(path)
        token = re.search(rb'name="csrf" value="([0-9a-f]{64})"', html)
        if not token:
            raise ValueError('Staging catalog form has no CSRF token')
        data = urlencode({**fields, 'csrf': token[1].decode()}).encode()
        try:
            with opener.open(Request(url + path, data=data, headers=headers), timeout=20):
                raise ValueError('Staging catalog form did not redirect after saving')
        except HTTPError as error:
            with closing(error):
                location = error.headers.get('Location', '')
                if error.code not in (302, 303) or not re.fullmatch(r'/products/[1-9][0-9]*', location):
                    raise ValueError('Staging catalog save did not return a product page') from None
                return location

    run = os.getenv('GITHUB_RUN_ID', '')
    if not run.isdecimal():
        run = secrets.token_hex(6)
    sku = f'STAGING-SMOKE-{run}'
    title = f'{sku} - created'
    updated = f'{sku} - edited'
    fields = {'title': title, 'sku': sku, 'purchase_price': '1.00', 'sale_price': '2.00',
              'quantity': '1', 'available': 'yes'}
    existing = re.search(rb'href="(/products/[1-9][0-9]*)">[^<]*' + sku.encode(), read('/products?q=' + sku))
    location = existing[1].decode() if existing else submit('/products/new', fields)
    if not existing and title.encode() not in read(location):
        raise ValueError('Staging catalog did not persist the new item')
    if submit(location + '/edit', {**fields, 'title': updated, 'sale_price': '3.25'}) != location:
        raise ValueError('Staging edit changed the product identity')
    detail = read(location)
    if updated.encode() not in detail or b'3.25' not in detail:
        raise ValueError('Staging catalog did not persist the edit')
    if updated.encode() not in read('/products?q=' + sku):
        raise ValueError('Staging catalog did not list the edited product')
    print(f'Staging catalog create/edit verified: {location}; fixture retained.', flush=True)


def backup_checksum(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()
