"""n8n stage contracts, request-scoped audit, durable notices, and review assets."""
import base64
import binascii
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import Field, UUID4
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from starlette.concurrency import run_in_threadpool

from config import ROOT, Settings
from database import (AuditLog, DecisionError, Invoice, InvoiceRequest, WorkflowNotification,
                      advisory_lock, get_db, master_vendors, transaction)
from decision_service import decide_request, persist_extraction, prior_file_request
from duplicate_detect import check_duplicates
from extract_pdf import read_pdf
from models import DecisionRevalidateRequest, ExtractionResult, Model
from validate import resolve_vendor, validate_invoice

router = APIRouter()


def require_workflow_token(x_workflow_token: str | None = Header(default=None)):
    expected = os.getenv('WORKFLOW_API_TOKEN')
    if not expected:
        raise DecisionError('WORKFLOW_NOT_CONFIGURED','Set WORKFLOW_API_TOKEN.',503)
    if not x_workflow_token or not secrets.compare_digest(x_workflow_token,expected):
        raise DecisionError('WORKFLOW_UNAUTHORIZED','Invalid workflow credential.',401)


def review_access(request: Request):
    password = os.getenv('REVIEW_PASSWORD')
    if not password:
        return
    try:
        scheme,encoded = request.headers.get('authorization','').split(' ',1)
        user,supplied = base64.b64decode(encoded).decode().split(':',1)
        valid = scheme.lower() == 'basic' and secrets.compare_digest(user,os.getenv('REVIEW_USERNAME','reviewer'))
        valid = valid and secrets.compare_digest(supplied,password)
    except (ValueError,UnicodeError,binascii.Error):
        valid = False
    if not valid:
        from fastapi import HTTPException
        raise HTTPException(status_code=401,detail='Reviewer login required',headers={'WWW-Authenticate':'Basic'})


def upload_directory():
    directory = Path(os.getenv('UPLOAD_DIR',ROOT.parent/'tmp'/'uploads'))
    directory.mkdir(parents=True,exist_ok=True)
    return directory


def save_original(data,file_hash,pages=None):
    if hashlib.sha256(data).hexdigest() != file_hash:
        raise DecisionError('HASH_MISMATCH','Original file hash mismatch.',422)
    destination = upload_directory()/(file_hash+'.pdf')
    if not destination.exists():
        with tempfile.NamedTemporaryFile(dir=destination.parent,delete=False) as stream:
            temp = Path(stream.name)
            stream.write(data)
        try:
            temp.replace(destination)
        finally:
            temp.unlink(missing_ok=True)
    if pages and not destination.with_suffix('.json').exists():
        metadata = [{'width':p['width'],'height':p['height']} for p in pages]
        with tempfile.NamedTemporaryFile(mode='w',dir=destination.parent,delete=False) as stream:
            temp = Path(stream.name)
            json.dump(metadata,stream)
        try:
            temp.replace(destination.with_suffix('.json'))
        finally:
            temp.unlink(missing_ok=True)
    return destination


def public_base():
    return os.getenv('PUBLIC_API_URL','http://localhost:8000').rstrip('/')


class UploadPayload(Model):
    request_id: UUID4
    file_base64: str = Field(min_length=1,max_length=70*1024*1024)
    filename: str = Field(min_length=1,max_length=255)


class HashPayload(Model):
    request_id: UUID4
    file_hash: str = Field(pattern=r'^[0-9a-f]{64}$')


class RequestPayload(Model):
    request_id: UUID4


class AuditPayload(Model):
    request_id: UUID4
    invoice_id: UUID | None = None
    event_id: str = Field(min_length=1,max_length=200)
    stage: str = Field(min_length=1,max_length=50)
    action: str = Field(min_length=1,max_length=50)
    before_json: dict = Field(default_factory=dict)
    after_json: dict = Field(default_factory=dict)
    user_id: str = Field(min_length=1,max_length=100)


class ReviewSubmission(DecisionRevalidateRequest):
    request_id: UUID4
    review_token: str = Field(min_length=1,max_length=2048)
    review_id: UUID4


async def stored_extraction(db,request_id):
    row = await db.get(InvoiceRequest,request_id)
    if not row or 'extraction' not in (row.response_json or {}):
        raise DecisionError('EXTRACTION_NOT_FOUND','Extract this request first.',404)
    return row,ExtractionResult.model_validate(row.response_json['extraction'])


@router.post('/workflow/validate-file',dependencies=[Depends(require_workflow_token)])
async def validate_file(payload: UploadPayload):
    if Path(payload.filename).name != payload.filename or '\\' in payload.filename or not payload.filename.lower().endswith('.pdf'):
        raise DecisionError('INVALID_FILENAME','Supply a PDF basename without directories.',422)
    try:
        data = base64.b64decode(payload.file_base64,validate=True)
    except (ValueError,binascii.Error) as error:
        raise DecisionError('INVALID_BASE64','Invalid base64 PDF.',400) from error
    pages = await run_in_threadpool(read_pdf,data,Settings())
    digest = hashlib.sha256(data).hexdigest()
    await run_in_threadpool(save_original,data,digest,pages)
    return {'request_id':payload.request_id,'file_hash':digest,'filename':payload.filename,
            'page_count':len(pages),'bytes':len(data)}


@router.post('/workflow/check-hash',dependencies=[Depends(require_workflow_token)])
async def check_hash(payload: HashPayload,db=Depends(get_db)):
    async def inspect(session):
        await advisory_lock(session,'request:'+str(payload.request_id))
        row = await session.get(InvoiceRequest,payload.request_id)
        if row:
            data = row.response_json or {}
            if row.file_hash != payload.file_hash:
                return {'kind':'idempotency_conflict','existing':{'request_id':str(row.request_id),
                    'decision':data.get('latest_decision'),'extraction':data.get('extraction')}}
            if data.get('latest_decision'):
                return {'kind':'decided','decision':data['latest_decision'],'extraction':data['extraction']}
            if data.get('extraction'):
                return {'kind':'extracted','extraction':data['extraction']}
            if row.status == 'FAILED':
                return {'kind':'failed','error':data.get('error')}
            if (datetime.now(timezone.utc)-row.updated_at).total_seconds() >= 120:
                return {'kind':'new','reclaim_expired_lease':True}
            return {'kind':'processing','retry_after':2}
        owner = await prior_file_request(session, payload.file_hash, payload.request_id)
        if owner and owner.response_json.get('extraction'):
            extraction = ExtractionResult.model_validate(owner.response_json['extraction'])
            extraction.request_id = payload.request_id
            extraction.llm_calls = []  # No provider was contacted for this new request.
            return {'kind':'exact_duplicate','extraction':extraction}
        return {'kind':'new'}
    outcome = await transaction(db,inspect)
    if outcome['kind'] == 'idempotency_conflict':
        return JSONResponse(status_code=409,content={**outcome,'error':{
            'code':'IDEMPOTENCY_CONFLICT','message':'Request ID belongs to different PDF bytes.'}})
    if outcome['kind'] == 'processing':
        return JSONResponse(status_code=202,headers={'Retry-After':'2'},content=outcome)
    if outcome['kind'] == 'exact_duplicate':
        extraction = await persist_extraction(db,outcome['extraction'])
        decision = await decide_request(db,extraction)
        return {'kind':'decided','extraction':extraction,'decision':decision,'hash_duplicate':True}
    return outcome


@router.post('/workflow/validate',dependencies=[Depends(require_workflow_token)])
async def validate_stage(payload: RequestPayload,db=Depends(get_db)):
    _,extraction = await stored_extraction(db,payload.request_id)
    vendors = await master_vendors(db)
    return validate_invoice(extraction.fields,vendors)


@router.post('/workflow/check-business-duplicate',dependencies=[Depends(require_workflow_token)])
async def duplicate_stage(payload: RequestPayload,db=Depends(get_db)):
    row,extraction = await stored_extraction(db,payload.request_id)
    fields = extraction.fields
    vendors = await master_vendors(db)
    vendor, _, _ = resolve_vendor(fields.vendor_name, vendors)
    if vendor is None or fields.invoice_number is None or fields.total is None or fields.invoice_date is None:
        return {'checked':False,'reason':'UNRESOLVED_REQUIRED_FIELDS'}
    existing = await check_duplicates(db,UUID(vendor['vendor_id']),fields.invoice_number,
        fields.total,fields.invoice_date,row.file_hash,row.invoice_id, fields.line_items,
        fields.po_references + [l.po_number for l in fields.line_items if l.po_number], fields.currency)
    return {'checked':True,'existing_invoice_id':existing.existing.id if existing.existing else None,
            'conflicts':existing.conflicts,'advisory_only':True}


@router.post('/audit-log',dependencies=[Depends(require_workflow_token)])
async def write_audit(payload: AuditPayload,db=Depends(get_db)):
    if len(json.dumps(payload.model_dump(mode='json'))) > 65536:
        raise DecisionError('AUDIT_TOO_LARGE','Audit event exceeds 64 KiB.',413)
    async def operation(session):
        await advisory_lock(session,'audit:'+payload.event_id)
        old = await session.scalar(select(AuditLog).where(AuditLog.event_id==payload.event_id))
        if old:
            if (old.request_id != payload.request_id or old.stage != payload.stage or old.action != payload.action
                    or old.before_json != payload.before_json or old.after_json != payload.after_json
                    or old.user_id != payload.user_id):
                raise DecisionError('AUDIT_IDEMPOTENCY_CONFLICT','Event ID belongs to another event.')
            return {'id':old.id,'replayed':True}
        row = await session.get(InvoiceRequest,payload.request_id)
        invoice_id = row.invoice_id if row else None
        if payload.invoice_id and payload.invoice_id != invoice_id:
            raise DecisionError('AUDIT_SUBJECT_MISMATCH','Invoice does not belong to this request.')
        entry = AuditLog(**payload.model_dump(exclude={'invoice_id'}),invoice_id=invoice_id)
        session.add(entry)
        await session.flush()
        return {'id':entry.id,'replayed':False}
    return await transaction(db,operation)


@router.get('/workflow/audit/{request_id}',dependencies=[Depends(require_workflow_token)])
async def request_audit(request_id: UUID,db=Depends(get_db)):
    logs = list((await db.scalars(select(AuditLog).where(AuditLog.request_id==request_id)
                                .order_by(AuditLog.created_at,AuditLog.id))).all())
    return {'items':[{'id':r.id,'invoice_id':r.invoice_id,'stage':r.stage,'action':r.action,
                     'before_json':r.before_json,'after_json':r.after_json,'user_id':r.user_id,
                     'created_at':r.created_at} for r in logs]}


async def latest_decision(db,request_id):
    row = await db.get(InvoiceRequest,request_id)
    if not row or 'latest_decision' not in (row.response_json or {}):
        raise DecisionError('DECISION_NOT_FOUND','A committed decision is required.',404)
    return row,row.response_json['latest_decision']


@router.post('/workflow/store',dependencies=[Depends(require_workflow_token)])
async def store_stage(payload: RequestPayload,db=Depends(get_db)):
    _,decision = await latest_decision(db,payload.request_id)
    return {'persisted':True,'decision':decision}


@router.post('/workflow/notify',dependencies=[Depends(require_workflow_token)])
async def notify_stage(payload: RequestPayload,db=Depends(get_db)):
    async def operation(session):
        await advisory_lock(session,'request:'+str(payload.request_id))
        _,decision = await latest_decision(session,payload.request_id)
        review_url = public_base()+'/review/'+str(payload.request_id) if decision['status']=='NEEDS_REVIEW' else None
        record = {**decision,'review_url':review_url,'request_url':public_base()+'/requests/'+str(payload.request_id)}
        await session.execute(insert(WorkflowNotification).values(id=uuid4(),request_id=payload.request_id,
            revision=decision['revision'],status=decision['status'],payload=record).on_conflict_do_nothing(
                constraint='uq_workflow_notification'))
        notification = await session.scalar(select(WorkflowNotification).where(
            WorkflowNotification.request_id==payload.request_id,WorkflowNotification.revision==decision['revision'],
            WorkflowNotification.status==decision['status']))
        return {**record,'notification_id':str(notification.id),'notification_channel':'internal_outbox'}
    return await transaction(db,operation)


def sign_review(request_id,revision):
    secret = os.getenv('WORKFLOW_API_TOKEN')
    if not secret:
        raise DecisionError('WORKFLOW_NOT_CONFIGURED','Set WORKFLOW_API_TOKEN.',503)
    message = base64.urlsafe_b64encode(json.dumps({'request_id':str(request_id),'revision':revision,
        'expires':int(time.time())+86400},sort_keys=True).encode()).decode()
    signature = hmac.new(secret.encode(),message.encode(),hashlib.sha256).hexdigest()
    return message+'.'+signature


@router.post('/workflow/review-check',dependencies=[Depends(require_workflow_token)])
async def review_check(payload: ReviewSubmission):
    try:
        message,signature = payload.review_token.rsplit('.',1)
        expected = hmac.new(os.environ['WORKFLOW_API_TOKEN'].encode(),message.encode(),hashlib.sha256).hexdigest()
        token = json.loads(base64.urlsafe_b64decode(message))
        valid = hmac.compare_digest(signature,expected) and token['request_id']==str(payload.request_id)
        valid = valid and token['revision']==payload.expected_revision and token['expires']>=time.time()
    except (ValueError,KeyError,TypeError,binascii.Error):
        valid = False
    if not valid:
        raise DecisionError('INVALID_REVIEW_TOKEN','Review link expired or does not match this request/revision.',403)
    review = payload.model_dump(mode='json',exclude={'review_token'})
    review['corrections'] = payload.corrections.model_dump(mode='json',exclude_unset=True)
    return {'request_id':payload.request_id,'review':review}


@router.get('/review',dependencies=[Depends(review_access)],response_class=HTMLResponse)
@router.get('/review/{request_id}',dependencies=[Depends(review_access)],response_class=HTMLResponse)
async def review_form(request_id: UUID | None = None):
    return (ROOT/'static'/'review.html').read_text()


@router.get('/review-assets/{name}',dependencies=[Depends(review_access)])
async def review_asset(name: str):
    if name not in {'review.js','review.css'}:
        raise DecisionError('NOT_FOUND','Asset not found.',404)
    return FileResponse(ROOT/'static'/name,media_type='text/javascript' if name.endswith('.js') else 'text/css')


def current_exception_brief(data):
    brief = data.get('exception_brief')
    decision = data.get('latest_decision') or {}
    if brief and brief['revision'] == decision.get('revision') and decision.get('status') == 'NEEDS_REVIEW':
        return brief
    return None


@router.get('/review-queue',dependencies=[Depends(review_access)])
async def review_queue(db=Depends(get_db)):
    rows = list((await db.scalars(select(InvoiceRequest).where(
        InvoiceRequest.response_json['latest_decision']['status'].astext=='NEEDS_REVIEW')
        .order_by(InvoiceRequest.created_at).limit(100))).all())
    return {'items':[{'request_id':r.request_id,'decision':r.response_json['latest_decision'],
        'fields':r.response_json['current_extraction']['fields'],
        'exception_brief':current_exception_brief(r.response_json)} for r in rows]}


@router.get('/review-data/{request_id}',dependencies=[Depends(review_access)])
async def review_data(request_id: UUID,db=Depends(get_db)):
    row,decision = await latest_decision(db,request_id)
    extraction = row.response_json['current_extraction']
    path = upload_directory()/(row.file_hash+'.pdf')
    metadata = []
    if path.exists():
        meta_path = path.with_suffix('.json')
        if not meta_path.exists():
            pages = await run_in_threadpool(read_pdf,path.read_bytes(),Settings())
            await run_in_threadpool(save_original,path.read_bytes(),row.file_hash,pages)
        metadata = json.loads(meta_path.read_text())
    return {'request_id':request_id,'decision':decision,'extraction':extraction,'pages':metadata,
        'exception_brief':current_exception_brief(row.response_json),
        'review_token':sign_review(request_id,decision['revision']),
        'review_webhook_url':os.getenv('PUBLIC_REVIEW_WEBHOOK_URL','http://localhost:5678/webhook/invoice-review'),
        'pdf_url':'/review-pdf/'+str(request_id) if path.exists() else None}


@router.get('/review-pdf/{request_id}',dependencies=[Depends(review_access)])
async def original_pdf(request_id: UUID,db=Depends(get_db)):
    row = await db.get(InvoiceRequest,request_id)
    if row is None:
        raise DecisionError('REQUEST_NOT_FOUND','Request not found.',404)
    path = upload_directory()/(row.file_hash+'.pdf')
    if not path.exists():
        raise DecisionError('PDF_NOT_AVAILABLE','Original PDF was not retained by this deployment.',404)
    return FileResponse(path,media_type='application/pdf',headers={'Content-Disposition':'inline; filename="invoice.pdf"'})


@router.get('/review-page/{request_id}/{page}',dependencies=[Depends(review_access)])
async def preview_page(request_id: UUID,page: int,db=Depends(get_db)):
    if not 1<=page<=100:
        raise DecisionError('INVALID_PAGE','Page must be between 1 and 100.',422)
    row = await db.get(InvoiceRequest,request_id)
    if row is None:
        raise DecisionError('REQUEST_NOT_FOUND','Request not found.',404)
    source = upload_directory()/(row.file_hash+'.pdf')
    if not source.exists():
        raise DecisionError('PDF_NOT_AVAILABLE','Original PDF is unavailable.',404)
    output = source.with_name(f'{row.file_hash}-page-{page}.png')
    if not output.exists():
        def render():
            with tempfile.TemporaryDirectory(dir=source.parent) as folder:
                prefix = Path(folder)/'page'
                try:
                    subprocess.run(['pdftoppm','-f',str(page),'-l',str(page),'-singlefile','-scale-to','1200',
                        '-png',str(source),str(prefix)],check=True,capture_output=True,timeout=20)
                    Path(str(prefix)+'.png').replace(output)
                except (OSError,subprocess.SubprocessError) as error:
                    raise DecisionError('PREVIEW_FAILED','PDF page could not be rendered.',422) from error
        await run_in_threadpool(render)
    return FileResponse(output,media_type='image/png')
