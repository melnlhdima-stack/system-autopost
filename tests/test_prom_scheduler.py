import os
import unittest
from unittest.mock import patch

from scripts import provision_prom_cron as setup


class PromSchedulerSetupTests(unittest.TestCase):
    @patch.dict(os.environ, {'PRODUCTION_RENDER_SERVICE_ID': 'srv-prod', 'RENDER_API_KEY': 'test'})
    @patch.object(setup, 'request_json')
    def test_copies_only_scheduler_keys_and_disables_olx(self, request):
        request.side_effect = [
            {'id': 'srv-prod', 'type': 'web_service', 'repo': setup.REPO, 'branch': 'main',
             'ownerId': 'tea-test', 'serviceDetails': {'region': 'ohio'}},
            [],
            [{'envVar': {'key': key, 'value': 'test'}} for key in setup.KEYS | {'ADMIN_PASSWORD'}],
            {'service': {'id': 'crn-test'}},
        ]
        setup.main()
        payload = request.call_args.args[2]
        environment = {row['key']: row['value'] for row in payload['envVars']}
        self.assertEqual(environment, {**dict.fromkeys(setup.KEYS, 'test'), **setup.FLAGS})
        self.assertEqual(payload['serviceDetails']['schedule'], '*/15 * * * *')
        self.assertEqual(payload['serviceDetails']['envSpecificDetails']['startCommand'], 'python scheduler.py')
