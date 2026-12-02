"""Read-only duplicate lookup. Call under hash/business-key transaction locks."""
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import re

from sqlalchemy import or_, select

from database import Invoice
from validate import normalize_invoice_number


def normalize(invoice_number):
    return normalize_invoice_number(invoice_number)


def _norm_decimal(value) -> str:
    if value is None:
        return '0.00'
    try:
        return str(Decimal(str(value)).quantize(Decimal('0.01')))
    except (InvalidOperation, ValueError):
        return str(value).strip()


def _line_signature(items) -> list[tuple[str, str, str, str]]:
    """Canonical sorted multiset of line items to catch altered-number/date duplicate bills."""
    sig = []
    for item in items or []:
        get = (lambda k: item.get(k)) if isinstance(item, dict) else (lambda k: getattr(item, k, None))
        desc = re.sub(r'\s+', ' ', str(get('description') or '').strip().lower())
        sig.append((
            desc,
            _norm_decimal(get('quantity')),
            _norm_decimal(get('unit_price')),
            _norm_decimal(get('line_total')),
        ))
    return sorted(sig)


@dataclass
class DuplicateMatch:
    existing: Invoice | None = None
    conflicts: list[dict] = field(default_factory=list)
    is_near: bool = False


async def check_duplicates(db, vendor_id, invoice_number, amount, date, file_hash,
                           exclude_invoice_id=None, line_items=None):
    norm_number = normalize(invoice_number)
    business_key = (Invoice.vendor_id == vendor_id) & (
        Invoice.normalized_invoice_number == norm_number)
    query = select(Invoice).where(or_(Invoice.file_hash == file_hash,business_key))
    if exclude_invoice_id:
        query = query.where(Invoice.id != exclude_invoice_id)
    matches = list((await db.scalars(query.order_by(Invoice.created_at,Invoice.id))).all())
    # Prefer an exact-file match even if another business-key match exists.
    existing = next((row for row in matches if row.file_hash == file_hash),matches[0] if matches else None)
    if existing is None:
        near_query = select(Invoice).where(
            Invoice.vendor_id == vendor_id,
            Invoice.total == amount,
        )
        if exclude_invoice_id:
            near_query = near_query.where(Invoice.id != exclude_invoice_id)
        near_rows = list((await db.scalars(near_query.order_by(Invoice.created_at, Invoice.id))).all())
        incoming_sig = _line_signature(line_items)
        for row in near_rows:
            other = row.normalized_invoice_number
            shorter = min(len(norm_number), len(other))
            # Flag suffix/prefix variants (e.g. INV-101 vs INV-101-A) on the same date,
            # OR identical line-item fingerprint even if invoice number/date was altered.
            similar_number = (
                row.invoice_date == date
                and other != norm_number
                and shorter >= 4
                and (other.startswith(norm_number) or norm_number.startswith(other))
            )
            same_lines = bool(incoming_sig) and incoming_sig == _line_signature(row.line_items)
            if similar_number or same_lines:
                reason = (
                    f'Same vendor, total ({amount}), and date ({date}) as prior invoice '
                    f'{row.invoice_number} (run {row.request_id}).'
                    if similar_number
                    else f'Same vendor, total ({amount}), and identical line items as prior invoice '
                         f'{row.invoice_number} (date {row.invoice_date}, run {row.request_id}) despite altered invoice number/date.'
                )
                return DuplicateMatch(
                    existing=row,
                    is_near=True,
                    conflicts=[{
                        'code': 'SUSPECTED_DUPLICATE',
                        'existing_invoice_id': str(row.id),
                        'existing_request_id': str(row.request_id),
                        'existing_invoice_number': row.invoice_number,
                        'existing_created_at': row.created_at.isoformat() if row.created_at else None,
                        'incoming_invoice_number': invoice_number,
                        'amount': str(amount),
                        'invoice_date': str(date),
                        'message': reason,
                    }],
                )
        return DuplicateMatch()
    if existing.file_hash == file_hash:
        return DuplicateMatch(existing,[{'code':'EXACT_FILE','file_hash':file_hash}])
    conflicts = []
    if existing.total != amount:
        conflicts.append({'code':'AMOUNT_MISMATCH','incoming':str(amount),'existing':str(existing.total)})
    if existing.invoice_date != date:
        conflicts.append({'code':'DATE_MISMATCH','incoming':str(date),'existing':str(existing.invoice_date)})
    conflicts.append({'code':'FILE_CONTENT_DIFFERS','incoming':file_hash,'existing':existing.file_hash})
    return DuplicateMatch(existing,conflicts)
