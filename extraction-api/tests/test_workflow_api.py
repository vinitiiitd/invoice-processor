import base64
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select

from database import AuditLog, PurchaseOrder, WorkflowNotification
from main import app
from tests.helpers import FIXTURES, run

pytestmark = pytest.mark.postgres


@pytest.fixture
def workflow_client(decision_db,monkeypatch,tmp_path):
    monkeypatch.setenv('WORKFLOW_API_TOKEN','test-workflow-api-token-that-is-not-a-real-secret')
    monkeypatch.setenv('UPLOAD_DIR',str(tmp_path/'uploads'))
    monkeypatch.delenv('REVIEW_PASSWORD',raising=False)
    with TestClient(app) as client:
        client.headers['X-Workflow-Token'] = 'test-workflow-api-token-that-is-not-a-real-secret'
        client.headers['X-Execution-ID'] = 'unit-execution'
        yield client


def upload(client,name='inv_perfect_01.pdf',request_id=None):
    payload = {'request_id':str(request_id or uuid4()),'filename':name,
        'file_base64':base64.b64encode((FIXTURES/'invoices'/name).read_bytes()).decode()}
    response = client.post('/workflow/validate-file',json=payload)
    assert response.status_code == 200,response.text
    extraction = client.post('/extract',json={'request_id':payload['request_id'],
        'pdf_base64':payload['file_base64'],'pipeline':'pdfplumber_tesseract'})
    assert extraction.status_code == 200,extraction.text
    decision = client.post('/match-decide',json={'extraction':extraction.json()})
    assert decision.status_code == 200,decision.text
    return payload,extraction.json(),decision.json()


def test_hash_cache_duplicate_and_conflict_return_existing(workflow_client):
    client = workflow_client
    payload,extraction,decision = upload(client)
    cached = client.post('/workflow/check-hash',json={'request_id':payload['request_id'],'file_hash':extraction['file_hash']})
    assert cached.json()['kind']=='decided' and cached.json()['decision']==decision
    duplicate = client.post('/workflow/check-hash',json={'request_id':str(uuid4()),'file_hash':extraction['file_hash']})
    assert duplicate.json()['decision']['status']=='REJECTED_DUPLICATE'
    conflict = client.post('/workflow/check-hash',json={'request_id':payload['request_id'],'file_hash':'b'*64})
    assert conflict.status_code==409 and conflict.json()['existing']['decision']==decision


def test_preinvoice_audit_reconciles_and_events_replay(workflow_client,decision_db):
    request_id = uuid4()
    event = {'request_id':str(request_id),'event_id':'execution-1:WEBHOOK:0','stage':'WEBHOOK',
        'action':'COMPLETED','before_json':{},'after_json':{'received':True},'user_id':'n8n:execution-1'}
    first = workflow_client.post('/audit-log',json=event)
    assert first.status_code==200,first.text
    assert workflow_client.post('/audit-log',json=event).json()['replayed']
    _,_,decision = upload(workflow_client,request_id=request_id)
    events = workflow_client.get('/workflow/audit/'+str(request_id)).json()['items']
    event = next(row for row in events if row['stage']=='WEBHOOK')
    assert event['invoice_id']==decision['invoice_id']


def test_unknown_vendor_review_preview_and_replay(workflow_client):
    client = workflow_client
    payload,_,decision = upload(client,'inv_unknown_vendor_10.pdf')
    assert decision['invoice_id'] is None and decision['status']=='NEEDS_REVIEW'
    data = client.get('/review-data/'+payload['request_id']).json()
    assert data['pages']==[{'width':612.0,'height':792.0}]
    assert client.get('/review-page/'+payload['request_id']+'/1').content.startswith(b'\x89PNG')
    submission = {'request_id':payload['request_id'],'expected_revision':1,
        'corrections':{'vendor_name':'Acme Corporation'},'comment':'Mapped to allowlisted vendor',
        'action':'approve','review_id':str(uuid4()),'review_token':data['review_token']}
    verified = client.post('/workflow/review-check',json=submission)
    assert verified.status_code==200,verified.text
    review = client.post('/revalidate',json=verified.json()['review'])
    assert review.status_code==200,review.text
    assert review.json()['status']=='APPROVED' and review.json()['revision']==2
    history = client.get('/audit/'+review.json()['invoice_id']).json()['items']
    correction = next(event for event in history if event['stage']=='REVIEW')
    assert correction['before_json']['vendor_name']=='Unlisted Supply Company'
    assert client.post('/revalidate',json=verified.json()['review']).json()==review.json()
    bad = client.post('/workflow/review-check',json={**submission,'review_token':'invalid'})
    assert bad.status_code==403


def test_manual_actions_and_notification_idempotency(workflow_client,decision_db):
    client = workflow_client
    payload,_,decision = upload(client)
    notify = lambda:client.post('/workflow/notify',json={'request_id':payload['request_id']})
    first = notify()
    assert first.status_code==200,first.text
    assert notify().json()['notification_id']==first.json()['notification_id']
    revision = 1
    for action,expected in [('request_clarification','NEEDS_REVIEW'),('approve','APPROVED'),('reject','REJECTED')]:
        data = client.get('/review-data/'+payload['request_id']).json()
        review = client.post('/revalidate',json={'request_id':payload['request_id'],
            'expected_revision':revision,'corrections':{},'action':action,'comment':'Recorded review action',
            'review_id':str(uuid4())})
        assert review.status_code==200,review.text
        assert review.json()['status']==expected
        revision += 1
        assert notify().json()['revision']==revision
    async def check():
        async with decision_db.sessions() as session:
            po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.po_number=='PO-2026-001'))
            assert po.amount_invoiced_to_date==0
            assert await session.scalar(select(func.count()).select_from(WorkflowNotification))==4
    run(check())


def test_review_approve_does_not_override_business_policy(workflow_client):
    client = workflow_client
    payload,_,decision = upload(client,'inv_large_diff_03.pdf')
    result = client.post('/revalidate',json={'request_id':payload['request_id'],'expected_revision':1,
        'corrections':{},'action':'approve','comment':'Reviewed; policy still applies'})
    assert result.json()['status']=='REJECTED'


def test_workflow_auth_and_review_login(workflow_client,monkeypatch):
    client = workflow_client
    assert client.post('/workflow/store',json={'request_id':str(uuid4())},
        headers={'X-Workflow-Token':'bad'}).status_code==401
    monkeypatch.setenv('REVIEW_PASSWORD','test-review-password')
    assert client.get('/review').status_code==401
    assert client.get('/review',auth=('reviewer','test-review-password')).status_code==200


def test_migration_can_be_applied_twice(decision_db):
    from sqlalchemy import text
    source = (Path(__file__).resolve().parents[2]/'migrations/004_workflow.sql').read_text().strip()
    source = source.removeprefix('BEGIN;').removesuffix('COMMIT;')
    async def check():
        for _ in range(2):
            async with decision_db.engine.begin() as connection:
                await connection.exec_driver_sql(source)
    run(check())
