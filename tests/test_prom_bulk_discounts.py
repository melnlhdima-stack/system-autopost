from datetime import date
from decimal import Decimal
import unittest
from unittest.mock import patch

from prom_bulk_discounts import update_page


class PromBulkDiscountTests(unittest.TestCase):
    def test_native_discount_and_inclusive_cursor(self):
        row = {'percent': Decimal('3'), 'starts_on': date(2026, 12, 3),
               'ends_on': date(2026, 12, 8), 'last_id': 10}
        with patch('prom_bulk_discounts.api.call', side_effect=[
            {'products': [{'id': 10}, {'id': 9}, {'id': 8}]},
            {'processed_ids': [8, 9]},
        ]) as call:
            self.assertEqual(update_page(row, 'test'), (8, 2))
            self.assertEqual(call.call_args_list[0].args[1], '/products/list?limit=100&last_id=10')
            self.assertEqual(call.call_args.args[2], [
                {'id': pid, 'discount': {'value': 3.0, 'type': 'percent',
                 'date_start': '03.12.2026', 'date_end': '08.12.2026'}} for pid in (8, 9)
            ])

    def test_removes_discount_and_checks_remote_result(self):
        row = {'percent': Decimal(0), 'last_id': None}
        with patch('prom_bulk_discounts.api.call', side_effect=[
            {'products': [{'id': 12}]}, {'processed_ids': [], 'errors': {'12': 'error'}},
        ]) as call:
            with self.assertRaises(ValueError):
                update_page(row, 'test')
            self.assertEqual(call.call_args.args[2], [{'id': 12, 'discount': None}])

    def test_finishes_if_only_boundary_is_returned(self):
        with patch('prom_bulk_discounts.api.call', return_value={'products': [{'id': 8}]}) as call:
            self.assertEqual(update_page({'percent': 0, 'last_id': 8}, 'test'), (None, 0))
            call.assert_called_once()
