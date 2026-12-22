"""分部盈亏按映射方向展示，原始披露和其他科目保持原口径。"""
import unittest
from decimal import Decimal

from src.finance_display.fixed_table import Table
from src.finance_display.model import Cell
from src.finance_display.worksheet import _apply_reported_directions


class SegmentProfitDirectionTest(unittest.TestCase):
    def check_direction(self, metric, convention, raw, expected):
        period = {'start': '2025-01-01', 'end': '2025-03-31'}
        mapping = {
            'metrics': {metric: {'definition_id': metric.split('__segment_')[0]}},
            'bindings': {'q1': {'metric': metric, 'period': period, 'variant': 'original'}},
            'value_conventions': {'q1': {'convention': convention, 'basis': '公告列示方向'}},
        }
        table = Table()
        table.source('raw', Cell(value=Decimal(raw), unit='money', currency='CNY', reference='raw'))
        key = (metric, 'reported', period['start'], period['end'], 'original')
        series = {key: 'raw'}
        _apply_reported_directions(mapping, series, table)
        result = table.cells[series[key]]
        self.assertEqual(Decimal(result['value']), Decimal(expected))
        self.assertEqual(table.cells['raw']['value'], raw)
        if series[key] != 'raw':
            self.assertEqual(result['calculation']['operands'], ['raw'])
            self.assertEqual(result['calculation']['weights'], ['-1'])
        table.validate()
        return result

    def test_segment_profit_and_loss(self):
        metric = 'operating_profit__segment_auto'
        loss = self.check_direction(metric, 'expense_positive', '31', '-31')
        self.assertEqual(loss['detail'], '公告列示方向')
        self.check_direction(metric, 'expense_positive', '0', '0')
        self.check_direction(metric, 'profit_contribution', '11', '11')
        self.check_direction(metric, 'profit_contribution', '-31', '-31')

    def test_other_directions(self):
        self.check_direction('operating_profit', 'expense_positive', '100', '100')
        self.check_direction('cogs__segment_auto', 'profit_contribution', '-20', '20')
        self.check_direction('buybacks', 'cash_contribution', '-8', '8')
        self.check_direction('ppe_purchase_payments', 'outflow_magnitude', '7', '-7')
