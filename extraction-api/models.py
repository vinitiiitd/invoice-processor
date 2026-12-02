"""Public extraction and business decision types; partial extraction is not approval."""
from datetime import date
from decimal import Decimal
from enum import Enum
from uuid import UUID
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, UUID4, model_validator

Money = Annotated[Decimal, Field(max_digits=19, decimal_places=4, allow_inf_nan=False)]
Pipeline = Literal['pdfplumber_only', 'pdfplumber_tesseract', 'pdfplumber_tesseract_llm']


class Model(BaseModel):
    model_config = ConfigDict(extra='forbid')


class LineItem(Model):
    description: str = Field(max_length=500)
    quantity: Money | None = None
    unit_price: Money | None = None
    line_total: Money | None = None
    po_number: str | None = Field(default=None, max_length=50)
    po_line_num: int | None = Field(default=None, gt=0)


class InvoiceFields(Model):
    vendor_name: str | None = Field(default=None, max_length=200)
    vendor_tax_id: str | None = Field(default=None, max_length=64)
    bank_account: str | None = Field(default=None, max_length=64)
    customer_name: str | None = Field(default=None, max_length=200)
    invoice_number: str | None = Field(default=None, max_length=100)
    invoice_date: date | None = None
    due_date: date | None = None
    currency: str | None = Field(default=None, max_length=3)
    line_items: list[LineItem] = Field(default_factory=list, max_length=1000)
    subtotal: Money | None = None
    tax: Money | None = None
    tax_mode: Literal['separated', 'embedded'] | None = None
    discount: Money | None = None
    shipping: Money | None = None
    total: Money | None = None
    po_references: list[str] = Field(default_factory=list, max_length=100)


class ConfidenceSignals(Model):
    extraction_completeness: float = Field(default=0, ge=0, le=1)
    arithmetic_consistency: Literal[0, 1] = 0
    vendor_similarity: float = Field(default=0, ge=0, le=1)
    ocr_mean_confidence: float | None = Field(default=None, ge=0, le=1)
    po_match_quality: float = Field(default=0, ge=0, le=1)


class Issue(Model):
    code: str
    field: str
    message: str


class ValidationResult(Model):
    passed: bool
    issues: list[Issue] = Field(default_factory=list)
    # Extraction-stage checks only; MatchDecisionResult reports the business outcome.
    business_checks_complete: bool = False
    business_validation_passed: bool = False


class SourceEvidence(Model):
    page: int = Field(ge=1)
    bbox: tuple[float, float, float, float]
    page_size: tuple[float, float]
    source_text: str
    source: Literal['pdfplumber', 'tesseract']


class LLMCall(Model):
    provider: Literal['anthropic', 'nvidia'] = 'anthropic'
    model: str
    provider_message_id: str | None = None
    input_tokens: int | None = Field(default=None,ge=0)
    output_tokens: int | None = Field(default=None,ge=0)
    cache_read_input_tokens: int | None = Field(default=None,ge=0)
    cache_creation_input_tokens: int | None = Field(default=None,ge=0)
    latency_ms: int = Field(ge=0)
    outcome: Literal['success','not_improved','timeout','error']
    error_code: str | None = None
    # Token usage is measured; it is not evidence of a per-request billed amount.
    billed_cost_usd: Decimal | None = Field(default=None,ge=0,max_digits=24,decimal_places=12)
    cost_source: Literal['unavailable','provider_billing'] = 'unavailable'


class ExtractionResult(Model):
    request_id: UUID4
    file_hash: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')
    fields: InvoiceFields
    extraction_method: Literal['pdfplumber', 'pdfplumber+tesseract',
                               'pdfplumber+tesseract+llm', 'llm_fallback_timeout']
    pipeline: Pipeline
    extraction_confidence: float = Field(ge=0, le=1)
    confidence_signals: ConfidenceSignals
    validation: ValidationResult
    business_validation_passed: bool = False
    source_evidence: dict[str, list[SourceEvidence]] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    fallback_status: Literal['not_needed', 'disabled', 'success', 'timeout', 'error', 'not_improved'] = 'not_needed'
    processing_time_ms: int = Field(ge=0)
    revision: int = Field(default=1, ge=1)
    llm_calls: list[LLMCall] = Field(default_factory=list)


class ExtractRequest(Model):
    request_id: UUID4
    pdf_base64: str = Field(min_length=1, max_length=70 * 1024 * 1024)
    pipeline: Pipeline = 'pdfplumber_tesseract_llm'


class RevalidateRequest(Model):
    extraction: ExtractionResult
    # Same type, but only explicitly supplied fields replace existing values.
    corrections: InvoiceFields
    expected_revision: int = Field(ge=1)


class Decision(str,Enum):
    APPROVED = 'APPROVED'
    APPROVED_WITH_NOTES = 'APPROVED_WITH_NOTES'
    NEEDS_REVIEW = 'NEEDS_REVIEW'
    REJECTED = 'REJECTED'
    REJECTED_DUPLICATE = 'REJECTED_DUPLICATE'


class POAllocationResult(Model):
    po_id: UUID
    po_number: str
    amount: Money
    deviation_pct: Decimal
    tier: str
    posted: bool
    line_quantities: list[dict]


class MatchDecisionResult(Model):
    request_id: UUID4
    invoice_id: UUID | None = None
    existing_invoice_id: UUID | None = None
    revision: int = Field(default=1,ge=1)
    status: Decision
    requires_review: bool
    business_validation_passed: bool
    escalation_path: str | None = None
    reasoning: list[dict] = Field(default_factory=list)
    conflicts: list[dict] = Field(default_factory=list)
    allocations: list[POAllocationResult] = Field(default_factory=list)


class MatchDecideRequest(Model):
    extraction: ExtractionResult


class DecisionRevalidateRequest(Model):
    invoice_id: UUID | None = None
    request_id: UUID4 | None = None
    corrections: InvoiceFields
    expected_revision: int = Field(ge=1)
    comment: str | None = Field(default=None,max_length=2000)
    action: Literal['revalidate','approve','reject','request_clarification'] = 'revalidate'
    review_id: UUID4 | None = None

    @model_validator(mode='after')
    def identifies_invoice_or_request(self):
        if self.invoice_id is None and self.request_id is None:
            raise ValueError('invoice_id or request_id is required')
        if self.action in {'reject','request_clarification'} and not (self.comment or '').strip():
            raise ValueError('A comment is required for rejection or clarification')
        return self


class ReplayRequest(Model):
    request_id: UUID4
    expected_revision: int = Field(ge=1)
    corrections: InvoiceFields = Field(default_factory=InvoiceFields)
    po_number: str | None = Field(default=None, min_length=1, max_length=50)
    po_authorized_amount: Money | None = Field(default=None, gt=0)
    receipt_line_num: int | None = Field(default=None, gt=0)
    ordered_quantity: Money | None = Field(default=None, gt=0)
    receipt_quantity: Money | None = Field(default=None, ge=0)

    @model_validator(mode='after')
    def complete_scenario(self):
        line_override = self.receipt_quantity is not None or self.ordered_quantity is not None
        if line_override != (self.receipt_line_num is not None):
            raise ValueError('Provide both receipt line number and total received quantity.')
        overrides_po = self.po_authorized_amount is not None or line_override
        if overrides_po != (self.po_number is not None):
            raise ValueError('Provide a PO number and a proposed amount, ordered quantity or received quantity.')
        if not overrides_po and not self.corrections.model_fields_set:
            raise ValueError('Provide at least one hypothetical change.')
        return self


class ExceptionBriefUpdate(Model):
    expected_revision: int = Field(ge=1)
    expected_version: int = Field(ge=0)
    owner: Literal['AP', 'Receiving', 'Buyer']
    next_action: str = Field(min_length=1, max_length=500, pattern=r'\S')
    due_date: date | None = None


class POImportRequest(Model):
    csv_text: str = Field(min_length=1, max_length=2_000_000)


class VendorApproveRequest(Model):
    request_id: UUID4 | None = None
    expense_terms: list[Annotated[str, Field(min_length=1, max_length=100, pattern=r'\S')]] = Field(default_factory=list, max_length=30)
    non_po_currency: str = Field(default='USD', pattern=r'^[A-Z]{3}$')
    vendor_name: str = Field(min_length=1, max_length=200, pattern=r'\S')
    po_mandatory: bool = True
    expense_category: str = Field(default='General', max_length=100)
    max_non_po_amount: Money = Field(default=Decimal('0.00'), ge=0)
