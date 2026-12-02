from datetime import date
from decimal import Decimal
import pytest

from config import reference_data
from extract_pdf import parse_text
from models import InvoiceFields, LineItem
from tests.helpers import ingest, run, synthetic_extraction
from validate import validate_invoice


def test_buyer_tax_id_and_bank_account_validation(monkeypatch):
    monkeypatch.setenv('EXPECTED_BUYER_NAME', 'Zamp Technologies')
    vendors, _ = reference_data()

    parsed = parse_text(
        'INVOICE\n'
        'Vendor: Acme Corporation\n'
        'Bill To: Other Company LLC\n'
        'GSTIN: 29WRONG9999F1Z5\n'
        'Bank Account: ****9999\n'
        'Invoice number: INV-2026-777\n'
        'Invoice date: 2026-01-15\n'
        'Currency: USD\n'
        'Description Qty Unit price Amount\n'
        'Platform Support 10 100.00 1000.00\n'
        'Subtotal: 1000.00\nTax: 0.00\nTotal: 1000.00'
    )
    assert parsed.customer_name == 'Other Company LLC'
    assert parsed.vendor_tax_id == '29WRONG9999F1Z5'
    assert parsed.bank_account == '****9999'

    issues = {i.code for i in validate_invoice(parsed, vendors).issues}
    assert {'WRONG_BUYER', 'TAX_ID_MISMATCH', 'BANK_DETAILS_CHANGED'} <= issues

    matching = InvoiceFields(
        vendor_name='Acme Corporation',
        customer_name='Zamp Technologies',
        vendor_tax_id='29AABCA1234F1Z5',
        bank_account='****4321',
        invoice_number='INV-2026-778',
        invoice_date=date(2026, 1, 15),
        currency='USD',
        line_items=[LineItem(description='Platform Support', quantity=Decimal('10'), unit_price=Decimal('100.00'), line_total=Decimal('1000.00'))],
        subtotal=Decimal('1000.00'),
        tax=Decimal('0.00'),
        total=Decimal('1000.00'),
    )
    assert validate_invoice(matching, vendors).passed


@pytest.mark.postgres
def test_offsetting_line_unit_prices_with_exact_grand_total_rejects_over_budget_po(decision_db):
    async def check():
        # PO-2026-009: Analytics Seats (4 * 100 = 400); PO-2026-010: Security Seats (6 * 100 = 600).
        # Invoice grand total matches 1000.00 exactly, but unit prices offset (+30/unit vs -20/unit).
        inv = await synthetic_extraction('OFFSET-4', po=None)
        inv.fields.po_references = ['PO-2026-009', 'PO-2026-010']
        inv.fields.line_items = [
            LineItem(description='Analytics Seats', quantity=Decimal('4'), unit_price=Decimal('130.00'),
                     line_total=Decimal('520.00'), po_number='PO-2026-009'),
            LineItem(description='Security Seats', quantity=Decimal('6'), unit_price=Decimal('80.00'),
                     line_total=Decimal('480.00'), po_number='PO-2026-010'),
        ]
        inv.fields.subtotal = Decimal('1000.00')
        inv.fields.tax = Decimal('0.00')
        inv.fields.total = Decimal('1000.00')
        decision = await ingest(decision_db, inv)
        assert decision.status == 'REJECTED'
        assert any(a.po_number == 'PO-2026-009' and a.deviation_pct == 30 for a in decision.allocations)
        assert any(r['code'] == 'PRICE_MISMATCH' for r in decision.reasoning)
        assert all(not a.posted for a in decision.allocations)

    run(check())
