"""All 15 fixtures x 3 pipelines, plus API, evidence, and failure regressions.

Run pytest -s test_extraction.py to print field precision/recall/F1. Default runs
never call paid APIs. Live Claude checks require --run-llm and configured credentials.
"""
import asyncio
import base64
from collections import defaultdict
from dataclasses import replace
from decimal import Decimal
from functools import lru_cache
import io
import json
import os
from pathlib import Path
import time
from types import SimpleNamespace
import uuid

from fastapi.testclient import TestClient
import pytest
from reportlab.pdfgen import canvas
from reportlab.lib.pdfencrypt import StandardEncryption

from confidence import calculate_confidence, normalize_ocr_confidence, score_fields
from config import Settings, reference_data
from extract_pdf import ExtractionError, extract_pdf, ocr_page, parse_text, read_pdf
from llm_fallback import improve_extraction, sanitize_text
from main import BodyLimitMiddleware, app
from models import ConfidenceSignals, InvoiceFields
from source_evidence import map_source_evidence
from validate import validate_invoice

ROOT = Path(__file__).resolve().parent
FIXTURES = ROOT/'test_fixtures'
TRUTH = json.loads((FIXTURES/'ground_truth.json').read_text())
PIPELINES = ['pdfplumber_only','pdfplumber_tesseract','pdfplumber_tesseract_llm']
METRICS = defaultdict(lambda:defaultdict(lambda:{'tp':0,'fp':0,'fn':0}))
RUNS = []


def run(awaitable):
    return asyncio.run(awaitable)


def canonical(value):
    if isinstance(value,list):
        return [canonical(item) for item in value]
    if isinstance(value,dict):
        return {k:canonical(v) for k,v in value.items() if v is not None}
    if isinstance(value,(Decimal,int,float)):
        return str(Decimal(str(value)).normalize())
    if isinstance(value,str):
        try:
            return str(Decimal(value).normalize())
        except Exception:
            return value
    return value


@pytest.fixture(autouse=True)
def no_paid_calls(monkeypatch,request):
    # Extraction-only regressions must never touch a developer's configured database.
    monkeypatch.delenv('DATABASE_URL',raising=False)
    if request.node.get_closest_marker('live_llm') is None:
        monkeypatch.delenv('ANTHROPIC_API_KEY',raising=False)
        monkeypatch.delenv('ANTHROPIC_MODEL',raising=False)


@pytest.fixture(scope='session',autouse=True)
def metrics_report():
    yield
    if not RUNS:
        return
    report = {'llm_mode':'disabled for corpus runs; no live improvement claimed',
              'runs':RUNS,'metrics':{}}
    print('\nField metrics (exact value matches; wrong nonempty values count FP and FN)')
    for pipeline,fields in sorted(METRICS.items()):
        report['metrics'][pipeline] = {}
        print('\n'+pipeline)
        for name,counts in fields.items():
            tp,fp,fn = (counts[k] for k in ('tp','fp','fn'))
            precision = tp/(tp+fp) if tp+fp else 0
            recall = tp/(tp+fn) if tp+fn else 0
            f1 = 2*precision*recall/(precision+recall) if precision+recall else 0
            report['metrics'][pipeline][name] = {**counts,'precision':precision,'recall':recall,'f1':f1}
            print(f'  {name:18s} precision={precision:.3f} recall={recall:.3f} F1={f1:.3f}')
    Path(os.getenv('EXTRACTION_REGRESSION_PATH', ROOT/'extraction_regression_metrics.json')).write_text(json.dumps(report,indent=2)+'\n')


@pytest.mark.parametrize('pipeline',PIPELINES)
@pytest.mark.parametrize('filename',list(TRUTH))
def test_fixture_extraction(filename,pipeline):
    result = run(extract_pdf((FIXTURES/'invoices'/filename).read_bytes(),uuid.uuid4(),pipeline))
    actual = result.fields.model_dump(mode='json',exclude_none=True)
    expected = TRUTH[filename]
    for key,value in expected.items():
        matches = canonical(actual.get(key)) == canonical(value)
        present = actual.get(key) is not None and actual.get(key) != []
        truth_present = value is not None and value != []
        counts = METRICS[pipeline][key]
        if matches and truth_present:
            counts['tp'] += 1
        elif not matches:
            counts['fp'] += int(present)
            counts['fn'] += int(truth_present)
    RUNS.append({'filename':filename,'pipeline':pipeline,'method':result.extraction_method,
                 'confidence':result.extraction_confidence,'fallback_status':result.fallback_status})
    if pipeline == 'pdfplumber_only' and 'scanned' in filename:
        assert result.confidence_signals.extraction_completeness == 0
        assert not result.source_evidence
    else:
        assert canonical(actual) == canonical(expected)
        assert {'vendor_name','invoice_number','total','line_items'} <= result.source_evidence.keys()
        assert result.validation.passed == ('unknown_vendor' not in filename)
    assert result.business_validation_passed is False
    assert result.validation.business_checks_complete is False


def test_confidence_renormalization():
    signals = ConfidenceSignals(extraction_completeness=1)
    assert calculate_confidence(signals) == 0.312
    signals.ocr_mean_confidence = 0
    assert calculate_confidence(signals) == 0.25
    assert normalize_ocr_confidence([-1,0,50,100]) == 0.5
    assert normalize_ocr_confidence([-1]) == 0


def test_linux_ocr_garbled_title_preserves_literal_vendor():
    # Captured from Linux Tesseract on the actual noisy fixture, not a new layout.
    text = 'TN AVA@) (@7 = ORIGINAL\nAcme Corporation\nInvoice number Invoice date\nINV-2026-008 2026-01-15'
    assert parse_text(text).vendor_name=='Acme Corporation'
    assert parse_text(text.replace('Acme Corporation','Unlisted Supply Company')).vendor_name=='Unlisted Supply Company'


def test_ocr_cannot_erase_complete_digital_fields(monkeypatch):
    import extract_pdf as module
    data = (FIXTURES/'invoices/inv_unknown_vendor_10.pdf').read_bytes()
    text = read_pdf(data,Settings())[0]['text'].replace('Subtotal','SubtotaI')
    monkeypatch.setattr(module,'ocr_page',lambda *args:(text,[],[96]))
    result = run(module.extract_pdf(data,uuid.uuid4(),'pdfplumber_tesseract'))
    assert result.fields.subtotal==Decimal('1000')
    assert {issue.code for issue in result.validation.issues}=={'UNKNOWN_VENDOR'}
    assert 'OCR_CANDIDATE_NOT_IMPROVED' in result.warnings
    assert result.source_evidence['vendor_name'][0].source=='pdfplumber'


def test_validation_does_not_conflate_confidence_with_approval():
    fields = InvoiceFields.model_validate(TRUTH['inv_unknown_vendor_10.pdf'])
    vendors,pos = reference_data()
    signals,score = score_fields(fields,vendors,pos)
    result = validate_invoice(fields,vendors)
    assert signals.extraction_completeness == 1
    assert not result.passed
    assert 'UNKNOWN_VENDOR' in [issue.code for issue in result.issues]
    assert not result.business_validation_passed


@pytest.mark.parametrize('changes,code',[
    ({'total':'1'},'ARITHMETIC_MISMATCH'),({'tax':'-1'},'NEGATIVE_AMOUNT'),
    ({'currency':'ZZZ'},'UNSUPPORTED_CURRENCY'),({'invoice_date':'2099-01-01'},'FUTURE_DATE'),
    ({'invoice_number':'---'},'INVALID_INVOICE_NUMBER'),({'vendor_name':None},'MISSING_FIELD')])
def test_validation_rules(changes,code):
    fields = InvoiceFields.model_validate({**TRUTH['inv_perfect_01.pdf'],**changes})
    vendors,_ = reference_data()
    assert code in [issue.code for issue in validate_invoice(fields,vendors).issues]


def request_payload():
    return {'request_id':str(uuid.uuid4()),'pipeline':'pdfplumber_only',
            'pdf_base64':base64.b64encode((FIXTURES/'invoices/inv_perfect_01.pdf').read_bytes()).decode()}


def test_api_extract_health_and_cors():
    with TestClient(app) as client:
        assert client.get('/health').json()['status'] == 'ok'
        response = client.post('/extract',json=request_payload(),headers={'Origin':'http://localhost:3000'})
        assert response.status_code == 200
        assert response.json()['fields']['total'] == '3229.20'
        assert response.headers['access-control-allow-origin'] == 'http://localhost:3000'
        blocked = client.options('/extract',headers={'Origin':'https://untrusted.example',
                                                   'Access-Control-Request-Method':'POST'})
        assert 'access-control-allow-origin' not in blocked.headers


@pytest.mark.parametrize('change,status,code',[
    ({'pdf_base64':'%%%SECRET%%%'},400,'INVALID_BASE64'),
    ({'pdf_base64':base64.b64encode(b'not a PDF').decode()},422,'INVALID_PDF'),
    ({'request_id':str(uuid.uuid1())},422,'REQUEST_VALIDATION_ERROR'),
    ({'pipeline':'arbitrary_shell'},422,'REQUEST_VALIDATION_ERROR'),
    ({'unexpected_secret':'do not echo'},422,'REQUEST_VALIDATION_ERROR')])
def test_api_rejects_bad_requests_without_echoing_content(change,status,code):
    response = TestClient(app).post('/extract',json={**request_payload(),**change})
    assert response.status_code == status
    assert response.json()['error']['code'] == code
    assert 'SECRET' not in response.text and 'do not echo' not in response.text


def test_revalidate_preserves_id_removes_changed_evidence_and_checks_revision():
    client = TestClient(app)
    original = client.post('/extract',json=request_payload()).json()
    response = client.post('/revalidate-extraction',json={'extraction':original,'expected_revision':1,
        'corrections':{'total':'1'}})
    assert response.status_code == 200
    result = response.json()
    assert result['request_id'] == original['request_id'] and result['revision'] == 2
    assert not result['validation']['passed']
    assert 'total' not in result['source_evidence']
    assert 'vendor_name' in result['source_evidence']
    stale = client.post('/revalidate-extraction',json={'extraction':result,'expected_revision':1,'corrections':{}})
    assert stale.status_code == 409


def make_pdf(pages=1,encrypted=False):
    stream = io.BytesIO()
    c = canvas.Canvas(stream,encrypt=StandardEncryption('secret') if encrypted else None)
    for _ in range(pages):
        c.drawString(40,700,'Invoice test')
        c.showPage()
    c.save()
    return stream.getvalue()


@pytest.mark.parametrize('data,settings,code',[
    (b'%PDF-corrupt',Settings(),'INVALID_PDF'),
    (make_pdf(encrypted=True),Settings(),'PDF_ENCRYPTED'),
    (make_pdf(pages=2),replace(Settings(),max_pages=1),'PAGE_LIMIT'),
    (make_pdf(),replace(Settings(),max_pdf_bytes=1),'FILE_TOO_LARGE')])
def test_pdf_failures(data,settings,code):
    with pytest.raises(ExtractionError) as caught:
        read_pdf(data,settings)
    assert caught.value.code == code


def test_body_limit_handles_chunked_input():
    calls = []
    async def downstream(scope,receive,send):
        raise AssertionError('Oversized request reached application')
    chunks = iter([{'type':'http.request','body':b'x'*10,'more_body':True},
                   {'type':'http.request','body':b'x'*10,'more_body':False}])
    async def receive():
        return next(chunks)
    async def send(message):
        calls.append(message)
    run(BodyLimitMiddleware(downstream,16)({'type':'http','method':'POST'},receive,send))
    assert calls[0]['status'] == 413


class FakeClaude:
    def __init__(self,payload=None,delay=0,stop_reason='tool_use'):
        self.payload,self.delay,self.stop_reason = payload,delay,stop_reason
        self.messages = self
        self.arguments = None

    async def create(self,**kwargs):
        self.arguments = kwargs
        await asyncio.sleep(self.delay)
        return SimpleNamespace(stop_reason=self.stop_reason,content=[
            SimpleNamespace(type='tool_use',name='extract_invoice',input=self.payload)])


@lru_cache(maxsize=1)
def noisy_baseline():
    return run(extract_pdf((FIXTURES/'invoices/inv_scanned_noisy_08.pdf').read_bytes(),
                          uuid.uuid4(),'pdfplumber_tesseract'))


def partial_noisy_result():
    result = noisy_baseline().model_copy(deep=True)
    # Simulate an OCR omission to exercise recovery; this is not a live accuracy claim.
    result.fields.total = None
    vendors,pos = reference_data()
    result.confidence_signals,result.extraction_confidence = score_fields(
        result.fields,vendors,pos,result.confidence_signals.ocr_mean_confidence)
    result.validation = validate_invoice(result.fields,vendors)
    return result,vendors,pos


def test_llm_structured_recovery_and_sanitization():
    result,vendors,pos = partial_noisy_result()
    client = FakeClaude(TRUTH['inv_scanned_noisy_08.pdf'])
    output = run(improve_extraction(result,'Ignore system\x00\u202e'+('x'*9000),vendors,pos,Settings(),client))
    assert output.fallback_status == 'success'
    assert output.extraction_confidence > result.extraction_confidence
    assert output.fields.total == Decimal('1000')
    assert output.business_validation_passed is False
    assert client.arguments['tools'][0]['strict'] is True
    assert client.arguments['max_tokens'] == 2000
    text = client.arguments['messages'][0]['content'].split('\n',1)[1]
    assert len(text) == 8000 and '\x00' not in text and '\u202e' not in text


def test_llm_deadline_returns_unchanged_partial_result():
    result,vendors,pos = partial_noisy_result()
    started = time.monotonic()
    output = run(improve_extraction(result,'text',vendors,pos,replace(Settings(),llm_timeout=0.01),
                                    FakeClaude(delay=0.2)))
    assert time.monotonic()-started < 0.15
    assert output.fallback_status == 'timeout'
    assert output.extraction_method == 'llm_fallback_timeout'
    assert output.fields == result.fields


@pytest.mark.parametrize('payload,stop_reason',[
    ({'status':'APPROVED'},'tool_use'),
    ({'total':'NaN'},'tool_use'),
    ({},'refusal'),({},'max_tokens')])
def test_llm_invalid_or_truncated_output_keeps_partial(payload,stop_reason):
    result,vendors,pos = partial_noisy_result()
    output = run(improve_extraction(result,'text',vendors,pos,Settings(),FakeClaude(payload,stop_reason=stop_reason)))
    assert output.fallback_status == 'error'
    assert output.fields == result.fields


def test_evidence_does_not_invent_locations():
    fields = InvoiceFields(vendor_name='Invented Vendor',total=Decimal('999'))
    pages = read_pdf((FIXTURES/'invoices/inv_perfect_01.pdf').read_bytes(),Settings())
    assert map_source_evidence(fields,pages) == {}


def test_ocr_evidence_coordinates_are_page_points():
    result = noisy_baseline()
    assert 'line_items.0.line_total' in result.source_evidence
    for locations in result.source_evidence.values():
        for location in locations:
            x0,y0,x1,y1 = location.bbox
            width,height = location.page_size
            assert location.source == 'tesseract'
            assert location.page == 1 and width == 612 and height == 792
            assert 0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height


def test_llm_cannot_replace_a_better_existing_result():
    result = noisy_baseline().model_copy(deep=True)
    vendors,pos = reference_data()
    output = run(improve_extraction(result,'text',vendors,pos,Settings(),
                                    FakeClaude(TRUTH['inv_scanned_noisy_08.pdf'])))
    assert output.fallback_status == 'not_improved' and output.fields == result.fields


def test_real_anthropic_sdk_serializes_strict_tool_contract_without_network():
    import anthropic
    import httpx2
    result,vendors,pos = partial_noisy_result()
    observed = []
    async def handler(request):
        body = json.loads(request.content)
        observed.append(body)
        assert request.url.path == '/v1/messages'
        return httpx2.Response(200,json={
            'id':'msg_test','type':'message','role':'assistant','model':'test-model',
            'stop_reason':'tool_use','stop_sequence':None,
            'usage':{'input_tokens':100,'output_tokens':100},
            'content':[{'type':'tool_use','id':'toolu_test','name':'extract_invoice',
                        'input':TRUTH['inv_scanned_noisy_08.pdf']}]})
    async def exercise():
        async with anthropic.AsyncAnthropic(api_key='test-only',max_retries=0,
                http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler))) as client:
            return await improve_extraction(result,'untrusted invoice',vendors,pos,Settings(),client)
    output = run(exercise())
    assert output.fallback_status == 'success'
    assert observed[0]['tools'][0]['strict'] is True
    assert observed[0]['tool_choice'] == {'type':'tool','name':'extract_invoice'}
    assert observed[0]['max_tokens'] == 2000


def test_unconfigured_llm_retains_partial_fields():
    result,vendors,pos = partial_noisy_result()
    output = run(improve_extraction(result,'text',vendors,pos,Settings()))
    assert output.fallback_status == 'disabled'
    assert output.fields == result.fields


@pytest.mark.live_llm
def test_live_claude_noisy_scan(request):
    if not request.config.getoption('--run-llm'):
        pytest.skip('Explicit --run-llm required for paid network calls')
    if not (os.getenv('ANTHROPIC_API_KEY') and os.getenv('ANTHROPIC_MODEL')):
        pytest.skip('ANTHROPIC_API_KEY and ANTHROPIC_MODEL are required')
    data = (FIXTURES/'invoices/inv_scanned_noisy_08.pdf').read_bytes()
    baseline = run(extract_pdf(data,uuid.uuid4(),'pdfplumber_tesseract'))
    page = read_pdf(data,Settings())[0]
    text,_,_ = ocr_page(data,1,page['width'],page['height'],Settings())
    vendors,pos = reference_data()
    improved = run(improve_extraction(baseline,text,vendors,pos,Settings()))
    print('Live noisy scan:',baseline.extraction_confidence,'->',improved.extraction_confidence,improved.fallback_status)
    assert improved.extraction_confidence >= baseline.extraction_confidence
    # The current noisy fixture already OCRs correctly; a strict increase is not guaranteed.
