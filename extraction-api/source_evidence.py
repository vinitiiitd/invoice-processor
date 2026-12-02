"""Field locations in PDF points, top-left origin, one-based page numbers.

OCR word coordinates must already be scaled from image pixels to page points.
Missing/changed/hallucinated values get no evidence, never a guessed rectangle.
"""
from decimal import Decimal, InvalidOperation
import re

from models import SourceEvidence


def normalize(text):
    return re.sub(r'[^a-z0-9]','',text.casefold())


def same_number(a,b):
    try:
        clean = lambda s: re.sub(r'[$€£,]','',s)
        return Decimal(clean(a)) == Decimal(clean(b))
    except InvalidOperation:
        return False


def locate(value, pages, label=None):
    if value is None or value == '':
        return []
    tokens = [normalize(token) for token in str(value).split() if normalize(token)]
    if not tokens:
        return []
    found = []
    for page_number,page in enumerate(pages,1):
        words = [word for word in page['words'] if normalize(word['text'])]
        for index in range(len(words)-len(tokens)+1):
            group = words[index:index+len(tokens)]
            match = [normalize(word['text']) for word in group] == tokens
            if not match and len(tokens) == 1:
                match = same_number(group[0]['text'],str(value))
            if not match:
                continue
            # Do not fabricate a box spanning unrelated rows or page columns.
            if max(word['top'] for word in group)-min(word['top'] for word in group) > 8:
                continue
            if label and not any(normalize(word['text']) in label and
                    abs(word['top']-group[0]['top']) < 6 and word['x0'] < group[0]['x0'] for word in words):
                continue
            found.append(SourceEvidence(page=page_number,
                bbox=tuple(round(v,3) for v in (min(w['x0'] for w in group),min(w['top'] for w in group),
                    max(w['x1'] for w in group),max(w['bottom'] for w in group))),
                page_size=(page['width'],page['height']),source_text=' '.join(w['text'] for w in group),
                source=page.get('source','pdfplumber')))
    return found


def map_source_evidence(fields, pages):
    evidence = {}
    for field in ('vendor_name','customer_name','invoice_number','invoice_date','currency',
                  'subtotal','tax','discount','shipping','total'):
        anchors = {'subtotal': {'subtotal', 'net'}, 'tax': {'tax','vat','gst'}, 'total': {'total','due','payable'}}
        matches = locate(getattr(fields,field), pages, label=anchors.get(field))
        if matches:
            evidence[field] = matches
    for index,line in enumerate(fields.line_items):
        prefix = f'line_items.{index}'
        descriptions = locate(line.description,pages)
        repeated = [i for i, item in enumerate(fields.line_items) if item.description == line.description]
        if len(repeated) > 1:
            descriptions = [descriptions[repeated.index(index)]] if len(descriptions) == len(repeated) else []
        if descriptions:
            evidence[prefix+'.description'] = descriptions
        for field in ('quantity','unit_price','line_total','po_number'):
            matches = locate(getattr(line,field),pages)
            matches = [match for match in matches if any(match.page == description.page and
                abs(match.bbox[1]-description.bbox[1]) < (25 if field == 'po_number' else 20)
                for description in descriptions)]
            # Equal unit and extended prices can occupy different cells on the same row.
            if len(matches) == 1:
                evidence[prefix+'.'+field] = matches
        if descriptions:
            evidence.setdefault('line_items',[]).extend(descriptions)
    for index,po in enumerate(fields.po_references):
        matches = locate(po,pages)
        if matches:
            evidence[f'po_references.{index}'] = matches
    return evidence


def retain_verified_evidence(evidence, before, after):
    """Keep only links which still describe the corresponding field on the same line."""
    retained = {}
    for key, boxes in evidence.items():
        field, *path = key.split('.')
        if field == 'line_items' and len(path) == 2:
            index, column = int(path[0]), path[1]
            if index >= min(len(before.line_items), len(after.line_items)):
                continue
            old, new = before.line_items[index], after.line_items[index]
            if old.description == new.description and getattr(old, column) == getattr(new, column):
                retained[key] = boxes
        elif field != 'line_items' and getattr(before, field, None) == getattr(after, field, None):
            retained[key] = boxes
    descriptions = [box for key, boxes in retained.items() if key.endswith('.description') for box in boxes]
    if descriptions:
        retained['line_items'] = descriptions
    return retained
