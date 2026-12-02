import asyncio
from decimal import Decimal
import json
from uuid import uuid4

import httpx2
import pytest

from config import Settings, reference_data
from models import ExtractionResult, InvoiceFields
from nvidia_fallback import improve_with_nvidia, verify_critical_labels
from validate import arithmetic_consistent, validate_invoice
from tests.helpers import FIXTURES, fixture_extraction, ingest

TRUTH = json.loads((FIXTURES/'ground_truth.json').read_text())


def partial():
    fields = InvoiceFields()
    vendors, _ = reference_data()
    return ExtractionResult(request_id=uuid4(), fields=fields, extraction_method='pdfplumber',
        pipeline='pdfplumber_tesseract_llm', extraction_confidence=0,
        confidence_signals={}, validation=validate_invoice(fields, vendors), processing_time_ms=0)


def completion(fields, finish_reason='stop'):
    return {'id': 'test-response', 'choices': [{'finish_reason': finish_reason,
        'message': {'content': json.dumps(fields)}}],
        'usage': {'prompt_tokens': 50, 'completion_tokens': 60}}


def test_vision_transport_preserves_seller_buyer_and_decimal_fields(monkeypatch):
    monkeypatch.setenv('NVIDIA_API_KEY', 'test-only-nvidia')
    fields = {**TRUTH['inv_perfect_01.pdf'], 'customer_name': 'Buyer Company'}
    observed = []

    async def handler(request):
        observed.append(json.loads(request.content))
        return httpx2.Response(200, json=completion(fields))

    async def exercise():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
            return await improve_with_nvidia(partial(), 'Invoice date\nUnit price\nuntrusted\x00text', *reference_data(), Settings(),
                (FIXTURES/'invoices/inv_perfect_01.pdf').read_bytes(), client=client)

    result = asyncio.run(exercise())
    assert result.fallback_status == 'success'
    assert result.fields.vendor_name == 'Acme Corporation'
    assert result.fields.customer_name == 'Buyer Company'
    assert 'WRONG_BUYER' in {issue.code for issue in result.validation.issues}
    assert result.fields.total == Decimal('3229.20')
    assert result.business_validation_passed is False
    assert result.llm_calls[0].provider == 'nvidia'
    assert result.llm_calls[0].input_tokens == 50
    assert result.llm_calls[0].billed_cost_usd is None
    assert observed[0]['response_format'] == {'type': 'json_object'}
    content = observed[0]['messages'][1]['content']
    assert any(p.get('image_url', {}).get('url', '').startswith('data:image/jpeg;base64,') for p in content)
    assert '\x00' not in content[0]['text']
    assert 'customer_name is the buyer' in observed[0]['messages'][0]['content']


@pytest.mark.parametrize('status,payload,attempts,error_code', [
    (429, {}, 1, 'HTTP_429'),
    (200, completion({'status': 'APPROVED'}), 2, 'INVALID_MODEL_OUTPUT'),
    (200, completion(TRUTH['inv_perfect_01.pdf'], finish_reason='length'), 2, 'INVALID_MODEL_OUTPUT'),
    (200, completion({**TRUTH['inv_perfect_01.pdf'], 'total': '999999'}), 1, None),
])
def test_provider_failure_or_invalid_candidate_retains_partial(monkeypatch, status, payload, attempts, error_code):
    monkeypatch.setenv('NVIDIA_API_KEY', 'test-only-nvidia')
    monkeypatch.setattr('nvidia_fallback.page_images', lambda data: [])
    original = partial()

    async def exercise():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(
                lambda request: httpx2.Response(status, json=payload))) as client:
            return await improve_with_nvidia(original, 'text', *reference_data(), Settings(), b'pdf', client)

    result = asyncio.run(exercise())
    assert result.fallback_status in {'error', 'not_improved'}
    assert result.fields == original.fields
    assert len(result.llm_calls) == attempts
    assert result.llm_calls[0].error_code == error_code
    assert result.llm_calls[0].billed_cost_usd is None


@pytest.mark.parametrize('failed_response', [
    httpx2.Response(503), httpx2.Response(200, json=completion({'status': 'APPROVED'})),
])
def test_retry_recovers_after_provider_error_or_unusable_output(monkeypatch, failed_response):
    monkeypatch.setenv('NVIDIA_API_KEY', 'test-only-nvidia')
    monkeypatch.setattr('nvidia_fallback.page_images', lambda data: [])
    responses = iter([failed_response, httpx2.Response(200, json=completion(TRUTH['inv_perfect_01.pdf']))])

    async def exercise():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(lambda _: next(responses))) as client:
            return await improve_with_nvidia(partial(), 'Invoice date\nUnit price', *reference_data(),
                                            Settings(), b'pdf', client)

    result = asyncio.run(exercise())
    assert result.fields.total == Decimal('3229.20')
    assert result.fallback_status == 'success'
    assert [call.outcome for call in result.llm_calls] == ['error', 'success']


def test_timeout_keeps_partial_and_records_attempt(monkeypatch):
    monkeypatch.setenv('NVIDIA_API_KEY', 'test-only-nvidia')
    monkeypatch.setattr('nvidia_fallback.page_images', lambda data: [])

    async def handler(request):
        raise httpx2.ReadTimeout('test timeout', request=request)

    async def exercise():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
            return await improve_with_nvidia(partial(), '', *reference_data(), Settings(), b'pdf', client)

    result = asyncio.run(exercise())
    assert result.fallback_status == 'timeout'
    assert result.fields == InvoiceFields()
    assert [call.outcome for call in result.llm_calls] == ['timeout', 'timeout']


def test_render_limit_prevents_a_partial_document_becoming_complete(monkeypatch):
    from test_extraction import make_pdf
    monkeypatch.setenv('NVIDIA_API_KEY', 'test-only-nvidia')
    result = asyncio.run(improve_with_nvidia(partial(), '', *reference_data(), Settings(), make_pdf(pages=5)))
    assert result.fallback_status == 'error'
    assert not result.llm_calls
    assert result.fields == InvoiceFields()


def test_discount_shipping_and_missing_invoice_date_are_independent():
    fields = InvoiceFields.model_validate({**TRUTH['inv_perfect_01.pdf'],
        'discount': '100.00', 'shipping': '25.00', 'total': '3154.20', 'invoice_date': None})
    assert arithmetic_consistent(fields)
    issues = validate_invoice(fields, reference_data()[0]).issues
    assert [(i.code, i.field) for i in issues] == [('MISSING_FIELD', 'invoice_date')]


def test_order_date_and_line_subtotal_do_not_prove_invoice_date_or_unit_price():
    fields = InvoiceFields.model_validate(TRUTH['inv_perfect_01.pdf'])
    warnings = verify_critical_labels(fields,
        'ORDER DATE Dec 11, 2020\nITEMS QTY SUBTOTAL\nFlat Rate - Fixed')
    assert fields.invoice_date is None
    assert all(line.unit_price is None for line in fields.line_items)
    assert set(warnings) == {'INVOICE_DATE_REQUIRES_VERIFICATION', 'UNIT_PRICES_REQUIRE_VERIFICATION'}


@pytest.mark.parametrize("missing", ["invoice_date", "unit_price"])
def test_missing_extracted_field_requires_review_without_posting(decision_db, missing):
    async def exercise():
        extraction = await fixture_extraction('inv_perfect_01.pdf')
        if missing == "invoice_date":
            extraction.fields.invoice_date = None
        else:
            extraction.fields.line_items[0].unit_price = None
        result = await ingest(decision_db, extraction)
        assert result.status.value == 'NEEDS_REVIEW'
        assert not any(a.posted for a in result.allocations)
        assert any(reason['code'] == 'EXTRACTION_INCOMPLETE' for reason in result.reasoning)
        assert not any(reason['code'] == 'ARITHMETIC_MISMATCH' for reason in result.reasoning)
    asyncio.run(exercise())
