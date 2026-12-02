"""n8n workflow contracts and optional live webhook integration.

Live checks require WORKFLOW_WEBHOOK_URL, WORKFLOW_API_URL, WORKFLOW_API_TOKEN and
a freshly seeded test deployment. No database is reset or deleted by this script.
"""
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from uuid import uuid4

import httpx
import pytest

ROOT = Path(__file__).resolve().parent
N8N = ROOT.parent/'n8n'
FIXTURES = ROOT/'test_fixtures'


def test_workflow_exports_are_connected_and_use_credentials():
    for filename in ('invoice_processing.json','invoice_review.json','email_intake.json'):
        workflow = json.loads((N8N/'workflows'/filename).read_text())
        nodes = {node['name']:node for node in workflow['nodes']}
        assert len(nodes)==len(workflow['nodes'])
        reachable = {node['name'] for node in workflow['nodes']
                     if node['type'] in {'n8n-nodes-base.webhook','n8n-nodes-base.emailReadImap'}}
        previous = None
        while previous != reachable:
            previous = set(reachable)
            for source in list(reachable):
                for outputs in workflow['connections'].get(source,{}).get('main',[]):
                    for edge in outputs:
                        assert edge['node'] in nodes
                        reachable.add(edge['node'])
        assert reachable==set(nodes),set(nodes)-reachable
        for node in nodes.values():
            if node['type']=='n8n-nodes-base.httpRequest':
                assert node['parameters']['authentication']=='genericCredentialType'
                assert node['credentials']['httpHeaderAuth']['id']=='invoiceWorkflowApi'
        assert workflow['settings']['saveDataSuccessExecution']=='none'


def test_extract_router_backoff_polling_and_conflict():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is needed to execute the actual workflow router code')
    script = (N8N/'code/route_extract.js').read_text()
    program = '''const source=JSON.parse(process.argv[1]);
const route=(context,response)=>new Function('$','$input',source)(()=>({last:()=>({json:context})}),{first:()=>({json:response})})[0].json;
let a=route({extract_attempt:0},{statusCode:503,body:{error:{code:'BUSY'}}});
let b=route(a,{statusCode:503,body:{error:{code:'BUSY'}}});
let c=route(b,{statusCode:503,body:{error:{code:'BUSY'}}});
if(a.wait_seconds!==5||b.wait_seconds!==15||c.route!=='error')throw Error('Retry sequence');
let p=route({polls:0},{statusCode:202,headers:{'retry-after':'7'},body:{}});
if(p.route!=='poll'||p.wait_seconds!==7)throw Error('Retry-After');
let q=route({polls:90},{statusCode:202,body:{}});if(q.http_status!==504)throw Error('Polling bound');
let d=route({},{statusCode:409,body:{error:{code:'IDEMPOTENCY_CONFLICT'}}});if(d.route!=='recheck')throw Error('Conflict provenance');
console.log('PASS: 5s/15s retries, bounded Retry-After polling, conflict recheck');'''
    subprocess.run([node,'-e',program,json.dumps(script)],check=True,capture_output=True,text=True)


@pytest.fixture(scope='module')
def live_workflow():
    webhook = os.getenv('WORKFLOW_WEBHOOK_URL')
    api = os.getenv('WORKFLOW_API_URL')
    token = os.getenv('WORKFLOW_API_TOKEN')
    if not (webhook and api and token):
        pytest.skip('Set WORKFLOW_WEBHOOK_URL, WORKFLOW_API_URL and WORKFLOW_API_TOKEN for live n8n checks')
    with httpx.Client(timeout=240,headers={'X-Workflow-Token':token}) as client:
        yield client,webhook.rstrip('/'),api.rstrip('/'),{}


def test_all_15_webhook_decisions(live_workflow):
    client,webhook,api,results = live_workflow
    manifest = json.loads((FIXTURES/'manifest.json').read_text())
    for record in manifest:
        request_id = str(uuid4())
        payload = {'request_id':request_id,'filename':record['filename'],
            'file_base64':base64.b64encode((FIXTURES/'invoices'/record['filename']).read_bytes()).decode()}
        for attempt in range(16):
            response = client.post(webhook+'/invoice-upload',json=payload)
            if response.status_code!=404 or 'webhook' not in response.text.lower() or attempt==15:
                break
            time.sleep(1)  # Readiness can precede webhook registration during startup.
        assert response.status_code==200,(record['filename'],response.text)
        decision = response.json()
        assert decision['status']==record['expected_business_decision'],(record['filename'],decision)
        results[record['filename']] = {'payload':payload,'decision':decision}
        print(record['filename'],decision['status'])


def test_same_id_replays_without_extract_or_match_post(live_workflow):
    client,webhook,api,results = live_workflow
    if not results:
        pytest.skip('Run all workflow integration checks in source order')
    original = results['inv_perfect_01.pdf']
    replay = client.post(webhook+'/invoice-upload',json=original['payload'])
    assert replay.status_code==200,replay.text
    assert replay.json()==original['decision']
    events = client.get(api+'/workflow/audit/'+original['payload']['request_id']).json()['items']
    extracts = [event for event in events if event['stage']=='EXTRACT' and event['action']=='COMPLETED']
    assert len(extracts)==1
    assert any(event['stage']=='MATCH_DECIDE' and event['action']=='SKIPPED_CACHED' for event in events)


def test_audit_trails_cover_all_stages(live_workflow):
    client,_,api,results = live_workflow
    if not results:
        pytest.skip('Run all workflow integration checks in source order')
    expected = {'WEBHOOK','FILE_VALIDATION','HASH_DUPLICATE_CHECK','EXTRACT','VALIDATE',
                'BUSINESS_DUPLICATE_CHECK','MATCH_DECIDE','STORE','NOTIFY'}
    for value in results.values():
        response = client.get(api+'/workflow/audit/'+value['payload']['request_id'])
        assert response.status_code==200,response.text
        entries = response.json()['items']
        assert expected <= {entry['stage'] for entry in entries}
        assert all(entry['user_id'].startswith('n8n:') for entry in entries if entry['stage']=='WEBHOOK')


def test_unknown_vendor_human_review_approves(live_workflow):
    client,webhook,api,results = live_workflow
    if not results:
        pytest.skip('Run all workflow integration checks in source order')
    original = results['inv_unknown_vendor_10.pdf']
    request_id = original['payload']['request_id']
    password = os.getenv('REVIEW_PASSWORD')
    auth = ('reviewer',password) if password else None
    data = client.get(api+'/review-data/'+request_id,auth=auth)
    assert data.status_code==200,data.text
    payload = {'request_id':request_id,'expected_revision':1,'corrections':{'vendor_name':'Acme Corporation'},
        'comment':'Resolved vendor from source invoice','action':'approve','review_id':str(uuid4()),
        'review_token':data.json()['review_token']}
    response = client.post(webhook+'/invoice-review',json=payload)
    assert response.status_code==200,response.text
    assert response.json()['status']=='APPROVED' and response.json()['revision']==2
    assert response.json()['invoice_id'] is not None
    replay = client.post(webhook+'/invoice-review',json=payload)
    assert replay.status_code==200 and replay.json()==response.json()
    entries = client.get(api+'/workflow/audit/'+request_id).json()['items']
    assert {'HUMAN_REVIEW','REVALIDATE'} <= {event['stage'] for event in entries}
    assert all(event['invoice_id']==response.json()['invoice_id'] for event in entries)


def test_large_upload_bytes_do_not_propagate_through_code_node_contexts():
    workflow=json.loads((N8N/'workflows/invoice_processing.json').read_text())
    nodes={n['name']:n for n in workflow['nodes']}
    source=nodes['Initialize']['parameters']['jsCode']
    program="""const code=JSON.parse(process.argv[1]);
const input={request_id:'bdd640fb-0667-4ad1-9c80-317fa3b1799d',filename:'large.pdf',file_base64:'x'.repeat(1000000)};
const result=new Function('$input',code)({first:()=>({json:{body:input}})})[0].json;
if('file_base64' in result||JSON.stringify(result).length>1024)throw Error('Upload bytes leaked into workflow stage contexts');
if(result.request_id!==input.request_id)throw Error('Request ID lost');
"""
    subprocess.run(['node','-e',program,json.dumps(source)],check=True,capture_output=True,text=True)
    for name in ['Extract','File Validation']:
        assert "$('Upload Webhook').first().json.body.file_base64" in nodes[name]['parameters']['jsonBody']
