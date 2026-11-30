from contextlib import redirect_stderr
import io
import os
import unittest
from unittest.mock import patch

from scripts import release


class ReleaseTests(unittest.TestCase):
    configuration = {
        'RELEASE_SHA': 'a' * 40, 'RELEASE_TARGET': 'staging',
        'RENDER_SERVICE_ID': 'srv-test', 'SUPABASE_PROJECT_REF': 'b' * 20,
        'PRODUCTION_RENDER_SERVICE_ID': 'srv-production', 'PRODUCTION_SUPABASE_PROJECT_REF': 'c' * 20,
        'RENDER_API_KEY': 'fixture-only',
        'DB_HOST': 'aws-1-eu-central-1.pooler.supabase.com', 'DB_PORT': '5432',
        'DB_NAME': 'postgres', 'DB_USER': 'postgres.' + 'b' * 20,
        'DB_PASSWORD': r" raw@#/%:+?='\ password " ,
        'SMOKE_USERNAME': 'fixture-only', 'SMOKE_PASSWORD': 'fixture-only',
        'GITHUB_REPOSITORY': 'example/system-autopost',
    }
    service = {'autoDeployTrigger': 'off', 'repo': 'https://github.com/example/system-autopost',
               'serviceDetails': {'url': 'https://fixture.onrender.com'}}

    @patch.object(release.socket, 'getaddrinfo')
    def test_ipv6_failure_and_auth_diagnostics_hide_secrets(self, dns):
        dns.return_value = [(release.socket.AF_INET6,)]
        host = 'db.example.supabase.co'
        secret = 'fixture-private'
        ipv6 = release.connection_error(OSError('network is unreachable ' + secret),
                                        host, '5432', 'direct', 'require')
        auth = release.connection_error(OSError('password authentication failed ' + secret),
                                        host, '5432', 'session pooler', 'require')
        self.assertIn('IPv6', str(ipv6))
        self.assertIn('Authentication', str(auth))
        for result in (ipv6, auth):
            self.assertNotIn(secret, str(result))
            self.assertNotIn(host, str(result))

    @patch.object(release, 'apply_migrations')
    @patch.object(release.psycopg2, 'connect')
    def test_staging_passes_raw_password_as_keyword_argument(self, connect, apply):
        from psycopg2.extensions import make_dsn
        ref = 'b' * 20
        params = {key: self.configuration[name] for name, key in release.STAGING_DB_FIELDS.items()}
        release.migrate_database(params, ref, staging=True)
        self.assertEqual(connect.call_args.args, ())
        self.assertEqual(connect.call_args.kwargs['password'], params['password'])
        self.assertEqual(release.parse_dsn(make_dsn(**connect.call_args.kwargs))['password'], params['password'])
        self.assertEqual(connect.call_args.kwargs['sslmode'], 'require')
        apply.assert_called_once_with(connect.return_value, True)

    @patch.object(release.psycopg2, 'connect')
    def test_staging_rejects_wrong_project_with_separate_fields(self, connect):
        params = {key: self.configuration[name] for name, key in release.STAGING_DB_FIELDS.items()}
        params['user'] = 'postgres.' + 'c' * 20
        with self.assertRaisesRegex(release.ReleaseCheckError, 'does not match'):
            release.migrate_database(params, 'b' * 20, staging=True)
        connect.assert_not_called()

    @patch.object(release, 'apply_migrations')
    @patch.object(release.psycopg2, 'connect')
    def test_session_pooler_parses_documented_format(self, connect, apply):
        ref = 'b' * 20
        dsn = (f'postgresql://postgres.{ref}:synthetic%40p%23%2F%25%3A%2B%3F'
               '@aws-1-eu-central-1.pooler.supabase.com:5432/postgres?sslmode=require')
        self.assertEqual(release.parse_dsn(dsn)['password'], 'synthetic@p#/%:+?')
        release.migrate(dsn, ref, True)
        connect.assert_called_once_with(dsn, host='aws-1-eu-central-1.pooler.supabase.com',
                                        sslmode='require', connect_timeout=10, gssencmode='disable')
        apply.assert_called_once_with(connect.return_value, True)

    @patch.object(release.psycopg2, 'connect')
    def test_raw_password_delimiters_fail_before_connect_without_leaking(self, connect):
        ref = 'b' * 20
        for password in ('synthetic@password', 'synthetic#password'):
            with self.assertRaisesRegex(release.ReleaseCheckError, 'unescaped delimiter') as failure:
                release.migrate(
                    f'postgresql://postgres.{ref}:{password}@aws-1-eu-central-1.pooler.supabase.com:5432/postgres',
                    ref, True,
                )
            self.assertNotIn(password, str(failure.exception))
        connect.assert_not_called()

    @patch.object(release.psycopg2, 'connect')
    def test_wrong_missing_and_spoofed_pooler_refs_fail_closed(self, connect):
        ref, other = 'b' * 20, 'c' * 20
        for host, user, reason in (
            ('aws-0-us-east-1.pooler.supabase.com', f'postgres.{other}', 'does not match'),
            ('aws-0-us-east-1.pooler.supabase.com', 'postgres', 'must end with'),
            ('aws-0-us-east-1.pooler.supabase.com.evil.example', f'postgres.{ref}', 'Unrecognized'),
            (f'db.{other}.supabase.co', 'postgres', 'does not match'),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(release.ReleaseCheckError, reason):
                release.migrate(f'postgresql://{user}:synthetic@{host}:5432/postgres', ref, True)
        connect.assert_not_called()

    @patch.object(release.psycopg2, 'connect')
    def test_rejects_transaction_pooler_before_connection(self, connect):
        ref = 'b' * 20
        dsn = f'postgresql://postgres.{ref}:fixture@aws-0-test.pooler.supabase.com:6543/postgres'
        with self.assertRaisesRegex(release.ReleaseCheckError, 'port 5432'):
            release.migrate(dsn, ref, True)
        connect.assert_not_called()

    @patch.object(release, 'migrate_database')
    @patch.object(release, 'request_json')
    def test_reports_all_empty_fields_before_provider_calls(self, request, migrate):
        config = {**self.configuration, 'RENDER_SERVICE_ID': ' ', 'SMOKE_PASSWORD': ''}
        output = io.StringIO()
        with patch.dict(os.environ, config), redirect_stderr(output):
            self.assertEqual(release.main(), 1)
        self.assertIn('RENDER_SERVICE_ID, SMOKE_PASSWORD', output.getvalue())
        self.assertNotIn('fixture-only', output.getvalue())
        request.assert_not_called()
        migrate.assert_not_called()

    @patch.object(release, 'migrate_database')
    @patch.object(release, 'request_json')
    @patch.object(release, 'request')
    def test_release_uses_expected_commit_and_read_only_checks(self, form, request, migrate):
        form.return_value.__enter__.return_value.read.return_value = (
            b'<form id="screenshot-form"><input name="csrf"></form><form id="ai-draft"></form>'
        )
        request.side_effect = [
            self.service, {'id': 'dep-test'}, {'status': 'live', 'commit': {'id': 'a' * 40}},
            {'status': 'ok'}, {'status': 'connected'},
            {'version': '1.8', 'statistics': {'database_connected': True}},
            {'attempts': 0, 'limit': 20},
        ]
        with patch.dict(os.environ, self.configuration):
            self.assertEqual(release.main(), 0)
        migrate.assert_called_once_with({
            parameter: self.configuration[name] for name, parameter in release.STAGING_DB_FIELDS.items()
        }, 'b' * 20, staging=True)
        self.assertTrue(form.call_args.args[0].endswith('/ai-import'))
        self.assertEqual(request.call_args_list[1].args[2], {'commitId': 'a' * 40})
        self.assertTrue(all(len(call.args) == 2 for call in request.call_args_list[2:]))

    @patch.object(release, 'migrate_database')
    @patch.object(release, 'request_json')
    def test_staging_cannot_use_production_project(self, request, migrate):
        with patch.dict(os.environ, {**self.configuration, 'SUPABASE_PROJECT_REF': 'c' * 20}):
            self.assertEqual(release.main(), 1)
        request.assert_not_called()
        migrate.assert_not_called()

    @patch.object(release, 'migrate_database')
    @patch.object(release, 'request_json')
    def test_autodeploy_blocks_before_migration(self, request, migrate):
        request.return_value = {**self.service, 'autoDeployTrigger': 'commit'}
        with patch.dict(os.environ, self.configuration):
            self.assertEqual(release.main(), 1)
        migrate.assert_not_called()


if __name__ == '__main__':
    unittest.main()
