"""Reproductions of failures observed through invoice intake and human review."""
import asyncio
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from database import AuditLog, InvoicePOAllocation, InvoiceRequest, PurchaseOrder
from extract_pdf import parse_text
from models import DecisionRevalidateRequest, InvoiceFields, LineItem
from decision_service import revalidate_request
from tests.helpers import fixture_extraction, ingest, run, synthetic_extraction
from tests.test_dashboard_api import client
from validate import arithmetic_consistent


def test_dates_and_po_ids_require_source_context():
    fields = parse_text("Invoice number: INV-WAIT-PO-901\nService period ended: 2026-09-30\n"
                        "Due date: 2026-10-31\nPO-2026-901")
    assert fields.invoice_date is None
    assert str(fields.due_date) == '2026-10-31'
    assert fields.po_references == ['PO-2026-901']


@pytest.mark.parametrize('line,subtotal,valid', [('105','105',True), ('100','100',True), ('97','100',False)])
def test_included_tax_disclosed_separately(line, subtotal, valid):
    fields = InvoiceFields(tax_mode='embedded', subtotal=subtotal, tax='5', total='105',
        line_items=[LineItem(description='Meter service',quantity=1,unit_price=line,line_total=line)])
    assert arithmetic_consistent(fields) is valid


@pytest.mark.parametrize('currency,other_vendor,code', [('USD',True,'PO_VENDOR_MISMATCH'),
                                                      ('EUR',False,'PO_CURRENCY_MISMATCH')])
def test_exact_order_takes_precedence_over_fuzzy(decision_db,currency,other_vendor,code):
    async def check():
        reference = 'PO-2026-002A'
        async with decision_db.sessions.begin() as db:
            db.add(PurchaseOrder(id=uuid4(),po_number=reference,vendor_id=uuid4() if other_vendor else
                UUID('8ccc21ae-4638-5b09-a7fe-f0fef9562901'),vendor_name='Registered supplier',currency=currency,
                status='OPEN',amount_authorized=1000))
        result = await ingest(decision_db, await synthetic_extraction('EXACT-OWNER',po=reference))
        assert result.status == 'NEEDS_REVIEW'
        assert code in {reason['code'] for reason in result.reasoning}
        async with decision_db.sessions() as db:
            assert await db.scalar(select(func.count()).select_from(InvoicePOAllocation)) == 0
            assert await db.scalar(select(func.sum(PurchaseOrder.amount_invoiced_to_date))) == 0
    run(check())


@pytest.mark.parametrize('description,currency', [('Office furniture','USD'), ('Monthly electricity','EUR')])
def test_utility_policy_requires_category_and_currency(decision_db,description,currency):
    async def check():
        doc = await synthetic_extraction('UTILITY',po=None,unit_price='420')
        doc.fields.vendor_name = 'Metro Power & Grid'
        doc.fields.currency = currency
        doc.fields.line_items[0].description = description
        result = await ingest(decision_db,doc)
        assert result.status == 'NEEDS_REVIEW'
        assert any(r['code']=='NON_PO_APPROVAL_REQUIRED' for r in result.reasoning)
    run(check())


def test_pending_identical_uploads_have_one_review_and_preserve_evidence(decision_db):
    async def check():
        pdf = await fixture_extraction('inv_unknown_vendor_10.pdf')
        copy = pdf.model_copy(deep=True)
        copy.request_id = uuid4()
        results = await asyncio.gather(ingest(decision_db,pdf),ingest(decision_db,copy))
        original = next(r for r in results if r.status=='NEEDS_REVIEW')
        duplicate = next(r for r in results if r.status=='REJECTED_DUPLICATE')
        assert duplicate.conflicts[0]['existing_request_id'] == str(original.request_id)
        assert original.invoice_id is None
        full_form = pdf.fields.model_copy(update={'vendor_name':'Acme Corporation'})
        async with decision_db.sessions() as db:
            corrected = await revalidate_request(db,DecisionRevalidateRequest(request_id=original.request_id,
                expected_revision=1,corrections=full_form,comment='Verified seller in procurement records.'))
            assert corrected.status == 'APPROVED'
            stored = (await db.get(InvoiceRequest,original.request_id)).response_json['current_extraction']
            assert set(stored['source_evidence']) == set(pdf.source_evidence)-{'vendor_name'}
            assert stored['source_evidence']['invoice_number']
            assert stored['source_evidence']['line_items.0.description']
    run(check())


def test_import_finds_late_invoice_and_limits_reprocessing(decision_db, monkeypatch):
    from datetime import datetime, timedelta, timezone
    async def prepare():
        async with decision_db.sessions.begin() as db:
            for index in range(55):
                db.add(InvoiceRequest(request_id=uuid4(),file_hash=f'{index:064x}',status='COMPLETED',
                    created_at=datetime.now(timezone.utc)-timedelta(days=1),response_json={
                        'latest_decision':{'status':'NEEDS_REVIEW','revision':1,'reasoning':[
                            {'code':'CLARIFICATION_REQUESTED'}]}}))
        return await ingest(decision_db,await synthetic_extraction('WAIT-PO-901', po='PO-2026-901'))
    waiting = run(prepare())
    c = client(monkeypatch)
    header = 'po_number,vendor_name,currency,amount_authorized,line_num,description,qty_ordered,unit_price\n'
    response = c.post('/dashboard/purchase-orders/import',json={'csv_text':
        header+'PO-2026-901,Acme Corporation,USD,100,1,Platform Support,1,100'})
    assert response.status_code == 200,response.text
    assert response.json()['reprocessed'] == [{'request_id':str(waiting.request_id),
                                              'previous_status':'NEEDS_REVIEW','new_status':'APPROVED'}]


def test_vendor_approval_is_idempotent_and_audited(decision_db,monkeypatch):
    c = client(monkeypatch)
    rid = uuid4()
    payload = {'request_id':str(rid),'vendor_name':'Tower Inspections','po_mandatory':True}
    assert c.post('/dashboard/vendors/approve',json=payload).json()['already_exists'] is False
    assert c.post('/dashboard/vendors/approve',json=payload).json()['already_exists'] is True
    async def check():
        async with decision_db.sessions() as db:
            logs = list(await db.scalars(select(AuditLog).where(AuditLog.request_id==rid)))
            assert len(logs)==1 and logs[0].stage=='VENDOR_MASTER'
            assert logs[0].after_json['vendor_name']==payload['vendor_name']
    run(check())


def test_dashboard_cost_counts_only_provider_billing(decision_db,monkeypatch):
    from tests.test_dashboard_api import seed
    ids = seed(decision_db)
    async def telemetry(calls):
        async with decision_db.sessions.begin() as db:
            row = await db.get(InvoiceRequest,ids[0])
            data = dict(row.response_json)
            data['extraction'] = {**data['extraction'],'llm_calls':calls}
            row.response_json = data
    client_api = client(monkeypatch)
    paid = {'cost_source':'provider_billing','billed_cost_usd':'0.03'}
    run(telemetry([paid]))
    assert client_api.get('/dashboard/stats').json()['ai_cost_per_invoice']==0.01
    run(telemetry([paid,{'cost_source':'unavailable','billed_cost_usd':None}]))
    assert client_api.get('/dashboard/stats').json()['ai_cost_per_invoice'] is None
