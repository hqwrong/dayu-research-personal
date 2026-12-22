"""Fiscal YTD supplements. Build after native rows so sums never become disclosures."""
from .windows import partition


def add(table, series, pages, calendar, periods, metrics, scope, ratios):
    if calendar.year_steps != 4:
        return
    rows = {(r['metric'], r['version']) for group in pages.values() for r in group}
    rules = dict(ratios)
    for mid, _ in rows:
        if '__segment_' not in mid:
            continue
        base, _, suffix = mid.rpartition('_')
        layer, _, segment = base.partition('__segment_')
        if suffix in ('share', 'margin') and segment:
            rules[mid] = (base, layer if suffix == 'share' else 'revenue__segment_' + segment)

    def eligible(ref):
        cell = table.cells.get(ref, {})
        return (cell.get('value') is not None and cell.get('result_kind') != 'known_part'
                and cell.get('qualification', {}).get('state', 'comparable') == 'comparable')

    def lookup(mid, version, p):
        return series.get((mid, version, p['start'], p['end'], 'original'))

    # Previous fiscal slots supply like-for-like comparison bases, even when
    # outside the visible dates. Never infer a fiscal boundary by month offset.
    for p in periods:
        year = p['fiscal_year']
        p['fiscal_start'] = calendar.parts(year)[0]['start']
        prior = calendar.parts(year - 1)
        p['prior_ytd'] = dict(start=prior[0]['start'], end=prior[p['slot'] - 1]['end'])
    windows = {(p['fiscal_year'] - offset, p['slot']) for p in periods for offset in (0, 1)}
    amounts = rows | {(component, v) for m, v in rows for component in rules.get(m, ())}
    for year, slot in sorted(windows):
        parts = calendar.parts(year)[:slot]
        if len(parts) != slot or any(not p['start'] or not p['end'] for p in parts):
            continue
        start, end = parts[0]['start'], parts[-1]['end']
        if not partition(parts, start, end):
            continue
        period = dict(start=start, end=end)
        for mid, version in sorted(amounts):
            metric = metrics.get(mid, {})
            if slot == 1 or metric.get('kind') != 'flow' or metric.get('unit') != 'money':
                continue
            refs = [lookup(mid, version, p) for p in parts]
            if not all(eligible(r) for r in refs):
                continue
            cells = [table.cells[r] for r in refs]
            if any(c['unit'] != 'money' or not c['currency'] or c['currency'] != cells[0]['currency']
                   or any(c['period'].get(k) != p[k] for k in ('start','end'))
                   for c, p in zip(cells, parts)):
                continue
            proof = scope(mid, parts, version)
            if proof['state'] != 'comparable':
                continue
            key = (mid, version, start, end, 'original')
            original = series.get(key)
            # A blocked or explicitly incomplete selection is not a missing binding.
            if original and (not eligible(original) or table.cells[original].get('origin') != 'source'
                             or table.cells[original]['currency'] != cells[0]['currency']):
                continue
            if original:
                proof = scope(mid, parts + [period], version)
                if proof['state'] != 'comparable':
                    continue
            total = table.formula('ytd|' + '|'.join(key), 'sum', refs, period=period, qualification=proof)
            if original:
                table.formula('ytd-check|' + version + '|' + original, 'sum', [original, total],
                              weights=[1, -1], period=period, qualification=proof)
            else:
                series[key] = total

        for mid, version in sorted(rows):
            if mid not in rules or lookup(mid, version, period):
                continue
            pair = [lookup(m, version, period) for m in rules[mid]]
            if not all(eligible(r) for r in pair):
                continue
            proof = None
            if '__segment_' in mid:
                # Containment must hold for the exact operands in every quarter.
                if not all(r.startswith('ytd|') or
                           ('ytd-check|' + version + '|' + r) in table.cells for r in pair):
                    continue
                checks = []
                for p in parts:
                    rate = table.cells.get(lookup(mid, version, p), {})
                    inputs = [lookup(m, version, p) for m in rules[mid]]
                    if ((rate.get('calculation') or {}).get('operands') != inputs
                            or rate.get('qualification', {}).get('state') != 'comparable'):
                        break
                    checks.append(rate['qualification'])
                if len(checks) != slot:
                    continue
                proof = dict(state='comparable', basis='逐季核对分部归属和分母范围。',
                             limits=[x for q in checks for x in q.get('limits', [])])
            key = (mid, version, start, end, 'original')
            series[key] = table.formula('ytd-rate|' + '|'.join(key), 'ratio', pair,
                                        period=period, qualification=proof, nonzero=mid == 'effective_tax_rate')
