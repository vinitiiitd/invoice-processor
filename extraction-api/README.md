# Extraction API (Day 2 foundations)

Day 3 adds persistent processing and full business revalidation. See
[DECISION_ENGINE.md](DECISION_ENGINE.md) for database setup and current decision
contracts. Day 4 adds n8n orchestration and the review form; see
[the orchestration guide](../n8n/README.md). The extraction-only correction endpoint described below is now
`/revalidate-extraction`; `/revalidate` runs the database-backed pipeline.

FastAPI service with label-based digital extraction, Tesseract OCR, optional Claude
structured fallback, local validation, and field-level PDF coordinates. The parser
is a baseline for the supplied synthetic layouts; accuracy on other invoice layouts
must be measured separately. It never reads ground_truth.json during extraction.

## Run locally

Python 3.12, Poppler, and English Tesseract are required:

```bash
brew install tesseract poppler
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -r requirements.lock -r requirements-dev.txt
.venv/bin/uvicorn main:app --reload
```

On Debian/Ubuntu the native packages are `tesseract-ocr tesseract-ocr-eng poppler-utils`.
Interactive API documentation: http://localhost:8000/docs. Health: GET /health.

POST /extract takes JSON, matching the Day 2 base64 upload contract:

```json
{
  "request_id": "18a18dc1-20f7-42cb-a4db-dc6a10538cb1",
  "pdf_base64": "BASE64_OF_ORIGINAL_PDF_BYTES",
  "pipeline": "pdfplumber_tesseract_llm"
}
```

Choose `pdfplumber_only`, `pdfplumber_tesseract`, or `pdfplumber_tesseract_llm`.
Example request using a real fixture:

```bash
.venv/bin/python - <<'PY' > /tmp/invoice-request.json
import base64, json, uuid
from pathlib import Path
print(json.dumps({
    'request_id': str(uuid.uuid4()),
    'pdf_base64': base64.b64encode(Path('test_fixtures/invoices/inv_perfect_01.pdf').read_bytes()).decode(),
    'pipeline': 'pdfplumber_tesseract_llm'
}))
PY
curl --fail-with-body http://localhost:8000/extract \
  -H 'Content-Type: application/json' --data-binary @/tmp/invoice-request.json
```

ExtractionResult contains fields (Decimal values serialize as strings), the client
request_id, extraction_method, extraction_confidence, confidence_signals,
validation, source_evidence, fallback_status, warnings, revision, and processing time.
Low confidence retains the partial result for review. API errors use
`{"error":{"code":"INVALID_PDF","message":"...","details":{},"request_id":"..."}}`.
Request validation errors omit submitted contents so base64 and invoice values are
not echoed. UUID v4 and valid base64 are required. Limits: 20 MiB decoded PDF,
70 MiB request body (including chunked requests), 100 pages, 40 million OCR pixels
per page, 20 seconds per render and OCR operation. Password-protected, encrypted,
corrupt, oversized, and unsupported PDFs receive explicit error codes.

## Pipelines and confidence

Digital extraction below 0.70 triggers OCR. An image-only page always triggers OCR
when enabled, even alongside readable digital pages. Tesseract is run at 300 dpi;
its word confidences exclude -1 structural entries and normalize 0..100 to 0..1.
The 0.75 post-OCR threshold gates Claude. OCR is evaluated as a candidate; it
cannot replace more complete, arithmetically consistent digital fields with a
worse result. OCR_CANDIDATE_NOT_IMPROVED records this selection; source evidence
and confidence signals follow the retained candidate. Confidence weights match BUSINESS_POLICIES.md,
including proportional renormalization when OCR is absent. Local checks cover
required fields, Decimal arithmetic, dates, currency, amounts, and the vendor allowlist.

The extraction stage does not approve invoices. With DATABASE_URL configured,
Day 3 performs duplicate checks, cumulative PO posting, receipt gates, persistent
idempotency, and audit storage through /match-decide and /revalidate. Authentication
remains a deployment boundary requirement.
`validation.passed` reports local checks; `business_checks_complete` and
`business_validation_passed` remain false. High extraction confidence alone cannot
grant business approval. The default reference data is the Day 1 demo allowlist/POs;
mount a directory and set REFERENCE_DATA_DIR to use production reference data.

## Claude fallback

Set ANTHROPIC_API_KEY and ANTHROPIC_MODEL in the process environment. Choose a model
supporting strict tool use and forced tool_choice. No model ID or key is hard-coded,
and `.env.example` is not loaded automatically. Both variables must be set to enable
network calls. Uploaded invoice text leaves the machine only when this fallback is
configured and its confidence gate is reached.

The implementation uses Anthropic's `messages.create` with strict tool input schema,
a fixed system prompt, control-character removal, an 8,000-character input cap,
and 2,000 output tokens. The current pinned SDK no longer accepts a temperature
parameter; sampling uses the selected model's default. The tool response is data only: no tool is
executed. Pydantic validates the result; refusal, truncation, unknown fields, invalid
money/dates, and provider errors retain the partial extraction. Prompt instructions
and sanitization reduce injection exposure but do not guarantee factual output.
Business validation remains deterministic.

An outer async deadline caps the request at five seconds; SDK retries are disabled.
Timeouts preserve fields and set extraction_method=`llm_fallback_timeout` plus
fallback_status=`timeout`. This method is also accepted by DATABASE_SCHEMA.sql.
Other errors retain the prior method with fallback_status=`error`. Missing credentials
yield `disabled`. A candidate replaces existing fields only if confidence increases
without adding validation issues; otherwise it is `not_improved`. Thus a model cannot
raise reported confidence by merely returning a claimed confidence number.

Official contract references: [strict tool use](https://platform.claude.com/docs/en/agents-and-tools/tool-use/strict-tool-use)
and [structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs).

## Source evidence

`source_evidence` maps field paths to lists of `{page,bbox,page_size,source_text,source}`.
Page numbers are one-based; bbox is `[x0,top,x1,bottom]` in PDF points, origin at the
top left. OCR pixels are scaled to page dimensions; do not divide these coordinates
by 300 dpi again. To overlay on a dashboard rendered at width W and height H, scale
x coordinates by W/page_size[0] and y coordinates by H/page_size[1]. Repeated values
may have multiple locations; totals use their row labels and line numbers use their
description rows. Keys include vendor_name, invoice_number, total, line_items, and
line_items.0.description/quantity/unit_price/line_total. Missing text gets no box.

## Revalidation

POST /revalidate-extraction takes the prior ExtractionResult, expected_revision, and a partial
InvoiceFields object named corrections:

```json
{
  "extraction": {"...": "complete previous ExtractionResult"},
  "expected_revision": 1,
  "corrections": {"total": "3229.20"}
}
```

It preserves request_id, increments revision, re-runs local validation and confidence,
and removes evidence for changed fields. A supplied revision mismatch returns 409.
This endpoint is stateless: the revision check compares the supplied snapshot only,
not authoritative database state. Do not use it as a concurrent review or approval
endpoint. Use Day 3 /revalidate for authoritative transaction-backed review. Corrected
values are marked CORRECTIONS_NOT_SOURCE_VERIFIED; a new extraction is required to
map them back to PDF text. Submitted snapshots are not trusted business decisions.

## Tests and metrics

```bash
.venv/bin/pytest -q -s test_extraction.py
```

This runs all 15 fixtures through all three pipelines and writes extraction_metrics.json
with precision/recall/F1 for each field and per-invoice confidence/method. A wrong
nonempty value counts both a false positive and a false negative; missing fields
count false negatives. Empty expected PO references are not positives. line_items
is scored as an exact ordered collection. Matching decimals are compared numerically.
Source evidence and error handling have separate regression checks.

Corpus runs disable paid calls, so pipeline 3 measures OCR with fallback available
but unconfigured. Separate mocked tests cover successful recovery of an OCR omission,
deadline enforcement, refusal, truncation, malformed output, and candidate rejection.
They do not establish live Claude accuracy. The current noisy fixture already OCRs
correctly here, so a strict live confidence increase is not assumed.

To explicitly test your configured Claude account (makes one paid call):

```bash
.venv/bin/pytest -q -s test_extraction.py -m live_llm --run-llm
```

This reports before/after confidence and checks the result does not degrade. It skips
without credentials. Improving already-correct OCR is not a validation requirement.

## Container

```bash
docker build -t extraction-api .
docker run --rm -p 8000:8000 --env-file .env.example extraction-api
curl --fail http://localhost:8000/health
```

The image installs Poppler/Tesseract and locked Python dependencies, runs as an
unprivileged user, and includes an HTTP health check. Credentials stay in runtime
environment variables. Only the demo allowlist and PO metadata are copied, not the
PDF corpus or ground truth. CORS_ORIGINS is a comma-separated exact-origin allowlist
(default http://localhost:3000); CORS is not authentication. Use an authenticated
gateway before external deployment. Docker build/run validation requires Docker.

Day 6 evaluation and production hardening are documented in
[DAY6_VALIDATION.md](../DAY6_VALIDATION.md). Provider attempts now retain measured
usage/latency telemetry; unknown billed costs remain null.
