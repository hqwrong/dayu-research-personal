import tempfile
import unittest

from ..reader import PublishedCompany
from .fixtures import fixture


class CurrencyTests(unittest.TestCase):
    def test_na_only_for_currency_free_quantities(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan, data = fixture(tmp, first=2025, last=2025)
            reader = PublishedCompany(data, 'TEST', plan['as_of'], plan['timezone'], plan['source_roles'])
            binding = next(m for m in plan['metrics'] if m['id'] == 'revenue')['bindings']['2025Q1']
            context = reader.records[binding['record_id']][0]['context']
            context.update(unit='辆', currency='N/A')

            def read(unit, currency):
                return reader.read(binding, plan['calendars']['Q'][0], unit=unit, currency=currency, kind='flow')

            self.assertEqual(read('number', None).value, 1000)
            self.assertEqual(read('money', 'USD').reason, 'incomparable')
            context.update(currency='USD')
            self.assertEqual(read('number', None).reason, 'incomparable')
