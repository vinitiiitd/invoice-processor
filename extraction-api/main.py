"""Extraction and persistent decision API. Run: uvicorn main:app --reload."""
import base64
import binascii
import logging
import os
import shutil
import time
from datetime import datetime
import json
from uuid import UUID

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from confidence import score_fields
from config import reference_data
from extract_pdf import ExtractionError, extract_pdf
from models import ExtractRequest, ExtractionResult, InvoiceFields, RevalidateRequest
from validate import validate_invoice
from database import AuditLog, DecisionError, Invoice, InvoiceRequest, get_db
from sqlalchemy import select, tuple_
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from database import live_reference_data
from source_evidence import retain_verified_evidence
from decision_service import (decide_request, finish_extraction, reserve_extraction,
                              revalidate_request)
from models import DecisionRevalidateRequest, MatchDecideRequest, MatchDecisionResult
from workflow_api import router as workflow_router, save_original
from dashboard_api import router as dashboard_router

log = logging.getLogger(__name__)
app = FastAPI(title='Invoice Processing API',version='0.6.0')
app.include_router(workflow_router)
app.include_router(dashboard_router)


@app.on_event('startup')
async def ensure_vendor_overrides_table():
    url = os.getenv('DATABASE_URL')
    if not url:
        return
    from database import configured_database
    async with configured_database(url).engine.begin() as conn:
        await conn.exec_driver_sql(
            'CREATE TABLE IF NOT EXISTS approved_vendor_overrides ('
            'vendor_id UUID PRIMARY KEY, '
            'name_key TEXT NOT NULL UNIQUE, '
            'policy JSONB NOT NULL, '
            'approved_at TIMESTAMPTZ NOT NULL DEFAULT now())'
        )


@app.get('/ready')
async def readiness(db=Depends(get_db)):
    try:
        await db.execute(text('SELECT event_id FROM audit_logs LIMIT 1'))
        await db.execute(text('SELECT id FROM workflow_notifications LIMIT 1'))
        await db.execute(text('SELECT vendor_id FROM approved_vendor_overrides LIMIT 1'))
    except DBAPIError as error:
        raise DecisionError('DATABASE_NOT_READY','Database or required invoice schema is unavailable.',503) from error
    return {'status':'ready'}


async def optional_db():
    if os.getenv('DATABASE_URL'):
        async for session in get_db():
            yield session
    else:
        yield None


class BodyLimitMiddleware:
    """Bound chunked bodies as well as Content-Length before JSON/base64 parsing."""
    def __init__(self, app, max_bytes=30*1024*1024):
        self.app, self.max_bytes = app, max_bytes

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope,receive,send)
        path=scope.get('path','')
        protected=path in {'/extract','/match-decide','/replay','/revalidate','/revalidate-extraction'} or path.startswith(('/requests/','/invoices/','/audit/','/workflow/','/dashboard/'))
        if os.getenv('INTERNAL_API_AUTH')=='required' and protected:
            from workflow_api import require_workflow_token
            from starlette.requests import Request as StarletteRequest
            try:
                require_workflow_token(StarletteRequest(scope).headers.get('x-workflow-token'))
            except DecisionError as error:
                return await error_response(error.code,error.message,error.status_code)(scope,receive,send)
        if scope['method'] not in {'POST','PUT','PATCH'}:
            return await self.app(scope,receive,send)
        body = bytearray()
        while True:
            message = await receive()
            if message['type'] == 'http.disconnect':
                return
            body.extend(message.get('body',b''))
            if len(body) > self.max_bytes:
                response = JSONResponse(status_code=413,content={'error':{
                    'code':'FILE_TOO_LARGE','message':'Request exceeds size limit.','details':{},'request_id':None}})
                return await response(scope,receive,send)
            if not message.get('more_body',False):
                break
        delivered = False
        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {'type':'http.request','body':bytes(body),'more_body':False}
            return await receive()
        return await self.app(scope,replay,send)


app.add_middleware(BodyLimitMiddleware)
app.add_middleware(CORSMiddleware,
    allow_origins=[origin.strip() for origin in os.getenv('CORS_ORIGINS','http://localhost:3000').split(',') if origin.strip()],
    allow_methods=['GET','POST'],allow_headers=['Content-Type','Authorization'],allow_credentials=False)


def error_response(code,message,status,request_id=None,details=None):
    reason={'INVALID_PDF':'unreadable','PDF_ENCRYPTED':'password_protected','FILE_TOO_LARGE':'oversized'}.get(code)
    return JSONResponse(status_code=status,content={**({'status':'REJECTED','rejection_reason':reason} if reason else {}),'error':{
        'code':code,'message':message,'details':{**(details or {}),**({'rejection_reason':reason} if reason else {})},'request_id':str(request_id) if request_id else None}})


@app.exception_handler(ExtractionError)
@app.exception_handler(DecisionError)
async def extraction_error(request: Request,error: ExtractionError):
    response = error_response(error.code,error.message,error.status_code,
        getattr(request.state,'request_id',None),getattr(error,'details',None))
    if error.status_code == 202:
        response.headers['Retry-After'] = '2'
    return response


@app.exception_handler(RequestValidationError)
async def request_error(request: Request,error: RequestValidationError):
    # Never echo the submitted base64/PDF, corrected text, or Pydantic input/context.
    details = {'issues':[{'field':'.'.join(map(str,e['loc'])),'type':e['type']} for e in error.errors()]}
    return error_response('REQUEST_VALIDATION_ERROR','Invalid request.',422,details=details)


@app.exception_handler(Exception)
async def unexpected_error(request: Request,error: Exception):
    log.error('Unhandled extraction error type=%s',type(error).__name__)
    return error_response('INTERNAL_ERROR','Extraction service failed.',500,getattr(request.state,'request_id',None))


@app.get('/health')
def health():
    return {'status':'ok','service':'extraction-api','version':'0.6.0',
            'capabilities':{'tesseract':bool(shutil.which('tesseract')),'poppler':bool(shutil.which('pdftoppm')),
                            'llm_configured':(bool(os.getenv('NVIDIA_API_KEY')) if os.getenv('LLM_PROVIDER') == 'nvidia' else bool(os.getenv('ANTHROPIC_API_KEY') and os.getenv('ANTHROPIC_MODEL'))),
                            'database_configured':bool(os.getenv('DATABASE_URL'))}}


@app.post('/extract',response_model=ExtractionResult)
async def extract(payload: ExtractRequest,request: Request,db=Depends(optional_db)):
    request.state.request_id = payload.request_id
    try:
        pdf = base64.b64decode(payload.pdf_base64,validate=True)
    except (binascii.Error,ValueError) as error:
        raise ExtractionError('INVALID_BASE64','pdf_base64 must be plain, valid base64.',400) from error
    lease = None
    if db is not None:
        import hashlib
        cached,lease = await reserve_extraction(db,payload.request_id,hashlib.sha256(pdf).hexdigest())
        if cached:
            return cached
    try:
        if db is None:
            result = await extract_pdf(pdf,payload.request_id,payload.pipeline)
        else:
            async with db.begin():
                references = await live_reference_data(db)
            result = await extract_pdf(pdf,payload.request_id,payload.pipeline,references=references)
    except ExtractionError as error:
        if db is not None:
            if db.in_transaction():
                await db.rollback()
            await finish_extraction(db,payload.request_id,lease,error=error)
        raise
    except Exception as error:
        if db is not None:
            if db.in_transaction():
                await db.rollback()
            await finish_extraction(
                db,payload.request_id,lease,
                error=ExtractionError('EXTRACTION_INTERNAL_ERROR',str(error)[:200],500),
            )
        raise
    if os.getenv('UPLOAD_DIR'):
        from starlette.concurrency import run_in_threadpool
        await run_in_threadpool(save_original,pdf,result.file_hash)
    if db is not None:
        await finish_extraction(db,payload.request_id,lease,result=result)
    return result


@app.post('/revalidate-extraction',response_model=ExtractionResult)
async def revalidate_extraction(payload: RevalidateRequest,request: Request,db=Depends(optional_db)):
    started = time.monotonic()
    result = payload.extraction.model_copy(deep=True)
    request.state.request_id = result.request_id
    if payload.expected_revision != result.revision:
        raise ExtractionError('STALE_REVISION','Revision does not match submitted extraction.',409)
    changes = payload.corrections.model_dump(exclude_unset=True)
    fields = InvoiceFields.model_validate({**result.fields.model_dump(),**changes})
    vendors,pos = await live_reference_data(db) if db is not None else reference_data()
    old_fields = result.fields
    result.fields = fields
    result.confidence_signals,result.extraction_confidence = score_fields(
        fields,vendors,pos,result.confidence_signals.ocr_mean_confidence)
    result.validation = validate_invoice(fields,vendors)
    result.business_validation_passed = False
    result.source_evidence = retain_verified_evidence(result.source_evidence, old_fields, fields)
    result.warnings = [w for w in result.warnings if w != 'LOW_EXTRACTION_CONFIDENCE']
    if result.extraction_confidence < 0.75:
        result.warnings.append('LOW_EXTRACTION_CONFIDENCE')
    result.warnings.append('CORRECTIONS_NOT_SOURCE_VERIFIED')
    result.revision += 1
    result.processing_time_ms = int((time.monotonic()-started)*1000)
    return result


@app.post('/match-decide',response_model=MatchDecisionResult)
async def match_decide(payload: MatchDecideRequest,request: Request,db=Depends(get_db)):
    request.state.request_id = payload.extraction.request_id
    return await decide_request(db,payload.extraction)


@app.post('/revalidate',response_model=MatchDecisionResult)
async def revalidate(payload: DecisionRevalidateRequest,request: Request,db=Depends(get_db)):
    request.state.request_id = payload.request_id
    import secrets
    token = os.getenv('WORKFLOW_API_TOKEN')
    execution = request.headers.get('x-execution-id','')[:80]
    actor = 'api-reviewer'
    if token and execution and secrets.compare_digest(request.headers.get('x-workflow-token',''),token):
        actor = 'n8n:'+execution
    return await revalidate_request(db,payload,reviewer_id=actor)


@app.get('/invoices/{invoice_id}')
async def invoice_detail(invoice_id: UUID,db=Depends(get_db)):
    invoice = await db.get(Invoice,invoice_id)
    if invoice is None:
        raise DecisionError('INVOICE_NOT_FOUND','Invoice not found.',404)
    row = await db.get(InvoiceRequest,invoice.request_id)
    return {'id':invoice.id,'request_id':invoice.request_id,'revision':invoice.revision,
            'extraction':row.response_json['current_extraction'],
            'decision':row.response_json['latest_decision']}


@app.get('/requests/{request_id}')
async def request_detail(request_id: UUID,db=Depends(get_db)):
    row = await db.get(InvoiceRequest,request_id)
    if row is None:
        raise DecisionError('REQUEST_NOT_FOUND','Request not found.',404)
    data = row.response_json or {}
    return {'request_id':row.request_id,'invoice_id':row.invoice_id,'status':row.status,
            'extraction':data.get('current_extraction',data.get('extraction')),
            'decision':data.get('latest_decision'),'error':data.get('error')}


@app.get('/audit/{invoice_id}')
async def audit_detail(invoice_id: UUID,limit: int = Query(default=50,ge=1,le=100),
                       cursor: str | None = None,db=Depends(get_db)):
    if await db.get(Invoice,invoice_id) is None:
        raise DecisionError('INVOICE_NOT_FOUND','Invoice not found.',404)
    query = select(AuditLog).where(AuditLog.invoice_id == invoice_id)
    if cursor:
        try:
            stamp,identifier = json.loads(base64.urlsafe_b64decode(cursor))
            if not isinstance(stamp,str) or not isinstance(identifier,str):
                raise ValueError('Invalid cursor types')
            stamp,identifier = datetime.fromisoformat(stamp),UUID(identifier)
            if stamp.tzinfo is None:
                raise ValueError('Timezone required')
        except (ValueError,TypeError,binascii.Error) as error:
            raise DecisionError('INVALID_CURSOR','Invalid audit cursor.',422) from error
        query = query.where(tuple_(AuditLog.created_at,AuditLog.id) > (stamp,identifier))
    logs = list((await db.scalars(query.order_by(AuditLog.created_at,AuditLog.id).limit(limit+1))).all())
    next_cursor = None
    if len(logs)>limit:
        tail = logs[limit-1]
        next_cursor = base64.urlsafe_b64encode(json.dumps([tail.created_at.isoformat(),str(tail.id)]).encode()).decode()
    return {'items':[{'id':entry.id,'stage':entry.stage,'action':entry.action,
        'before_json':entry.before_json,'after_json':entry.after_json,'user_id':entry.user_id,
        'created_at':entry.created_at} for entry in logs[:limit]],'next_cursor':next_cursor}
