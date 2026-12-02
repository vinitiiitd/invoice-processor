#!/usr/bin/env python3
"""Build reproducible n8n 2.49.7 workflow exports; never embed credentials."""
import argparse
import hashlib
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

ROOT = Path(__file__).resolve().parent
CREDENTIAL = {'httpHeaderAuth':{'id':'invoiceWorkflowApi','name':'Invoice Workflow API'}}


class Workflow:
    def __init__(self,name,identifier,api_url):
        self.name,self.identifier,self.api_url = name,identifier,api_url.rstrip('/')
        self.nodes,self.connections = [],{}

    def node(self,name,kind,parameters,version=1,**settings):
        position = [len(self.nodes)%12*240,len(self.nodes)//12*300]
        self.nodes.append({'id':str(uuid5(NAMESPACE_URL,self.identifier+'/'+name)),
            'name':name,'type':'n8n-nodes-base.'+kind,'typeVersion':version,
            'position':position,'parameters':parameters,**settings})
        return name

    def connect(self,source,target,index=0):
        outputs = self.connections.setdefault(source,{'main':[]})['main']
        while len(outputs)<=index:
            outputs.append([])
        outputs[index].append({'node':target,'type':'main','index':0})

    def code(self,name,source):
        return self.node(name,'code',{'jsCode':source},2)

    def http(self,name,path,body):
        return self.node(name,'httpRequest',{'method':'POST','url':self.api_url+path,
            'authentication':'genericCredentialType','genericAuthType':'httpHeaderAuth',
            'sendHeaders':True,'headerParameters':{'parameters':[{'name':'X-Execution-ID','value':'={{ $execution.id }}'}]},
            'sendBody':True,'contentType':'json','specifyBody':'json','jsonBody':'={{ JSON.stringify('+body+') }}',
            'options':{'timeout':120000,'response':{'response':{'fullResponse':True,'neverError':True,'responseFormat':'json'}}}},
            4.2,credentials=CREDENTIAL,onError='continueRegularOutput')

    def switch(self,name,values,field='route'):
        return self.node(name,'switch',{'rules':{'values':[{'conditions':{
            'options':{'caseSensitive':True,'leftValue':'','typeValidation':'strict','version':2},
            'conditions':[{'leftValue':'={{ $json.'+field+' }}','rightValue':value,
                           'operator':{'type':'string','operation':'equals'}}],'combinator':'and'},
            'renameOutput':True,'outputKey':value} for value in values]},'options':{'fallbackOutput':'extra'}},3.2)

    def audit(self,name,stage,source,action=None):
        stage_expr = json.dumps(stage)
        action_expr = json.dumps(action) if action else "(c.skipped ? 'SKIPPED_CACHED' : (c.route === 'retry' ? 'RETRY_SCHEDULED' : (c.route === 'poll' ? 'PROCESSING' : (c.route === 'error' ? 'FAILED' : 'COMPLETED'))))"
        body = "({request_id:c.request_id,invoice_id:c.decision?.invoice_id || c.decision?.existing_invoice_id || null,"+\
            "event_id:String($execution.id)+':"+name+":'+String($runIndex),stage:"+stage_expr+",action:"+action_expr+","+\
            "user_id:'n8n:'+String($execution.id),before_json:{file_hash:c.file_hash||null},after_json:{route:c.route,http_status:c.http_status,status:c.decision?.status,"+\
            "revision:c.decision?.revision,attempt:c.extract_attempt||0,polls:c.polls||0,wait_seconds:c.wait_seconds,changed_fields:Object.keys(c.review?.corrections||{}),"+\
            "review_action:c.review?.action,error:c.error||null}})"
        body = body.replace('c.',"$('"+source+"').last().json.")
        # n8n's expression splitter treats adjacent closing braces as a delimiter.
        body = body.replace('}}','} }')
        audit = self.http(name,'/audit-log',body)
        restore = self.code('After '+name,"const r=$input.first().json;if(r.error || Number(r.statusCode||200)>=400) throw new Error('Audit persistence failed: '+String(r.statusCode||0)+' '+String(r.body?.error?.code||r.error?.message||r.error||'unknown'));return [{json:$('"+source+"').last().json}];")
        self.connect(source,audit)
        self.connect(audit,restore)
        return restore

    def stage(self,label,path,body,assign=''):
        prepare = self.code(label+' State','return $input.all();')
        http = self.http(label,path,body)
        route = self.code('Route '+label,"const c=$('"+prepare+"').last().json;const r=$input.first().json;const b=r.body??r;const s=Number(r.statusCode||(r.error?503:200));const out={...c,skipped:false,route:s>=200&&s<300?'next':'error',http_status:s};"+
            "if(out.route==='error')out.error=b.error||{code:'UPSTREAM_ERROR',message:'Stage failed'};else{"+assign+"}return [{json:out}];")
        self.connect(prepare,http)
        self.connect(http,route)
        return prepare,route

    def guarded(self,label,stage,route,next_node):
        restore = self.audit('Audit '+label,stage,route)
        gate = self.switch(label+' Result',['next'])
        self.connect(restore,gate)
        self.connect(gate,next_node,0)
        self.connect(gate,'Respond Error',1)

    def finish(self):
        branch = self.code('Branch Decision',"const c=$input.first().json;const s=c.decision?.status;return [{json:{...c,route:'next',branch:['APPROVED','APPROVED_WITH_NOTES'].includes(s)?'approved':s==='NEEDS_REVIEW'?'review':'rejected'}}];")
        gate = self.switch('Decision Branch',['approved','review','rejected'],'branch')
        self.connect(branch,gate)
        store,state = self.stage('Store Committed Result','/workflow/store','{request_id:$json.request_id}','out.decision=b.decision;')
        for index,(name,stage) in enumerate([('Approved','BRANCH_APPROVED'),('Human Review Queue','HUMAN_REVIEW'),('Rejected','BRANCH_REJECTED')]):
            anchor = self.code(name+' State','return $input.all();')
            self.connect(gate,anchor,index)
            self.connect(self.audit('Audit '+name,stage,anchor),store)
        self.connect(gate,'Respond Error',3)
        notify,notify_route = self.stage('Notify','/workflow/notify','{request_id:$json.request_id}','out.final=b;out.decision=b;')
        self.guarded('Store','STORE',state,notify)
        restored = self.audit('Audit Notify','NOTIFY',notify_route)
        result_gate = self.switch('Notify Result',['next'])
        self.connect(restored,result_gate)
        success = self.node('Respond Result','respondToWebhook',{'respondWith':'json','responseBody':'={{ $json.final }}',
            'options':{'responseCode':200}},1.4)
        self.connect(result_gate,success)
        self.connect(result_gate,'Respond Error',1)
        return branch

    def export(self):
        return {'id':self.identifier,'name':self.name,'active':False,
            'versionId':str(uuid5(NAMESPACE_URL,self.identifier+'/'+hashlib.sha256(json.dumps([self.nodes,self.connections],sort_keys=True).encode()).hexdigest())),'nodes':self.nodes,
            'connections':self.connections,'settings':{'executionOrder':'v1','executionTimeout':600,
                'saveDataSuccessExecution':'none','saveDataErrorExecution':'none','saveManualExecutions':False},
            'pinData':{},'tags':[]}


def errors(workflow):
    workflow.node('Respond Error','respondToWebhook',{'respondWith':'json',
        'responseBody':"={{ {request_id:$json.request_id,error:$json.error||{code:'WORKFLOW_ERROR',message:'Workflow failed'},existing:$json.existing||null} }}",
        'options':{'responseCode':'={{ Number($json.http_status)>=400 ? Number($json.http_status) : 502 }}'}},1.4)


def upload_workflow(api_url):
    w = Workflow('Invoice processing - Day 4','invoiceUploadDay4',api_url)
    errors(w)
    hook = w.node('Upload Webhook','webhook',{'httpMethod':'POST','path':'invoice-upload',
        'authentication':'headerAuth','responseMode':'responseNode','options':{}},2,credentials=CREDENTIAL,
        webhookId=str(uuid5(NAMESPACE_URL,'invoice-upload-day4')))
    initialize = w.code('Initialize',"const b=$input.first().json.body||{};const valid=typeof b.request_id==='string'&&b.request_id.length===36&&/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(b.request_id||'');return [{json:{request_id:valid?b.request_id:null,filename:typeof b.filename==='string'?b.filename.slice(0,256):null,extract_attempt:0,polls:0,route:valid?'next':'error',http_status:valid?200:400,error:valid?null:{code:'INVALID_REQUEST_ID',message:'Supply a UUID v4 request_id'}}}];")
    w.connect(hook,initialize)
    valid = w.switch('Valid Request ID',['next'])
    w.connect(initialize,valid)
    file_state,file_route = w.stage('File Validation','/workflow/validate-file',
        "{request_id:$json.request_id,file_base64:$('Upload Webhook').first().json.body.file_base64,filename:$json.filename}",
        'out.file_hash=b.file_hash;out.page_count=b.page_count;out.error=null;delete out.file_base64;')
    intake = w.audit('Audit Webhook','WEBHOOK',initialize)
    w.connect(valid,'Audit Webhook',0)
    # audit() connected Initialize directly; only the ID-valid gate should enter it.
    w.connections[initialize]['main'][0] = [entry for entry in w.connections[initialize]['main'][0] if entry['node']!='Audit Webhook']
    w.connect(intake,file_state)
    w.connect(valid,'Respond Error',1)
    hash_state = w.code('Hash State','return $input.all();')
    hash_http = w.http('Hash Duplicate Check','/workflow/check-hash','{request_id:$json.request_id,file_hash:$json.file_hash}')
    hash_route = w.code('Route Hash',"const c=$('Hash State').last().json;const r=$input.first().json;const b=r.body??r;const s=Number(r.statusCode||(r.error?503:200));const out={...c,http_status:s,error:null};if(s===202||b.kind==='processing'){out.polls=(c.polls||0)+1;out.wait_seconds=Math.max(1,Math.min(30,Number(r.headers?.['retry-after']||b.retry_after||2)));out.route=out.polls<=90?'poll':'error';if(out.route==='error'){out.http_status=504;out.error={code:'PROCESSING_TIMEOUT',message:'Polling limit reached'};}}else if(s>=400){out.route='error';out.error=b.error||{code:'HASH_CHECK_FAILED',message:'Hash check failed'};out.existing=b.existing||null;}else if(b.kind==='failed'){out.route='error';out.http_status=b.error?.status_code||422;out.error=b.error;}else{out.route=b.kind;out.extraction=b.extraction||c.extraction;out.decision=b.decision||c.decision;}return [{json:out}];")
    w.connect(hash_state,hash_http);w.connect(hash_http,hash_route)
    w.guarded('File Validation','FILE_VALIDATION',file_route,hash_state)
    hash_after = w.audit('Audit Hash','HASH_DUPLICATE_CHECK',hash_route)
    hash_gate = w.switch('Hash Result',['new','extracted','decided','poll'])
    w.connect(hash_after,hash_gate)
    extract_state = w.code('Extract State','return $input.all();')
    extract_http = w.http('Extract','/extract',"{request_id:$json.request_id,pdf_base64:$('Upload Webhook').first().json.body.file_base64,pipeline:'pdfplumber_tesseract_llm'}")
    extract_route = w.code('Route Extract',(ROOT/'code'/'route_extract.js').read_text())
    w.connect(extract_state,extract_http);w.connect(extract_http,extract_route)
    extract_after = w.audit('Audit Extract','EXTRACT',extract_route)
    extract_gate = w.switch('Extract Result',['next','retry','poll','recheck'])
    w.connect(extract_after,extract_gate)
    w.connect(hash_gate,extract_state,0)
    resume = w.code('Resume Extraction',"return [{json:{...$input.first().json,route:'next',skipped:true,error:null}}];")
    w.connect(hash_gate,resume,1)
    resume_after = w.audit('Audit Resumed Extract','EXTRACT',resume)
    validate_state,validate_route = w.stage('Validate','/workflow/validate','{request_id:$json.request_id}','out.validation=b;out.skipped=false;')
    w.connect(extract_gate,validate_state,0);w.connect(resume_after,validate_state)
    business_state,business_route = w.stage('Business Duplicate Check','/workflow/check-business-duplicate',
        '{request_id:$json.request_id}','out.duplicate_check=b;')
    w.guarded('Validate','VALIDATE',validate_route,business_state)
    match_state,match_route = w.stage('Match Decide','/match-decide','{extraction:$json.extraction}','out.decision=b;')
    w.guarded('Business Duplicate Check','BUSINESS_DUPLICATE_CHECK',business_route,match_state)
    branch = w.finish()
    w.guarded('Match Decide','MATCH_DECIDE',match_route,branch)
    skip = w.code('Cached Decision',"return [{json:{...$input.first().json,route:'next',skipped:true,error:null}}];")
    w.connect(hash_gate,skip,2)
    source = skip
    for label,stage in [('Cached Extract','EXTRACT'),('Cached Validate','VALIDATE'),('Cached Business Check','BUSINESS_DUPLICATE_CHECK'),('Cached Match Decide','MATCH_DECIDE')]:
        source = w.audit('Audit '+label,stage,source)
    w.connect(source,branch)
    hash_wait = w.node('Wait Processing','wait',{'resume':'timeInterval','amount':'={{ $json.wait_seconds }}','unit':'seconds'},1.1)
    poll_after = w.audit('Audit Poll','POLL',hash_route,action='WAIT')
    # Only the poll output should enter the poll audit.
    w.connections[hash_route]['main'][0] = [entry for entry in w.connections[hash_route]['main'][0] if entry['node']!='Audit Poll']
    w.connect(hash_gate,'Audit Poll',3);w.connect(poll_after,hash_wait);w.connect(hash_wait,hash_state)
    w.connect(hash_gate,'Respond Error',4)
    wait = w.node('Wait Extraction Backoff','wait',{'resume':'timeInterval','amount':'={{ $json.wait_seconds }}','unit':'seconds'},1.1)
    wait_anchor = w.code('Extraction Wait State','return $input.all();')
    wait_after = w.audit('Audit Extraction Wait','EXTRACT_WAIT',wait_anchor,action='WAIT')
    for index in (1,2):w.connect(extract_gate,wait_anchor,index)
    w.connect(wait_after,wait);w.connect(wait,hash_state)
    w.connect(extract_gate,hash_state,3);w.connect(extract_gate,'Respond Error',4)
    return w.export()


def review_workflow(api_url):
    w = Workflow('Invoice human review - Day 4','invoiceReviewDay4',api_url)
    errors(w)
    hook = w.node('Review Webhook','webhook',{'httpMethod':'POST','path':'invoice-review','responseMode':'responseNode',
        'options':{'allowedOrigins':'http://localhost:8000,http://127.0.0.1:8000'}},2,
        webhookId=str(uuid5(NAMESPACE_URL,'invoice-review-day4')))
    initialize = w.code('Review Input',"const body=$input.first().json.body||{};return [{json:{request_id:body.request_id,review_input:body,route:'next'}}];")
    w.connect(hook,initialize)
    check_state,check_route = w.stage('Verify Review','/workflow/review-check','$json.review_input','out.review=b.review;')
    w.connect(initialize,check_state)
    revalidate_state,revalidate_route = w.stage('Revalidate','/revalidate','$json.review','out.decision=b;')
    w.guarded('Review Form','HUMAN_REVIEW',check_route,revalidate_state)
    branch = w.finish()
    w.guarded('Revalidate','REVALIDATE',revalidate_route,branch)
    return w.export()


def email_intake_workflow(webhook_url='http://127.0.0.1:5678/webhook/invoice-upload'):
    w = Workflow('Invoice email intake (IMAP)', 'invoiceEmailIntake', webhook_url)
    imap = w.node(
        'AP Inbox (IMAP)',
        'emailReadImap',
        {'mailbox': 'INBOX', 'postProcessAction': 'read', 'downloadAttachments': True, 'format': 'simple'},
        2,
        credentials={'imap': {'id': 'invoiceApMailbox', 'name': 'Invoice AP Mailbox'}},
    )
    extract_pdfs = w.code(
        'Extract PDF Attachments',
        "const crypto = require('crypto');\n"
        "const items = $input.all();\n"
        "const out = [];\n"
        "for (let i = 0; i < items.length; i++) {\n"
        "  const item = items[i];\n"
        "  const binaries = item.binary || {};\n"
        "  for (const [key, meta] of Object.entries(binaries)) {\n"
        "    const name = String(meta.fileName || key || 'invoice.pdf');\n"
        "    const isPdf = meta.mimeType === 'application/pdf' || name.toLowerCase().endsWith('.pdf');\n"
        "    if (!isPdf) continue;\n"
        "    const buf = await this.helpers.getBinaryDataBuffer(i, key);\n"
        "    out.push({json: {\n"
        "      request_id: crypto.randomUUID(),\n"
        "      filename: name.slice(0, 255),\n"
        "      file_base64: buf.toString('base64'),\n"
        "      email_from: item.json?.from || null,\n"
        "      email_subject: item.json?.subject || null,\n"
        "    }});\n"
        "  }\n"
        "}\n"
        "return out;",
    )
    w.connect(imap, extract_pdfs)
    submit = w.http(
        'Submit to Upload Workflow',
        '',
        '{request_id:$json.request_id,filename:$json.filename,file_base64:$json.file_base64}',
    )
    w.connect(extract_pdfs, submit)
    format_result = w.code(
        'Format Intake Outcome',
        "const r = $input.first().json;\n"
        "const b = r.body ?? r;\n"
        "return [{json: {\n"
        "  request_id: b.request_id || null,\n"
        "  status: b.status || 'ERROR',\n"
        "  review_url: b.review_url || null,\n"
        "  notification_id: b.notification_id || null,\n"
        "  reasoning: b.reasoning || [],\n"
        "  error: b.error || null,\n"
        "}}];",
    )
    w.connect(submit, format_result)
    return w.export()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--api-url',default='http://fastapi:8000')
    parser.add_argument('--webhook-url',default='http://127.0.0.1:5678/webhook/invoice-upload')
    parser.add_argument('--output-dir',type=Path,default=ROOT/'workflows')
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True,exist_ok=True)
    exports = [
        ('invoice_processing.json', upload_workflow(args.api_url)),
        ('invoice_review.json', review_workflow(args.api_url)),
        ('email_intake.json', email_intake_workflow(args.webhook_url)),
    ]
    for name, workflow in exports:
        (args.output_dir/name).write_text(json.dumps(workflow,indent=2)+'\n')
        print(name,len(workflow['nodes']),'nodes')


if __name__ == '__main__':
    main()
