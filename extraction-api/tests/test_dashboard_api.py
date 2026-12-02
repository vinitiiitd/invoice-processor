import asyncio
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi.testclient import TestClient

from database import AuditLog, InvoiceRequest
from main import app


def seed(database):
    ids=[uuid4() for _ in range(3)]
    statuses=['APPROVED','NEEDS_REVIEW','REJECTED_DUPLICATE']
    async def insert():
        async with database.sessions.begin() as db:
            for i,(rid,status) in enumerate(zip(ids,statuses)):
                fields={'vendor_name':'Acme 100%' if i==0 else 'Other','invoice_number':f'TEST-{i}',
                    'currency':'USD','total':str(100+i*100),'line_items':[],'po_references':[]}
                db.add(InvoiceRequest(request_id=rid,file_hash=str(i)*64,status='COMPLETED',response_json={
                    'extraction':{'fields':fields},'current_extraction':{'fields':fields},
                    'decision':{'status':status},'latest_decision':{'status':status}}))
                now=datetime.now(timezone.utc)
                for stage,seconds in [('WEBHOOK',0),('EXTRACT',2),('MATCH_DECIDE',3),('STORE',4),('NOTIFY',5)]:
                    db.add(AuditLog(request_id=rid,stage=stage,action='SKIPPED_CACHED' if i==2 and stage=='NOTIFY' else 'COMPLETED',user_id='n8n:123',
                        created_at=now+timedelta(seconds=seconds),after_json={},before_json={}))
    asyncio.run(insert())
    return ids


def client(monkeypatch):
    monkeypatch.setenv('WORKFLOW_API_TOKEN','dashboard-test-token')
    return TestClient(app,headers={'X-Workflow-Token':'dashboard-test-token'})


def test_history_attempts_filters_sort_pagination(decision_db,monkeypatch):
    seed(decision_db)
    c=client(monkeypatch)
    body=c.get('/dashboard/invoices?page_size=2&sort=total&order=desc').json()
    assert body['total']==3 and len(body['items'])==2
    assert body['items'][0]['fields']['total']=='300'
    assert c.get('/dashboard/invoices?vendor=100%25').json()['total']==1
    assert c.get('/dashboard/invoices?status=NEEDS_REVIEW').json()['total']==1
    assert c.get('/dashboard/invoices?min_amount=200&max_amount=250').json()['total']==1
    assert c.get('/dashboard/invoices?search=TEST-0').json()['total']==1
    assert c.get('/dashboard/invoices?sort=unsafe').status_code==422
    assert c.get('/dashboard/invoices?date_from=2099-01-01').json()['total']==0
    assert TestClient(app).get('/dashboard/invoices').status_code==401


def test_measured_stats_original_decisions(decision_db,monkeypatch):
    seed(decision_db)
    body=client(monkeypatch).get('/dashboard/stats').json()
    assert body['total_processed']==3
    assert body['auto_approval_rate']==1/3
    assert body['review_rate']==1/3
    assert body['duplicate_prevented_usd']=='300'
    assert body['avg_processing_ms']==5000
    assert body['ai_cost_per_invoice'] is None


def test_status_evidence_detail_and_unknown_request(decision_db,monkeypatch):
    ids=seed(decision_db);c=client(monkeypatch)
    result=c.get('/workflow/status/'+str(ids[0])).json()
    assert result['status']=='completed'
    assert c.get('/workflow/status/'+str(ids[2])).json()['status']=='completed'
    stages={s['name']:s for s in result['stages']}
    assert stages['extract']['duration_ms']==2000
    assert stages['match']['status']==stages['decide']['status']=='completed'
    assert stages['decide']['duration_ms'] is None
    assert c.get('/dashboard/invoices/'+str(ids[0])).json()['fields']['invoice_number']=='TEST-0'
    assert c.get('/dashboard/invoices/'+str(uuid4())).status_code==404
    assert c.get('/workflow/status/'+str(uuid4())).json()['status']=='waiting'


def test_purchase_orders_and_vendors_endpoints(decision_db, monkeypatch):
    c = client(monkeypatch)
    assert TestClient(app).get('/dashboard/purchase-orders').status_code == 401
    assert TestClient(app).get('/dashboard/vendors').status_code == 401
    pos = c.get('/dashboard/purchase-orders').json()
    assert len(pos['items']) == 15
    po8 = next(item for item in pos['items'] if item['po_number'] == 'PO-2026-008')
    assert po8['amount_authorized'] == '10000.0000'
    assert po8['remaining_amount'] == '10000.0000'
    assert len(po8['receipts']) == 1
    vendors = c.get('/dashboard/vendors').json()
    assert vendors['items'][0]['vendor_name'] == 'Acme Corporation'
    assert 'Acme Corp' in vendors['items'][0]['aliases']
