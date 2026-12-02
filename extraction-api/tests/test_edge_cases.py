import asyncio
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from database import POLineItem, PurchaseOrder
from extract_pdf import extract_pdf, parse_text
from tests.helpers import ingest, run

EDGE_ROOT = Path(__file__).resolve().parent.parent / 'edge_case_fixtures'
EDGE_MANIFEST = json.loads((EDGE_ROOT / 'manifest.json').read_text()) if (EDGE_ROOT / 'manifest.json').exists() else []


def test_parse_text_handles_varied_layouts_and_dates():
    bundled = parse_text(
        'TAX INVOICE\nSupplier: Acme Corporation\nBill No: BND-2026-41\n'
        'Issue date: 15 Jan 2026\nPurchase Order: PO-2026-007\n'
        'Item Qty Rate Line Total\nQ1 Bundle 1 $1,500.00 $1,500.00\n'
        'Subtotal: $1,500.00\nTax: $0.00\nTotal: $1,500.00'
    )
    assert bundled.vendor_name == 'Acme Corporation'
    assert bundled.invoice_number == 'BND-2026-41'
    assert bundled.invoice_date == date(2026, 1, 15)
    assert bundled.currency == 'USD'
    assert bundled.total == Decimal('1500.00')
    assert bundled.po_references == ['PO-2026-007']
    assert len(bundled.line_items) == 1

    embedded = parse_text(
        'INVOICE STATEMENT\nFrom: Acme Corporation\nRef # EMB-2026-77\n'
        'Billing date: Jan 15, 2026\nPrices include tax (tax-inclusive billing).\n'
        'Service Quantity Each Total\nPlatform Support 10 $100.00 $1,000.00\n'
        'Total (incl. tax): $1,000.00'
    )
    assert embedded.invoice_number == 'EMB-2026-77'
    assert embedded.invoice_date == date(2026, 1, 15)
    assert embedded.tax_mode == 'embedded'
    assert embedded.total == Decimal('1000.00')

    header_word = parse_text('INVOICE\nInvoice number\n\nSubtotal 145.00\nTotal (USD) 154.06')
    assert header_word.invoice_number is None

    dated = parse_text('Vendor: Acme Corporation\nInvoice #: 1001\nDate: 15 Jan 2026\nDue Date: 15/02/2026\nTotal: $100.00')
    assert dated.invoice_number == '1001'
    assert dated.invoice_date == date(2026, 1, 15)
    assert dated.due_date == date(2026, 2, 15)


def test_edge_case_pdfs_extract_cleanly():
    for filename in (
        'edge_bundled_items.pdf',
        'edge_embedded_tax.pdf',
        'edge_missing_fields.pdf',
        'edge_vendor_alias_multipage.pdf',
    ):
        pdf = (EDGE_ROOT / 'invoices' / filename).read_bytes()
        result = run(extract_pdf(pdf, uuid4(), 'pdfplumber_only'))
        if filename == 'edge_missing_fields.pdf':
            assert result.fields.invoice_number is None
            assert result.fields.invoice_date is None
            assert {i.code for i in result.validation.issues} == {'MISSING_FIELD'}
        elif filename == 'edge_embedded_tax.pdf':
            assert result.fields.tax_mode == 'embedded'
            assert result.validation.passed, result.validation.issues
        else:
            assert result.validation.passed, (filename, result.validation.issues)


@pytest.mark.postgres
def test_edge_case_corpus_through_full_pipeline(decision_db):
    async def check():
        async with decision_db.sessions.begin() as session:
            po7 = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number == 'PO-2026-007'))
            session.add(POLineItem(
                po_id=po7.id, line_num=2, description='Onboarding Package',
                qty_ordered=Decimal('5'), unit_price=Decimal('100'),
            ))
            po7.amount_authorized = Decimal('1500.00')

        manifest = json.loads((EDGE_ROOT / 'manifest.json').read_text())
        for record in manifest:
            pdf = (EDGE_ROOT / 'invoices' / record['filename']).read_bytes()
            extraction = await extract_pdf(pdf, record['request_id'], 'pdfplumber_only')
            decision = await ingest(decision_db, extraction)
            assert decision.status == record['expected_business_decision'], (record['filename'], decision.reasoning)

    run(check())
