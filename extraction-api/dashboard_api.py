"""Authenticated dashboard read models. Workflow audit events are the source of live status."""
import csv
from datetime import date, datetime, time, timezone
from decimal import Decimal, InvalidOperation
import io
from uuid import UUID, uuid4, uuid5, NAMESPACE_DNS

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Numeric, cast, func, select

from database import (ApprovedVendor, advisory_lock, master_vendors, AuditLog, DecisionError, GoodsReceipt, Invoice, InvoicePOAllocation,
                      InvoiceRequest, POLineItem, PurchaseOrder, get_db, transaction)
from accuracy import actual_cost
from match_decide import unique_best
from decision_service import replay_decision, revalidate_request
from models import (DecisionRevalidateRequest, ExceptionBriefUpdate, InvoiceFields,
                    POImportRequest, ReplayRequest, VendorApproveRequest)
from validate import normalize_name, resolve_vendor
from workflow_api import current_exception_brief, require_workflow_token

router = APIRouter(dependencies=[Depends(require_workflow_token)])
STAGES = ['upload','extract','validate','dup_check','match','decide','store','notify']
STAGE_MAP = {'WEBHOOK':'upload','FILE_VALIDATION':'upload','HASH_DUPLICATE_CHECK':'dup_check',
    'EXTRACT':'extract','EXTRACT_WAIT':'extract','VALIDATE':'validate',
    'BUSINESS_DUPLICATE_CHECK':'dup_check','MATCH_DECIDE':'match','DECIDE':'decide',
    'STORE':'store','NOTIFY':'notify','BRANCH_APPROVED':'decide','BRANCH_REJECTED':'decide','HUMAN_REVIEW':'decide'}


def row_data(row):
    data = row.response_json or {}
    extraction = data.get('current_extraction') or data.get('extraction') or {}
    decision = data.get('latest_decision')
    return {'request_id':row.request_id,'invoice_id':row.invoice_id,'created_at':row.created_at,
        'updated_at':row.updated_at,'status':decision['status'] if decision else row.status,
        'fields':extraction.get('fields',{}),'decision':decision,
        'processing_time_ms':extraction.get('processing_time_ms'),
        'extraction_confidence':extraction.get('extraction_confidence')}


@router.get('/dashboard/invoices')
async def invoices(vendor: str = Query('',max_length=200), search: str = Query('',max_length=200),
        status: str | None = None, date_from: date | None = None, date_to: date | None = None,
        min_amount: Decimal | None = None, max_amount: Decimal | None = None,
        sort: str = 'created_at', order: str = 'desc', page: int = Query(1,ge=1),
        page_size: int = Query(15,ge=1,le=100), db=Depends(get_db)):
    if sort not in {'created_at','vendor','invoice_number','total','status'} or order not in {'asc','desc'}:
        raise DecisionError('INVALID_SORT','Unsupported sort or order.',422)
    fields = func.coalesce(InvoiceRequest.response_json['current_extraction']['fields'],
                           InvoiceRequest.response_json['extraction']['fields'])
    state = func.coalesce(InvoiceRequest.response_json['latest_decision']['status'].astext,InvoiceRequest.status)
    amount = cast(fields['total'].astext,Numeric)
    filters=[]
    def literal(value):
        return value.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')
    if vendor: filters.append(fields['vendor_name'].astext.ilike('%'+literal(vendor)+'%',escape='\\'))
    if search: filters.append(fields['invoice_number'].astext.ilike('%'+literal(search)+'%',escape='\\'))
    if status: filters.append(state==status)
    if date_from: filters.append(InvoiceRequest.created_at>=datetime.combine(date_from,time.min,timezone.utc))
    if date_to: filters.append(InvoiceRequest.created_at<=datetime.combine(date_to,time.max,timezone.utc))
    if min_amount is not None: filters.append(amount>=min_amount)
    if max_amount is not None: filters.append(amount<=max_amount)
    columns={'created_at':InvoiceRequest.created_at,'vendor':fields['vendor_name'].astext,
             'invoice_number':fields['invoice_number'].astext,'total':amount,'status':state}
    column=columns[sort]
    total=await db.scalar(select(func.count()).select_from(InvoiceRequest).where(*filters))
    rows=(await db.scalars(select(InvoiceRequest).where(*filters).order_by(
        (column.asc() if order=='asc' else column.desc()).nulls_last(),InvoiceRequest.request_id)
        .offset((page-1)*page_size).limit(page_size))).all()
    return {'items':[row_data(r) for r in rows],'total':total,'page':page,'page_size':page_size}


@router.get('/dashboard/invoices/{request_id}')
async def detail(request_id: UUID,db=Depends(get_db)):
    row=await db.get(InvoiceRequest,request_id)
    if row is None: raise DecisionError('REQUEST_NOT_FOUND','Request not found.',404)
    data=row.response_json or {}
    return {**row_data(row),'extraction':data.get('current_extraction') or data.get('extraction'),
            'original_decision':data.get('decision'),'error':data.get('error'),
            'exception_brief':current_exception_brief(data)}


@router.post('/replay')
async def replay(scenario: ReplayRequest, db=Depends(get_db)):
    return await replay_decision(db,scenario)


@router.post('/dashboard/invoices/{request_id}/exception-brief')
async def save_exception_brief(request_id: UUID, update: ExceptionBriefUpdate, db=Depends(get_db)):
    async def save(session):
        row = await session.get(InvoiceRequest,request_id,with_for_update=True)
        data = (row.response_json or {}) if row else {}
        decision = data.get('latest_decision')
        if not decision:
            raise DecisionError('DECISION_NOT_FOUND','Invoice decision was not found.',404)
        if decision['status'] != 'NEEDS_REVIEW' or decision['revision'] != update.expected_revision:
            raise DecisionError('STALE_REVISION','Invoice changed. Reload the latest review before saving.')
        previous = current_exception_brief(data)
        version = previous['version'] if previous else 0
        if version != update.expected_version:
            raise DecisionError('STALE_BRIEF','Exception brief changed. Reload before saving.')
        brief = {'revision':decision['revision'],'version':version+1,'owner':update.owner,
                 'next_action':update.next_action.strip(),
                 'due_date':update.due_date.isoformat() if update.due_date else None}
        row.response_json = {**data,'exception_brief':brief}
        session.add(AuditLog(request_id=request_id,invoice_id=row.invoice_id,stage='EXCEPTION_BRIEF',
                             action='UPDATED' if previous else 'CREATED',user_id='dashboard-reviewer',
                             before_json=previous,after_json=brief))
        return brief
    return await transaction(db,save)


@router.get('/dashboard/purchase-orders')
async def purchase_orders(db=Depends(get_db)):
    pos = (await db.scalars(select(PurchaseOrder).order_by(PurchaseOrder.po_number))).all()
    po_ids = [po.id for po in pos]
    lines_by_po = {po_id: [] for po_id in po_ids}
    receipts_by_po = {po_id: [] for po_id in po_ids}
    allocations_by_po = {po_id: [] for po_id in po_ids}
    if po_ids:
        for line in (await db.scalars(select(POLineItem).where(POLineItem.po_id.in_(po_ids))
                                      .order_by(POLineItem.po_id, POLineItem.line_num))).all():
            lines_by_po[line.po_id].append({
                'line_num': line.line_num,
                'description': line.description,
                'qty_ordered': str(line.qty_ordered),
                'unit_price': str(line.unit_price),
                'qty_received': str(line.qty_received),
                'qty_invoiced': str(line.qty_invoiced),
            })
        for receipt in (await db.scalars(select(GoodsReceipt).where(GoodsReceipt.po_id.in_(po_ids))
                                         .order_by(GoodsReceipt.received_date, GoodsReceipt.gr_number))).all():
            receipts_by_po[receipt.po_id].append({
                'gr_number': receipt.gr_number,
                'received_date': receipt.received_date.isoformat(),
                'line_items': receipt.line_items,
            })
        rows = (await db.execute(
            select(InvoicePOAllocation, Invoice.request_id, Invoice.invoice_number, Invoice.status)
            .join(Invoice, Invoice.id == InvoicePOAllocation.invoice_id)
            .where(InvoicePOAllocation.po_id.in_(po_ids))
            .order_by(Invoice.created_at, Invoice.id)
        )).all()
        for allocation, req_id, inv_num, inv_status in rows:
            allocations_by_po[allocation.po_id].append({
                'request_id': str(req_id),
                'invoice_id': str(allocation.invoice_id),
                'invoice_number': inv_num,
                'invoice_status': inv_status,
                'amount': str(allocation.amount),
                'line_quantities': allocation.line_quantities,
            })
    items = []
    for po in pos:
        remaining = po.amount_authorized - po.amount_invoiced_to_date
        utilization = float(round((po.amount_invoiced_to_date / po.amount_authorized) * 100, 2))
        items.append({
            'id': str(po.id),
            'po_number': po.po_number,
            'vendor_id': str(po.vendor_id),
            'vendor_name': po.vendor_name,
            'currency': po.currency,
            'status': po.status,
            'amount_authorized': str(po.amount_authorized),
            'amount_invoiced_to_date': str(po.amount_invoiced_to_date),
            'remaining_amount': str(remaining),
            'utilization_pct': utilization,
            'tolerance_pct': str(po.tolerance_pct),
            'line_items': lines_by_po[po.id],
            'receipts': receipts_by_po[po.id],
            'allocations': allocations_by_po[po.id],
        })
    return {'items': items}


@router.get('/dashboard/vendors')
async def vendors(db=Depends(get_db)):
    return {'items': await master_vendors(db)}


@router.post('/dashboard/vendors/approve')
async def approve_vendor(payload: VendorApproveRequest, db=Depends(get_db)):
    async def approve(session):
        name = payload.vendor_name.strip()
        key = normalize_name(name)
        if not key:
            raise DecisionError('INVALID_VENDOR_NAME', 'Enter a supplier name.', 422)
        await advisory_lock(session, 'vendor-master:'+key)
        existing = await master_vendors(session)
        matched, kind, _ = resolve_vendor(name, existing)
        if matched and kind in {'exact', 'alias'}:
            return {'vendor': matched, 'already_exists': True}
        if matched:
            raise DecisionError('VENDOR_NAME_AMBIGUOUS', 'Verify the similar existing supplier before onboarding.')
        entry = {'vendor_id': str(uuid5(NAMESPACE_DNS, 'approved-vendor/'+key)), 'vendor_name': name,
                 'status': 'Approved', 'aliases': [], 'po_mandatory': payload.po_mandatory,
                 'expense_category': payload.expense_category, 'expense_terms': payload.expense_terms,
                 'non_po_currency': payload.non_po_currency, 'max_non_po_amount': str(payload.max_non_po_amount)}
        session.add(ApprovedVendor(vendor_id=UUID(entry['vendor_id']), name_key=key, policy=entry))
        session.add(AuditLog(request_id=payload.request_id or uuid4(), stage='VENDOR_MASTER',
                             action='APPROVED', user_id='dashboard-reviewer', after_json=entry))
        return {'vendor': entry, 'already_exists': False}
    return await transaction(db, approve, request_lifecycle=True)


@router.post('/dashboard/purchase-orders/import')
async def import_purchase_orders(payload: POImportRequest, db=Depends(get_db)):
    reader = csv.DictReader(io.StringIO(payload.csv_text.strip()))
    required_cols = {'po_number', 'vendor_name', 'currency', 'amount_authorized',
                     'line_num', 'description', 'qty_ordered', 'unit_price'}
    if not reader.fieldnames or not required_cols <= {f.strip() for f in reader.fieldnames}:
        raise DecisionError('INVALID_PO_CSV', f'CSV must include columns: {", ".join(sorted(required_cols))}.', 422)
    async with db.begin():
        vendors_list = await master_vendors(db)
    grouped = {}
    for idx, raw in enumerate(reader, 2):
        row = {k.strip(): (v or '').strip() for k, v in raw.items() if k}
        po_number = row.get('po_number', '').upper()
        vendor_name = row.get('vendor_name', '')
        currency = row.get('currency', '').upper()
        if not po_number or not vendor_name or len(currency) != 3:
            raise DecisionError('INVALID_PO_CSV', f'Row {idx}: po_number, vendor_name, and 3-letter currency are required.', 422)
        vendor, kind, _ = resolve_vendor(vendor_name, vendors_list)
        if vendor is None or kind == 'fuzzy':
            raise DecisionError('UNKNOWN_VENDOR_IN_CSV', f'Row {idx}: vendor "{vendor_name}" is not in the allowlist.', 422)
        try:
            authorized = Decimal(row['amount_authorized'])
            line_num = int(row['line_num'])
            qty = Decimal(row['qty_ordered'])
            price = Decimal(row['unit_price'])
        except (InvalidOperation, ValueError, KeyError) as error:
            raise DecisionError('INVALID_PO_CSV', f'Row {idx}: invalid numeric value.', 422) from error
        if not all(n.is_finite() for n in (authorized, qty, price)) or authorized <= 0 or line_num <= 0 or qty <= 0 or price < 0 or not row.get('description'):
            raise DecisionError('INVALID_PO_CSV', f'Row {idx}: amounts/quantities must be positive and description non-empty.', 422)
        entry = grouped.setdefault(po_number, {
            'po_number': po_number,
            'vendor_id': UUID(vendor['vendor_id']),
            'vendor_name': vendor['vendor_name'],
            'currency': currency,
            'amount_authorized': authorized,
            'lines': [],
        })
        if (entry['vendor_id'], entry['currency'], entry['amount_authorized']) != (UUID(vendor['vendor_id']), currency, authorized):
            raise DecisionError('INVALID_PO_CSV', f'Row {idx}: conflicting PO header.', 422)
        if any(line['line_num'] == line_num for line in entry['lines']):
            raise DecisionError('INVALID_PO_CSV', f'Row {idx}: duplicate PO line number.', 422)
        entry['lines'].append({
            'line_num': line_num,
            'description': row['description'],
            'qty_ordered': qty,
            'unit_price': price,
        })
    if not grouped:
        raise DecisionError('INVALID_PO_CSV', 'CSV contains no purchase order rows.', 422)

    async def save(session):
        existing = set((await session.scalars(
            select(PurchaseOrder.po_number).where(PurchaseOrder.po_number.in_(list(grouped)))
        )).all())
        imported, skipped = [], []
        for po_number, data in grouped.items():
            if po_number in existing:
                skipped.append(po_number)
                continue
            po = PurchaseOrder(
                id=uuid4(),
                po_number=po_number,
                vendor_id=data['vendor_id'],
                vendor_name=data['vendor_name'],
                currency=data['currency'],
                status='OPEN',
                amount_authorized=data['amount_authorized'],
            )
            session.add(po)
            await session.flush()
            for line in data['lines']:
                session.add(POLineItem(po_id=po.id, **line))
            imported.append(po_number)
        return imported, skipped

    imported_pos, skipped_pos = await transaction(db, save)
    reprocessed = []
    if imported_pos:
        async with db.begin():
            pending = (await db.scalars(
                select(InvoiceRequest)
                .where(
                    InvoiceRequest.response_json['latest_decision']['status'].astext == 'NEEDS_REVIEW',
                    InvoiceRequest.status != 'REJECTED_DUPLICATE',
                )
                .order_by(InvoiceRequest.created_at)
            )).all()
            imported_set = {number.upper() for number in imported_pos}
            blocking_po_codes = {'PO_NOT_FOUND_OR_AMBIGUOUS', 'LINE_NOT_IN_PO_OR_AMBIGUOUS', 'UNALLOCATED_LINES'}
            targets = []
            for r in pending:
                decision = (r.response_json or {}).get('latest_decision') or {}
                codes = {reason.get('code') for reason in decision.get('reasoning', [])}
                if 'CLARIFICATION_REQUESTED' in codes:
                    continue
                if not (codes & blocking_po_codes):
                    continue
                fields = ((r.response_json or {}).get('current_extraction')
                          or (r.response_json or {}).get('extraction') or {}).get('fields') or {}
                refs = set(fields.get('po_references') or []) | {
                    li.get('po_number') for li in (fields.get('line_items') or []) if li.get('po_number')
                }
                if refs:
                    if imported_set.isdisjoint(str(ref).upper() for ref in refs):
                        continue
                else:
                    vendor, _, _ = resolve_vendor(fields.get('vendor_name'), vendors_list)
                    lines = [line for number in imported_pos for line in grouped[number]['lines']
                             if vendor and str(grouped[number]['vendor_id']) == vendor['vendor_id']
                             and grouped[number]['currency'] == fields.get('currency')]
                    if not any(unique_best(item.get('description') or '', lines, lambda line: line['description'],
                                           threshold=0.90, margin=0) for item in fields.get('line_items', [])):
                        continue
                targets.append((r.request_id, decision['revision']))
        for req_id, rev in targets:
            try:
                updated = await revalidate_request(
                    db,
                    DecisionRevalidateRequest(
                        request_id=req_id,
                        expected_revision=rev,
                        corrections=InvoiceFields(),
                        comment='Auto-reprocessed after PO import',
                    ),
                    reviewer_id='system:po-import',
                )
                reprocessed.append({
                    'request_id': str(req_id),
                    'previous_status': 'NEEDS_REVIEW',
                    'new_status': updated.status.value,
                })
            except DecisionError:
                continue
    return {'imported_pos': imported_pos, 'skipped_pos': skipped_pos, 'reprocessed': reprocessed}


@router.get('/dashboard/stats')
async def stats(db=Depends(get_db)):
    # Rates use the original automatic decision so later reviewer actions do not inflate them.
    original=InvoiceRequest.response_json['decision']['status'].astext
    latest=InvoiceRequest.response_json['latest_decision']['status'].astext
    total,approved,review,duplicates= (await db.execute(select(
        func.count().filter(original.is_not(None)),
        func.count().filter(original.in_(['APPROVED','APPROVED_WITH_NOTES'])),
        func.count().filter(original=='NEEDS_REVIEW'),
        func.count().filter(latest=='REJECTED_DUPLICATE')))).one()
    fields=func.coalesce(InvoiceRequest.response_json['current_extraction']['fields'],
                         InvoiceRequest.response_json['extraction']['fields'])
    currency=fields['currency'].astext.label('currency')
    prevented=(await db.execute(select(currency,
        func.sum(cast(fields['total'].astext,Numeric))).where(latest=='REJECTED_DUPLICATE')
        .group_by(currency))).all()
    spans=select(AuditLog.request_id,
        (func.extract('epoch',func.min(AuditLog.created_at).filter(
            (AuditLog.stage=='NOTIFY') & (AuditLog.action.in_(['COMPLETED','SKIPPED_CACHED']))))-
         func.extract('epoch',func.min(AuditLog.created_at).filter(AuditLog.stage=='WEBHOOK'))).label('seconds')
        ).group_by(AuditLog.request_id).subquery()
    avg_ms=await db.scalar(select(func.avg(spans.c.seconds)*1000).where(spans.c.seconds>=0))
    recorded = await db.scalars(select(InvoiceRequest.response_json['extraction']['llm_calls'])
                                .where(original.is_not(None)))
    provider_calls = [call for group in recorded if group for call in group]
    billed = actual_cost(provider_calls) if provider_calls else None
    cost_note = ('Provider-reported charges across completed invoices.' if billed is not None else
                 'No provider calls recorded.' if not provider_calls else 'Provider billing amount unavailable.')
    return {'total_processed':total,'auto_approval_rate':approved/total if total else 0,
        'review_rate':review/total if total else 0,'duplicate_count':duplicates,
        'duplicate_prevented':{currency or 'UNKNOWN':str(value or 0) for currency,value in prevented},
        'duplicate_prevented_usd':str(next((v for c,v in prevented if c=='USD'),Decimal(0))),
        'avg_processing_ms':float(avg_ms) if avg_ms is not None else None,
        'ai_cost_per_invoice':float(billed/total) if billed is not None and total else None,'ai_cost_note':cost_note,
        'timing_basis':'First WEBHOOK to first completed NOTIFY audit timestamp; completed measured runs only.',
        'rate_basis':'Original automatic decisions, before human review.'}


@router.get('/workflow/status/{request_id}')
async def workflow_status(request_id: UUID,db=Depends(get_db)):
    logs=(await db.scalars(select(AuditLog).where(AuditLog.request_id==request_id)
        .order_by(AuditLog.created_at,AuditLog.id))).all()
    row=await db.get(InvoiceRequest,request_id)
    stages={s:{'name':s,'status':'pending','duration_ms':None,'events':[]} for s in STAGES}
    previous=None
    failed=None
    finished=False
    last_stage=None
    for event in logs:
        if not (event.user_id or '').startswith('n8n:'): continue
        mapped=STAGE_MAP.get(event.stage)
        if not mapped: continue
        last_stage=event.stage
        snapshot={'stage':event.stage,'action':event.action,'created_at':event.created_at,
                  'before':event.before_json,'after':event.after_json}
        stage=stages[mapped]
        stage['events'].append(snapshot)
        stage['status']=('failed' if event.action=='FAILED' else 'skipped' if event.action=='SKIPPED_CACHED'
            else 'running' if event.action in {'WAIT','PROCESSING','RETRY_SCHEDULED'} else 'completed')
        if previous is not None:
            stage['duration_ms']=(stage['duration_ms'] or 0)+max(0,(event.created_at-previous).total_seconds()*1000)
        previous=event.created_at
        if event.stage=='MATCH_DECIDE':
            stages['decide']={**stage,'name':'decide','duration_ms':None,'events':list(stage['events'])}
        failed= snapshot if event.action=='FAILED' else None
        if event.stage=='NOTIFY' and event.action in {'COMPLETED','SKIPPED_CACHED'}: finished=True
    data=(row.response_json or {}) if row else {}
    decision=data.get('latest_decision')
    state='completed' if finished else 'failed' if failed or data.get('error') else 'running' if logs or row else 'waiting'
    if state=='running':
        # A completed audit event establishes which backend operation comes next.
        upcoming={'WEBHOOK':'upload','FILE_VALIDATION':'dup_check','HASH_DUPLICATE_CHECK':'extract',
            'EXTRACT':'validate','VALIDATE':'dup_check','BUSINESS_DUPLICATE_CHECK':'match',
            'MATCH_DECIDE':'store','BRANCH_APPROVED':'store','BRANCH_REJECTED':'store',
            'HUMAN_REVIEW':'store','STORE':'notify'}.get(last_stage)
        if upcoming and stages[upcoming]['status'] in {'pending','completed'}:
            stages[upcoming]['status']='running'
    return {'request_id':request_id,'status':state,'decision':decision,'error':data.get('error') or (failed or {}).get('after'),
        'stages':list(stages.values()),'timing_basis':'Intervals between persisted audit events; match and decide share one backend operation.'}
