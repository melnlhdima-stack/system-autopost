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
        'RENDER_API_KEY': 'fixture-only', 'MIGRATION_DATABASE_URL': 'fixture-only',
        'SMOKE_USERNAME': 'fixture-only', 'SMOKE_PASSWORD': 'fixture-only',
        'GITHUB_REPOSITORY': 'example/system-autopost',
    }
    service = {'autoDeployTrigger': 'off', 'repo': 'https://github.com/example/system-autopost',
               'serviceDetails': {'url': 'https://fixture.onrender.com'}}

    @patch.object(release, 'migrate')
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

    @patch.object(release, 'migrate')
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
        migrate.assert_called_once_with('fixture-only', 'b' * 20, True)
        self.assertTrue(form.call_args.args[0].endswith('/ai-import'))
        self.assertEqual(request.call_args_list[1].args[2], {'commitId': 'a' * 40})
        self.assertTrue(all(len(call.args) == 2 for call in request.call_args_list[2:]))

    @patch.object(release, 'migrate')
    @patch.object(release, 'request_json')
    def test_staging_cannot_use_production_project(self, request, migrate):
        with patch.dict(os.environ, {**self.configuration, 'SUPABASE_PROJECT_REF': 'c' * 20}):
            self.assertEqual(release.main(), 1)
        request.assert_not_called()
        migrate.assert_not_called()

    @patch.object(release, 'migrate')
    @patch.object(release, 'request_json')
    def test_autodeploy_blocks_before_migration(self, request, migrate):
        request.return_value = {**self.service, 'autoDeployTrigger': 'commit'}
        with patch.dict(os.environ, self.configuration):
            self.assertEqual(release.main(), 1)
        migrate.assert_not_called()


if __name__ == '__main__':
    unittest.main()
