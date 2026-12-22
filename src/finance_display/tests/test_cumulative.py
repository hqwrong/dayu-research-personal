import unittest
from src.finance_display.cumulative import add
from src.finance_display.fixed_table import Table


class Calendar:
    year_steps = 4

    def parts(self, year):
        return [dict(start=f'{year}-{m:02}-01', end=f'{year}-{m+2:02}-{d}',
                     fiscal_year=year, slot=i)
                for i, (m, d) in enumerate([(1,31),(4,30),(7,30),(10,31)], 1)]


class CumulativeTests(unittest.TestCase):
    def setUp(self):
        self.table = Table()
        self.series = {}
        self.ps = Calendar().parts(2026)
        self.metrics = {m: dict(kind='flow', unit='money') for m in ('profit', 'sales')}
        self.state = 'comparable'
        for m, values in [('sales', (10,30,40,0)), ('profit', (1,6,0,-1))]:
            for p, value in zip(self.ps, values):
                self.put(m, p, value)

    def put(self, m, p, value):
        k = (m, 'reported', p['start'], p['end'], 'original')
        r = '|'.join(k)
        self.series[k] = self.table.add(r, dict(value=str(value), currency='CNY',
                                               origin='source', unit='money', period=p))
        return r

    def ref(self, metric, slot=2):
        return self.series.get((metric, 'reported', '2026-01-01', self.ps[slot-1]['end'], 'original'))

    def build(self):
        rows = [dict(metric=m, version='reported') for m in ('sales','profit','margin')]
        add(self.table, self.series, {'test':rows}, Calendar(), self.ps[1:], self.metrics,
            lambda *args: dict(state=self.state, basis='test'), {'margin': ('profit','sales')})

    def test_sum_and_ratio_use_actual_inputs(self):
        self.build()
        self.assertEqual(self.table.cells[self.ref('margin')]['value'], '0.175')
        self.assertEqual(self.table.cells[self.ref('profit', 4)]['value'], '6')
        self.assertEqual(self.table.cells[self.ref('sales', 3)]['value'], '80')

    def test_source_wins_and_discrepancy_is_traceable(self):
        r = self.put('sales', dict(start='2026-01-01', end='2026-06-30'), 41)
        self.build()
        self.assertEqual(self.ref('sales'), r)
        self.assertEqual(self.table.cells['ytd-check|reported|' + r]['value'], '1')
        self.assertEqual(self.table.cells[self.ref('margin')]['calculation']['operands'][1], r)

    def test_ineligible_inputs(self):
        for changes in (dict(currency='USD'), dict(result_kind='known_part'), dict(value=None),
                        dict(period=dict(start='2026-01-02', end='2026-03-31'))):
            with self.subTest(changes=changes):
                self.setUp()
                self.table.cells[self.ref('sales', 1)].update(changes)
                self.build()
                self.assertIsNone(self.ref('sales'))
                self.assertIsNone(self.ref('margin'))

    def test_scope_and_nonadditive(self):
        self.metrics['sales']['kind'] = 'balance'
        self.build()
        self.assertIsNone(self.ref('sales'))
        self.setUp()
        self.state = 'pending'
        self.build()
        self.assertIsNone(self.ref('sales'))

    def test_zero_base(self):
        self.table.cells[self.ref('sales',1)]['value'] = '-30'
        self.build()
        self.assertIsNone(self.table.cells[self.ref('margin')]['value'])

    def test_missing_quarter_and_overlapping_ranges(self):
        del self.series['sales','reported','2026-01-01','2026-03-31','original']
        self.build()
        self.assertIsNone(self.ref('sales'))
        self.setUp()
        class Overlap(Calendar):
            def parts(self, year):
                parts = super().parts(year)
                parts[1]['start'] = f'{year}-03-31'
                return parts
        add(self.table, self.series, {'test':[dict(metric='sales',version='reported')]},
            Overlap(), self.ps, self.metrics, lambda *a: dict(state='comparable'), {})
        self.assertIsNone(self.ref('sales'))

    def test_no_reported_fallback_for_normalized(self):
        rows = [dict(metric='sales', version='normalized')]
        add(self.table, self.series, {'test':rows}, Calendar(), self.ps, self.metrics,
            lambda *a: dict(state='comparable'), {})
        self.assertFalse(any(k[1]=='normalized' for k in self.series))

    def test_comparison_requires_same_scope_as_source(self):
        r = self.put('sales', dict(start='2026-01-01', end='2026-06-30'), 41)
        add(self.table, self.series, {'test':[dict(metric='sales',version='reported')]},
            Calendar(), self.ps, self.metrics,
            lambda m, parts, v: dict(state='comparable' if len(parts)==2 else 'pending'), {})
        self.assertEqual(self.ref('sales'), r)
        self.assertNotIn('ytd-check|reported|' + r, self.table.cells)
