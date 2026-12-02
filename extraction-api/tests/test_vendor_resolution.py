from decimal import Decimal

from confidence import score_fields
from config import reference_data
from models import InvoiceFields, LineItem
from validate import resolve_vendor, validate_invoice


def test_vendor_alias_and_fuzzy_resolution():
    vendors, pos = reference_data()

    exact, kind, sim = resolve_vendor('Acme Corporation', vendors)
    assert exact is not None and kind == 'exact' and sim == 1.0

    alias, kind, sim = resolve_vendor('Acme Corp.', vendors)
    assert alias is not None and alias['vendor_name'] == 'Acme Corporation' and kind == 'alias' and sim == 1.0

    fuzzy, kind, sim = resolve_vendor('Acme Corporaton', vendors)
    assert fuzzy is not None and fuzzy['vendor_name'] == 'Acme Corporation' and kind == 'fuzzy' and sim >= 0.92

    unknown, kind, _ = resolve_vendor('Unlisted Supply Company', vendors)
    assert unknown is None and kind is None

    ambiguous_vendors = [
        {'vendor_id': '11111111-1111-4111-8111-111111111111', 'vendor_name': 'Global Systems Inc'},
        {'vendor_id': '22222222-2222-4222-8222-222222222222', 'vendor_name': 'Global Systems Corp'},
    ]
    ambiguous, _, _ = resolve_vendor('Global Systems Ltd', ambiguous_vendors)
    assert ambiguous is None


def test_vendor_alias_passes_validation_and_scores_po_candidates():
    vendors, pos = reference_data()
    fields = InvoiceFields(
        vendor_name='Acme Corp.',
        invoice_number='INV-2026-999',
        invoice_date='2026-01-15',
        currency='USD',
        line_items=[LineItem(description='Platform Support', quantity=Decimal('10'), unit_price=Decimal('100'), line_total=Decimal('1000'))],
        subtotal=Decimal('1000'),
        tax=Decimal('0'),
        total=Decimal('1000'),
        po_references=['PO-2026-002'],
    )
    validation = validate_invoice(fields, vendors)
    assert validation.passed, validation.issues
    signals, _ = score_fields(fields, vendors, pos)
    assert signals.vendor_similarity == 1.0
    assert signals.po_match_quality == 1.0


def test_approve_vendor_persists_in_master_and_audit(decision_db, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from main import app

    monkeypatch.setenv('UPLOAD_DIR', str(tmp_path))
    monkeypatch.setenv('WORKFLOW_API_TOKEN', 'test-token-approve-vendor')
    client = TestClient(app, headers={'X-Workflow-Token': 'test-token-approve-vendor'})
    resp = client.post('/dashboard/vendors/approve', json={
        'vendor_name': 'East Repair Inc.',
        'po_mandatory': False,
        'expense_category': 'Repairs',
        'max_non_po_amount': '5000.00',
    })
    assert resp.status_code == 200, resp.text
    assert resp.json()['already_exists'] is False
    vendors = client.get('/dashboard/vendors').json()['items']
    resolved, kind, _ = resolve_vendor('East Repair Inc.', vendors)
    assert resolved is not None and kind == 'exact'
    assert resolved['po_mandatory'] is False
