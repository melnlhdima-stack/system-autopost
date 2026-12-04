from unittest import TestCase
from unittest.mock import Mock, patch

import prom_catalog_removal as removal


class PromCatalogRemovalTests(TestCase):
    @patch('prom_store_api.call')
    def test_catalog_scan_counts_undeleted_products_and_advances_past_boundary(self, call):
        call.return_value = {'products': [{'id': 12, 'status': 'on_display'},
                                          {'id': 9, 'status': 'deleted'}]}
        self.assertEqual(removal.scan('token', 12), ([12], 8))
        call.assert_called_once_with('token', '/products/list?limit=100&last_id=12')

    @patch('prom_catalog_removal.store_for')
    def test_confirmation_requires_catalog_snapshot_and_exact_store(self, store_for):
        store = {'name': 'Lux', 'prom_api_token': b'key'}
        store_for.return_value = store
        cur = Mock()
        cur.fetchone.return_value = {'state': 'ready', 'product_ids': [12], 'store_id': 1,
                                      'store_name': 'Lux', 'token_hash': removal.token_hash(store)}
        with self.assertRaises(ValueError):
            removal.change(cur, 'catalog_confirm', {'job_id': '1', 'store_name': 'Other'})
        self.assertEqual(cur.execute.call_count, 1)
        removal.change(cur, 'catalog_confirm', {'job_id': '1', 'store_name': 'Lux'})
        self.assertIn("state='queued'", cur.execute.call_args.args[0])

    @patch('prom_store_api.call')
    def test_partial_prom_response_requires_review(self, call):
        call.return_value = {'processed_ids': [12], 'errors': {}}
        with self.assertRaises(ValueError):
            removal.remove_batch('token', [12, 11])
