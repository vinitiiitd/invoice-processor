"""Read-only duplicate lookup. Call under hash/business-key transaction locks."""
from dataclasses import dataclass, field

from sqlalchemy import or_, select

from database import Invoice
from validate import normalize_invoice_number


def normalize(invoice_number):
    return normalize_invoice_number(invoice_number)


@dataclass
class DuplicateMatch:
    existing: Invoice | None = None
    conflicts: list[dict] = field(default_factory=list)


async def check_duplicates(db, vendor_id, invoice_number, amount, date, file_hash,
                           exclude_invoice_id=None):
    business_key = (Invoice.vendor_id == vendor_id) & (
        Invoice.normalized_invoice_number == normalize(invoice_number))
    query = select(Invoice).where(or_(Invoice.file_hash == file_hash,business_key))
    if exclude_invoice_id:
        query = query.where(Invoice.id != exclude_invoice_id)
    matches = list((await db.scalars(query.order_by(Invoice.created_at,Invoice.id))).all())
    # Prefer an exact-file match even if another business-key match exists.
    existing = next((row for row in matches if row.file_hash == file_hash),matches[0] if matches else None)
    if existing is None:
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
