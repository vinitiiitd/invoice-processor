import pytest

from database import Invoice
from decision_service import decide_request, persist_extraction
from duplicate_detect import check_duplicates, normalize
from tests.helpers import fixture_extraction, ingest, run

pytestmark = pytest.mark.postgres


@pytest.mark.parametrize('filename,flags',[
    ('inv_duplicate_04a.pdf',{'EXACT_FILE'}),
    ('inv_duplicate_04b.pdf',{'FILE_CONTENT_DIFFERS'}),
    ('inv_conflict_amt_05.pdf',{'AMOUNT_MISMATCH','FILE_CONTENT_DIFFERS'}),
    ('inv_conflict_date_06.pdf',{'DATE_MISMATCH','FILE_CONTENT_DIFFERS'})])
def test_conflict_flags_and_rejected_request_replay(decision_db,filename,flags):
    async def check():
        original = await ingest(decision_db,await fixture_extraction('inv_perfect_01.pdf'))
        extraction = await fixture_extraction(filename)
        rejected = await ingest(decision_db,extraction)
        assert rejected.status == 'REJECTED_DUPLICATE'
        assert rejected.existing_invoice_id == original.invoice_id
        assert {conflict['code'] for conflict in rejected.conflicts} == flags
        async with decision_db.sessions() as session:
            replay = await decide_request(session,extraction)
            assert replay == rejected
    run(check())


def test_revalidation_excludes_current_invoice_for_hash_and_business_key(decision_db):
    async def check():
        extraction = await fixture_extraction('inv_perfect_01.pdf')
        result = await ingest(decision_db,extraction)
        async with decision_db.sessions() as session:
            invoice = await session.get(Invoice,result.invoice_id)
            found = await check_duplicates(session,invoice.vendor_id,invoice.invoice_number,invoice.total,
                                           invoice.invoice_date,invoice.file_hash,invoice.id)
            assert found.existing is None
            assert normalize('inv_2026/001') == invoice.normalized_invoice_number
    run(check())
