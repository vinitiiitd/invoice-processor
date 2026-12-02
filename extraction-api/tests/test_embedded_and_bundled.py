from datetime import date
from decimal import Decimal
import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import select

from confidence import score_fields
from config import reference_data
from database import POLineItem, PurchaseOrder
from models import InvoiceFields, LineItem
from tests.helpers import ingest, run, synthetic_extraction
from validate import arithmetic_consistent, validate_invoice


def test_embedded_tax_passes_validation_without_separate_tax_or_subtotal():
    vendors, pos = reference_data()
    fields = InvoiceFields(
        vendor_name='Acme Corporation',
        invoice_number='BILL-2026-88',
        invoice_date=date(2026, 1, 15),
        currency='USD',
        line_items=[LineItem(description='Platform Support', quantity=Decimal('10'), unit_price=Decimal('100'), line_total=Decimal('1000'))],
        subtotal=None,
        tax=None,
        tax_mode='embedded',
        total=Decimal('1000'),
        po_references=['PO-2026-002'],
    )
    assert arithmetic_consistent(fields)
    validation = validate_invoice(fields, vendors)
    assert validation.passed, validation.issues
    signals, _ = score_fields(fields, vendors, pos)
    assert signals.extraction_completeness == 1.0
    assert signals.arithmetic_consistency == 1


@pytest.mark.postgres
def test_bundled_lines_approve_with_notes_on_2way_po_and_review_on_3way_po(decision_db):
    async def check():
        # PO-2026-007 has no goods receipts (2-way PO). Add a second line to exercise bundling 2 lines into 1.
        async with decision_db.sessions.begin() as session:
            po7 = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number == 'PO-2026-007'))
            session.add(POLineItem(
                po_id=po7.id, line_num=2, description='Onboarding Package',
                qty_ordered=Decimal('5'), unit_price=Decimal('100'),
            ))
            po7.amount_authorized = Decimal('1500.00')

        bundled_2way = await synthetic_extraction('BUNDLE-2WAY', po='PO-2026-007')
        bundled_2way.fields.line_items = [LineItem(
            description='Q1 Platform & Onboarding Bundle',
            quantity=Decimal('1'), unit_price=Decimal('1500'), line_total=Decimal('1500'),
        )]
        bundled_2way.fields.subtotal = Decimal('1500')
        bundled_2way.fields.total = Decimal('1500')
        result_2way = await ingest(decision_db, bundled_2way)
        assert result_2way.status == 'APPROVED_WITH_NOTES'
        assert any(r['code'] == 'BUNDLED_LINE_MATCH' for r in result_2way.reasoning)
        assert result_2way.allocations[0].posted is True

        # PO-2026-002 has a goods receipt (3-way PO): bundled line must require review.
        bundled_3way = await synthetic_extraction('BUNDLE-3WAY', po='PO-2026-002')
        bundled_3way.fields.line_items = [LineItem(
            description='Consolidated Support Bundle',
            quantity=Decimal('1'), unit_price=Decimal('1000'), line_total=Decimal('1000'),
        )]
        bundled_3way.fields.subtotal = Decimal('1000')
        bundled_3way.fields.total = Decimal('1000')
        result_3way = await ingest(decision_db, bundled_3way)
        assert result_3way.status == 'NEEDS_REVIEW'
        assert any(r['code'] == 'BUNDLED_LINE_REQUIRES_RECEIPT_REVIEW' for r in result_3way.reasoning)
        assert all(not a.posted for a in result_3way.allocations)

    run(check())
