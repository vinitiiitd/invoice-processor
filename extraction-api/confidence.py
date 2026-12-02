from difflib import SequenceMatcher

from models import ConfidenceSignals, InvoiceFields
from validate import REQUIRED, arithmetic_consistent, effective_amounts, normalize_name, resolve_vendor, vendor_candidates

WEIGHTS = {'extraction_completeness':0.25, 'arithmetic_consistency':0.20,
           'vendor_similarity':0.15, 'ocr_mean_confidence':0.20, 'po_match_quality':0.20}


def normalize_ocr_confidence(values):
    """Tesseract scores 0..100; -1 indicates a structural/non-word entry."""
    valid = [float(value) for value in values if 0 <= float(value) <= 100]
    return sum(valid)/len(valid)/100 if valid else 0.0


def calculate_confidence(signals: ConfidenceSignals) -> float:
    weights = dict(WEIGHTS)
    if signals.ocr_mean_confidence is None:
        del weights['ocr_mean_confidence']
    denominator = sum(weights.values())
    return round(sum((getattr(signals,key) or 0)*weight for key,weight in weights.items())/denominator,3)


def score_fields(fields: InvoiceFields, vendors, pos, ocr_confidence=None):
    effective_subtotal, effective_tax = effective_amounts(fields)
    def present(key):
        value = effective_subtotal if key == 'subtotal' else effective_tax if key == 'tax' else getattr(fields, key)
        return value is not None and value != [] and (not isinstance(value, str) or bool(value.strip()))
    found = sum(present(key) for key in REQUIRED)
    vendor = normalize_name(fields.vendor_name or '')
    similarity = max((SequenceMatcher(None,vendor,normalize_name(name)).ratio()
                      for v in vendors for name in vendor_candidates(v)),default=0) if vendor else 0
    resolved_vendor, _, _ = resolve_vendor(fields.vendor_name, vendors)
    vendor_ids = {resolved_vendor['vendor_id']} if resolved_vendor else set()
    candidates = [p for p in pos if p['vendor_id'] in vendor_ids and p['currency'] == fields.currency]
    quality = 0
    if fields.po_references:
        matched = {p['po_number'] for p in candidates} & set(fields.po_references)
        quality = len(matched)/len(set(fields.po_references))
    elif fields.line_items:
        descriptions = {normalize_name(l.description) for l in fields.line_items}
        inferred = [p for p in candidates if descriptions <=
                    {normalize_name(l['description']) for l in p['line_items']}]
        quality = 1 if len(inferred) == 1 else 0
    signals = ConfidenceSignals(extraction_completeness=found/len(REQUIRED),
        arithmetic_consistency=int(arithmetic_consistent(fields)), vendor_similarity=similarity,
        po_match_quality=quality, ocr_mean_confidence=ocr_confidence)
    return signals, calculate_confidence(signals)
