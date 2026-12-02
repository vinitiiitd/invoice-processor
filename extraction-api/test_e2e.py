"""Day 6: reuse actual dashboard browser scenarios, then reconcile with PostgreSQL.

Set DASHBOARD_LIVE=1, DASHBOARD_URL, REVIEW_PASSWORD, WORKFLOW_API_TOKEN and
E2E_DATABASE_URL for a fresh isolated deployment. No live data is reset.
"""
import base64
from decimal import Decimal
import importlib.util
import json
import os
from pathlib import Path
import urllib.request

import psycopg
import pytest

ROOT=Path(__file__).resolve().parent.parent
spec=importlib.util.spec_from_file_location('day6_browser',ROOT/'dashboard/test_dashboard.py')
browser=importlib.util.module_from_spec(spec);spec.loader.exec_module(browser)
pytestmark=browser.pytestmark
browser_run=browser.browser_run
for name in dir(browser):
    if name.startswith('test_'): globals()[name]=getattr(browser,name)


def test_08_audit_and_analytics_match_postgresql():
    url=os.getenv('E2E_DATABASE_URL')
    if not url: pytest.fail('E2E_DATABASE_URL must identify the isolated browser-test database')
    base=os.getenv('DASHBOARD_URL','http://127.0.0.1:3001').rstrip('/')
    auth=base64.b64encode(f"reviewer:{os.environ['REVIEW_PASSWORD']}".encode()).decode()
    request=urllib.request.Request(base+'/api/stats',headers={'Authorization':'Basic '+auth})
    with urllib.request.urlopen(request) as response: stats=json.load(response)
    with psycopg.connect(url,options='-cdefault_transaction_read_only=on') as db:
        row=db.execute("""SELECT count(*),count(*) FILTER (WHERE response_json->'decision'->>'status' IN ('APPROVED','APPROVED_WITH_NOTES')),
            count(*) FILTER (WHERE response_json->'decision'->>'status'='NEEDS_REVIEW'),
            count(*) FILTER (WHERE response_json->'latest_decision'->>'status'='REJECTED_DUPLICATE')
            FROM invoice_requests""").fetchone()
        assert row[0]==stats['total_processed']==15
        assert row[1]/row[0]==stats['auto_approval_rate']
        assert row[2]/row[0]==stats['review_rate']
        assert row[3]==stats['duplicate_count']==4
        total=db.execute("""SELECT sum((response_json->'current_extraction'->'fields'->>'total')::numeric)
            FROM invoice_requests WHERE response_json->'latest_decision'->>'status'='REJECTED_DUPLICATE'""").fetchone()[0]
        assert Decimal(stats['duplicate_prevented_usd'])==total
        required={'WEBHOOK','FILE_VALIDATION','HASH_DUPLICATE_CHECK','EXTRACT','VALIDATE',
                  'BUSINESS_DUPLICATE_CHECK','MATCH_DECIDE','STORE','NOTIFY'}
        ids=db.execute('SELECT request_id FROM invoice_requests').fetchall()
        for (request_id,) in ids:
            logs=db.execute('SELECT stage,before_json,after_json,user_id FROM audit_logs WHERE request_id=%s',(request_id,)).fetchall()
            workflow=[r for r in logs if (r[3] or '').startswith('n8n:') and r[0] in required]
            assert required<={r[0] for r in workflow},str(request_id)
            assert all(r[1] is not None and r[2] is not None for r in workflow)
            # Core creation events can legitimately have no preceding state (null before_json).
        assert db.execute("SELECT count(*) FROM invoice_requests WHERE response_json->'current_extraction'->'fields'->>'invoice_number'='INV-2026-010' AND response_json->'latest_decision'->>'status'='APPROVED'").fetchone()[0]==1


def test_09_real_upload_rejects_hostile_files_and_protects_backend():
    from uuid import uuid4
    from urllib.error import HTTPError
    from test_security import pdf
    base=os.environ['DASHBOARD_URL'].rstrip('/')
    auth='Basic '+base64.b64encode(f"reviewer:{os.environ['REVIEW_PASSWORD']}".encode()).decode()
    for data,code in [(b'%PDF-1.7\nbroken','INVALID_PDF'),(pdf(encrypted=True),'PDF_ENCRYPTED'),
                      (b'%PDF-1.7\n'+b' '*(12*1024*1024),'INVALID_PDF')]:
        body=json.dumps({'request_id':str(uuid4()),'filename':'security.pdf',
            'file_base64':base64.b64encode(data).decode()}).encode()
        req=urllib.request.Request(base+'/api/upload',data=body,headers={
            'Authorization':auth,'Origin':base,'Content-Type':'application/json'})
        try: urllib.request.urlopen(req,timeout=60);pytest.fail('Hostile file was accepted')
        except HTTPError as error:
            assert error.code==422
            assert json.load(error)['error']['code']==code
    oversized=json.dumps({'request_id':str(uuid4()),'filename':'large.pdf',
        'file_base64':base64.b64encode(b'%PDF-1.7\n'+b' '*(20*1024*1024)).decode()}).encode()
    req=urllib.request.Request(base+'/api/upload',data=oversized,headers={
        'Authorization':auth,'Origin':base,'Content-Type':'application/json'})
    try: urllib.request.urlopen(req,timeout=60);pytest.fail('Oversized upload was accepted')
    except HTTPError as error: assert error.code==413
    api=os.getenv('E2E_API_URL','http://127.0.0.1:8001')
    req=urllib.request.Request(api+'/extract',data=b'{}',headers={'Content-Type':'application/json'})
    try: urllib.request.urlopen(req);pytest.fail('Internal endpoint accepted a missing credential')
    except HTTPError as error: assert error.code==401


def test_10_batch_scans_and_retry_keeps_original_request_id(browser_run):
    browser_run('batch-retry')
