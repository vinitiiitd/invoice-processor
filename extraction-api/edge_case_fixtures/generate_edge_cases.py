#!/usr/bin/env python3
"""Generate 4 realistic multi-layout edge-case PDFs in an isolated folder."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import uuid

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parent


def make_bundled_pdf() -> bytes:
    stream = io.BytesIO()
    c = canvas.Canvas(stream, pagesize=letter, invariant=1, pageCompression=1)
    c.setFont('Helvetica-Bold', 18)
    c.drawString(48, 740, 'TAX INVOICE')
    c.setFont('Helvetica', 11)
    c.drawString(48, 712, 'Supplier: Acme Corporation')
    c.drawString(48, 692, 'Bill No: BND-2026-41')
    c.drawString(48, 672, 'Issue date: 15 Jan 2026')
    c.drawString(48, 652, 'Purchase Order: PO-2026-007')
    c.setFont('Helvetica-Bold', 10)
    c.drawString(48, 610, 'Item   Qty   Rate   Line Total')
    c.setFont('Helvetica', 10)
    c.drawString(48, 588, 'Q1 Platform & Onboarding Bundle   1   $1,500.00   $1,500.00')
    c.drawString(48, 540, 'Subtotal: $1,500.00')
    c.drawString(48, 520, 'Tax: $0.00')
    c.setFont('Helvetica-Bold', 11)
    c.drawString(48, 496, 'Total: $1,500.00')
    c.save()
    return stream.getvalue()


def make_embedded_tax_pdf() -> bytes:
    stream = io.BytesIO()
    c = canvas.Canvas(stream, pagesize=letter, invariant=1, pageCompression=1)
    c.setFillColor(colors.HexColor('#243b53'))
    c.setFont('Helvetica-Bold', 18)
    c.drawString(48, 740, 'INVOICE STATEMENT')
    c.setFillColor(colors.black)
    c.setFont('Helvetica', 11)
    c.drawString(48, 710, 'From: Acme Corporation')
    c.drawString(48, 690, 'Ref # EMB-2026-77')
    c.drawString(48, 670, 'Billing date: Jan 15, 2026')
    c.drawString(48, 650, 'PO reference: PO-2026-011')
    c.drawString(48, 630, 'Note: Prices include tax (tax-inclusive billing).')
    c.setFont('Helvetica-Bold', 10)
    c.drawString(48, 590, 'Service   Quantity   Each   Total')
    c.setFont('Helvetica', 10)
    c.drawString(48, 568, 'Reserved Service 11   10   $100.00   $1,000.00')
    c.setFont('Helvetica-Bold', 11)
    c.drawString(48, 524, 'Total (incl. tax): $1,000.00')
    c.save()
    return stream.getvalue()


def make_missing_fields_pdf() -> bytes:
    stream = io.BytesIO()
    c = canvas.Canvas(stream, pagesize=letter, invariant=1, pageCompression=1)
    c.setFont('Helvetica-Bold', 18)
    c.drawString(48, 740, 'DRAFT INVOICE')
    c.setFont('Helvetica', 11)
    c.drawString(48, 710, 'Vendor: Acme Corporation')
    c.drawString(48, 690, 'Currency: USD')
    c.drawString(48, 670, 'PO reference: PO-2026-002')
    c.setFont('Helvetica-Bold', 10)
    c.drawString(48, 630, 'Description   Qty   Unit price   Amount')
    c.setFont('Helvetica', 10)
    c.drawString(48, 608, 'Platform Support   10   100.00   1000.00')
    c.drawString(48, 566, 'Subtotal: 1000.00')
    c.drawString(48, 546, 'Tax: 0.00')
    c.setFont('Helvetica-Bold', 11)
    c.drawString(48, 522, 'Total (USD): 1000.00')
    c.save()
    return stream.getvalue()


def make_vendor_alias_multipage_pdf() -> bytes:
    stream = io.BytesIO()
    c = canvas.Canvas(stream, pagesize=letter, invariant=1, pageCompression=1)
    c.setFont('Helvetica-Bold', 18)
    c.drawString(48, 740, 'VENDOR BILL')
    c.setFont('Helvetica', 11)
    c.drawString(48, 710, 'Vendor: Acme Corp.')
    c.drawString(48, 690, 'Invoice #: ALIAS-2026-55')
    c.drawString(48, 670, 'Invoice date: 15/01/2026')
    c.drawString(48, 650, 'PO reference: PO-2026-012')
    c.drawString(48, 610, 'See page 2 for itemized charges and amount due.')
    c.showPage()
    c.setFont('Helvetica-Bold', 10)
    c.drawString(48, 740, 'Description   Qty   Unit price   Amount')
    c.setFont('Helvetica', 10)
    c.drawString(48, 716, 'Reserved Service 12   10   $100.00   $1,000.00')
    c.drawString(48, 676, 'Subtotal: $1,000.00')
    c.drawString(48, 656, 'Tax: $0.00')
    c.setFont('Helvetica-Bold', 11)
    c.drawString(48, 632, 'Amount due (USD): $1,000.00')
    c.save()
    return stream.getvalue()


def main():
    invoices = ROOT / 'invoices'
    invoices.mkdir(parents=True, exist_ok=True)
    specs = [
        ('edge_bundled_items.pdf', make_bundled_pdf(), 'APPROVED_WITH_NOTES',
         'Different vendor layout billing a bundled line item against a multi-line 2-way PO'),
        ('edge_embedded_tax.pdf', make_embedded_tax_pdf(), 'APPROVED',
         'Tax-inclusive invoice without separated subtotal/tax rows, non-ISO date, and Ref # ID'),
        ('edge_missing_fields.pdf', make_missing_fields_pdf(), 'NEEDS_REVIEW',
         'Invoice missing critical identifier and issue date routes cleanly to review'),
        ('edge_vendor_alias_multipage.pdf', make_vendor_alias_multipage_pdf(), 'APPROVED',
         'Multi-page invoice using vendor alias (Acme Corp.), DD/MM/YYYY date, and Amount due'),
    ]
    manifest = []
    for index, (filename, data, expected, summary) in enumerate(specs, 1):
        (invoices / filename).write_bytes(data)
        manifest.append({
            'filename': filename,
            'request_id': str(uuid.UUID(bytes=hashlib.sha256(filename.encode()).digest()[:16], version=4)),
            'sha256': hashlib.sha256(data).hexdigest(),
            'expected_business_decision': expected,
            'summary': summary,
        })
    (ROOT / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    print(f'Generated {len(manifest)} edge-case fixtures in {ROOT}')


if __name__ == '__main__':
    main()
