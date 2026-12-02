"""PO matching and atomic replacement of current invoice contributions."""
from collections import defaultdict
from decimal import Decimal, ROUND_DOWN
from difflib import SequenceMatcher
import re

from sqlalchemy import delete, func, select

from database import (DecisionError, GoodsReceipt, Invoice, InvoicePOAllocation, POLineItem, PurchaseOrder,
                      TolerancePolicy, lock_purchase_orders)
from duplicate_detect import normalize
from models import Decision, POAllocationResult
from validate import normalize_name

D = Decimal
BUNDLE_WORDS = re.compile(
    r'\b(?:bundle|bundled|package|consolidated|combined|lump\s*sum|milestone|retainer)\b', re.I)
APPROVALS = {Decision.APPROVED,Decision.APPROVED_WITH_NOTES}
SEVERITY = {Decision.APPROVED:0,Decision.APPROVED_WITH_NOTES:1,
            Decision.NEEDS_REVIEW:2,Decision.REJECTED:3}


def evaluate_tolerance(deviation_pct):
    """Do not round: negative partial-invoice deviations are also APPROVED."""
    if deviation_pct <= 0:
        return Decision.APPROVED,False
    if deviation_pct <= D('2'):
        return Decision.APPROVED_WITH_NOTES,False
    if deviation_pct <= D('5'):
        return Decision.NEEDS_REVIEW,True
    return Decision.REJECTED,True


def unique_best(value, candidates, key, threshold=0.90, margin=0.05):
    ranked = sorted(((SequenceMatcher(None,normalize_name(value),normalize_name(key(row))).ratio(),row)
                     for row in candidates),key=lambda pair:pair[0],reverse=True)
    if not ranked or ranked[0][0] < threshold:
        return None
    if len(ranked)>1 and ranked[0][0]-ranked[1][0] < margin:
        return None
    return ranked[0][1]


def allocate_amounts(subtotals,total):
    """Proportional tax/residual allocation with exact, nonnegative 4dp amounts."""
    if not subtotals:
        return {}
    ordered = sorted(subtotals,key=str)
    subtotal = sum(subtotals.values(),D(0))
    if subtotal == 0:
        return {key:total if key == ordered[0] else D(0) for key in ordered}
    quantum = D('0.0001')
    raw = {key:total*value/subtotal for key,value in subtotals.items()}
    result = {key:value.quantize(quantum,rounding=ROUND_DOWN) for key,value in raw.items()}
    remaining_units = int((total-sum(result.values(),D(0)))/quantum)
    ranked = sorted(ordered,key=lambda key:(-(raw[key]-result[key]),str(key)))
    for key in ranked[:remaining_units]:
        result[key] += quantum
    return result


async def resolve_lines(db,fields,vendor_id):
    """Explicit exact -> high-confidence fuzzy reference -> unambiguous line inference."""
    pos = list((await db.scalars(select(PurchaseOrder).where(
        PurchaseOrder.vendor_id == vendor_id,PurchaseOrder.currency == fields.currency))).all())
    po_ids = [po.id for po in pos]
    lines = list((await db.scalars(select(POLineItem).where(POLineItem.po_id.in_(po_ids)))).all())
    by_id = {po.id:po for po in pos}
    selected,reasoning,flags = {},[],[]
    references = list(dict.fromkeys(fields.po_references + [l.po_number for l in fields.line_items if l.po_number]))
    global_matches = (await db.scalars(select(PurchaseOrder).where(
        func.upper(PurchaseOrder.po_number).in_([ref.upper() for ref in references])
    ))).all() if references else []
    for reference in references:
        printed = [p for p in global_matches if p.po_number.upper() == reference.upper()]
        po = printed[0] if len(printed) == 1 else None
        if po and (po.vendor_id != vendor_id or po.currency != fields.currency):
            code = 'PO_VENDOR_MISMATCH' if po.vendor_id != vendor_id else 'PO_CURRENCY_MISMATCH'
            flags.append(code)
            reasoning.append({'code': code, 'reference': reference, 'registered_vendor': po.vendor_name,
                              'po_currency': po.currency, 'invoice_currency': fields.currency,
                              'message': f'Printed PO {reference} belongs to {po.vendor_name} in {po.currency}.'})
            continue
        if not printed:
            po = unique_best(reference,pos,lambda p:p.po_number,0.93,0.03)
        if po is None:
            flags.append('PO_NOT_FOUND_OR_AMBIGUOUS')
            reasoning.append({'code':'PO_NOT_FOUND_OR_AMBIGUOUS','reference':reference})
            continue
        selected[reference] = po
        reasoning.append({'code':'PO_EXACT_MATCH' if po.po_number.upper() == reference.upper() else 'PO_FUZZY_MATCH',
                          'reference':reference,'po_number':po.po_number})
    assignments = []
    for index,line in enumerate(fields.line_items):
        if any(getattr(line,k) is None for k in ('quantity','unit_price','line_total')):
            flags.append('INCOMPLETE_LINE')
            continue
        if line.po_number:
            candidates = [selected[line.po_number]] if line.po_number in selected else []
        elif references:
            candidates = list({po.id:po for po in selected.values()}.values())
        else:
            candidates = pos
        candidate_ids = {po.id for po in candidates}
        compatible = [row for row in lines if row.po_id in candidate_ids]
        if line.po_line_num is not None:
            compatible = [row for row in compatible if row.line_num == line.po_line_num]
        exact = [row for row in compatible if normalize_name(row.description) == normalize_name(line.description)]
        matched = exact[0] if len(exact)==1 else (
            unique_best(line.description,compatible,lambda row:row.description,0.90,0.08) if not exact else None)
        if matched is None:
            # Only an explicitly referenced single PO plus explicit bundle wording
            # qualifies. A merely misspelled description must still go to review.
            is_bundled = (
                line.po_line_num is None
                and len(candidates) == 1
                and bool(line.po_number or references)
                and bool(BUNDLE_WORDS.search(line.description))
            )
            if is_bundled and compatible:
                po = candidates[0]
                assignments.append((index, line, po.id, None))
                reasoning.append({
                    'code': 'BUNDLED_LINE_MATCH',
                    'line': index,
                    'po_number': po.po_number,
                    'po_line_count': len(compatible),
                    'message': 'Bundled invoice line matched to PO total without 1-to-1 line itemization.',
                })
                continue
            flags.append('LINE_NOT_IN_PO_OR_AMBIGUOUS')
            reasoning.append({'code':'LINE_NOT_IN_PO_OR_AMBIGUOUS','line':index})
            continue
        po = by_id[matched.po_id]
        assignments.append((index,line,po.id,matched.line_num))
        reasoning.append({'code':'LINE_INFERRED_PO' if not references else 'LINE_MATCH',
                          'line':index,'po_number':po.po_number,'po_line_num':matched.line_num})
    return assignments,reasoning,flags


def policy_for(deviation,policies):
    for policy in policies:
        if not policy.is_active:
            continue
        if policy.tier == 'EXACT':
            fits = deviation <= 0
        else:
            fits = deviation > policy.min_deviation_pct and (
                policy.max_deviation_pct is None or deviation <= policy.max_deviation_pct)
        if fits:
            return policy.tier,Decision(policy.decision)
    return 'UNCONFIGURED',Decision.NEEDS_REVIEW


async def match_and_post(db,invoice,fields,validation,confidence,review_action='revalidate', *, preview=None,
                         review_reasons=(), vendor_policy=None):
    old = list((await db.scalars(select(InvoicePOAllocation).where(
        InvoicePOAllocation.invoice_id == invoice.id))).all())
    old_amounts = {allocation.po_id:allocation.amount for allocation in old}
    old_quantities = defaultdict(lambda:D(0))
    for allocation in old:
        for line in allocation.line_quantities:
            old_quantities[allocation.po_id,int(line['line_num'])] += D(line['quantity'])
    assignments,reasoning,flags = await resolve_lines(db,fields,invoice.vendor_id)
    # Caller-supplied gates (for example a fuzzy vendor match) block posting.
    for reason in review_reasons:
        flags.append(reason['code'])
        reasoning.append(dict(reason))
    ids = set(old_amounts) | {assignment[2] for assignment in assignments}
    if preview:
        pos = list((await db.scalars(select(PurchaseOrder).where(PurchaseOrder.id.in_(ids)))).all())
    else:
        pos = await lock_purchase_orders(db,ids)
    po_by_id = {po.id:po for po in pos}
    line_query = select(POLineItem).where(POLineItem.po_id.in_(ids)).order_by(POLineItem.po_id,POLineItem.line_num)
    if not preview:
        line_query = line_query.with_for_update().execution_options(populate_existing=True)
    locked_lines = list((await db.scalars(line_query)).all())
    line_by_key = {(line.po_id,line.line_num):line for line in locked_lines}
    receipts = list((await db.scalars(select(GoodsReceipt).where(GoodsReceipt.po_id.in_(ids)))).all())
    receipt_pos = {receipt.po_id for receipt in receipts}
    received = defaultdict(lambda:D(0))
    for receipt in receipts:
        for line in receipt.line_items:
            received[receipt.po_id,int(line['line_num'])] += D(line['qty_received'])
    quantities,subtotals = defaultdict(lambda:D(0)),defaultdict(lambda:D(0))
    bundled_pos = set()
    for index,line,po_id,line_num in assignments:
        subtotals[po_id] += line.line_total
        if line_num is None:
            bundled_pos.add(po_id)
            continue
        quantities[po_id,line_num] += line.quantity
        matched = line_by_key[po_id,line_num]
        if abs(matched.unit_price-line.unit_price) > D('0.01'):
            flags.append('PRICE_MISMATCH')
            reasoning.append({'code':'PRICE_MISMATCH','line':index,'po_number':po_by_id[po_id].po_number})
    if len(assignments) != len(fields.line_items):
        flags.append('UNALLOCATED_LINES')
    proposed = {}
    if subtotals and len(assignments) == len(fields.line_items):
        # Distribute the full total, algebraically equivalent to proportional tax.
        # Largest remainders avoid negative last allocations from cumulative rounding.
        proposed = allocate_amounts(subtotals,fields.total)
    override_id = None
    if preview and preview.po_number:
        override_id = next((pid for pid in proposed if po_by_id[pid].po_number == preview.po_number), None)
        if override_id is None:
            raise DecisionError('PO_NOT_IN_PREVIEW', 'The selected PO must match this invoice.', 422)
        if preview.receipt_line_num is not None:
            receipt_key = (override_id, preview.receipt_line_num)
            if receipt_key not in quantities:
                raise DecisionError('RECEIPT_LINE_NOT_IN_PREVIEW', 'Select a PO line matched to this invoice.', 422)
            if preview.receipt_quantity is not None:
                receipt_pos.add(override_id)
                received[receipt_key] = preview.receipt_quantity
    policies = list((await db.scalars(select(TolerancePolicy).order_by(TolerancePolicy.min_deviation_pct,
                                                                    TolerancePolicy.tier))).all())
    status = Decision.APPROVED
    allocations = []
    for po_id,amount in proposed.items():
        po = po_by_id[po_id]
        baseline = po.amount_invoiced_to_date-old_amounts.get(po_id,D(0))
        authorized = po.amount_authorized
        if preview and po_id == override_id and preview.po_authorized_amount is not None:
            authorized = preview.po_authorized_amount
        deviation = (amount-(authorized-baseline))/authorized*100
        tier,decision = policy_for(deviation,policies)
        status = max(status,decision,key=SEVERITY.__getitem__)
        if po.status == 'CLOSED':
            flags.append('PO_CLOSED')
        if po.vendor_id != invoice.vendor_id or po.currency != fields.currency:
            flags.append('PO_VENDOR_OR_CURRENCY_MISMATCH')
        line_quantities = [{'line_num':line_num,'quantity':str(quantity)}
            for (quantity_po,line_num),quantity in sorted(quantities.items(),key=lambda pair:str(pair[0]))
            if quantity_po == po_id]
        allocations.append(POAllocationResult(po_id=po_id,po_number=po.po_number,amount=amount,
            deviation_pct=deviation,tier=tier,posted=False,line_quantities=line_quantities))
        reasoning.append({'code':'TOLERANCE','po_number':po.po_number,'authorized':str(authorized),
            'baseline_invoiced':str(baseline),'proposed_amount':str(amount),
            'deviation_pct':str(deviation),'tier':tier,'decision':decision.value})
    for key,quantity in quantities.items():
        line = line_by_key[key]
        prior_qty = line.qty_invoiced-old_quantities[key]
        proposed_qty = prior_qty+quantity
        if key[0] in receipt_pos and proposed_qty > received[key]:
            flags.append('QUANTITY_EXCEEDS_RECEIVED')
            reasoning.append({'code':'QUANTITY_EXCEEDS_RECEIVED','po_number':po_by_id[key[0]].po_number,
                'line_num':key[1],'qty_received':str(received[key]),'proposed_qty_invoiced':str(proposed_qty)})
        ordered = line.qty_ordered
        if (preview and preview.ordered_quantity is not None and key == (override_id, preview.receipt_line_num)):
            ordered = preview.ordered_quantity
        if proposed_qty > ordered:
            flags.append('QUANTITY_EXCEEDS_ORDERED')
            reasoning.append({
                'code': 'QUANTITY_EXCEEDS_ORDERED',
                'po_number': po_by_id[key[0]].po_number,
                'line_num': key[1],
                'already_invoiced_qty': str(prior_qty),
                'incoming_qty': str(quantity),
                'qty_ordered': str(ordered),
                'proposed_qty_invoiced': str(proposed_qty),
                'message': (
                    f'PO line {key[1]} ({line.description}) already has {prior_qty} of '
                    f'{ordered} ordered units billed; incoming {quantity} exceeds ordered quantity.'
                ),
            })
        elif prior_qty > 0:
            reasoning.append({
                'code': 'LINE_PARTIAL_HISTORY',
                'po_number': po_by_id[key[0]].po_number,
                'line_num': key[1],
                'already_invoiced_qty': str(prior_qty),
                'incoming_qty': str(quantity),
                'remaining_ordered_qty': str(ordered - prior_qty),
                'qty_ordered': str(ordered),
                'message': (
                    f'PO line {key[1]} ({line.description}) had {prior_qty} units already billed; '
                    f'this invoice bills {quantity} within the {ordered} ordered.'
                ),
            })
    for po_id in sorted(bundled_pos, key=str):
        if po_id in receipt_pos:
            flags.append('BUNDLED_LINE_REQUIRES_RECEIPT_REVIEW')
            reasoning.append({
                'code': 'BUNDLED_LINE_REQUIRES_RECEIPT_REVIEW',
                'po_number': po_by_id[po_id].po_number,
                'message': 'Bundled invoice lines cannot be verified against line-level goods receipts automatically.',
            })
        else:
            status = max(status, Decision.APPROVED_WITH_NOTES, key=SEVERITY.__getitem__)
    non_po_approved = False
    references = list(dict.fromkeys(fields.po_references + [l.po_number for l in fields.line_items if l.po_number]))
    if (not references and not assignments and vendor_policy
            and vendor_policy.get('po_mandatory') is False):
        flags = [f for f in flags if f not in {'LINE_NOT_IN_PO_OR_AMBIGUOUS', 'UNALLOCATED_LINES'}]
        reasoning = [r for r in reasoning if r.get('code') not in {'LINE_NOT_IN_PO_OR_AMBIGUOUS'}]
        max_non_po = D(str(vendor_policy.get('max_non_po_amount', '0')))
        category = vendor_policy.get('expense_category', 'Utility / Service')
        policy_currency = vendor_policy.get('non_po_currency', 'USD')
        terms = vendor_policy.get('expense_terms') or [category]
        qualified = all(any(re.search(r'\b' + re.escape(term.strip()) + r'\b', line.description, re.I)
                            for term in terms if term.strip()) for line in fields.line_items)
        if validation.passed and fields.total <= max_non_po and fields.currency == policy_currency and qualified:
            non_po_approved = True
            status = max(status, Decision.APPROVED_WITH_NOTES, key=SEVERITY.__getitem__)
            reasoning.append({
                'code': 'NON_PO_EXPENSE_ALLOWED',
                'expense_category': category,
                'max_non_po_amount': str(max_non_po),
                'message': f'Approved under {category} non-PO expense policy (limit {max_non_po}).',
            })
        else:
            flags.append('NON_PO_APPROVAL_REQUIRED')
            reasoning.append({
                'code': 'NON_PO_APPROVAL_REQUIRED',
                'expense_category': category,
                'max_non_po_amount': str(max_non_po),
                'message': f'Verify eligible {category} charges and the {policy_currency} {max_non_po} cap.',
                'category_matched': qualified, 'policy_currency': policy_currency, 'invoice_currency': fields.currency,
            })
    if (status == Decision.APPROVED_WITH_NOTES and review_action != 'approve'
            and any(a.deviation_pct > 0 for a in allocations)):
        prior_notes = (await db.scalars(
            select(Invoice.decision_reasons)
            .where(Invoice.vendor_id == invoice.vendor_id, Invoice.id != invoice.id,
                   Invoice.status == Decision.APPROVED_WITH_NOTES.value)
            .order_by(Invoice.created_at.desc())
            .limit(10)
        )).all()
        prior_overages = sum(
            1 for reasons in prior_notes
            if any(r.get('code') == 'TOLERANCE' and D(str(r.get('deviation_pct', '0'))) > 0
                   for r in (reasons or []))
        )
        if prior_overages >= 3:
            flags.append('TOLERANCE_EXPLOITATION_PATTERN')
            reasoning.append({
                'code': 'TOLERANCE_EXPLOITATION_PATTERN',
                'prior_minor_overages': prior_overages,
                'message': f'Vendor has {prior_overages} prior invoices just within the 2% tolerance; manual review required.',
            })
    if not validation.passed:
        status = Decision.REJECTED
    elif 'SUSPECTED_DUPLICATE' in flags:
        # Resolve the possible re-bill before applying a second charge to the PO.
        status = Decision.NEEDS_REVIEW
    elif flags or (not proposed and not non_po_approved) or confidence < 0.75:
        status = max(status,Decision.NEEDS_REVIEW,key=SEVERITY.__getitem__)
    if confidence < 0.75:
        reasoning.append({'code':'LOW_EXTRACTION_CONFIDENCE','confidence':confidence})
    reasoning.extend({'code':flag} for flag in dict.fromkeys(flags)
                     if not any(reason['code'] == flag for reason in reasoning))
    if review_action == 'reject':
        status = Decision.REJECTED
        reasoning.append({'code':'MANUAL_REJECT'})
    elif review_action == 'request_clarification':
        status = max(status,Decision.NEEDS_REVIEW,key=SEVERITY.__getitem__)
        reasoning.append({'code':'CLARIFICATION_REQUESTED'})
    if preview:
        return status, allocations, reasoning
    posting = status in APPROVALS
    new_amounts = proposed if posting else {}
    new_quantities = quantities if posting else {}
    # Rows remain locked through decision, audit, response persistence, and COMMIT.
    for po in pos:
        po.amount_invoiced_to_date += new_amounts.get(po.id,D(0))-old_amounts.get(po.id,D(0))
        if po.status != 'CLOSED':
            po.status = ('OPEN' if po.amount_invoiced_to_date == 0 else
                         'PARTIALLY_INVOICED' if po.amount_invoiced_to_date < po.amount_authorized else 'FULLY_INVOICED')
    for key,line in line_by_key.items():
        line.qty_invoiced += new_quantities.get(key,D(0))-old_quantities[key]
        if key[0] in receipt_pos:
            line.qty_received = received[key]
    await db.execute(delete(InvoicePOAllocation).where(InvoicePOAllocation.invoice_id == invoice.id))
    for allocation in allocations:
        allocation.posted = posting
        if posting:
            db.add(InvoicePOAllocation(invoice_id=invoice.id,po_id=allocation.po_id,
                                       amount=allocation.amount,line_quantities=allocation.line_quantities))
    return status,allocations,reasoning
