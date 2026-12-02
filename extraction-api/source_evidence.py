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
            if label and not any(normalize(word['text']) == label and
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
        matches = locate(getattr(fields,field),pages,label=field if field in {'subtotal','tax','total'} else None)
        if matches:
            evidence[field] = matches
    for index,line in enumerate(fields.line_items):
        prefix = f'line_items.{index}'
        descriptions = locate(line.description,pages)
        if descriptions:
            evidence[prefix+'.description'] = descriptions
        for field in ('quantity','unit_price','line_total','po_number'):
            matches = locate(getattr(line,field),pages)
            matches = [match for match in matches if any(match.page == description.page and
                abs(match.bbox[1]-description.bbox[1]) < (25 if field == 'po_number' else 20)
                for description in descriptions)]
            if matches:
                evidence[prefix+'.'+field] = matches
        if descriptions:
            evidence.setdefault('line_items',[]).extend(descriptions)
    for index,po in enumerate(fields.po_references):
        matches = locate(po,pages)
        if matches:
            evidence[f'po_references.{index}'] = matches
    return evidence
