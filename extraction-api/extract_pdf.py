"""Bounded PDF text/OCR extraction. No ground-truth data is read here."""
import io
import hashlib
import re
import subprocess
import tempfile
import time
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pdfplumber
import pytesseract
from PIL import Image
from pydantic import ValidationError

from confidence import normalize_ocr_confidence, score_fields
from config import Settings, reference_data
from models import ExtractionResult, InvoiceFields, LineItem
from validate import validate_invoice


class ExtractionError(Exception):
    def __init__(self, code, message, status_code=422):
        self.code, self.message, self.status_code = code, message, status_code
        super().__init__(message)


def decimal_value(text):
    try:
        return Decimal(text.replace(',',''))
    except InvalidOperation:
        return None


def detect_tax_mode(text):
    if re.search(
        r'\b(?:prices?\s+include\s+tax|tax[- ]inclusive|incl(?:uding|\.)\s*(?:tax|vat|gst)|gst\s+included|vat\s+included)\b',
        text,
        re.I,
    ):
        return 'embedded'
    return None


def detect_slash_date_order(text: str) -> str | None:
    """Infer DD/MM vs MM/DD when another slash date in the document has a day > 12."""
    saw_dmy = False
    saw_mdy = False
    for token in re.findall(r'\b(\d{1,2}/\d{1,2}/\d{4})\b', text):
        first, second, _ = (int(part) for part in token.split('/'))
        if first > 12 >= second:
            saw_dmy = True
        elif second > 12 >= first:
            saw_mdy = True
    if saw_dmy and not saw_mdy:
        return 'dmy'
    if saw_mdy and not saw_dmy:
        return 'mdy'
    return None


def parse_date_candidate(row, *, allow_non_iso=False, slash_order=None):
    for match in re.findall(r'\b\d{4}-\d{2}-\d{2}\b', row):
        try:
            return date.fromisoformat(match)
        except ValueError:
            pass
    if not allow_non_iso:
        return None
    for pattern, fmt in (
        (r'\b(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})\b', ('%d %b %Y', '%d %B %Y')),
        (r'\b([A-Za-z]{3,9}\s+\d{1,2},\s+\d{4})\b', ('%b %d, %Y', '%B %d, %Y')),
    ):
        for token in re.findall(pattern, row):
            for candidate_fmt in fmt:
                try:
                    return datetime.strptime(token, candidate_fmt).date()
                except ValueError:
                    continue
    for token in re.findall(r'\b(\d{1,2}/\d{1,2}/\d{4})\b', row):
        first, second, year = (int(part) for part in token.split('/'))
        if first > 12 >= second or (slash_order == 'dmy' and first <= 12 and second <= 12):
            try:
                return date(year, second, first)
            except ValueError:
                pass
        elif second > 12 >= first or (slash_order == 'mdy' and first <= 12 and second <= 12):
            try:
                return date(year, first, second)
            except ValueError:
                pass
    return None


def parse_text(text):
    """Label-based baseline, retaining missing values instead of inventing them."""
    rows = [re.sub(r'\s+',' ',row).strip() for row in text.splitlines() if row.strip()]
    fields = {}
    tax_mode = detect_tax_mode(text)
    if tax_mode:
        fields['tax_mode'] = tax_mode
    # Common labeled headers, then the first plain line under the INVOICE title.
    for row in rows:
        match = re.match(r'^(?:Vendor|Supplier|From)\s*:\s*(.+)',row,re.I)
        if match:
            fields['vendor_name'] = match[1]
            break
    for row in rows:
        if 'customer_name' not in fields:
            m = re.match(r'^(?:Bill\s*To|Buyer|Customer)\s*:\s*(.+)', row, re.I)
            if m:
                fields['customer_name'] = m[1]
        if 'vendor_tax_id' not in fields:
            m = re.match(r'^(?:GSTIN|Tax\s*ID|VAT\s*(?:ID|No\.?)|TIN)\s*:\s*([A-Z0-9-]+)', row, re.I)
            if m:
                fields['vendor_tax_id'] = m[1]
        if 'bank_account' not in fields:
            m = re.match(r'^(?:Bank\s*(?:Account|Acct)|IBAN|Account\s*(?:No\.?|Number))\s*:\s*([A-Z0-9*-]+)', row, re.I)
            if m:
                fields['bank_account'] = m[1]
    if 'vendor_name' not in fields:
        for index,row in enumerate(rows[:-1]):
            if re.match(r'^(?:INVOICE|TAX\s+INVOICE|BILL)(?:\s+(?:ORIGINAL|REISSUED COPY))?$',row,re.I):
                following = [r for r in rows[index+1:]
                             if r.upper() not in {'ORIGINAL','REISSUED COPY'}]
                if following:
                    fields['vendor_name'] = following[0]
                break
    if 'vendor_name' not in fields:
        # OCR may destroy a low-contrast title while reading the vendor and labels
        # correctly. In the supported header layout the vendor precedes this pair.
        for index,row in enumerate(rows):
            if index and re.search(r'Invoice\s+number\s+Invoice\s+date',row,re.I):
                candidate = rows[index-1]
                if candidate.upper() not in {'ORIGINAL','REISSUED COPY'}:
                    fields['vendor_name'] = candidate
                break
    for index,row in enumerate(rows):
        if re.search(r'(?:Invoice\s+(?:number|no\.?|#|id)|Bill\s+(?:number|no\.?|#)|Ref\s*#)',row,re.I):
            values = row if re.search(r'(?:INV[-_/\d]|[A-Z]+-\d+|\d{4,})',row,re.I) else (rows[index+1] if index+1<len(rows) else '')
            match = re.search(r'\b(INV[-_/A-Z0-9]*\d[-_/A-Z0-9]*)',values,re.I)
            if not match:
                match = re.search(r'(?:Invoice\s+(?:number|no\.?|#|id)|Bill\s+(?:number|no\.?|#)|Ref\s*#)\s*:?\s*([A-Z0-9][A-Z0-9/_-]*\d[A-Z0-9/_-]*)',values,re.I)
            if not match and values != row:
                match = re.match(r'^([A-Z0-9][A-Z0-9/_-]*\d[A-Z0-9/_-]*)\b',values,re.I)
            if not match:
                # Some vendors use alphabetic references, e.g. INV-HASH-FIRST.
                match = re.search(r'\b(INV[-_/][A-Z][A-Z/_-]*)\b', values, re.I)
            if match:
                fields['invoice_number'] = match[1]
        if 'due_date' not in fields and re.search(r'\bDue\s+date\b', row, re.I):
            parsed_due = parse_date_candidate(row, allow_non_iso=True, slash_order=detect_slash_date_order(text))
            if parsed_due:
                fields['due_date'] = parsed_due
        if 'invoice_date' not in fields and not re.search(r'\b(?:Order|Due|Delivery|Ship(?:ping)?)\s+date\b', row, re.I):
            header_context = bool(re.search(
                r'(?:Invoice|Issue|Issued|Billing)\s+date|\bDate\s+of\s+issue\b|^\s*(?:Date|Dated)\s*:',
                row, re.I,
            ))
            prev_header = bool(index and re.search(r'Invoice\s+(?:number|no\.?|#).*Invoice\s+date',rows[index-1],re.I))
            parsed_date = parse_date_candidate(row, allow_non_iso=(header_context or prev_header),
                                               slash_order=detect_slash_date_order(text))
            if (header_context or prev_header) and parsed_date:
                fields['invoice_date'] = parsed_date
        match = re.search(r'Currency\s*:\s*([A-Z]{3})\b',row,re.I)
        if match:
            fields['currency'] = match[1].upper()
        amount_row = re.sub(r'^(?:Included (?:VAT|GST|tax)|(?:VAT|GST|Tax) included)\b', 'Tax', row, flags=re.I)
        amount_row = re.sub(r'^Net charges\b', 'Subtotal', amount_row, flags=re.I)
        for key in ('subtotal','tax','total'):
            match = re.match(
                rf'^{key}\b(?:\s*\((?:([A-Z]{{3}})|incl\.?\s*(?:tax|vat|gst))\)|\s+incl\.?\s*(?:tax|vat|gst))?\s*:?\s*(?:([A-Z]{{3}})\s+)?([$€£₹]?[-\d,.]+)\s*$',
                amount_row,
                re.I,
            )
            if match:
                fields[key] = decimal_value(match[3].lstrip('$€£₹'))
                code = match[1] or match[2]
                if code:
                    fields['currency'] = code.upper()
        if 'total' not in fields:
            due = re.match(r'^Amount\s+due\b(?:\s*\(([A-Z]{3})\))?\s*:?\s*(?:([A-Z]{3})\s+)?([$€£₹]?[-\d,.]+)\s*$',row,re.I)
            if due:
                fields['total'] = decimal_value(due[3].lstrip('$€£₹'))
                code = due[1] or due[2]
                if code:
                    fields['currency'] = code.upper()
    if 'currency' not in fields:
        symbols = {sym for sym, code in (('$', 'USD'), ('€', 'EUR'), ('£', 'GBP'), ('₹', 'INR')) if sym in text}
        if len(symbols) == 1:
            sym = next(iter(symbols))
            fields['currency'] = {'$': 'USD', '€': 'EUR', '£': 'GBP', '₹': 'INR'}[sym]
    fields['po_references'] = list(dict.fromkeys(re.findall(r'(?<![A-Z0-9_/-])PO-[A-Z0-9-]+',text,re.I)))
    lines = []
    in_table = False
    # Each item ends in quantity, unit price, line amount; column headers delimit it.
    number = r'[$€£₹]?(-?\d[\d,]*(?:\.\d+)?)'
    for row in rows:
        if re.search(r'(?:Description|Item|Service).*(?:Qty|Quantity).*(?:Unit\s*price|Rate|Price|Each).*(?:Amount|Total|Line\s*Total)',row,re.I):
            in_table = True
            continue
        if re.match(r'^(?:Subtotal|Tax|Total|Amount\s+due)\b',row,re.I):
            in_table = False
        if not in_table:
            continue
        match = re.match(rf'^(.+?)\s+{number}\s+{number}\s+{number}$',row)
        if match:
            try:
                lines.append(LineItem(description=match[1],quantity=decimal_value(match[2]),
                    unit_price=decimal_value(match[3]),line_total=decimal_value(match[4])))
            except ValidationError:
                continue
        elif lines and re.match(r'^PO\s*:',row,re.I):
            match = re.search(r'(?<![A-Z0-9_/-])PO-[A-Z0-9-]+',row,re.I)
            if match:
                lines[-1].po_number = match[0]
    fields['line_items'] = lines
    # Individual bad values become partial extraction, not a crashed request.
    try:
        return InvoiceFields.model_validate(fields)
    except ValidationError as error:
        for issue in error.errors():
            fields.pop(issue['loc'][0],None)
        return InvoiceFields.model_validate(fields)


def has_hidden_text(page) -> bool:
    """Detect microscopic (<2pt) text or white text outside any filled dark banner."""
    filled_rects = [
        r for r in (page.rects or [])
        if r.get('fill') and r.get('non_stroking_color') not in ((1, 1, 1), (1.0, 1.0, 1.0), 1, 1.0, None)
    ]
    hidden_count = 0
    for ch in (page.chars or []):
        if not str(ch.get('text', '')).strip():
            continue
        if float(ch.get('size', 10)) < 2.0:
            hidden_count += 1
        elif ch.get('non_stroking_color') in ((1, 1, 1), (1.0, 1.0, 1.0), 1, 1.0):
            cx, cy = float(ch.get('x0', 0)), float(ch.get('top', 0))
            on_dark_bg = any(
                float(r['x0']) <= cx <= float(r['x1']) and float(r['top']) <= cy <= float(r['bottom'])
                for r in filled_rects
            )
            if not on_dark_bg:
                hidden_count += 1
        if hidden_count >= 4:
            return True
    return False


def read_pdf(data, settings):
    if len(data) > settings.max_pdf_bytes:
        raise ExtractionError('FILE_TOO_LARGE','PDF exceeds the size limit.',413)
    if not data.startswith(b'%PDF-'):
        raise ExtractionError('INVALID_PDF','Invalid PDF magic bytes.')
    # Avoid pdfminer's full-file repair scan on malformed uploads. Supported PDFs
    # have a bounded trailer and a real xref table/stream at the declared offset.
    trailer = data[-65536:]
    matches = list(re.finditer(rb'startxref\s+(\d{1,12})\s+%%EOF',trailer))
    if not matches:
        raise ExtractionError('INVALID_PDF','PDF trailer is missing or malformed.')
    offset = int(matches[-1][1])
    target = data[offset:offset+64].lstrip() if 0 < offset < len(data) else b''
    if not (target.startswith(b'xref') or re.match(rb'\d+\s+\d+\s+obj\b',target)):
        raise ExtractionError('INVALID_PDF','PDF cross-reference offset is invalid.')
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            if pdf.doc.encryption:
                raise ExtractionError('PDF_ENCRYPTED','Encrypted PDFs are not supported.')
            if not pdf.pages:
                raise ExtractionError('INVALID_PDF','PDF has no pages.')
            if len(pdf.pages) > settings.max_pages:
                raise ExtractionError('PAGE_LIMIT','PDF exceeds the page limit.')
            pages = []
            for page in pdf.pages:
                if not 0 < page.width <= 14400 or not 0 < page.height <= 14400:
                    raise ExtractionError('PAGE_SIZE_LIMIT','PDF page dimensions exceed limits.')
                pages.append({'text':page.extract_text() or '', 'width':float(page.width),
                              'height':float(page.height), 'words':page.extract_words(),
                              'hidden_text': has_hidden_text(page)})
            return pages
    except ExtractionError:
        raise
    except Exception as error:
        from pdfminer.pdfdocument import PDFPasswordIncorrect
        # pdfplumber wraps pdfminer errors; inspect the exception chain, not text.
        cause, seen, encrypted = error, set(), False
        while cause is not None and id(cause) not in seen:
            seen.add(id(cause))
            encrypted = encrypted or isinstance(cause,PDFPasswordIncorrect)
            cause = cause.__cause__ or cause.__context__
        code = 'PDF_ENCRYPTED' if encrypted else 'INVALID_PDF'
        raise ExtractionError(code,'Encrypted PDF.' if code == 'PDF_ENCRYPTED' else 'PDF parsing failed.') from error


def ocr_page(data, page_index, width, height, settings):
    if width*height*(300/72)**2 > settings.max_ocr_pixels:
        raise ExtractionError('RENDER_LIMIT','Page exceeds OCR pixel limit.')
    with tempfile.TemporaryDirectory(prefix='invoice-ocr-') as folder:
        source, prefix = Path(folder)/'input.pdf', Path(folder)/'page'
        source.write_bytes(data)
        try:
            subprocess.run(['pdftoppm','-f',str(page_index),'-l',str(page_index),'-r','300',
                '-singlefile','-gray','-png',str(source),str(prefix)],check=True,
                capture_output=True,timeout=settings.render_timeout)
            with Image.open(str(prefix)+'.png') as image:
                result = pytesseract.image_to_data(image,config='--psm 6',
                    output_type=pytesseract.Output.DICT,timeout=settings.ocr_timeout)
                size = image.size
        except FileNotFoundError as error:
            raise ExtractionError('OCR_UNAVAILABLE','Poppler is not installed.',503) from error
        except pytesseract.TesseractNotFoundError as error:
            raise ExtractionError('OCR_UNAVAILABLE','Tesseract is not installed.',503) from error
        except (subprocess.TimeoutExpired, RuntimeError) as error:
            raise ExtractionError('OCR_TIMEOUT','OCR or rendering timed out.',503) from error
        except (subprocess.CalledProcessError,OSError) as error:
            raise ExtractionError('OCR_FAILED','PDF rendering or OCR failed.') from error
    groups, words, confidence = {}, [], []
    for index, word in enumerate(result['text']):
        if not word.strip():
            continue
        key = tuple(result[k][index] for k in ('block_num','par_num','line_num'))
        groups.setdefault(key,[]).append(word)
        confidence.append(result['conf'][index])
        x,y,w,h = (result[k][index] for k in ('left','top','width','height'))
        words.append({'text':word,'x0':x/size[0]*width,'top':y/size[1]*height,
                      'x1':(x+w)/size[0]*width,'bottom':(y+h)/size[1]*height})
    return '\n'.join(' '.join(line) for line in groups.values()), words, confidence


async def extract_pdf(data, request_id, pipeline='pdfplumber_tesseract_llm', settings=None, *, references=None):
    from starlette.concurrency import run_in_threadpool
    started = time.monotonic()
    settings = settings or Settings()
    vendors, pos = references if references is not None else reference_data()
    pages = await run_in_threadpool(read_pdf,data,settings)
    texts = [page['text'] for page in pages]
    fields = parse_text('\n'.join(texts))
    signals, score = score_fields(fields,vendors,pos)
    digital_fields,digital_signals,digital_score = fields,signals,score
    digital_pages,digital_texts = [dict(page) for page in pages],list(texts)
    method = 'pdfplumber'
    warnings, ocr_conf = [], []
    if any(page.get('hidden_text') for page in pages):
        warnings.append('HIDDEN_TEXT_SUSPECTED')
    # Per-page OCR prevents a readable cover page from hiding image-only pages.
    for index, page in enumerate(pages):
        if pipeline != 'pdfplumber_only' and (not page['text'].strip() or score < settings.digital_threshold):
            text, words, conf = await run_in_threadpool(ocr_page,data,index+1,page['width'],page['height'],settings)
            page.update(text=text,words=words,source='tesseract')
            texts[index] = text
            ocr_conf.extend(conf)
            method = 'pdfplumber+tesseract'
    if method != 'pdfplumber':
        ocr_fields = parse_text('\n'.join(texts))
        ocr_signals,ocr_score = score_fields(ocr_fields,vendors,pos,normalize_ocr_confidence(ocr_conf))
        quality = lambda s,value:(s.extraction_completeness,s.arithmetic_consistency,value)
        if quality(ocr_signals,ocr_score) >= quality(digital_signals,digital_score):
            fields,signals,score = ocr_fields,ocr_signals,ocr_score
        else:
            # Vendor/PO uncertainty can trigger OCR even when digital text is clean.
            # Retain the complete candidate if OCR loses labels or breaks arithmetic.
            fields,signals,score = digital_fields,digital_signals,digital_score
            pages,texts = digital_pages,digital_texts
            warnings.append('OCR_CANDIDATE_NOT_IMPROVED')
            if any(not page['text'].strip() for page in digital_pages):
                score = min(score,0.74)
                warnings.append('UNREADABLE_PAGES_REQUIRE_REVIEW')
    result = ExtractionResult(request_id=request_id,file_hash=hashlib.sha256(data).hexdigest(),fields=fields,extraction_method=method,
        pipeline=pipeline,extraction_confidence=score,confidence_signals=signals,
        validation=validate_invoice(fields,vendors),warnings=warnings,
        processing_time_ms=int((time.monotonic()-started)*1000))
    if pipeline == 'pdfplumber_tesseract_llm' and score < settings.ocr_threshold:
        from llm_fallback import improve_extraction
        result = await improve_extraction(result,'\n'.join(texts),vendors,pos,settings,pdf_data=data)
    from source_evidence import map_source_evidence
    result.source_evidence = map_source_evidence(result.fields,pages)
    if result.extraction_confidence < settings.ocr_threshold:
        result.warnings.append('LOW_EXTRACTION_CONFIDENCE')
    result.processing_time_ms = int((time.monotonic()-started)*1000)
    return result
