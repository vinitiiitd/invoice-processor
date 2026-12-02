"""Persistent request lifecycle, decision transaction, and full revalidation."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import select, text, update

from confidence import score_fields
from source_evidence import retain_verified_evidence
from database import (master_vendors, live_reference_data, AuditLog, DecisionError, DuplicateConflict, ExtractionRecord, Invoice,
                      InvoiceRequest, ReviewAction, advisory_lock, transaction)
from duplicate_detect import check_duplicates, normalize
from match_decide import APPROVALS, match_and_post
from models import Decision, ExtractionResult, InvoiceFields, MatchDecisionResult
from validate import effective_amounts, resolve_vendor, validate_invoice


async def reserve_extraction(db,request_id,file_hash):
    async def operation(session):
        await advisory_lock(session,'request:'+str(request_id))
        row = await session.get(InvoiceRequest,request_id,with_for_update=True)
        if row:
            if row.file_hash != file_hash:
                raise DecisionError('IDEMPOTENCY_CONFLICT','request_id is bound to different PDF bytes.')
            data = row.response_json or {}
            if 'extraction' in data:
                return ExtractionResult.model_validate(data['extraction']),None
            if row.status == 'FAILED':
                error = data['error']
                raise DecisionError(error['code'],error['message'],error['status_code'])
            if (datetime.now(timezone.utc)-row.updated_at).total_seconds() < 120:
                raise DecisionError('REQUEST_PROCESSING','Extraction is already running; retry shortly.',202)
        lease = str(uuid4())
        if row is None:
            row = InvoiceRequest(request_id=request_id,file_hash=file_hash)
            session.add(row)
        row.status = 'PROCESSING'
        row.response_json = {'stage':'EXTRACTING','lease_id':lease}
        await session.flush()
        return None,lease
    return await transaction(db,operation,request_lifecycle=True)


async def finish_extraction(db,request_id,lease,result=None,error=None):
    async def operation(session):
        await advisory_lock(session,'request:'+str(request_id))
        row = await session.get(InvoiceRequest,request_id,with_for_update=True)
        if not row or (row.response_json or {}).get('lease_id') != lease:
            raise DecisionError('EXTRACTION_LEASE_EXPIRED','A newer extraction owns this request.')
        if result:
            if result.file_hash != row.file_hash:
                raise DecisionError('HASH_MISMATCH','Extraction hash does not match uploaded bytes.')
            row.response_json = {'stage':'EXTRACTED','extraction':result.model_dump(mode='json')}
        else:
            row.status = 'FAILED'
            row.response_json = {'error':{'code':error.code,'message':error.message,'status_code':error.status_code}}
    await transaction(db,operation,request_lifecycle=True)


async def persist_extraction(db,result):
    """Internal ingestion helper for trusted extraction workers and integration tests."""
    if not result.file_hash:
        raise DecisionError('MISSING_FILE_HASH','Hash original PDF bytes before ingestion.',422)
    cached,lease = await reserve_extraction(db,result.request_id,result.file_hash)
    if cached:
        return cached
    await finish_extraction(db,result.request_id,lease,result=result)
    return result


def result_for(request_id,status,revision=1,**kwargs):
    approved = status in APPROVALS
    escalation = None if approved else ('AP Manager' if status == Decision.REJECTED else 'AP Team Lead')
    return MatchDecisionResult(request_id=request_id,status=status,revision=revision,
        requires_review=not approved,business_validation_passed=approved,escalation_path=escalation,**kwargs)


async def prior_file_request(db, file_hash, request_id):
    return await db.scalar(select(InvoiceRequest).where(
        InvoiceRequest.file_hash == file_hash, InvoiceRequest.request_id != request_id,
        InvoiceRequest.status == 'COMPLETED',
    ).order_by(InvoiceRequest.created_at, InvoiceRequest.request_id).limit(1))


async def _record_exact_duplicate(session, row, extraction, review, existing, conflicts, revision, preview):
    result = result_for(
        row.request_id,
        Decision.REJECTED_DUPLICATE,
        revision if preview else 1,
        existing_invoice_id=existing.id,
        conflicts=conflicts,
        reasoning=[{
            'code': 'DUPLICATE_CHECK',
            'existing_invoice_id': str(existing.id),
            'existing_request_id': str(existing.request_id),
            'existing_created_at': existing.created_at.isoformat() if existing.created_at else None,
        }],
    )
    if preview:
        return result
    for conflict in conflicts:
        session.add(DuplicateConflict(
            request_id=row.request_id,
            existing_invoice_id=existing.id,
            conflict_type=conflict['code'],
            conflict_detail=conflict,
        ))
    row.invoice_id = existing.id
    await session.execute(update(AuditLog).where(
        AuditLog.request_id == row.request_id,
        AuditLog.invoice_id.is_(None),
    ).values(invoice_id=existing.id))
    _save_result(row, result, extraction, review)
    return result


async def _process(session,row,extraction,invoice=None,review=None,reviewer_id='api-reviewer', *, preview=None):
    fields = extraction.fields
    vendors = await master_vendors(session)
    validation = validate_invoice(fields,vendors)
    reasoning = [{'code':issue.code,'field':issue.field,'message':issue.message} for issue in validation.issues]
    vendor, vendor_match_kind, vendor_similarity = resolve_vendor(fields.vendor_name, vendors)
    vendor_review = []
    if vendor_match_kind == 'alias':
        # Configured aliases are trusted master data, so they may auto-approve.
        reasoning.append({'code': 'VENDOR_ALIAS_MATCH', 'extracted_vendor': fields.vendor_name,
                          'matched_vendor': vendor['vendor_name'], 'similarity': 1.0})
    elif vendor_match_kind == 'fuzzy':
        # A lookalike name can be a fraud signal: never pay it without a person.
        vendor_review.append({'code': 'VENDOR_FUZZY_MATCH', 'extracted_vendor': fields.vendor_name,
                              'matched_vendor': vendor['vendor_name'],
                              'similarity': round(vendor_similarity, 3),
                              'message': 'Vendor name is close to, but not exactly, an approved vendor.'})
    if fields.tax_mode == 'embedded':
        reasoning.append({'code': 'TAX_EMBEDDED',
                          'message': 'The invoice marks prices as tax-inclusive. Any disclosed included tax is counted once.'})
    effective_subtotal, effective_tax = effective_amounts(fields)
    if 'HIDDEN_TEXT_SUSPECTED' in extraction.warnings and not (review and review.action == 'approve'):
        vendor_review.append({
            'code': 'HIDDEN_TEXT_SUSPECTED',
            'message': 'PDF contains hidden or microscopic text; verify the rendered document before approval.',
        })
    revision = (invoice.revision if invoice else (row.response_json.get('latest_decision') or {}).get('revision',1))
    if review:
        revision += 1
    required_values = (
        fields.vendor_name, fields.invoice_number, fields.invoice_date, fields.currency,
        effective_subtotal, effective_tax, fields.total,
    )
    structurally_valid = all(value is not None for value in required_values) and bool(fields.line_items)
    structurally_valid = structurally_valid and all(
        getattr(line, key) is not None for line in fields.line_items
        for key in ('quantity', 'unit_price', 'line_total'))
    structurally_valid = structurally_valid and all(
        value >= 0 for value in (effective_subtotal, effective_tax, fields.total) if value is not None)
    structurally_valid = structurally_valid and bool(normalize(fields.invoice_number or ''))
    if not preview:
        await advisory_lock(session,'file:'+row.file_hash)
    if not invoice:
        existing_by_hash = await session.scalar(
            select(Invoice).where(Invoice.file_hash == row.file_hash).order_by(Invoice.created_at, Invoice.id).limit(1)
        )
        if existing_by_hash is not None:
            return await _record_exact_duplicate(
                session, row, extraction, review, existing_by_hash,
                [{'code': 'EXACT_FILE', 'file_hash': row.file_hash}], revision, preview,
            )
        if not review and not preview:
            pending = await prior_file_request(session, row.file_hash, row.request_id)
            if pending is not None and pending.invoice_id is None:
                conflict = {'code': 'EXACT_FILE', 'existing_request_id': str(pending.request_id),
                            'message': 'This PDF already has a decision. Open the original request.'}
                result = result_for(row.request_id, Decision.REJECTED_DUPLICATE, revision,
                                    conflicts=[conflict], reasoning=[conflict])
                _save_result(row, result, extraction, review)
                session.add(AuditLog(request_id=row.request_id, stage='DUPLICATE_CHECK',
                                     action='DECISION', after_json=conflict, user_id='system'))
                return result
    if not structurally_valid or vendor is None:
        if invoice:
            raise DecisionError('INVALID_CORRECTION','Correction cannot remove required fields or vendor mapping.',422)
        hard = any(issue.code not in {'UNKNOWN_VENDOR', 'MISSING_FIELD'} for issue in validation.issues)
        if not structurally_valid:
            if not review and extraction.fallback_status in {'error', 'timeout', 'not_improved'}:
                reasoning.insert(0, {'code': 'EXTRACTION_FALLBACK_INCOMPLETE',
                    'message': 'The extraction model did not return usable fields. The fields below come from PDF text and OCR.',
                    'fallback_status': extraction.fallback_status})
            reasoning.append({'code': 'EXTRACTION_INCOMPLETE',
                'message': 'Some invoice fields could not be verified. Review the source PDF before deciding.'})
        status = Decision.REJECTED if hard or (review and review.action == 'reject') else Decision.NEEDS_REVIEW
        if preview:
            if preview.po_number:
                raise DecisionError('PO_NOT_IN_PREVIEW','Verify the invoice fields and vendor before simulating a PO.',422)
            return result_for(row.request_id,status,revision,reasoning=reasoning)
        if review:
            reasoning.append({'code':'REVIEW_ACTION','action':review.action,'comment':review.comment})
            session.add(AuditLog(request_id=row.request_id,stage='REVIEW',action='CORRECTION',
                user_id=reviewer_id,before_json=(row.response_json.get('current_extraction') or row.response_json['extraction'])['fields'],
                after_json={'revision':revision,'fields':fields.model_dump(mode='json'),
                                             'action':review.action,'comment':review.comment}))
        result = result_for(row.request_id,status,revision,reasoning=reasoning)
        _save_result(row,result,extraction,review)
        return result
    vendor_id = UUID(vendor['vendor_id'])
    # Request -> file hash -> sorted business keys -> invoice -> sorted PO rows/lines.
    if not preview:
        keys = [f'business:{vendor_id}:{normalize(fields.invoice_number)}']
        if invoice:
            keys.append(f'business:{invoice.vendor_id}:{normalize(invoice.invoice_number)}')
        for key in sorted(set(keys)):
            await advisory_lock(session,key)
    duplicate = await check_duplicates(session,vendor_id,fields.invoice_number,fields.total,
                                       fields.invoice_date,row.file_hash,invoice.id if invoice else None,
                                       line_items=fields.line_items, currency=fields.currency,
                                       po_references=fields.po_references + [l.po_number for l in fields.line_items if l.po_number])
    near_duplicate_reasons = []
    if duplicate.existing and not duplicate.is_near:
        if review:
            raise DecisionError('DUPLICATE_CORRECTION','Corrected fields collide with another invoice.',409,
                                {'existing_invoice_id':str(duplicate.existing.id),'conflicts':duplicate.conflicts})
        return await _record_exact_duplicate(
            session, row, extraction, review, duplicate.existing, duplicate.conflicts, revision, preview,
        )
    if duplicate.existing and duplicate.is_near:
        if review and review.action == 'approve':
            reasoning.append({
                'code': 'SUSPECTED_DUPLICATE_CLEARED',
                'existing_request_id': str(duplicate.existing.request_id),
                'message': 'Reviewer confirmed this invoice is distinct from the similar prior submission.',
            })
        else:
            near_duplicate_reasons = duplicate.conflicts
    if preview:
        candidate = Invoice(id=invoice.id if invoice else uuid4(),vendor_id=vendor_id)
        status,allocations,matching = await match_and_post(
            session,candidate,fields,validation,extraction.extraction_confidence,preview=preview,
            review_reasons=vendor_review + near_duplicate_reasons, vendor_policy=vendor)
        return result_for(row.request_id,status,revision,invoice_id=invoice.id if invoice else None,
                          allocations=allocations,reasoning=reasoning+matching)
    before = ((row.response_json.get('current_extraction') or row.response_json['extraction'])['fields']
              if review else None)
    if invoice:
        invoice = (await session.scalars(select(Invoice).where(Invoice.id == invoice.id).with_for_update()
                                        .execution_options(populate_existing=True))).one()
        before = (row.response_json.get('current_extraction') or row.response_json['extraction'])['fields']
    else:
        invoice = Invoice(request_id=row.request_id,file_hash=row.file_hash)
        session.add(invoice)
    invoice.vendor_id = vendor_id
    for key in ('invoice_number','invoice_date','currency','total'):
        setattr(invoice,key,getattr(fields,key))
    invoice.subtotal, invoice.tax = effective_subtotal, effective_tax
    invoice.line_items = [line.model_dump(mode='json') for line in fields.line_items]
    invoice.po_number = fields.po_references[0] if len(fields.po_references)==1 else None
    invoice.extraction_confidence = Decimal(str(extraction.extraction_confidence))
    invoice.extraction_method = extraction.extraction_method
    invoice.revision = revision
    await session.flush()
    status,allocations,matching = await match_and_post(session,invoice,fields,validation,
        extraction.extraction_confidence,review.action if review else 'revalidate',
        review_reasons=vendor_review + near_duplicate_reasons, vendor_policy=vendor)
    reasoning.extend(matching)
    result = result_for(row.request_id,status,revision,invoice_id=invoice.id,allocations=allocations,reasoning=reasoning)
    invoice.status = status.value
    invoice.business_validation_passed = result.business_validation_passed
    invoice.requires_review,invoice.escalation_path = result.requires_review,result.escalation_path
    invoice.decision_reasons = reasoning
    row.invoice_id = invoice.id
    await session.execute(update(AuditLog).where(AuditLog.request_id==row.request_id,
        AuditLog.invoice_id.is_(None)).values(invoice_id=invoice.id))
    action_ids = []
    if review:
        old_fields = InvoiceFields.model_validate(before)
        for key in sorted(review.corrections.model_fields_set):
            if getattr(old_fields,key) == getattr(fields,key):
                continue
            action = ReviewAction(id=uuid4(),invoice_id=invoice.id,reviewer_id=reviewer_id,revision=revision,
                field_changed=key,old_value=(before or {}).get(key),new_value=fields.model_dump(mode='json')[key],
                comment=review.comment)
            action_ids.append(str(action.id))
            session.add(action)
        if review.action != 'revalidate':
            action = ReviewAction(id=uuid4(),invoice_id=invoice.id,reviewer_id=reviewer_id,revision=revision,
                field_changed='review_action',old_value=None,new_value=review.action,comment=review.comment)
            action_ids.append(str(action.id))
            session.add(action)
        session.add(AuditLog(invoice_id=invoice.id,request_id=row.request_id,stage='REVIEW',action='CORRECTION',user_id=reviewer_id,
                            before_json=before,after_json={'revision':revision,'review_action_ids':action_ids,
                                                         'fields':fields.model_dump(mode='json'),
                                                         'action':review.action,'comment':review.comment}))
    else:
        session.add(ExtractionRecord(invoice_id=invoice.id,method=extraction.extraction_method,
            structured_json=extraction.model_dump(mode='json'),
            confidence_signals=extraction.confidence_signals.model_dump(),processing_time_ms=extraction.processing_time_ms))
        session.add(AuditLog(invoice_id=invoice.id,request_id=row.request_id,stage='EXTRACT',action='INSERT',after_json=extraction.model_dump(mode='json')))
    for stage in ('VALIDATE','DUPLICATE_CHECK','MATCH_DECIDE'):
        session.add(AuditLog(invoice_id=invoice.id,request_id=row.request_id,stage=stage,action='DECISION',
            after_json={'revision':revision,'passed':validation.passed,'reasoning':reasoning}))
    session.add(AuditLog(invoice_id=invoice.id,request_id=row.request_id,stage='REVALIDATE' if review else 'DECISION',action='DECISION',
        user_id=reviewer_id if review else 'system',before_json=before,
        after_json={**result.model_dump(mode='json'),'review_action_ids':action_ids}))
    _save_result(row,result,extraction,review)
    await session.flush()
    return result


def _save_result(row,result,extraction,review):
    stored = dict(row.response_json or {})
    if not review:
        stored['decision'] = result.model_dump(mode='json')
    stored['latest_decision'] = result.model_dump(mode='json')
    stored['current_extraction'] = extraction.model_dump(mode='json')
    stored['stage'] = 'DECIDED'
    row.response_json = stored
    row.status = 'REJECTED_DUPLICATE' if result.status == Decision.REJECTED_DUPLICATE else 'COMPLETED'


async def decide_request(db,extraction):
    async def operation(session):
        await advisory_lock(session,'request:'+str(extraction.request_id))
        row = await session.get(InvoiceRequest,extraction.request_id,with_for_update=True)
        if not row or 'extraction' not in (row.response_json or {}):
            raise DecisionError('EXTRACTION_NOT_FOUND','Upload and extract this request first.',404)
        trusted = ExtractionResult.model_validate(row.response_json['extraction'])
        if trusted.model_dump(mode='json') != extraction.model_dump(mode='json'):
            raise DecisionError('EXTRACTION_MISMATCH','Use the unmodified persisted extraction result.')
        if 'decision' in row.response_json:
            return MatchDecisionResult.model_validate(row.response_json['decision'])
        return await _process(session,row,trusted)
    return await transaction(db,operation)


async def revalidate_request(db,review,reviewer_id='api-reviewer'):
    async def operation(session):
        request_id = review.request_id
        if request_id is None:
            request_id = await session.scalar(select(Invoice.request_id).where(Invoice.id == review.invoice_id))
        if request_id is None:
            raise DecisionError('INVOICE_NOT_FOUND','Invoice not found.',404)
        await advisory_lock(session,'request:'+str(request_id))
        row = await session.get(InvoiceRequest,request_id,with_for_update=True)
        if not row or 'latest_decision' not in (row.response_json or {}):
            raise DecisionError('DECISION_NOT_FOUND','Make an initial decision before review.',404)
        if row.status == 'REJECTED_DUPLICATE':
            raise DecisionError('DUPLICATE_REVIEW','Review the canonical invoice, not the rejected attempt.')
        review_content = review.model_dump(mode='json')
        review_content['corrections'] = review.corrections.model_dump(mode='json',exclude_unset=True)
        fingerprint = hashlib.sha256(json.dumps(review_content,sort_keys=True).encode()).hexdigest()
        receipts = (row.response_json or {}).get('review_receipts',{})
        if review.review_id and str(review.review_id) in receipts:
            receipt = receipts[str(review.review_id)]
            if receipt['fingerprint'] != fingerprint:
                raise DecisionError('REVIEW_IDEMPOTENCY_CONFLICT','Review ID is bound to a different submission.')
            return MatchDecisionResult.model_validate(receipt['decision'])
        invoice = await session.get(Invoice,row.invoice_id) if row.invoice_id else None
        if review.invoice_id and (invoice is None or invoice.id != review.invoice_id):
            raise DecisionError('REQUEST_INVOICE_MISMATCH','Invoice does not belong to request.')
        revision = invoice.revision if invoice else row.response_json['latest_decision']['revision']
        if review.expected_revision != revision:
            raise DecisionError('STALE_REVISION','Invoice has changed; reload before reviewing.')
        extraction = corrected_extraction(row,review.corrections,revision+1, await live_reference_data(session))
        result = await _process(session,row,extraction,invoice,review,reviewer_id)
        if review.review_id:
            receipts = dict(receipts)
            receipts[str(review.review_id)] = {'fingerprint':fingerprint,'decision':result.model_dump(mode='json')}
            row.response_json = {**row.response_json,'review_receipts':receipts}
        return result
    return await transaction(db,operation)


def corrected_extraction(row, corrections, revision, references):
    extraction = ExtractionResult.model_validate(row.response_json['current_extraction'])
    old_fields = extraction.fields
    changes = corrections.model_dump(exclude_unset=True)
    try:
        extraction.fields = InvoiceFields.model_validate({**extraction.fields.model_dump(),**changes})
    except ValidationError as error:
        raise DecisionError('INVALID_CORRECTION','Corrected fields failed validation.',422) from error
    vendors,pos = references
    extraction.confidence_signals,extraction.extraction_confidence = score_fields(
        extraction.fields,vendors,pos,extraction.confidence_signals.ocr_mean_confidence)
    extraction.validation = validate_invoice(extraction.fields,vendors)
    extraction.revision = revision
    extraction.source_evidence = retain_verified_evidence(extraction.source_evidence, old_fields, extraction.fields)
    return extraction


async def replay_decision(db, scenario):
    async with db.begin():
        # One consistent snapshot, and PostgreSQL rejects any accidental write.
        await db.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY'))
        await db.execute(text("SET LOCAL statement_timeout = '10s'"))
        row = await db.get(InvoiceRequest,scenario.request_id)
        recorded = (row.response_json or {}).get('latest_decision') if row else None
        if not recorded:
            raise DecisionError('DECISION_NOT_FOUND','Make an initial decision before replay.',404)
        if row.status == 'REJECTED_DUPLICATE':
            raise DecisionError('DUPLICATE_REVIEW','Open the canonical invoice to replay its decision.')
        revision = recorded['revision']
        if revision != scenario.expected_revision:
            raise DecisionError('STALE_REVISION','Invoice has changed; reload before replaying.')
        invoice = await db.get(Invoice,row.invoice_id) if row.invoice_id else None
        extraction = (corrected_extraction(row,scenario.corrections,revision, await live_reference_data(db))
                      if scenario.corrections.model_fields_set
                      else ExtractionResult.model_validate(row.response_json['current_extraction']))
        preview = await _process(db,row,extraction,invoice,preview=scenario)
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=30)
        return {'recorded':recorded,'preview':preview,'expires_at':expires_at}
