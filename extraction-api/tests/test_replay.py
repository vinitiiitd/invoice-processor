import asyncio

from sqlalchemy import func, select

from database import AuditLog, GoodsReceipt, InvoicePOAllocation, InvoiceRequest, PurchaseOrder
from tests.helpers import fixture_extraction, ingest
from tests.test_dashboard_api import client


def test_split_po_replay_resolves_blockers_without_writing(decision_db, monkeypatch):
    async def prepare():
        for suffix in 'abc':
            result = await ingest(decision_db, await fixture_extraction(f'inv_split_po_11{suffix}.pdf'))
        return result

    async def snapshot(request_id):
        async with decision_db.sessions() as db:
            po = await db.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number == 'PO-2026-008'))
            receipt = await db.scalar(select(GoodsReceipt.line_items).where(GoodsReceipt.po_id == po.id))
            row = await db.get(InvoiceRequest, request_id)
            allocations = await db.scalar(select(func.count()).select_from(InvoicePOAllocation))
            audit = await db.scalar(select(func.count()).select_from(AuditLog))
            return po.amount_authorized, po.amount_invoiced_to_date, receipt, row.response_json, allocations, audit

    result = asyncio.run(prepare())
    assert result.status.value == 'NEEDS_REVIEW'
    before = asyncio.run(snapshot(result.request_id))
    c = client(monkeypatch)
    payload = {'request_id':str(result.request_id),'expected_revision':1,'po_number':'PO-2026-008',
               'po_authorized_amount':'10300.00'}
    partial = c.post('/replay', json=payload)
    assert partial.status_code == 200, partial.text
    assert partial.json()['preview']['status'] == 'NEEDS_REVIEW'
    assert any(reason['code']=='QUANTITY_EXCEEDS_RECEIVED' for reason in partial.json()['preview']['reasoning'])

    response = c.post('/replay', json={**payload,'receipt_line_num':1,'receipt_quantity':'103'})
    assert response.status_code == 200, response.text
    assert response.json()['preview']['status'] == 'NEEDS_REVIEW'
    assert any(r['code'] == 'QUANTITY_EXCEEDS_ORDERED' for r in response.json()['preview']['reasoning'])
    response = c.post('/replay', json={**payload,'receipt_line_num':1,'receipt_quantity':'103','ordered_quantity':'103'})
    assert response.status_code == 200
    result_json = response.json()
    assert result_json['recorded']['status'] == 'NEEDS_REVIEW'
    assert result_json['preview']['status'] == 'APPROVED'
    assert result_json['preview']['allocations'][0]['posted'] is False
    assert asyncio.run(snapshot(result.request_id)) == before
    assert c.post('/replay', json={**payload,'expected_revision':2}).status_code == 409
    assert c.post('/replay', json={**payload,'po_number':'PO-2026-009'}).status_code == 422
    assert c.post('/replay', json=payload,headers={'X-Workflow-Token':'invalid'}).status_code == 401


def test_exception_brief_and_correction_preview_follow_the_current_revision(decision_db, monkeypatch):
    async def prepare():
        return await ingest(decision_db, await fixture_extraction('inv_unknown_vendor_10.pdf'))

    result = asyncio.run(prepare())
    invoice = '/dashboard/invoices/' + str(result.request_id)
    c = client(monkeypatch)
    draft = {'owner':'AP','next_action':'Confirm the legal vendor name with Procurement.',
             'expected_revision':1,'expected_version':0,'due_date':'2026-12-04'}
    created = c.post(invoice+'/exception-brief', json=draft)
    assert created.status_code == 200, created.text
    assert created.json()['version'] == 1
    assert c.post(invoice+'/exception-brief',json=draft).status_code == 409
    modified = c.post(invoice+'/exception-brief', json={**draft,'expected_version':1,'owner':'Buyer'})
    assert modified.json()['version'] == 2
    assert c.get(invoice).json()['exception_brief']['owner'] == 'Buyer'
    async def audit():
        async with decision_db.sessions() as db:
            return (await db.scalars(select(AuditLog).where(AuditLog.request_id==result.request_id,
                AuditLog.stage=='EXCEPTION_BRIEF').order_by(AuditLog.created_at))).all()
    events = asyncio.run(audit())
    assert [event.action for event in events] == ['CREATED','UPDATED']
    assert events[1].before_json['owner'] == 'AP'
    assert events[1].after_json['owner'] == 'Buyer'

    scenario = {'request_id':str(result.request_id),'expected_revision':1,
                'corrections':{'vendor_name':'Acme Corporation'}}
    preview = c.post('/replay', json=scenario)
    assert preview.status_code == 200, preview.text
    assert preview.json()['preview']['status'] == 'APPROVED'
    assert c.get(invoice).json()['decision']['status'] == 'NEEDS_REVIEW'
    reviewed = c.post('/revalidate', json=scenario)
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()['status'] == 'APPROVED'
    assert c.get(invoice).json()['exception_brief'] is None
    assert c.post(invoice+'/exception-brief', json={**draft,'expected_version':2}).status_code == 409
