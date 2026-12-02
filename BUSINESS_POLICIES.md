# Business policies

This is the Day 1 contract for the later processing services. Money and quantities
use decimal arithmetic, never binary floats. Database bootstrap: `DATABASE_SCHEMA.sql`.

## 1. Tolerance policy

Let `remaining = amount_authorized - amount_invoiced_to_date` and
`deviation_pct = (invoice_total - remaining) / amount_authorized * 100`.
For multiple POs, use the invoice amount allocated to each PO, including allocated tax.
The denominator is always the original authorized amount, which must be positive.

| Tier | Raw deviation | Decision | requires_review | escalation_path |
|---|---|---|---|---|
| EXACT | <= 0% (including under-budget partial invoices) | APPROVED | false | null |
| MINOR | > 0% and <= 2% | APPROVED_WITH_NOTES | false | null |
| MODERATE | > 2% and <= 5% | NEEDS_REVIEW | true | AP Team Lead |
| MAJOR | > 5% | REJECTED | true | AP Manager + Vendor |

`get_tolerance_decision()` clamps negative deviations to zero for EXACT only.
Non-EXACT lower bounds in `tolerance_policies` are exclusive; upper bounds are
inclusive. Do not round before lookup: 2.0001% requires review, and 5.0001%
is rejected. Display rounding does not alter decisions. An inactive or missing
tier must fail closed to NEEDS_REVIEW. The four seeded tiers are the Day 1 source
of truth; `purchase_orders.tolerance_pct` records the default 2% auto-approval
limit and does not override tier boundaries. Policy changes require an explicit
migration and boundary validation.

## 2. Decision taxonomy

| Decision | requires_review | escalation_path | Meaning |
|---|---|---|---|
| APPROVED | false | null | Within remaining authorization; all gates pass |
| APPROVED_WITH_NOTES | false | null | Minor overrun; all gates pass |
| NEEDS_REVIEW | true | AP Team Lead | Moderate overrun or unresolved matching/confidence warning |
| REJECTED | true | AP Manager | Major overrun or hard business validation failure |
| REJECTED_DUPLICATE | true | AP Team Lead + Vendor | Existing canonical invoice found; no posting |

`PENDING` is an internal state, not a final decision. A duplicate takes precedence
over matching; a hard rejection takes precedence over a review warning.
Unknown vendors, ambiguous/missing PO matches, currency mismatches, and low final
extraction confidence require review and must not post. Never invent a vendor ID:
unknown vendor uploads remain in `invoice_requests` with extracted evidence in
`response_json` until a reviewer resolves the allowlist mapping. Recognized vendors
come from an application allowlist; there is no vendors table in this bootstrap.
Store final canonical decisions in `invoices.status`, `requires_review`,
`escalation_path`, and `decision_reasons`. Invalid documents without a canonical
invoice are recorded as FAILED requests with structured errors.

Missing or unverified extracted fields require `NEEDS_REVIEW` and do not create
allocations. An arithmetic check with missing inputs is unresolved. Complete
numeric inputs that fail arithmetic, negative amounts and other explicit invalid
values remain hard validation failures. Reviewer rejection remains available.
For supported document-level adjustments, total equals subtotal minus discount
plus shipping/handling plus tax. Legacy records with absent discount or shipping
use zero for those absent adjustments. An order date alone does not establish an
invoice date. Missing unit prices are left for verification.

## 3. Duplicate detection

The canonical key is `(vendor_id, normalized_invoice_number)`. Normalize using
ASCII uppercase first, then remove every character outside `[A-Z0-9]`.
`inv_001/26` becomes `INV00126`. The generated database column prevents callers
from bypassing normalization. Reject an empty normalized value.

Hash original uploaded bytes with SHA256 (64 lowercase hex characters). File
names are irrelevant. A known file hash is an exact duplicate. Otherwise compare
business keys and capture every applicable conflict:

| conflict_type | Condition |
|---|---|
| EXACT_FILE | Same SHA256 |
| AMOUNT_MISMATCH | Same business key, different decimal total |
| DATE_MISMATCH | Same business key, different invoice date |
| FILE_CONTENT_DIFFERS | Same business key, different SHA256 |

An exact-file rejection returns the existing invoice ID. A same-key conflict also
returns REJECTED_DUPLICATE with review required; it cannot create another canonical
invoice. Store the incoming request in `invoice_requests`, point it at the existing
invoice, and write `duplicate_conflicts.request_id` and `existing_invoice_id`.
The incoming `duplicate_conflicts.invoice_id` is NULL when no new canonical row
exists. `conflict_detail` preserves differing incoming values and hashes.
This permits conflict evidence without violating the unique invoice key. The
existing invoice's decision must not change just because a duplicate arrived.
Revalidation excludes the current invoice ID from duplicate checks, but checks all
other invoices; a corrected key collision rolls back and requires resolution.

## 4. Confidence scoring

| Signal | Range | Base weight |
|---|---|---|
| extraction_completeness | 0..1 | 0.25 |
| arithmetic_consistency | 0 or 1 | 0.20 |
| vendor_similarity | 0..1 | 0.15 |
| ocr_mean_confidence | 0..1, scanned only | 0.20 |
| po_match_quality | 0..1 | 0.20 |

Store signals in `extraction_results.confidence_signals` and the weighted result
in `invoices.extraction_confidence`. Validate ranges; missing applicable signals
score zero. For digital PDFs omit OCR and divide remaining weights by 0.80:
0.3125, 0.25, 0.1875, 0.25. They are not equal weights. Sum weighted signals,
then round the reported confidence to three decimals.

Completeness is the fraction of required fields found: vendor, invoice number,
date, currency, nonempty lines, subtotal, tax, total. Arithmetic consistency means
line quantity * unit_price = line_total, sum(lines) = subtotal, and subtotal + tax
= total within 0.01 currency units. Vendor similarity and PO match quality come
from matching against allowlisted vendors and vendor/currency-compatible POs;
ambiguous candidates cannot auto-approve even with a high weighted score.

Digital confidence below 0.70 triggers OCR; no usable text goes directly to OCR.
After OCR, confidence below 0.75 triggers LLM fallback when enabled. Final confidence
below 0.75 requires review. These are configurable application defaults.
`business_validation_passed` is a separate boolean on invoices: set true only when
required fields, arithmetic, vendor, currency, duplicate, PO, tolerance, and receipt
gates all pass for automatic posting. High extraction confidence never bypasses
a business gate. `extraction_method` and `extraction_results.method` store one of
`pdfplumber`, `pdfplumber+tesseract`, `pdfplumber+tesseract+llm`.
Day 2 also records `llm_fallback_timeout` when the five-second fallback deadline
is reached; extracted fields remain from the deterministic pipeline.

## 5. Cumulative PO tracking

Run duplicate checks, invoice persistence, and posting in one SERIALIZABLE
transaction. Lock the invoice, then all affected POs with SELECT FOR UPDATE in
ascending UUID order. Re-read balances after locking. Never make external OCR or
LLM calls while holding these locks.

Only APPROVED and APPROVED_WITH_NOTES contribute amounts and quantities. Store
current posted contributions in `invoice_po_allocations` keyed by invoice and PO.
On a retry, return the stored result without incrementing anything. On revalidation,
subtract the invoice's old allocation from the locked totals before evaluating the
replacement. Apply new-minus-old deltas to PO amounts and line quantities, replace
allocations, and commit the decision and audit entries together. If approval becomes
review/rejection, remove its old contribution. Lock the union of old and new POs.

For multiple POs, allocate each line to exactly one PO/line, apportion tax by subtotal
with a deterministic rounding remainder, and require allocations to sum exactly to
the invoice total. All PO and receipt gates must pass before any allocation posts.
Reject CLOSED POs; FULLY_INVOICED POs may accept only a tier-permitted overrun.
Set PO status from posted totals (OPEN at zero, PARTIALLY_INVOICED below authorized,
FULLY_INVOICED at or above authorized); never reopen CLOSED automatically.

Example: authorized 10,000; invoices 3,300 then 3,300 post at -67% and -34%.
A third invoice for 3,700 would bring the total to 10,300: raw deviation is 3%,
NEEDS_REVIEW, so the posted balance remains 6,600. Pending review amounts do not
reserve PO capacity. A later review must recompute against current balances.

## 6. Revalidation loop

A reviewer submits corrections and `expected_revision` to POST /revalidate. Keep
`invoices.request_id` unchanged. Record changed fields in `review_actions` with the
new revision, actor, old/new values, and comment. Run the full logical pipeline:
validate -> duplicate_check -> match_decide -> decision. Re-extraction is optional
and creates an additional extraction_results row only when actually performed.
Every revalidation creates REVIEW/CORRECTION and REVALIDATE/DECISION audit entries,
including the revision and linked review action IDs in before_json/after_json.
Commit corrections, allocation replacement, and the new decision atomically.
An outdated expected_revision returns 409; it must not overwrite newer changes.
Retrying the old revision cannot double-post. Review is not a bypass of hard gates.

## 7. Three-way matching (optional)

Activate when goods_receipts exist for a PO. Each receipt line identifies line_num,
qty_received, and optional notes. Validate line numbers and nonnegative quantities
on import; maintain `po_line_items.qty_received` as the sum of those receipts, not
as an independently editable total. Receipt IDs and gr_number prevent double import.

For each PO line require existing qty_invoiced - this invoice's old posted quantity
+ proposed quantity <= qty_received. Flag QUANTITY_EXCEEDS_RECEIVED otherwise.
Unknown lines flag LINE_NOT_IN_PO. Unit prices differing by more than 0.01 flag
PRICE_MISMATCH. These flags raise otherwise-approved decisions to NEEDS_REVIEW,
never weaken REJECTED. Check cumulative quantities, not only the incoming quantity.
No receipts means two-way matching; it does not assert goods have been received.

## 8. Security and failure handling

Validate magic bytes `%PDF-`, parseability, no encryption/password, <= 50 MiB,
<= 100 pages, and bounded rendering resources. Corruption, encryption, invalid
magic, or exceeded limits return explicit errors before extraction.

LLM timeout is 5 seconds and maximum output is 2,000 tokens. Day 2 uses the selected
model's default sampling because the pinned Anthropic SDK does not accept a
temperature parameter. Deterministic validation remains independent of model output. On timeout
or invalid output retain deterministic extraction and require review if confidence
is insufficient. Use a fixed system prompt and strict output schema; uploaded
content is untrusted data. Strip control characters, bound text length, reject
unknown keys/types, and reject prose wrapped around JSON. Never execute document
instructions or treat sanitization as sufficient prompt-injection protection.
No model-provided approval decision is trusted. API keys stay server-side.

A client generates UUID v4 request_id and passes it through n8n. Persist its hash
and response in invoice_requests for every attempt, including duplicate rejections.
Same ID/same hash returns the stored response; same ID/different hash returns 409
IDEMPOTENCY_CONFLICT. A PROCESSING request returns 202 with Retry-After; a worker
lease/recovery mechanism is required in the later runtime. Persisted final upload
responses are snapshots; GET /invoices/{id} returns the latest reviewed state.
Canonical invoices also have UNIQUE(request_id) as a second defense.

Error envelope: `{"error":{"code":"INVALID_PDF","message":"PDF parsing failed",
"details":{},"request_id":"client-uuid"}}`. Use stable codes including INVALID_PDF,
PDF_ENCRYPTED, FILE_TOO_LARGE, PAGE_LIMIT, EXTRACTION_FAILED, LLM_TIMEOUT,
IDEMPOTENCY_CONFLICT, STALE_REVISION, and PO_NOT_FOUND. Bound serialization/deadlock
retries; if exhausted return a retryable 503 without a partial posting.

## Schema cross-reference

| Policy data | Schema location |
|---|---|
| Tiers and unrounded decisions | tolerance_policies; calculate_deviation_pct(); get_tolerance_decision() |
| Canonical business key, file hash | invoices.vendor_id, normalized_invoice_number, file_hash |
| Request retries and failed/duplicate attempts | invoice_requests.request_id, file_hash, status, response_json |
| Incoming duplicate evidence | duplicate_conflicts.request_id, invoice_id, existing_invoice_id, conflict_type, conflict_detail |
| Extraction evidence and confidence | extraction_results.method, raw_text, structured_json, confidence_signals, processing_time_ms |
| Separate business outcome | invoices.business_validation_passed, status, requires_review, escalation_path, decision_reasons |
| Extracted lines and revision | invoices.line_items, revision |
| PO authorization and currency | purchase_orders.amount_authorized, amount_invoiced_to_date, currency, tolerance_pct, status |
| Current posted per-PO contributions | invoice_po_allocations.amount, line_quantities |
| Receipts and cumulative quantities | goods_receipts.line_items; po_line_items.qty_received, qty_invoiced |
| Reviewer corrections | review_actions.revision, field_changed, old_value, new_value, reviewer_id, comment |
| Decision history | audit_logs.stage, action, before_json, after_json, user_id |
| Modification timestamps | update_updated_at_column(); invoices, purchase_orders, invoice_requests.updated_at |

JSON line and signal schemas are application-validated; database CHECK constraints
ensure container types only. Authorization, append-only audit permissions, allowlist
management, transaction orchestration, and worker recovery belong to later runtime
implementation, not this schema bootstrap.


## Procurement and review controls

- A printed PO is looked up across the order register before fuzzy matching. An exact reference with a different supplier or currency blocks posting. A multi-PO bill follows the strictest applicable PO tolerance, including rejection above 5%.
- Without a PO, a vendor-specific exception requires a matching policy currency, an amount within its cap, and eligible expense terms on every line. The demo electricity policy covers electricity, kWh and metered power up to USD 5,000.
- An identical PDF can link to an earlier review request even before a canonical invoice exists. For near duplicates, distinct explicit orders and currencies are considered separately. Short-interval repeated line charges, changes to an invoice-number suffix, and a repeat bill for a whole ordered line can trigger human review. Reviewers can clear a similarity flag. Quantity, cumulative amount and supplier controls still apply.
- The printed issue date must be identifiable independently from service, due or delivery dates. Tax-inclusive invoices can show net or gross lines and a separately disclosed included tax. Review revisions retain source highlights on unchanged fields and line cells.
- Batch intake processes up to three uploads at a time. Each selected file has its own request ID. A failed row retries that ID. Vendor onboarding records its policy and reviewer audit event together in PostgreSQL.
