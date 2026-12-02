"""Full fixture pipeline and real multi-connection PostgreSQL regressions."""
import asyncio
from decimal import Decimal

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select

from database import (AuditLog, DecisionError, Invoice, InvoicePOAllocation,
                      InvoiceRequest, POLineItem, PurchaseOrder, ReviewAction)
from decision_service import (decide_request, persist_extraction, reserve_extraction,
                              revalidate_request)
from main import app
from models import DecisionRevalidateRequest
from tests.helpers import MANIFEST, fixture_extraction, ingest, run, synthetic_extraction

pytestmark = pytest.mark.postgres


def test_all_15_fixtures_through_full_pipeline(decision_db):
    async def check():
        for record in MANIFEST:
            extraction = await fixture_extraction(record['filename'])
            decision = await ingest(decision_db,extraction)
            assert decision.status == record['expected_business_decision'],record['filename']
            print(record['filename'],decision.status.value)
        async with decision_db.sessions() as session:
            assert await session.scalar(select(func.count()).select_from(InvoiceRequest)) == 15
            assert await session.scalar(select(func.count()).select_from(Invoice)) == 10
    run(check())


def test_ten_parallel_invoices_post_once_each(decision_db):
    async def check():
        extractions = [await synthetic_extraction(f'CONCURRENT-{index}') for index in range(10)]
        results = await asyncio.gather(*(ingest(decision_db,extraction) for extraction in extractions))
        assert all(result.status == 'APPROVED' for result in results)
        async with decision_db.sessions() as session:
            po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number=='PO-2026-002'))
            assert po.amount_invoiced_to_date == Decimal('1000')
            assert await session.scalar(select(func.count()).select_from(InvoicePOAllocation)) == 10
            line = await session.scalar(select(POLineItem).where(POLineItem.po_id==po.id))
            assert line.qty_invoiced == Decimal('10')
    run(check())


def test_ten_parallel_retries_do_not_double_allocate(decision_db):
    async def check():
        extraction = await fixture_extraction('inv_perfect_01.pdf')
        async with decision_db.sessions() as session:
            await persist_extraction(session,extraction)
        async def decide():
            async with decision_db.sessions() as session:
                return await decide_request(session,extraction)
        results = await asyncio.gather(*(decide() for _ in range(10)))
        assert all(result == results[0] for result in results)
        async with decision_db.sessions() as session:
            po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number=='PO-2026-001'))
            assert po.amount_invoiced_to_date == Decimal('3229.20')
            assert await session.scalar(select(func.count()).select_from(InvoicePOAllocation)) == 1
            assert await session.scalar(select(func.count()).select_from(AuditLog).where(
                AuditLog.stage=='DECISION')) == 1
    run(check())


def test_parallel_capacity_checks_cannot_over_allocate(decision_db):
    async def check():
        async with decision_db.sessions.begin() as session:
            po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number=='PO-2026-002'))
            po.amount_authorized = Decimal('500')
        extractions = [await synthetic_extraction(f'CAPACITY-{index}') for index in range(10)]
        results = await asyncio.gather(*(ingest(decision_db,extraction) for extraction in extractions))
        assert sum(result.status == 'APPROVED' for result in results) == 5
        assert sum(result.status == 'REJECTED' for result in results) == 5
        async with decision_db.sessions() as session:
            po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number=='PO-2026-002'))
            assert po.amount_invoiced_to_date == Decimal('500')
    run(check())


def test_review_recomputes_split_po_and_stale_retry_is_rejected(decision_db):
    async def check():
        for suffix in 'ab':
            await ingest(decision_db,await fixture_extraction(f'inv_split_po_11{suffix}.pdf'))
        original = await ingest(decision_db,await fixture_extraction('inv_split_po_11c.pdf'))
        review = DecisionRevalidateRequest(invoice_id=original.invoice_id,expected_revision=1,
            corrections={'line_items':[{'description':'Compute Credits','quantity':'34','unit_price':'100',
                                        'line_total':'3400'}],'subtotal':'3400','total':'3400'},
            comment='Corrected billed quantity')
        async with decision_db.sessions() as session:
            revised = await revalidate_request(session,review,reviewer_id='test-reviewer')
            assert revised.status == 'APPROVED' and revised.revision == 2
            assert revised.request_id == original.request_id
            with pytest.raises(DecisionError,match='Invoice has changed'):
                await revalidate_request(session,review)
        async with decision_db.sessions() as session:
            po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number=='PO-2026-008'))
            assert po.amount_invoiced_to_date == Decimal('10000')
            line = await session.scalar(select(POLineItem).where(POLineItem.po_id==po.id))
            assert line.qty_invoiced == Decimal('100')
            assert await session.scalar(select(func.count()).select_from(ReviewAction)) == 3
            assert await session.scalar(select(func.count()).select_from(AuditLog).where(
                AuditLog.stage=='REVALIDATE')) == 1
    run(check())


def test_review_reverses_old_approval_and_self_is_not_duplicate(decision_db):
    async def check():
        extraction = await fixture_extraction('inv_slight_diff_02.pdf')
        original = await ingest(decision_db,extraction)
        async with decision_db.sessions() as session:
            unchanged = await revalidate_request(session,DecisionRevalidateRequest(
                invoice_id=original.invoice_id,expected_revision=1,corrections={}))
            assert unchanged.status == 'APPROVED_WITH_NOTES'
            rejected = await revalidate_request(session,DecisionRevalidateRequest(
                invoice_id=original.invoice_id,expected_revision=2,corrections={'tax':'60','total':'1060'}))
            assert rejected.status == 'REJECTED'
        async with decision_db.sessions() as session:
            po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number=='PO-2026-002'))
            assert po.amount_invoiced_to_date == 0
            assert await session.scalar(select(func.count()).select_from(InvoicePOAllocation)) == 0
    run(check())


def test_review_collision_rolls_back_without_touching_balances(decision_db):
    async def check():
        first = await ingest(decision_db,await fixture_extraction('inv_perfect_01.pdf'))
        second = await ingest(decision_db,await synthetic_extraction('OTHER'))
        async with decision_db.sessions() as session:
            with pytest.raises(DecisionError) as caught:
                await revalidate_request(session,DecisionRevalidateRequest(invoice_id=second.invoice_id,
                    expected_revision=1,corrections={'invoice_number':'INV-2026-001'}))
            assert caught.value.code == 'DUPLICATE_CORRECTION'
        async with decision_db.sessions() as session:
            invoice = await session.get(Invoice,second.invoice_id)
            assert invoice.invoice_number == 'INV-OTHER' and invoice.revision == 1
            assert await session.scalar(select(func.count()).select_from(InvoicePOAllocation)) == 2
    run(check())


def test_unknown_vendor_request_can_be_resolved_without_placeholder_vendor(decision_db):
    async def check():
        original = await ingest(decision_db,await fixture_extraction('inv_unknown_vendor_10.pdf'))
        assert original.status == 'NEEDS_REVIEW' and original.invoice_id is None
        async with decision_db.sessions() as session:
            revised = await revalidate_request(session,DecisionRevalidateRequest(request_id=original.request_id,
                expected_revision=1,corrections={'vendor_name':'Acme Corporation'}))
            assert revised.status == 'APPROVED' and revised.invoice_id is not None
            assert revised.request_id == original.request_id and revised.revision == 2
    run(check())


def test_request_id_hash_binding_and_tampered_extraction_rejection(decision_db):
    async def check():
        extraction = await fixture_extraction('inv_perfect_01.pdf')
        async with decision_db.sessions() as session:
            await persist_extraction(session,extraction)
            with pytest.raises(DecisionError) as caught:
                await reserve_extraction(session,extraction.request_id,'b'*64)
            assert caught.value.code == 'IDEMPOTENCY_CONFLICT'
            tampered = extraction.model_copy(deep=True)
            tampered.fields.total = Decimal('1')
            with pytest.raises(DecisionError) as caught:
                await decide_request(session,tampered)
            assert caught.value.code == 'EXTRACTION_MISMATCH'
    run(check())


def test_persistent_api_match_decide_and_revalidate(decision_db):
    import base64
    from uuid import uuid4
    from tests.helpers import FIXTURES
    client = TestClient(app)
    payload = {'request_id':str(uuid4()),'pipeline':'pdfplumber_only',
        'pdf_base64':base64.b64encode((FIXTURES/'invoices/inv_perfect_01.pdf').read_bytes()).decode()}
    extracted = client.post('/extract',json=payload)
    assert extracted.status_code == 200
    assert client.post('/extract',json=payload).json() == extracted.json()
    matched = client.post('/match-decide',json={'extraction':extracted.json()})
    assert matched.status_code == 200,matched.text
    assert matched.json()['status'] == 'APPROVED'
    assert client.post('/match-decide',json={'extraction':extracted.json()}).json() == matched.json()
    corrected = client.post('/revalidate',json={'invoice_id':matched.json()['invoice_id'],
        'expected_revision':1,'corrections':{}})
    assert corrected.status_code == 200,corrected.text
    assert corrected.json()['revision'] == 2 and corrected.json()['status'] == 'APPROVED'
    current = client.get('/invoices/'+matched.json()['invoice_id']).json()
    assert current['revision'] == 2 and current['decision'] == corrected.json()
    request_state = client.get('/requests/'+payload['request_id']).json()
    assert request_state['decision'] == corrected.json()
    ids,cursor = [],None
    while True:
        params = {'limit':2}
        if cursor:
            params['cursor'] = cursor
        response = client.get('/audit/'+matched.json()['invoice_id'],params=params)
        assert response.status_code == 200,response.text
        page = response.json()
        ids.extend(row['id'] for row in page['items'])
        cursor = page['next_cursor']
        if cursor is None:
            break
    assert len(ids) == len(set(ids)) == 10
