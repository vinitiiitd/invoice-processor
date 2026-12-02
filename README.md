# PS-1 — Invoice Processing

An invoice can be legible and still be unsafe to pay. This application extracts
invoice fields, checks vendor and purchase-order policies, prevents duplicates,
and routes uncertain cases to a reviewer with the original PDF and field evidence.
Every decision includes reasons and an audit trail.

Stack: **n8n + FastAPI + PostgreSQL + Next.js/React**. Money uses `Decimal`;
PostgreSQL transactions protect cumulative PO allocations and request replay.

## Current completion status

The seven-day submission is partially complete. The local extraction, decision,
workflow and dashboard code is implemented and has recorded fixture-based test
results. NVIDIA vision extraction is now configured locally. Public deployment and final
submission remain pending. The December 1 integration is being checked separately
from the earlier fixture-only results below.

| Plan | Implemented | Outstanding or limited verification |
| --- | --- | --- |
| Day 1 | Schema, business policies, architecture and 15 synthetic invoice fixtures | Fixtures cover a limited set of layouts |
| Day 2 | FastAPI endpoints, text extraction, OCR, Claude client, structured-output validation, timeout handling and source evidence | NVIDIA vision provider added for low-confidence extraction; live access confirmed. Broader unseen-layout evaluation remains pending |
| Day 3 | Duplicate checks, PO/receipt matching, cumulative posting, revision checks and transactional idempotency | A new real vendor/order needs corresponding procurement records |
| Day 4 | n8n upload/review workflows, retry/polling, audit events and notification outbox | External email ingestion/delivery has not been verified |
| Day 5 | Upload, history, detail, review, live stages and analytics dashboard | Missing/unverified extracted fields now route to review; explicit invalid values and inconsistent complete arithmetic still fail validation |
| Day 6 | Accuracy, security, concurrency and browser checks, hardened containers and local restore drill | Recorded results apply to the checked-in corpus; unseen-layout robustness and live-model accuracy/cost remain unverified |
| Day 7 | README, demo script, interview Q&A, source bundle and synthesized rehearsal video | Public deployment, deployed acceptance tests, candidate-narrated final video, shared video URL and coordinator submission remain pending |
| Assessment extensions | Read-only Decision Replay and a persistent Exception Brief for reviewer assignments | A preview uses the current database snapshot and expires after 30 seconds |

### Review and replay

Open a canonical invoice's **Decision Replay** page to compare its recorded
decision with a hypothetical result. Try an invoice correction or a matched PO's
proposed authorization and total received quantity. Both sides show the
cumulative amount, deviation and remaining blockers. PostgreSQL runs the preview
in a read-only transaction. To apply reviewed invoice corrections, open the
prefilled review form and submit through the existing n8n revalidation workflow.
Update PO and receipt records separately through their source system.

For the third split invoice (`inv_split_po_11c.pdf`), preview a `10300` authorized
amount for `PO-2026-008`. The receipt check still requires review. Add `103` as
the total received quantity for PO line 1 and the preview becomes `APPROVED`.
The recorded decision stays in review and the actual posted total remains `6600`.

On an invoice awaiting review, the **Exception Brief** suggests an owner and
next action based on the recorded blockers. Set an owner, an optional due date
and a next action, then save. The review queue shows the assignment. Evidence
links highlight available fields in the source PDF, and changes appear in the
audit trail. A new review revision uses a fresh brief and retains the old
assignment in the audit history.

A user-supplied scanned invoice on December 1 exposed a baseline parsing failure:
its printed numeric invoice number and grand total were missed. Its discount and
shipping also exceed the current subtotal-plus-tax arithmetic schema. That
rejection establishes an extraction/validation limitation, rather than evidence
that the bill is commercially invalid. NVIDIA vision support now supplements the baseline, with explicit seller/customer
roles, discount/shipping fields and checks for unsupported date or unit-price
assumptions. Anthropic/Claude support is retained.

```mermaid
flowchart LR
    U[Upload PDF] --> D[Next.js dashboard / authenticated BFF]
    D --> N[n8n upload workflow]
    N --> F[File validation + hash check]
    F --> E[pdfplumber → Tesseract → conditional Claude]
    E --> V[Validation + business duplicates]
    V --> M[PO matching + cumulative decision]
    M --> P[(PostgreSQL: requests, allocations, audit)]
    M --> A[Approved / rejected + notification outbox]
    M --> R[Human review: PDF evidence + corrections]
    R --> Q[Revision-checked revalidation]
    Q --> M
```

## Run locally

Prerequisites: Docker Engine/Desktop with Compose v2, Python 3, approximately
4 GB available container memory, and free disk space for image builds. From this
directory in a fresh checkout:

```bash
python3 deployment/generate_env.py
python3 deployment/prepare-secrets.py
docker compose -f docker-compose.prod.yml up -d --build --wait
docker compose -f docker-compose.prod.yml exec -T fastapi python database.py --seed
curl --fail http://localhost:8000/health
curl --fail http://localhost:3000/api/health
```

Open [dashboard](http://localhost:3000) and sign in as `reviewer` using
`REVIEW_PASSWORD` from your private `.env`. The generator refuses to overwrite
existing credentials. Secret preparation likewise refuses conflicting copies.
Keep `.env` and `.secrets/` private. Seeding imports reference vendors, POs and
receipts; it does not submit invoice PDFs. n8n imports and publishes the bundled
workflows on first startup. Initial startup can take several minutes.
[n8n](http://localhost:5678) is available for workflow inspection.

Subsequent starts use `docker compose -f docker-compose.prod.yml up -d`.
`down` retains volumes; avoid `down -v` when data matters. On this development
machine, use `sh deployment/colima-compose.sh` in place of `docker compose` to
access the isolated Colima profile without changing the default Docker context.

Production Compose binds ports to loopback, runs services as non-root, uses
read-only root filesystems, drops capabilities, and limits memory, processes and
logs. Public hosting additionally needs TLS, private service networking,
persistent storage and externally supplied credentials. A public deployment has
**not yet been verified**; localhost URLs are not submission URLs.

## Business rules

| Check | Behavior |
| --- | --- |
| File safety | PDF only; 20 MiB decoded limit; unreadable, malformed and password-protected PDFs rejected |
| Exact duplicates | SHA-256 detects the same file under another filename |
| Business duplicates | Vendor + normalized invoice number; amount, date and file-content conflicts retained |
| PO selection | Exact reference, constrained fuzzy match, then unambiguous vendor/currency/item inference |
| Cumulative tolerance | Proposed overage ≤0%: APPROVED; >0–2%: APPROVED_WITH_NOTES; >2–5%: NEEDS_REVIEW; >5%: REJECTED |
| Goods receipts | Available receipt quantities checked; mismatches can independently require review |
| Posting | Only approved decisions post allocations; review/rejected proposals do not consume capacity |
| Revalidation | Expected revision required; exclude self from duplicates; atomically replace allocations |
| Idempotency | Persistent UUID key; identical retries replay the original result; changed payloads conflict |

Tolerance comparisons use full decimal precision. Under-invoicing is permitted
because split invoices arrive before a PO is fully consumed. The split fixture
proposes 3,300 + 3,300 + 3,700 = 10,300 against 10,000: **3% → review**.
Only 6,600 is posted while the third invoice awaits review. See
[policies](BUSINESS_POLICIES.md) and [transaction design](ARCHITECTURE.md).


## NVIDIA vision extraction

The local deployment selects NVIDIA Nemotron 3 Nano Omni through
LLM_PROVIDER=nvidia. Clean installations default to the existing Anthropic
provider until a provider is selected. The NVIDIA key is stored in
.secrets/nvidia_api_key and mounted into the API service. It is never added to
browser configuration or an image.

For low-confidence extraction, the selected NVIDIA provider receives bounded
page images and sanitized OCR text. It returns candidate invoice fields, which
undergo schema and arithmetic validation. Seller and customer remain separate.
The arithmetic schema supports subtotal minus document discount plus shipping
and tax. Missing invoice dates and unit prices remain unverified when the OCR
text lacks their labels. These conservative checks can require human review.

NVIDIA fallback has a 55-second total deadline and can retry once on a transient
failure or unusable response. The existing Anthropic deadline remains five seconds. Vision
fallback is limited to four pages per document. Longer documents retain partial
extraction and require review instead of sending an incomplete subset to the
model. Timeouts or invalid responses preserve partial fields. Telemetry records
provider, model, token usage, latency and outcome. It does not claim billed cost
without provider billing evidence.

To select NVIDIA after privately configuring the key, add these non-secret
settings to the local .env, run deployment/prepare-secrets.py and rebuild/restart
the API with the production Compose file:

```dotenv
LLM_PROVIDER=nvidia
NVIDIA_MODEL=nvidia/nemotron-3-nano-omni-30b-a3b-reasoning
NVIDIA_TIMEOUT_SECONDS=55
```

The earlier 45-run extraction report below had zero provider calls. A new live
NVIDIA smoke/document check is separate from that historical report. It does not
establish general invoice accuracy.

On December 1, a fresh upload of the previously rejected external scanned invoice
completed through the dashboard API, n8n, NVIDIA, matching and persistence. It
recovered seller StripesShop, invoice number 9000000001, five items, subtotal
141.00 USD, discount 14.10, shipping 25.00, tax 10.47 and total 162.37. The invoice
went to NEEDS_REVIEW with no allocation because the seller is outside the demo
allowlist and invoice date/unit prices need verification. An order date proposed
by the model was cleared by the label-verification check. The full upload took
69.41 seconds, including a measured 16.69-second model call. This is one live
document check, with provider billing cost unavailable.

## Measured validation

The final Day 7 checks passed: **141 backend tests** (14 optional checks skipped),
**five dashboard tests** plus TypeScript, and **nine fresh local acceptance checks**.
Earlier reruns missed the different-PO >5/s gate at 2.35/s and 4.53/s; focused and
final reruns passed without changing the threshold. All allocation checks passed.
These retained samples show host-sensitive performance, not a guaranteed rate.
See [Day 7 verification](DAY7_VALIDATION.md). The corpus is **15 synthetic PDFs: 13 digital and two
scanned**, with ground truth, POs and receipts in
[test_fixtures](extraction-api/test_fixtures). These are development results,
not a representative production benchmark.

| Validation | Observed result |
| --- | --- |
| Final backend suite | 141 passed; 14 optional external/live checks skipped (94.17s) |
| Dashboard unit tests + TypeScript | 5 passed; type check passed |
| Fresh Day 7 browser/full-stack suite | 9 passed against an isolated local hardened stack (104.39s) |
| Initial fixture decisions | 15/15 matched manifest |
| December 1 concurrent logical uploads, same / different PO | 12.42 / 7.84 uploads/s in the isolated rerun; no double allocation |
| December 1 three split requests with ten retries | 4.45 logical uploads/s, including required polling delays |
| Backup drill | Database restore and archive checks verified without replacing live data |

Throughput measures in-process FastAPI ASGI requests plus real PostgreSQL,
including extraction and matching. It excludes network and n8n overhead.
One different-PO run taken alongside the image build measured 4.96 uploads/s.
See [validation record](DAY6_VALIDATION.md),
[concurrency samples](extraction-api/concurrency_metrics.json), and
[extraction report](extraction-api/extraction_metrics.json).

| Fixture | Initial expected and observed decision | Reason exercised |
| --- | --- | --- |
| inv_perfect_01.pdf | APPROVED | Exact match |
| inv_slight_diff_02.pdf | APPROVED_WITH_NOTES | Small permitted overage |
| inv_large_diff_03.pdf | REJECTED | Over tolerance |
| inv_duplicate_04a.pdf | REJECTED_DUPLICATE | Exact file |
| inv_duplicate_04b.pdf | REJECTED_DUPLICATE | Business key, different content |
| inv_conflict_amt_05.pdf | REJECTED_DUPLICATE | Amount conflict |
| inv_conflict_date_06.pdf | REJECTED_DUPLICATE | Date conflict |
| inv_scanned_clean_07.pdf | APPROVED | Image-only scan |
| inv_scanned_noisy_08.pdf | APPROVED | Noisy scan; OCR succeeds |
| inv_missing_po_09.pdf | APPROVED | Unambiguous inferred PO |
| inv_unknown_vendor_10.pdf | NEEDS_REVIEW | Unknown vendor |
| inv_split_po_11a.pdf | APPROVED | First partial invoice |
| inv_split_po_11b.pdf | APPROVED | Second partial invoice |
| inv_split_po_11c.pdf | NEEDS_REVIEW | 3% cumulative proposal + receipt flag |
| inv_multi_po_12.pdf | APPROVED | Multiple PO allocations |

Run fixtures in manifest order against a fresh isolated deployment. Reuploading
to a populated database deliberately exercises duplicates. Human review changes
current status without erasing the initial decision. Correcting the unknown
vendor to Acme Corporation revalidates that case to APPROVED.

## Extraction accuracy and actual AI cost

The latest report runs all 15 PDFs through each configured pipeline (45 runs).
Header fields are vendor, number, date, currency, subtotal, tax, total and the PO
reference field; all share the total-field scores below. Each complete line-item tuple
is one scoring unit; there are 16 items.

| Pipeline | Header precision / recall / F1 | Item precision / recall / F1 | Mean extraction wall time | Provider calls | Actual provider cost per invoice |
| --- | --- | --- | --- | --- | --- |
| pdfplumber_only | 1.000 / 0.867 / 0.929 | 1.000 / 0.875 / 0.933 | 13.30 ms | 0 | $0 |
| pdfplumber_tesseract | 1.000 / 1.000 / 1.000 | 1.000 / 1.000 / 1.000 | 899.68 ms | 0 | $0 |
| pdfplumber_tesseract_llm | 1.000 / 1.000 / 1.000 | 1.000 / 1.000 / 1.000 | 810.58 ms | 0 | $0 |

OCR recovers both scans. The hybrid run made **no live Claude requests**: fallback
was unnecessary in 14 cases and disabled for the unknown-vendor case because no
key was configured. The noisy scan succeeds with OCR alone. This establishes OCR
benefit, not additional Claude accuracy. Latency differences between the two
OCR-capable pipelines reflect variation across separate runs.

Zero cost means zero provider calls, not free Claude inference. Attempt telemetry
records outcome, token usage and latency. A call without a billed amount has
unknown actual cost; token-price estimates are not billing. Historical dashboard
records without telemetry show unavailable cost. A paid held-out evaluation is
needed before claiming a Claude cost/accuracy tradeoff.

## Signature edge cases

Beyond the 15 baseline cases above, four realistic scenarios exercise deliberate non-happy-path logic (also covered in [edge_case_fixtures](extraction-api/edge_case_fixtures) and backend tests):

1. **Split-PO cumulative breach + 3-way receipt gate (`inv_split_po_11a/b/c.pdf`)**: Two partial invoices (`3,300` + `3,300`) post against a `10,000` PO (`66%`). The third (`3,700`) proposes `103%` (`3%` overage) and exceeds `qty_received` (`100` units). It routes to `NEEDS_REVIEW` without reserving capacity, leaving the posted PO balance at `6,600`.
2. **Same-key duplicate with tampered metadata (`inv_duplicate_04b`, `05`, `06`)**: Normalizes invoice numbers (`inv_2026/001` $\rightarrow$ `INV2026001`) under `(vendor_id, normalized_invoice_number)`, rejects as `REJECTED_DUPLICATE`, and records `FILE_CONTENT_DIFFERS`, `AMOUNT_MISMATCH`, and `DATE_MISMATCH` evidence in `duplicate_conflicts` without altering the original invoice.
3. **Bundled line items & embedded/inclusive tax (`edge_bundled_items.pdf`, `edge_embedded_tax.pdf`)**: When an invoice bundles multiple PO lines into one summary line, a 2-way PO within tolerance passes with `APPROVED_WITH_NOTES` (`BUNDLED_LINE_MATCH`), whereas a 3-way PO with goods receipts fails closed to `NEEDS_REVIEW` (`BUNDLED_LINE_REQUIRES_RECEIPT_REVIEW`). Tax-inclusive PDFs set `tax_mode = "embedded"` so missing separate `Subtotal`/`Tax` rows do not trigger false `MISSING_FIELD` rejections while enforcing `Decimal` consistency.
4. **Messy multi-layout vendor variations & missing critical fields (`edge_vendor_alias_multipage.pdf`, `edge_missing_fields.pdf`)**: Handles non-`INV` invoice IDs, non-ISO dates (`15 Jan 2026`, `15/01/2026`), currency inference from symbols, vendor aliases (`Acme Corp.` $\rightarrow$ `Acme Corporation` with `VENDOR_ALIAS_MATCH`), multi-page tables, and missing invoice identifiers/dates routed to `NEEDS_REVIEW` with PDF evidence boxes and Decision Replay.

## Verify or extend

```bash
cd extraction-api
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
# Set TEST_DATABASE_URL to a disposable PostgreSQL test database.
.venv/bin/pytest -q
cd ../dashboard
npm ci
npm test
```

Native extraction needs Tesseract and Poppler; both are included in the API image.
PostgreSQL tests create and drop their own schemas; use a test database.
Live Claude tests require explicit `--run-llm` and a configured model/key.
External workflow/browser tests are opt-in; see
[E2E setup and demo](demo/demo_script.md), [dashboard checks](dashboard/README.md)
and [backup/restore validation](DAY6_VALIDATION.md).

## Limits and next work

The corpus is small, English-only and synthetic. Rotated/multi-page invoices,
unusual currencies and complex tables need broader held-out coverage. Evidence
text matching can be ambiguous when values repeat. Prompt sanitization and
schema checks reduce exposure but do not prove resistance to every adversarial
document. Notifications are a durable outbox; sending and email ingestion need an
external account. Basic reviewer auth needs production identity and role controls.
Public hosting, a shared video URL, external billing validation and an off-host
encrypted backup destination remain submission tasks.

Next: real invoice evaluation data, measured paid-model comparisons, SSO/RBAC,
an extraction queue with worker/resource limits, object storage, tenant isolation
and operational alerting. Keep allocation transactions in PostgreSQL when scaling
stateless API workers.

Submission material: [demo script](demo/demo_script.md),
[interview Q&A](demo/qa.md), [email draft](demo/submission_email.md).
The local demo is complete: 4:30.5, real browser interactions, synthesized
narration, three automated rehearsal checks and verified audio/video decoding.
The MP4 is delivered separately from the source export; a shared video URL is
still pending. Day 7 also passed nine fresh local acceptance checks, including
all fifteen initial decisions and the review/reconciliation flow.
Registry publication and hosting configuration are prepared in the
[deployment handoff](deployment/PUBLIC_DEPLOYMENT.md); publication and public
verification remain pending.
