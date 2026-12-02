from datetime import date
from decimal import Decimal
import pytest

from config import reference_data
from models import InvoiceFields, LineItem
from tests.helpers import ingest, run, synthetic_extraction
from tests.test_dashboard_api import client
from validate import validate_invoice


def test_blocked_vendor_fails_validation():
    vendors, _ = reference_data()
    fields = InvoiceFields(
        vendor_name='ABC Blocked Solutions',
        invoice_number='INV-BLK-1',
        invoice_date=date(2026, 1, 15),
        currency='USD',
        line_items=[LineItem(description='Platform Support', quantity=Decimal('1'), unit_price=Decimal('100.00'), line_total=Decimal('100.00'))],
        subtotal=Decimal('100.00'),
        tax=Decimal('0.00'),
        total=Decimal('100.00'),
    )
    issues = {i.code for i in validate_invoice(fields, vendors).issues}
    assert 'BLOCKED_VENDOR' in issues


@pytest.mark.postgres
def test_po_vendor_mismatch_non_po_policy_and_csv_import_auto_reprocess(decision_db, monkeypatch):
    async def check():
        # 1. Cross-vendor PO mismatch (Metro Power referencing Acme's PO-2026-001)
        cross = await synthetic_extraction('CROSS-1', po='PO-2026-001')
        cross.fields.vendor_name = 'Metro Power & Grid'
        cross_res = await ingest(decision_db, cross)
        assert cross_res.status == 'NEEDS_REVIEW'
        assert any(r['code'] == 'PO_VENDOR_MISMATCH' for r in cross_res.reasoning)

        # 2. Non-PO expense within limit (Metro Power, Electricity <= 5000) -> APPROVED_WITH_NOTES
        non_po_ok = await synthetic_extraction('ELEC-1', po=None, quantity=1, unit_price='450.00')
        non_po_ok.fields.vendor_name = 'Metro Power & Grid'
        non_po_ok.fields.line_items[0].description = 'Monthly Electricity Usage'
        ok_res = await ingest(decision_db, non_po_ok)
        assert ok_res.status == 'APPROVED_WITH_NOTES'
        assert any(r['code'] == 'NON_PO_EXPENSE_ALLOWED' for r in ok_res.reasoning)

        # 3. Non-PO expense over limit (> 5000) -> NEEDS_REVIEW (NON_PO_APPROVAL_REQUIRED)
        non_po_over = await synthetic_extraction('ELEC-2', po=None, quantity=1, unit_price='6000.00')
        non_po_over.fields.vendor_name = 'Metro Power & Grid'
        non_po_over.fields.line_items[0].description = 'Monthly Electricity Usage'
        over_res = await ingest(decision_db, non_po_over)
        assert over_res.status == 'NEEDS_REVIEW'
        assert any(r['code'] == 'NON_PO_APPROVAL_REQUIRED' for r in over_res.reasoning)

        # 4. Missing PO invoice waits in NEEDS_REVIEW, then PO CSV import auto-reprocesses it to APPROVED
        waiting = await synthetic_extraction('WAIT-PO-901', po='PO-2026-901', quantity=5, unit_price='200.00')
        waiting.fields.line_items[0].description = 'Cloud Compute Cluster'
        wait_res = await ingest(decision_db, waiting)
        assert wait_res.status == 'NEEDS_REVIEW'
        return str(wait_res.request_id)

    waiting_id = run(check())
    c = client(monkeypatch)
    csv_text = (
        'po_number,vendor_name,currency,amount_authorized,line_num,description,qty_ordered,unit_price\n'
        'PO-2026-901,Acme Corporation,USD,1000.00,1,Cloud Compute Cluster,5,200.00\n'
    )
    resp = c.post('/dashboard/purchase-orders/import', json={'csv_text': csv_text})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body['imported_pos'] == ['PO-2026-901']
    reprocessed = next(item for item in body['reprocessed'] if item['request_id'] == waiting_id)
    assert reprocessed['previous_status'] == 'NEEDS_REVIEW'
    assert reprocessed['new_status'] == 'APPROVED'


@pytest.mark.postgres
def test_unrelated_po_import_preserves_clarification_hold(decision_db, monkeypatch):
    from decision_service import revalidate_request
    from models import DecisionRevalidateRequest

    async def setup():
        ext = await synthetic_extraction('CLARIFY-HOLD-1', po='PO-2026-002')
        res = await ingest(decision_db, ext)
        assert res.status == 'APPROVED'
        async with decision_db.sessions() as session:
            held = await revalidate_request(
                session,
                DecisionRevalidateRequest(
                    request_id=res.request_id,
                    expected_revision=res.revision,
                    corrections=InvoiceFields(),
                    comment='Hold pending buyer clarification',
                    action='request_clarification',
                ),
            )
            assert held.status == 'NEEDS_REVIEW'
            return str(res.request_id)

    held_id = run(setup())
    c = client(monkeypatch)
    csv_text = (
        'po_number,vendor_name,currency,amount_authorized,line_num,description,qty_ordered,unit_price\n'
        'PO-2026-999,Acme Corporation,USD,1000.00,1,Unrelated Service,5,200.00\n'
    )
    resp = c.post('/dashboard/purchase-orders/import', json={'csv_text': csv_text})
    assert resp.status_code == 200, resp.text
    assert all(item['request_id'] != held_id for item in resp.json()['reprocessed'])
    assert c.get('/dashboard/invoices/' + held_id).json()['status'] == 'NEEDS_REVIEW'
