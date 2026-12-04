from unittest import TestCase
from unittest.mock import Mock, patch

import store_removal


class StoreRemovalTests(TestCase):
    def test_prom_sets_deleted_for_selected_product_only(self):
        cur = Mock()
        cur.fetchone.return_value = {'prom_api_token': b'encrypted'}
        with patch('prom_store_api.token_for', return_value='token'), patch('prom_store_api.call') as call:
            call.return_value = {'processed_ids': [12], 'errors': {}}
            store_removal.remove_prom(cur, {'account_id': 4, 'item_id': 12})
            call.assert_called_once_with('token', '/products/edit', [{'id': 12, 'status': 'deleted'}])

    def test_olx_checks_identity_then_deactivates_and_deletes(self):
        cur = Mock()
        cur.fetchone.return_value = {'encrypted_tokens': b'encrypted', 'external_user_id': 9,
                                     'external_id': 'autopost-6'}
        row = {'account_id': 4, 'item_id': 6, 'remote_id': '12'}
        with patch('olx_auth.configuration', return_value=(None, None, None, None)), \
                patch('olx_auth.unseal', return_value={'access_token': 'token'}), \
                patch('olx_maintenance.set_enabled') as maintenance, \
                patch('olx_maintenance.read_ad', return_value={'status': 'active'}) as read, \
                patch('olx_api.request_json', return_value={}) as remote:
            store_removal.remove_olx(cur, row)
        url = f'{store_removal.BASE}/12'
        maintenance.assert_called_once_with(cur, 6, False)
        read.assert_called_once_with(url, 'token', '12', 'autopost-6')
        self.assertEqual([call.args[1] for call in remote.call_args_list], ['POST', 'DELETE'])
        self.assertIn("remote_status='deleted'", cur.execute.call_args.args[0])
