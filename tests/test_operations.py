import unittest
from decimal import Decimal
from operations import number, positive_id, price_for

class OperationsTests(unittest.TestCase):
    def rule(self, **kw):
        return dict(dict(active=True, supplier_id=None, min_price=Decimal('0'),
                         max_price=None, markup_percent=Decimal('25'), markup_fixed=Decimal('10'),
                         name='rule'), **kw)

    def test_price(self):
        self.assertEqual(price_for('100', [self.rule()], None)[0], Decimal('135.00'))

    def test_specific_overrides_global(self):
        r = self.rule(supplier_id=4, markup_percent=Decimal('50'))
        self.assertEqual(price_for('100', [self.rule(), r], 4)[0], Decimal('160.00'))

    def test_ambiguous(self):
        with self.assertRaises(ValueError):
            price_for('100', [self.rule(), self.rule()], None)

    def test_missing(self):
        with self.assertRaises(ValueError):
            price_for('100', [self.rule(active=False)], None)

    def test_bounds(self):
        for value in ('NaN', 'Infinity', '-1', '100000000', ''):
            with self.subTest(value=value), self.assertRaises(ValueError):
                number(value)

    def test_ids(self):
        for value in ('0', '-1', '1.5', '9223372036854775808', None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                positive_id(value)
        self.assertEqual(positive_id('42'), 42)

if __name__ == '__main__':
    unittest.main()
