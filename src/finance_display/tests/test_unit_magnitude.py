from decimal import Decimal
import unittest

from src.finance_display.display_units import assign
from src.finance_display.fixed_table import Table
from src.finance_display.model import base_scale, unit_magnitude
from src.finance_display.statement_units import latest_units, statement_role


class UnitMagnitudeTests(unittest.TestCase):
    def test_unit_name_carries_quantity_level(self):
        self.assertEqual(unit_magnitude('人民幣千元'), Decimal(1000))
        self.assertEqual(unit_magnitude('人民幣百萬元'), Decimal(1000000))
        self.assertEqual(unit_magnitude('億元'), Decimal(100000000))
        self.assertEqual(unit_magnitude('千股'), Decimal(1000))
        self.assertEqual(unit_magnitude('百萬台'), Decimal(1000000))
        self.assertEqual(unit_magnitude('人民幣元'), Decimal(1))
        self.assertEqual(unit_magnitude('USD'), Decimal(1))
        self.assertEqual(unit_magnitude(None), Decimal(1))

    def test_base_scale_combines_scale_and_unit_magnitude(self):
        self.assertEqual(base_scale('1', '人民幣千元'), Decimal(1000))
        self.assertEqual(base_scale('1000000', 'USD'), Decimal(1000000))

    def test_thousand_unit_displays_in_original_presentation(self):
        table = Table('CNY')
        table.evidence['fact'] = {'record_id': 'id',
                                  'context': {'scale': '1', 'unit': '人民幣千元', 'currency': 'CNY'}}
        table.add('v', dict(reference='v', period={'end': '2025-03-31'},
                            value='10892746000', currency='CNY', unit='money', sources=['fact']))
        row = dict(id='gni', unit_label='', values={'period': {'2025-03-31': 'v'}})
        assign(table, {'p': [row]}, statement_units={'CNY': {'scale': '1000'}})
        self.assertEqual(row['unit_label'], '千元人民币')
        self.assertEqual(row['view_formats']['period']['scale'], '1000')

    def test_earnings_release_counts_as_filing(self):
        packet = {'source': {'source_type': 'Earnings-Release'},
                  'records': [dict(id='1', label='收入', origin='source', context=dict(
                      statement='簡明合併損益表', currency='CNY', scale='1', unit='人民幣千元',
                      period={'end': '2025-03-31'}))]}
        for record in packet['records']:
            self.assertEqual(statement_role(record['context']['statement']), 'income')
        from types import SimpleNamespace
        from datetime import date
        reader = SimpleNamespace(reported={'id'}, packets={'id': packet}, timezone='Asia/Shanghai',
                                 as_of='2025-12-31', source_day=lambda _: date(2025, 5, 27))
        unit = latest_units(reader)['CNY']
        self.assertEqual(unit['scale'], '1000')


if __name__ == '__main__':
    unittest.main()
