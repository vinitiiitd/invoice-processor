#!/usr/bin/env python3
"""Check corpus integrity and extraction characteristics without an API server."""
import hashlib
import json
import re
from decimal import Decimal
from pathlib import Path
import unittest

import pdfplumber

ROOT = Path(__file__).resolve().parent


class FixtureChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.truth = json.loads((ROOT/'ground_truth.json').read_text())
        cls.pos = json.loads((ROOT/'po_dataset.json').read_text())
        cls.grs = json.loads((ROOT/'gr_dataset.json').read_text())
        cls.manifest = json.loads((ROOT/'manifest.json').read_text())

    def test_counts_and_names(self):
        self.assertEqual(len(self.truth), 15)
        self.assertEqual({p.name for p in (ROOT/'invoices').glob('*.pdf')}, set(self.truth))
        self.assertEqual(len(self.pos), 15)
        self.assertEqual(len(self.grs), 8)
        self.assertEqual([r['processing_order'] for r in self.manifest], list(range(1,16)))

    def test_money_and_references(self):
        po_ids = {po['id'] for po in self.pos}
        numbers = {po['po_number'] for po in self.pos}
        for name, invoice in self.truth.items():
            with self.subTest(name=name):
                subtotal = Decimal(0)
                for line in invoice['line_items']:
                    value = Decimal(str(line['quantity'])) * Decimal(line['unit_price'])
                    self.assertEqual(value, Decimal(line['line_total']))
                    subtotal += value
                self.assertEqual(subtotal, Decimal(invoice['subtotal']))
                self.assertEqual(subtotal+Decimal(invoice['tax']), Decimal(invoice['total']))
                self.assertTrue(set(invoice['po_references']) <= numbers)
        for receipt in self.grs:
            self.assertIn(receipt['po_id'], po_ids)

    def test_file_content_and_scans(self):
        for record in self.manifest:
            path = ROOT/'invoices'/record['filename']
            with self.subTest(name=path.name):
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), record['sha256'])
                with pdfplumber.open(path) as pdf:
                    self.assertEqual(len(pdf.pages), 1)
                    page = pdf.pages[0]
                    text = page.extract_text() or ''
                    if record['type'] == 'scanned':
                        self.assertEqual(text.strip(), '')
                        self.assertEqual(len(page.images), 1)
                        self.assertEqual(page.images[0]['srcsize'], (2550, 3300))
                    else:
                        truth = self.truth[path.name]
                        self.assertIn(truth['invoice_number'], text)
                        self.assertIn(truth['invoice_date'], text)
                        self.assertIn(truth['total'], text)

    def test_duplicate_semantics(self):
        by_name = {r['filename']:r for r in self.manifest}
        original = by_name['inv_perfect_01.pdf']['sha256']
        self.assertEqual(original, by_name['inv_duplicate_04a.pdf']['sha256'])
        self.assertNotEqual(original, by_name['inv_duplicate_04b.pdf']['sha256'])
        normalized = lambda n: re.sub('[^A-Z0-9]', '', n.upper())
        key = normalized(self.truth['inv_perfect_01.pdf']['invoice_number'])
        for r in self.manifest:
            if r['expected_conflicts']:
                self.assertEqual(normalized(self.truth[r['filename']]['invoice_number']), key)

    def test_business_scenarios(self):
        by_po = {p['po_number']:p for p in self.pos}
        for filename, number, expected in [('inv_slight_diff_02.pdf','PO-2026-002',Decimal('1.5')),
                                          ('inv_large_diff_03.pdf','PO-2026-003',Decimal('6'))]:
            total = Decimal(self.truth[filename]['total'])
            authorized = Decimal(by_po[number]['amount_authorized'])
            self.assertEqual((total-authorized)/authorized*100, expected)
        totals = [Decimal(self.truth[f'inv_split_po_11{suffix}.pdf']['total']) for suffix in 'abc']
        self.assertEqual(totals, [Decimal('3300'),Decimal('3300'),Decimal('3700')])
        self.assertEqual(sum(totals)/Decimal('10000'), Decimal('1.03'))
        missing = self.truth['inv_missing_po_09.pdf']
        self.assertEqual(missing['po_references'], [])
        description = missing['line_items'][0]['description']
        matches = [p for p in self.pos if p['line_items'][0]['description'] == description]
        self.assertEqual([p['po_number'] for p in matches], ['PO-2026-006'])
        multi = self.truth['inv_multi_po_12.pdf']
        self.assertEqual({x['po_number'] for x in multi['line_items']}, set(multi['po_references']))


if __name__ == '__main__':
    unittest.main(verbosity=2)
