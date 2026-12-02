#!/usr/bin/env python3
"""Deterministic Day 1 corpus. Run from any working directory; see README.md."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import random
import shutil
import subprocess
import tempfile
import uuid
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parent
ACME = str(uuid.uuid5(uuid.NAMESPACE_DNS, 'fixtures.acme.example'))
OTHER = str(uuid.uuid5(uuid.NAMESPACE_DNS, 'fixtures.unknown.example'))


def money(value):
    return f'{Decimal(str(value)):.2f}'


def item(description, quantity, unit_price, po=None):
    result = {'description': description, 'quantity': quantity,
              'unit_price': money(unit_price),
              'line_total': money(Decimal(str(quantity)) * Decimal(str(unit_price)))}
    if po:
        result['po_number'] = po
    return result


def invoice(number, po, lines=None, tax='0.00', **changes):
    lines = lines or [item('Platform Support', 10, 100)]
    subtotal = sum(Decimal(line['line_total']) for line in lines)
    result = {'vendor_name': 'Acme Corporation', 'invoice_number': number,
              'invoice_date': '2026-01-15', 'currency': 'USD', 'line_items': lines,
              'subtotal': money(subtotal), 'tax': money(tax),
              'total': money(subtotal + Decimal(tax)), 'po_references': po}
    result.update(changes)
    return result


def corpus():
    base = invoice('INV-2026-001', ['PO-2026-001'],
                   [item('API Gateway License', 10, 299)], '239.20')
    entries = [
        ('inv_perfect_01.pdf', base, 'APPROVED'),
        ('inv_slight_diff_02.pdf', invoice('INV-2026-002', ['PO-2026-002'], tax='15'), 'APPROVED_WITH_NOTES'),
        ('inv_large_diff_03.pdf', invoice('INV-2026-003', ['PO-2026-003'], tax='60'), 'REJECTED'),
        ('inv_duplicate_04a.pdf', deepcopy(base), 'REJECTED_DUPLICATE'),
        ('inv_duplicate_04b.pdf', invoice('inv_2026/001', ['PO-2026-001'], deepcopy(base['line_items']), '239.20'), 'REJECTED_DUPLICATE'),
        ('inv_conflict_amt_05.pdf', invoice('INV-2026-001', ['PO-2026-001'], deepcopy(base['line_items']), '240.20'), 'REJECTED_DUPLICATE'),
        ('inv_conflict_date_06.pdf', dict(deepcopy(base), invoice_date='2026-01-16'), 'REJECTED_DUPLICATE'),
        ('inv_scanned_clean_07.pdf', invoice('INV-2026-007', ['PO-2026-004']), 'APPROVED'),
        ('inv_scanned_noisy_08.pdf', invoice('INV-2026-008', ['PO-2026-005']), 'APPROVED'),
        ('inv_missing_po_09.pdf', invoice('INV-2026-009', [], [item('Managed Backup Annual Plan', 5, 200)]), 'APPROVED'),
        ('inv_unknown_vendor_10.pdf', invoice('INV-2026-010', ['PO-2026-007'], vendor_name='Unlisted Supply Company'), 'NEEDS_REVIEW'),
        ('inv_split_po_11a.pdf', invoice('INV-2026-011A', ['PO-2026-008'], [item('Compute Credits', 33, 100)]), 'APPROVED'),
        ('inv_split_po_11b.pdf', invoice('INV-2026-011B', ['PO-2026-008'], [item('Compute Credits', 33, 100)]), 'APPROVED'),
        ('inv_split_po_11c.pdf', invoice('INV-2026-011C', ['PO-2026-008'], [item('Compute Credits', 37, 100)]), 'NEEDS_REVIEW'),
        ('inv_multi_po_12.pdf', invoice('INV-2026-012', ['PO-2026-009','PO-2026-010'],
            [item('Analytics Seats', 4, 100, 'PO-2026-009'), item('Security Seats', 6, 100, 'PO-2026-010')]), 'APPROVED'),
    ]
    pos = []
    for n in range(1, 16):
        lines = [item('Platform Support', 10, 100)]
        authorized = '1000.00'
        if n == 1:
            lines, authorized = deepcopy(base['line_items']), base['total']
        elif n == 6:
            lines = [item('Managed Backup Annual Plan', 5, 200)]
        elif n == 8:
            lines, authorized = [item('Compute Credits', 100, 100)], '10000.00'
        elif n in (9, 10):
            lines = [item('Analytics Seats' if n == 9 else 'Security Seats', 4 if n == 9 else 6, 100)]
            authorized = lines[0]['line_total']
        elif n > 10:
            lines = [item(f'Reserved Service {n}', 10, 100)]
        po = {'id': str(uuid.uuid5(uuid.NAMESPACE_URL, f'fixture/po/{n}')),
              'po_number': f'PO-2026-{n:03}', 'vendor_id': ACME,
              'vendor_name': 'Acme Corporation', 'currency': 'USD', 'status': 'OPEN',
              'amount_authorized': authorized, 'amount_invoiced_to_date': '0.00',
              'tolerance_pct': '2.00', 'line_items': []}
        for line_num, line in enumerate(lines, 1):
            po['line_items'].append({'line_num': line_num, 'description': line['description'],
                'qty_ordered': str(line['quantity']), 'unit_price': line['unit_price'],
                'qty_received': '0', 'qty_invoiced': '0'})
        pos.append(po)
    receipts = []
    for n in [1, 2, 3, 4, 5, 6, 8, 9]:
        po = pos[n-1]
        line = po['line_items'][0]
        line['qty_received'] = line['qty_ordered']
        receipts.append({'id': str(uuid.uuid5(uuid.NAMESPACE_URL, f'fixture/gr/{n}')),
            'gr_number': f'GR-2026-{n:03}', 'po_id': po['id'],
            'received_date': '2026-01-14', 'line_items': [
                {'line_num': 1, 'qty_received': line['qty_received'], 'notes': 'Received in full'}]})
    return entries, pos, receipts


def draw_invoice(data, label='ORIGINAL'):
    stream = io.BytesIO()
    c = canvas.Canvas(stream, pagesize=letter, invariant=1, pageCompression=1)
    c.setTitle('Invoice ' + data['invoice_number'])
    c.setAuthor(data['vendor_name'])
    c.setFillColor(colors.HexColor('#152b45'))
    c.rect(0, 686, 612, 106, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont('Helvetica-Bold', 24)
    c.drawString(42, 744, 'INVOICE')
    c.setFont('Helvetica', 12)
    c.drawString(42, 718, data['vendor_name'])
    c.setFont('Helvetica', 9)
    c.drawRightString(570, 745, label)
    c.setFillColor(colors.HexColor('#152b45'))
    c.setFont('Helvetica-Bold', 10)
    c.drawString(42, 650, 'Invoice number')
    c.drawString(330, 650, 'Invoice date')
    c.setFont('Helvetica', 12)
    c.drawString(42, 630, data['invoice_number'])
    c.drawString(330, 630, data['invoice_date'])
    c.setFont('Helvetica', 10)
    c.drawString(42, 595, 'Currency: ' + data['currency'])
    c.drawString(42, 575, 'PO reference: ' + (', '.join(data['po_references']) or 'Not supplied'))
    c.setFillColor(colors.HexColor('#e9eff5'))
    c.rect(42, 526, 528, 28, fill=1, stroke=0)
    c.setFillColor(colors.HexColor('#152b45'))
    c.setFont('Helvetica-Bold', 9)
    for x, heading in [(50, 'Description'), (338, 'Qty'), (398, 'Unit price'), (503, 'Amount')]:
        c.drawString(x, 536, heading)
    y = 501
    for line in data['line_items']:
        c.setFont('Helvetica', 10)
        c.drawString(50, y, line['description'])
        c.drawRightString(360, y, str(line['quantity']))
        c.drawRightString(454, y, line['unit_price'])
        c.drawRightString(562, y, line['line_total'])
        if line.get('po_number'):
            c.setFont('Helvetica', 8)
            c.drawString(50, y-15, 'PO: ' + line['po_number'])
        y -= 43
    c.setStrokeColor(colors.HexColor('#ced7e2'))
    c.line(42, y+10, 570, y+10)
    y -= 28
    for heading, key in [('Subtotal','subtotal'), ('Tax','tax'), ('Total ('+data['currency']+')','total')]:
        c.setFont('Helvetica-Bold' if key == 'total' else 'Helvetica', 12)
        c.drawString(356, y, heading)
        c.drawRightString(562, y, data[key])
        y -= 26
    c.setFont('Helvetica', 9)
    c.drawString(42, 85, 'Payment terms: Net 30')
    c.drawString(42, 68, 'Synthetic test document - no payment is due.')
    c.drawRightString(570, 42, 'Page 1 / 1')
    c.save()
    return stream.getvalue()


def scanned_pdf(source, noisy=False):
    """Rasterize at 300dpi and embed only pixels: no hidden selectable text."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)
        (path / 'source.pdf').write_bytes(source)
        subprocess.run(['pdftoppm', '-r', '300', '-singlefile', '-gray', '-png',
            str(path/'source.pdf'), str(path/'page')], check=True, capture_output=True)
        with Image.open(path/'page.png') as original:
            image = original.convert('L')
        if noisy:
            image = ImageEnhance.Contrast(image).enhance(0.48)
            image = image.filter(ImageFilter.GaussianBlur(0.55))
            image = image.rotate(1.4, resample=Image.Resampling.BICUBIC,
                                 expand=False, fillcolor=220)
            # Fixed grain seed keeps output bytes reproducible across runs.
            noise = Image.frombytes('L', image.size,
                random.Random(2026).randbytes(image.width * image.height))
            image = Image.blend(image, noise, 0.10)
        stream = io.BytesIO()
        c = canvas.Canvas(stream, pagesize=letter, invariant=1, pageCompression=1)
        c.drawImage(ImageReader(image), 0, 0, width=612, height=792)
        c.save()
        return stream.getvalue()


def generate(destination):
    if not shutil.which('pdftoppm'):
        raise SystemExit('pdftoppm is required (macOS: brew install poppler).')
    destination.mkdir(parents=True, exist_ok=True)
    invoices = destination / 'invoices'
    invoices.mkdir(exist_ok=True)
    entries, pos, receipts = corpus()
    expected_names = {name for name, _, _ in entries}
    unexpected = {p.name for p in invoices.glob('*.pdf')} - expected_names
    if unexpected:
        raise SystemExit(f'Refusing to remove unexpected PDFs: {sorted(unexpected)}')
    truth, manifest = {}, []
    request_rng = random.Random(42)
    for order, (name, data, decision) in enumerate(entries, 1):
        if name == 'inv_duplicate_04a.pdf':
            pdf = (invoices/'inv_perfect_01.pdf').read_bytes()
        else:
            pdf = draw_invoice(data, 'REISSUED COPY' if name == 'inv_duplicate_04b.pdf' else 'ORIGINAL')
            if 'scanned' in name:
                pdf = scanned_pdf(pdf, noisy='noisy' in name)
        (invoices/name).write_bytes(pdf)
        truth[name] = data
        conflicts = []
        if order in (4, 5, 6, 7):
            conflicts = ['EXACT_FILE'] if order == 4 else ['FILE_CONTENT_DIFFERS']
            if order == 6:
                conflicts.insert(0, 'AMOUNT_MISMATCH')
            if order == 7:
                conflicts.insert(0, 'DATE_MISMATCH')
        entry = {'filename': name, 'processing_order': order,
            'request_id': str(uuid.UUID(int=request_rng.getrandbits(128), version=4)),
            'sha256': hashlib.sha256(pdf).hexdigest(),
            'type': 'scanned' if 'scanned' in name else 'digital',
            'expected_business_decision': decision, 'expected_conflicts': conflicts}
        if conflicts:
            entry['duplicate_of'] = 'inv_perfect_01.pdf'
        if order == 10:
            entry['inferred_po'] = 'PO-2026-006'
        if order == 11:
            entry['expected_flags'] = ['UNKNOWN_VENDOR']
        if order == 14:
            entry['expected_flags'] = ['QUANTITY_EXCEEDS_RECEIVED']
            entry['deviation_pct'] = '3.00'
        manifest.append(entry)
    for name, value in [('ground_truth.json', truth), ('po_dataset.json', pos),
                        ('gr_dataset.json', receipts), ('manifest.json', manifest),
                        ('vendor_allowlist.json', [{'vendor_id': ACME, 'vendor_name': 'Acme Corporation',
                                                    'aliases': ['Acme Corp', 'Acme Corp.', 'ACME']}])]:
        (destination/name).write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')
    print(f'Generated {len(truth)} PDFs, {len(pos)} POs, {len(receipts)} receipts in {destination}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, default=ROOT)
    generate(parser.parse_args().output_dir.resolve())
