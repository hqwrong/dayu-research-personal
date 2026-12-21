"""Batch corrections against fictional, fully published temporary collections."""
import copy
import unittest
from unittest.mock import patch
import uuid

import publication as pub
import test_context_update as context
from test_raw_admission import review_for

digest = pub.raw_admission.digest
raw_digest = pub.raw_admission.raw_digest


class BatchCorrection(unittest.TestCase):
    company, raw, notes, norm = (context.ContextCorrection.company, context.ContextCorrection.raw,
                                 context.ContextCorrection.notes, context.ContextCorrection.norm)
    checks, approval = context.ContextCorrection.checks, context.ContextCorrection.approval
    write, begin, reject = (context.ContextCorrection.write, context.ContextCorrection.begin,
                            context.ContextCorrection.reject)
    setUp = context.ContextCorrection.setUp

    def correction(self, *, only_removal=False, mutate=None):
        packet, notes = copy.deepcopy((self.packet, self.note))
        package = pub.raw_admission.load_json(self.root / self.norm)
        _, _, nr = context.fictional_inputs()
        withdrawn = packet['records'].pop(-2)
        br = dict(fields={}, additions={}, withdrawals={withdrawn['id']: raw_digest(packet, withdrawn)},
                  notes={})
        scope = []
        if not only_removal:
            added = dict(copy.deepcopy(withdrawn), id='data_' + str(uuid.uuid4()))
            packet['records'].append(added)
            br['additions'][added['id']] = raw_digest(packet, added)
            row, target = packet['records'][0], packet['records'][3]
            row['label'] = '收入'
            row['context']['statement'] = '利润表'
            br['fields'][row['id']] = ['context.statement', 'label']
            target['context']['period'] = dict(label='2023FY', start='2023-01-01', end='2023-12-31')
            br['fields'][target['id']] = ['context.period']
            package['records'][3]['period'] = dict(target['context']['period'], basis='cumulative')
            note = notes['notes'][0]
            note['record_ids'].append(added['id'])
            note['summary'] += '。此项限制也适用于新增披露。'
            br['notes'][note['id']] = digest(note)
            scope = [row, target, added]
            for i in [0, 3]:
                entry = nr['records'][i]
                entry['record_sha256'] = digest(package['records'][i])
                entry['raw_dependencies'][0]['record_sha256'] = raw_digest(packet, packet['records'][i])
            nr['records'] = [nr['records'][0], nr['records'][3]]
        if mutate:
            mutate(packet, notes, package, br, nr)
        rr = review_for([dict(packet, records=scope)], notes)
        if not scope:
            rr['source_roles'].clear()
        raw = self.write(self.base / 'raw', packet)
        notes['covered_sources'][0]['content_sha256'] = raw['sha256']
        replacements = {self.raw: raw, self.notes: self.write(self.base / 'notes', notes)}
        update = dict(base_transaction_id=self.old['transaction_id'], replacements=replacements,
                      raw_review=rr, batch_review=br)
        proof = dict(status='batch_correction', basis='fictional', base_transaction_id=self.old['transaction_id'],
                     raw_review_sha256=digest(rr), batch_review_sha256=digest(br))
        if not only_removal:
            replacements[self.norm] = self.write(self.base / 'norm', package)
            update['normalize_review'] = nr
            proof['normalize_review_sha256'] = digest(nr)
        update['dependency_review'] = self.write(self.base / 'dependency', proof)
        return update

    def publish(self, update):
        tx = self.begin(update)
        reviews = dict(raw_review=update['raw_review'], normalize_review=update.get('normalize_review'))
        saved = pub.save(self.root, self.company, tx, self.files, update['replacements'], **reviews)
        result = pub.publish(self.root, self.company, tx, saved['files'], self.checks, **reviews)
        self.assertEqual(result, pub.verify(self.root, self.company))
        return result

    def test_verified_delta_and_receipts(self):
        result = self.publish(self.correction())
        plan = result['context_update']
        self.assertEqual((2, 1, 1, 1, 3), (plan['count'], plan['added_count'], plan['withdrawn_count'],
                                           plan['synchronized_count'], plan['scoped_count']))
        self.assertEqual(result['raw_admission']['admitted_count'], len(self.packet['records']))
        self.assertEqual(result['normalize_admission']['review_sha256'], digest(plan))

    def test_only_removal(self):
        result = self.publish(self.correction(only_removal=True))
        self.assertEqual(result['context_update']['scoped_count'], 0)
        self.assertEqual(result['raw_admission']['admitted_count'], len(self.packet['records']) - 1)
        self.assertEqual(result['files'][self.norm], self.files[self.norm])

    def test_protected_delta_and_exact_approval(self):
        for mutate in (
            lambda p, n, a, b, r: b['fields'].clear(),
            lambda p, n, a, b, r: b['additions'].clear(),
            lambda p, n, a, b, r: b['withdrawals'].clear(),
            lambda p, n, a, b, r: b['notes'].clear(),
            lambda p, n, a, b, r: p['source'].update(title='other'),
            lambda p, n, a, b, r: p['records'].reverse(),
            lambda p, n, a, b, r: p['records'][-2].update(label='other'),
            lambda p, n, a, b, r: p['records'][0].update(origin='derived'),
            lambda p, n, a, b, r: p['records'][0]['value'].update(decimal='5', raw='5'),
            lambda p, n, a, b, r: n['notes'][0].update(summary='replacement'),
            lambda p, n, a, b, r: a['records'][3].update(note='other'),
            lambda p, n, a, b, r: a['records'][0]['amount'].update(value='35'),
            lambda p, n, a, b, r: r['records'].pop(0),
            lambda p, n, a, b, r: r['records'][0].update(approval_ref='other'),
            lambda p, n, a, b, r: r['records'][0]['raw_dependencies'][0].update(record_sha256='0' * 64),
        ):
            with self.subTest(line=mutate.__code__.co_firstlineno):
                self.reject(self.correction(mutate=mutate))

    def test_period_and_schema_even_if_exactly_declared(self):
        def date(p, n, a, b, r):
            a['records'][3]['period']['end'] = '2023-12-30'
            r['records'][1]['record_sha256'] = digest(a['records'][3])

        def schema(p, n, a, b, r):
            p['records'][0]['context']['statement'] = {'bad': 'type'}
            r['records'][0]['raw_dependencies'][0]['record_sha256'] = raw_digest(p, p['records'][0])

        self.reject(self.correction(mutate=date))
        self.reject(self.correction(mutate=schema))

    def test_gap_period_only(self):
        package, raw, nr = context.fictional_inputs()
        row = package['records'][3]
        row.update(adjust=True, fact_status='gap',
                   execution=dict(status='unavailable', reason='unquantified', detail='虚构未量化'))
        nr['records'][3].update(category='adjust_gap', record_sha256=digest(row))
        with patch.object(context, 'fictional_inputs', return_value=(package, raw, nr)):
            self.setUp()
            update = self.correction()
        self.publish(update)
        actual = pub.raw_admission.load_json(self.root / self.norm)['records'][3]
        self.assertEqual(dict(actual, period=row['period']), row)

    def test_textual_reference_and_withdrawal(self):
        package, _, review = context.fictional_inputs()
        row = package['records'][1]
        other = package['records'][0]['target_record_id']
        row['sources'][0]['locator'] += ' ' + other
        delta = dict(fields={other: ['label']}, withdrawals={})
        nr = dict(review, records=review['records'][:2])
        check = pub.publication_batch._normalize_delta
        with self.assertRaisesRegex(ValueError, '依赖核验'):
            check(package, package, delta, nr, self.approval)
        nr['records'][1]['raw_dependencies'].append(nr['records'][0]['raw_dependencies'][0])
        self.assertEqual(check(package, package, delta, nr, self.approval), 0)
        delta['withdrawals'][other] = 'hash'
        with self.assertRaisesRegex(ValueError, '撤出'):
            check(package, package, delta, nr, self.approval)

    def test_share_event_template(self):
        old = copy.deepcopy(self.note)
        note = old['notes'][0]
        binding = dict(measure='per_share', reflected_event_ids=['E1'], record_id=note['record_ids'][0])
        note['share_basis'] = dict(bindings=[binding], events=[{'id': 'E1'}])
        new = copy.deepcopy(old)
        changed = new['notes'][0]
        new_id = self.packet['records'][1]['id']
        changed['record_ids'].append(new_id)
        added = dict(binding, record_id=new_id)
        changed['share_basis']['bindings'].append(added)
        delta = dict(fields={}, notes={}, withdrawals={})
        check = pub.publication_batch._notes_delta
        self.assertEqual(check(old, new, delta, {}), {new_id})
        for events in ([], ['E2'], None):
            added['reflected_event_ids'] = events
            with self.assertRaisesRegex(ValueError, '股份绑定'):
                check(old, new, delta, {})

    def test_numeric_boundary_and_verbatim(self):
        original = dict(kind='decimal', raw='1200', decimal='1200')
        check = pub.publication_batch._value_boundary
        check(original, dict(kind='range', raw='超过1200', lower=original))
        check(original, dict(kind='verbatim', raw='约1,200'))
        for altered in (dict(original, raw='5', decimal='5'), dict(kind='verbatim', raw='约12001'),
                        dict(kind='range', raw='超过1000', lower=dict(original, decimal='1000'))):
            with self.assertRaisesRegex(ValueError, '替换原数值'):
                check(original, altered)

    def test_note_selection_and_removed_reference(self):
        old = copy.deepcopy(self.note)
        note = old['notes'][0]
        first = note['record_ids'][0]
        removed = self.packet['records'][-2]['id']
        note['record_ids'].append(removed)
        new = copy.deepcopy(old)
        new['notes'][0]['record_ids'].remove(removed)
        delta = dict(fields={}, notes={}, withdrawals={removed: 'hash'})
        check = pub.publication_batch._notes_delta
        self.assertEqual(check(old, new, delta, {}), set())
        with self.assertRaisesRegex(ValueError, '撤出'):
            check(old, old, delta, {})
        note['selection'] = dict(preferred_record_ids=[first])
        delta['fields'][first] = ['label']
        with self.assertRaisesRegex(ValueError, '选值'):
            check(old, old, delta, {})

    def test_batch_digest_and_pending_after_candidate_swap(self):
        update = self.correction()
        update['batch_review']['fields'].clear()
        self.reject(update)
        update = self.correction()
        tx = self.begin(update)
        update['replacements'][self.norm] = self.write(
            self.base / 'original', pub.raw_admission.load_json(self.root / self.norm))
        with self.assertRaisesRegex(ValueError, '预验不符'):
            pub.save(self.root, self.company, tx, self.files, update['replacements'],
                     update['raw_review'], update['normalize_review'])
        self.assertEqual(self.files, pub.snapshot(self.root, self.company))
        self.assertEqual('pending', pub.load_record(self.control, self.company)['status'])

    def test_basis_change_only_on_new_record_limit(self):
        change = dict(before='不含处置款', after='包括处置款', effective_period='2024FY',
                      historical_recast='partial', comparability='仅当期比较栏采用新口径')

        def with_limit(*, invalid=False, existing=False, source_level=False):
            def mutate(packet, notes, package, br, nr):
                note = notes['notes'][0]
                if not existing:
                    note = dict(note, id='N2', record_ids=[packet['records'][3]['id']])
                    notes['notes'].append(note)
                note['basis_change'] = dict(change)
                if invalid:
                    del note['basis_change']['comparability']
                if source_level:
                    note['source_ids'] = [packet['source']['id']]
                br['notes'][note['id']] = digest(note)
            return self.correction(mutate=mutate)

        self.reject(with_limit(invalid=True))
        self.reject(with_limit(existing=True))
        self.reject(with_limit(source_level=True))
        self.publish(with_limit())
        notes = pub.raw_admission.load_json(self.root / self.notes)
        self.assertEqual(notes['notes'][-1]['basis_change'], change)

    def reference_plan(self, notes, *, first=False):
        note = notes['notes'][-1]
        raw = review_for([dict(self.packet, records=[self.packet['records'][-2]])], notes)
        raw['records'][0]['approval_ref'] = self.approval
        batch = dict(fields={}, additions={}, withdrawals={}, notes={note['id']: digest(note)})
        proof = dict(status='batch_correction' if first else 'batch_reference',
                     base_transaction_id=self.old['transaction_id'], basis='fictional', ledger=self.ledger,
                     raw_review_sha256=digest(raw), batch_review_sha256=digest(batch))
        if first:
            dep = self.write(self.folder / '依赖核验.json', proof)
            dep['path'] = str((self.folder / '依赖核验.json').relative_to(self.base))
        else:
            proof['authorization'] = self.auth
            dep = self.write(self.base / 'reference', proof)
        return dict(base_transaction_id=self.old['transaction_id'], raw_review=raw, batch_review=batch,
                    replacements={self.notes: self.write(self.base / 'notes', notes)}, dependency_review=dep)

    def reference_fixture(self):
        from pathlib import Path
        from contextlib import chdir
        self.enterContext(chdir(self.base))
        task = Path('records/reviews/fictional')
        self.folder = self.base / task / '交审包' / self.company
        self.ledger = self.write(self.folder / '逐项依据.json', {'fictional': True})
        self.ledger['path'] = str((self.folder / '逐项依据.json').relative_to(self.base))
        self.approval = str(task / '批准与范围.json')
        notes = copy.deepcopy(self.note)
        note = dict(notes['notes'][0], id='N2', review_ref=self.ledger['path'],
                    record_ids=[self.packet['records'][-2]['id']])
        notes['notes'].append(note)
        update = self.reference_plan(notes, first=True)
        self.old = self.publish(update)
        self.files = self.old['files']
        self.before = self.control.read_bytes()
        scope = dict(preflight=digest(self.old['context_update']),
                     review={s['path']: s['sha256'] for s in (self.ledger, update['dependency_review'])})
        self.auth = self.write(Path(self.approval), dict(approved=True, companies={self.company: scope}))
        note['review_ref'] = '../../' + self.ledger['path']
        return notes

    def test_reference_rebind(self):
        notes = self.reference_fixture()
        correct = notes['notes'][-1]
        for changes in (dict(summary='different'), dict(review_ref='../../records/reviews/other'),
                        dict(record_ids=[self.packet['records'][0]['id']])):
            self.reject(self.reference_plan(dict(notes, notes=[notes['notes'][0], dict(correct, **changes)])))
        update = self.reference_plan(notes)
        proof = pub.raw_admission.load_json(self.base / 'reference')
        update['raw_review'].update(records=[], source_roles={})
        proof.update(raw_review_sha256=digest(update['raw_review']))
        update['dependency_review'] = self.write(self.base / 'reference', proof)
        self.reject(update)
        result = self.publish(self.reference_plan(notes))
        self.assertEqual(result['context_update']['reference_ledger'], self.ledger)
        self.assertEqual(result['context_update']['scoped_count'], 1)
        self.assertEqual(pub.raw_admission.load_json(self.root / self.notes), notes)

    def test_reference_requires_approved_version_at_every_step(self):
        from pathlib import Path
        update = self.reference_plan(self.reference_fixture())
        ledger = Path(self.ledger['path'])
        original = ledger.read_bytes()
        ledger.write_bytes(original + b' ')
        self.reject(update)
        ledger.write_bytes(original)
        tx = self.begin(update)
        ledger.write_bytes(original + b' ')
        args = self.root, self.company, tx
        with self.assertRaises(ValueError):
            pub.save(*args, self.files, update['replacements'], update['raw_review'])
        self.assertEqual(self.files, pub.snapshot(self.root, self.company))
        ledger.write_bytes(original)
        files = pub.save(*args, self.files, update['replacements'], update['raw_review'])['files']
        Path(self.approval).write_bytes(b'{}')
        with self.assertRaises(ValueError):
            pub.publish(*args, files, self.checks, raw_review=update['raw_review'])
        self.assertEqual('pending', pub.load_record(self.control, self.company)['status'])
