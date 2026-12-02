"""Local extraction checks, deliberately separate from full business approval."""
from datetime import date
from decimal import Decimal
from difflib import SequenceMatcher
import os
import re

from models import InvoiceFields, Issue, ValidationResult

REQUIRED = ('vendor_name', 'invoice_number', 'invoice_date', 'currency',
            'line_items', 'subtotal', 'tax', 'total')


def normalize_name(name):
    return re.sub(r'[^a-z0-9]', '', name.lower().replace('&', ' and '))


def vendor_candidates(vendor: dict) -> list[str]:
    names = [vendor['vendor_name'], *(vendor.get('aliases') or [])]
    return [n for n in names if isinstance(n, str) and n.strip()]


def resolve_vendor(vendor_name: str | None, vendors: list[dict]) -> tuple[dict | None, str | None, float]:
    """Resolve an extracted vendor string via exact name, configured alias, or unambiguous fuzzy match."""
    norm = normalize_name(vendor_name or '')
    if not norm:
        return None, None, 0.0
    exact = [v for v in vendors if normalize_name(v['vendor_name']) == norm]
    if len(exact) == 1:
        return exact[0], 'exact', 1.0
    if len(exact) > 1:
        return None, None, 1.0
    aliased = [v for v in vendors if any(normalize_name(a) == norm for a in (v.get('aliases') or []))]
    if len(aliased) == 1:
        return aliased[0], 'alias', 1.0
    if len(aliased) > 1:
        return None, None, 1.0
    ranked = sorted(
        ((max((SequenceMatcher(None, norm, normalize_name(c)).ratio() for c in vendor_candidates(v)), default=0.0), v)
         for v in vendors),
        key=lambda pair: pair[0],
        reverse=True,
    )
    if not ranked or ranked[0][0] < 0.92:
        return None, None, ranked[0][0] if ranked else 0.0
    if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < 0.04:
        return None, None, ranked[0][0]
    return ranked[0][1], 'fuzzy', ranked[0][0]


def normalize_invoice_number(value):
    # Match PostgreSQL upper(value COLLATE "C"), including Unicode edge cases.
    upper_ascii = value.translate(str.maketrans('abcdefghijklmnopqrstuvwxyz','ABCDEFGHIJKLMNOPQRSTUVWXYZ'))
    return re.sub('[^A-Z0-9]','',upper_ascii)


def effective_amounts(fields: InvoiceFields):
    """For tax-inclusive/embedded invoices, derive missing subtotal/tax from total without inventing separate tax."""
    if fields.tax_mode == 'embedded' and fields.total is not None:
        tax = fields.tax or Decimal('0')
        gross = fields.total + (fields.discount or 0) - (fields.shipping or 0)
        # Persist the net subtotal even if the printed subtotal is gross.
        net = gross - tax
        return (net if fields.subtotal is None or fields.subtotal == gross else fields.subtotal), tax
    return fields.subtotal, fields.tax


def arithmetic_inputs_complete(fields: InvoiceFields) -> bool:
    subtotal, tax = effective_amounts(fields)
    if not fields.line_items or any(value is None for value in (subtotal, tax, fields.total)):
        return False
    return all(getattr(line, key) is not None for line in fields.line_items
               for key in ('quantity', 'unit_price', 'line_total'))


def arithmetic_consistent(fields: InvoiceFields) -> bool:
    if not arithmetic_inputs_complete(fields):
        return False
    subtotal = Decimal(0)
    for line in fields.line_items:
        if abs(line.quantity * line.unit_price - line.line_total) > Decimal('0.01'):
            return False
        subtotal += line.line_total
    effective_subtotal, effective_tax = effective_amounts(fields)
    line_subtotals = [effective_subtotal]
    if fields.tax_mode == 'embedded':
        line_subtotals.append(effective_subtotal + effective_tax)
    return (any(abs(subtotal - expected) <= Decimal('0.01') for expected in line_subtotals)
            and abs(effective_subtotal - (fields.discount or Decimal(0))
                    + (fields.shipping or Decimal(0)) + effective_tax - fields.total) <= Decimal('0.01'))


def validate_invoice(fields: InvoiceFields, vendors: list[dict], today=None, expected_buyer=None):
    issues = []
    def add(code, field, message):
        issues.append(Issue(code=code, field=field, message=message))
    buyer_target = expected_buyer if expected_buyer is not None else os.getenv('EXPECTED_BUYER_NAME', 'Zamp Technologies')
    if buyer_target and fields.customer_name and normalize_name(fields.customer_name) != normalize_name(buyer_target):
        add('WRONG_BUYER', 'customer_name', f'Invoice buyer does not match {buyer_target}.')
    effective_subtotal, effective_tax = effective_amounts(fields)
    for key in REQUIRED:
        if key == 'subtotal':
            value = effective_subtotal
        elif key == 'tax':
            value = effective_tax
        else:
            value = getattr(fields, key)
        if value is None or value == [] or (isinstance(value,str) and not value.strip()):
            add('MISSING_FIELD',key,'Required field is missing.')
    if fields.invoice_number and not normalize_invoice_number(fields.invoice_number):
        add('INVALID_INVOICE_NUMBER','invoice_number','Invoice number must contain ASCII letters or digits.')
    if fields.invoice_date and fields.invoice_date > (today or date.today()):
        add('FUTURE_DATE','invoice_date','Invoice date is in the future.')
    if fields.currency and fields.currency not in {'USD','EUR','GBP','INR','CAD','AUD','JPY','CHF','SGD'}:
        add('UNSUPPORTED_CURRENCY','currency','Currency is outside the configured supported set.')
    resolved_vendor, _, _ = resolve_vendor(fields.vendor_name, vendors)
    if fields.vendor_name and resolved_vendor is None:
        add('UNKNOWN_VENDOR','vendor_name','Vendor requires allowlist review.')
    if resolved_vendor is not None:
        if str(resolved_vendor.get('status', 'Approved')).lower() == 'blocked':
            add('BLOCKED_VENDOR', 'vendor_name', f"{resolved_vendor['vendor_name']} is blocked from payment approval.")
        expected_tax_id = resolved_vendor.get('tax_id')
        if fields.vendor_tax_id and expected_tax_id and normalize_name(fields.vendor_tax_id) != normalize_name(expected_tax_id):
            add('TAX_ID_MISMATCH', 'vendor_tax_id', 'Vendor GSTIN / Tax ID does not match allowlisted supplier record.')
        expected_bank = resolved_vendor.get('bank_account')
        if fields.bank_account and expected_bank and normalize_name(fields.bank_account)[-4:] != normalize_name(expected_bank)[-4:]:
            add('BANK_DETAILS_CHANGED', 'bank_account', 'Bank account differs from allowlisted supplier record; manual verification required.')
    for key in ('subtotal','tax','total','discount','shipping'):
        if getattr(fields,key) is not None and getattr(fields,key) < 0:
            add('NEGATIVE_AMOUNT',key,'Amount must be nonnegative.')
    for index, line in enumerate(fields.line_items):
        if not line.description.strip():
            add('MISSING_FIELD',f'line_items.{index}.description','Description is required.')
        for key in ('quantity','unit_price','line_total'):
            value = getattr(line,key)
            if value is None:
                add('MISSING_FIELD',f'line_items.{index}.{key}','Line value is required.')
            elif value < 0 or (key == 'quantity' and value == 0):
                add('INVALID_LINE_AMOUNT',f'line_items.{index}.{key}','Quantity must be positive; amounts nonnegative.')
    if arithmetic_inputs_complete(fields) and not arithmetic_consistent(fields):
        add('ARITHMETIC_MISMATCH','line_items','Line arithmetic or invoice totals do not reconcile.')
    return ValidationResult(passed=not issues, issues=issues)
