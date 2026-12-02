from decimal import Decimal
import pytest
from sqlalchemy import select

from database import POLineItem, PurchaseOrder
from models import LineItem
from tests.helpers import ingest, run, synthetic_extraction


@pytest.mark.postgres
def test_near_duplicate_altered_invoice_number_flagged_with_run_id_and_timestamp(decision_db):
    async def check():
        first = await synthetic_extraction('101', po='PO-2026-002', quantity=10, unit_price='100.00')
        r1 = await ingest(decision_db, first)
        assert r1.status == 'APPROVED'

        second = await synthetic_extraction('101-A', po='PO-2026-002', quantity=10, unit_price='100.00')
        r2 = await ingest(decision_db, second)
        assert r2.status == 'NEEDS_REVIEW'
        suspected = next(r for r in r2.reasoning if r['code'] == 'SUSPECTED_DUPLICATE')
        assert suspected['existing_request_id'] == str(r1.request_id)
        assert suspected['existing_created_at'] is not None

    run(check())


@pytest.mark.postgres
def test_partial_overlap_with_already_settled_item_vs_reordered_item(decision_db):
    async def check():
        async with decision_db.sessions.begin() as session:
            po7 = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number == 'PO-2026-007'))
            po7.amount_authorized = Decimal('2000.00')
            line1 = await session.scalar(select(POLineItem).where(POLineItem.po_id == po7.id, POLineItem.line_num == 1))
            line1.qty_ordered = Decimal('10')
            session.add(POLineItem(
                po_id=po7.id, line_num=2, description='Security Audit',
                qty_ordered=Decimal('5'), unit_price=Decimal('100.00'),
            ))

        # First invoice settles 10/10 units of Platform Support.
        inv1 = await synthetic_extraction('OVERLAP-1', po='PO-2026-007', quantity=10, unit_price='100.00')
        r1 = await ingest(decision_db, inv1)
        assert r1.status == 'APPROVED'

        # Second invoice repeats Platform Support (already settled) + adds extra Security Audit.
        inv2 = await synthetic_extraction('OVERLAP-2', po='PO-2026-007', quantity=5, unit_price='100.00')
        inv2.fields.line_items = [
            LineItem(description='Platform Support', quantity=Decimal('5'), unit_price=Decimal('100.00'), line_total=Decimal('500.00')),
            LineItem(description='Security Audit', quantity=Decimal('5'), unit_price=Decimal('100.00'), line_total=Decimal('500.00')),
        ]
        inv2.fields.subtotal = Decimal('1000.00')
        inv2.fields.total = Decimal('1000.00')
        r2 = await ingest(decision_db, inv2)
        assert r2.status == 'NEEDS_REVIEW'
        exceeded = [r for r in r2.reasoning if r['code'] == 'QUANTITY_EXCEEDS_ORDERED']
        assert len(exceeded) == 1
        assert exceeded[0]['line_num'] == 1
        assert exceeded[0]['already_invoiced_qty'] == '10.0000'

    run(check())
