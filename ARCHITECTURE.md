# Invoice processor architecture

Day 1 provides the schema, policies, and synthetic corpus. The APIs and deployment
below are the original Day 1 contracts. Day 2 implements a stateless extraction
service: see extraction-api/README.md for its base64 /extract, extraction-level
/revalidate, and /health contracts. Day 3 adds PostgreSQL decision transactions, persistent idempotency, full
/revalidate, and current-state/audit reads; see extraction-api/DECISION_ENGINE.md.
Day 4 implements n8n orchestration, a separate review webhook, and a browser
review form; see n8n/README.md for current stage contracts and Compose setup.
Day 5+ adds the Next.js portal (`dashboard/`), including batch PDF upload,
live stage execution (`LiveRunView`), interactive PDF bounding-box evidence,
human review with `ExceptionBrief`, read-only `Decision Replay`, and the
Purchase Orders & Vendors ledger (`/purchase-orders`). See `dashboard/README.md`.

## 1. System overview

```mermaid
flowchart LR
    Client[Upload client] -->|request_id + PDF| N[n8n :5678]
    N -->|authenticated multipart request| API[FastAPI :8000]
    API --> DB[(PostgreSQL :5432)]
    Portal[Next.js review portal :3000] -->|server-side API calls| API
    API -->|status and audit| Portal
    API --> Extract[pdfplumber / Tesseract / optional LLM]
    API -->|committed result| N
```

| Component | Responsibility | Persistent data | API boundary |
|---|---|---|---|
| Upload client | UUID v4, upload, retry | invoice_requests through API | POST /extract |
| n8n | Orchestration and notification after commit | request/result through API; own n8n volume | POST /extract, /validate, /match-decide |
| FastAPI | Extraction, rules, database transactions | all application tables | all contracts below |
| Extraction workers | Text/OCR/LLM evidence | extraction_results via FastAPI | internal pipeline in /extract |
| PostgreSQL | Constraints, locks, history | nine requested tables plus invoice_requests and invoice_po_allocations | private SQL connection only |
| Next.js | Corrections and audit views | review_actions, audit_logs through API | POST /revalidate, GET /invoices/{id}, GET /audit/{invoice_id} |

Client UIs and orchestration components do not need separate application tables.
The vendor allowlist is application configuration in Day 1; fixture IDs are in
vendor_allowlist.json. Uploaded files need private object storage or a private
mounted upload volume in the later runtime; store hashes in the database.

## 2. Data flow

```mermaid
sequenceDiagram
    participant C as Client
    participant N as n8n
    participant A as FastAPI
    participant E as Extractor
    participant D as PostgreSQL
    C->>N: PDF + request_id
    N->>A: POST /extract
    A->>D: Claim request ID and bind SHA256
    alt Completed retry
        D-->>A: Stored response
        A-->>N: Existing result
    else New upload
        A->>E: Validate PDF; text/OCR/LLM
        E-->>A: Structured fields + signals
        A->>D: Persist canonical invoice or duplicate/error evidence
        A-->>N: invoice_id + revision + evidence
        N->>A: POST /validate
        A-->>N: Validation evidence
        N->>A: POST /match-decide
        A->>D: SERIALIZABLE: validate, duplicate check, lock POs, decide, post, audit
        D-->>A: Commit result and final request response
        A-->>N: Final decision
        N-->>C: Result / notification after commit
    end
```

Finalization re-runs validation and duplicate checks against locked current data;
previous validation responses are advisory and cannot authorize a posting. For a
duplicate or failed PDF, /extract can return the final rejection without later
stages. A crash after extraction resumes from the persisted PENDING invoice rather
than treating its own business key as a duplicate. No LLM/network calls occur inside
the posting transaction. Notifications should use durable workflow retries keyed
by request ID; delivery is at-least-once with idempotent consumers.

## 3. API contracts

All JSON uses snake_case; UUIDs and ISO dates are strings. Money and quantities
are decimal strings. Confidence is a JSON number 0..1. Internal stage endpoints
require service authentication; user endpoints require user identity and invoice
access checks. PDF content is never returned by audit APIs.

Shared InvoiceFields schema:

```json
{
  "vendor_name": "Acme Corporation",
  "invoice_number": "INV-2026-001",
  "invoice_date": "2026-01-15",
  "currency": "USD",
  "line_items": [{"description":"API Gateway License","quantity":"10",
                  "unit_price":"299.00","line_total":"2990.00"}],
  "subtotal": "2990.00", "tax": "239.20", "total": "3229.20",
  "po_references": ["PO-2026-001"]
}
```

Line items may additionally include po_number and po_line_num for explicit matches.
Extraction does not accept a model-generated vendor_id; the server resolves it.
Decimal numeric quantity values in fixture ground truth must be converted to strings
at the API boundary. Required extracted fields that are missing are represented as
null in extraction evidence and must be resolved before canonical persistence.

| Method/path | Request | Success response | Errors |
|---|---|---|---|
| POST /extract | multipart file: binary PDF; request_id: UUID v4 | 201 `{request_id,invoice_id,revision,fields,extraction_method,extraction_confidence,confidence_signals}` for new canonical evidence; 200 final result for duplicate or completed replay; 202 for processing | 400 invalid UUID; 409 ID/hash conflict; 413 size; 422 encrypted/corrupt/page-limit; 503 transient failure |
| POST /validate | `{invoice_id,request_id,expected_revision}` | 200 `{invoice_id,revision,validation_passed,issues:[{code,field,message}]}` | 404 missing; 409 stale revision/request mismatch |
| POST /match-decide | `{invoice_id,request_id,expected_revision}` | 200 DecisionResult below | 404 missing; 409 stale revision/request mismatch; 503 exhausted transaction retries |
| POST /revalidate | `{invoice_id,expected_revision,corrections:InvoiceFields subset,comment}` | 200 DecisionResult with incremented revision | 403 reviewer not authorized; 409 stale revision or corrected business-key collision; 422 invalid correction |
| GET /invoices/{id} | path UUID | 200 `{id,request_id,revision,fields,status,extraction_confidence,business_validation_passed,requires_review,escalation_path,decision_reasons,allocations,created_at,updated_at}` | 403/404 |
| GET /audit/{invoice_id} | path UUID; limit 1..100 (default 50), optional cursor | 200 `{items:[{id,stage,action,before_json,after_json,user_id,created_at}],next_cursor}` | 403/404/422 |

DecisionResult:

```json
{
  "request_id": "f3d2138f-348a-4c63-818a-96d24d651310",
  "invoice_id": "e95e6ac5-a0bc-4d5e-bd68-2fb3370aa26d",
  "revision": 1, "status": "APPROVED", "requires_review": false,
  "business_validation_passed": true, "escalation_path": null,
  "decision_reasons": [],
  "allocations": [{"po_number":"PO-2026-001","amount":"3229.20",
                   "deviation_pct":"0","tier":"EXACT"}]
}
```

A duplicate result adds existing_invoice_id and conflicts. It reports the incoming
attempt's REJECTED_DUPLICATE outcome without modifying the existing invoice.
Unknown-vendor attempts return 202 with request_id, invoice_id:null, extracted fields,
and UNKNOWN_VENDOR review evidence until vendor resolution; their request remains
PROCESSING. Invalid PDFs return the shared error envelope and a persisted FAILED
request. Applications must provide a request review/resume route in a later phase
for unresolved attempts without canonical invoices. Stage endpoints verify that
request_id belongs to the specified canonical invoice, never accept decision,
requires_review, posted amount, reviewer_id, or confidence overrides from clients.
Reviewer identity comes from authentication. Revalidation does not use the original
upload ID as a new deduplication key. Audit pagination orders by (created_at,id)
and uses both values in the cursor to avoid skipped equal-time records.

## 4. Idempotency design

1. Client creates request_id UUID v4; n8n preserves it across retries.
2. Validate request ID, compute SHA256, then INSERT invoice_requests ON CONFLICT
   DO NOTHING. Compare the persisted hash on every collision.
3. Completed same-hash requests replay response_json; different hashes return 409.
   Processing requests return 202; workers recover interrupted work under a lease.
4. Persist canonical invoices with UNIQUE(request_id) and generated business key.
   Store duplicate-only attempts separately so every rejected request is replayable.
5. /match-decide stores the final response in the same transaction as allocations.
   A repeated stage call checks for the stored result before any write.

Day 3 uses a timestamp lease and lease ID for extraction recovery. Durable worker
scheduling and lease heartbeats remain future work; see DECISION_ENGINE.md. Hash collisions and business-key races must
be serialized as described below. Replaying upload snapshots does not return
subsequent review corrections; use GET for current state.

## 5. Revalidation loop

```mermaid
flowchart LR
    R[Reviewer correction + expected_revision] --> V[Validate all fields]
    V --> D[Duplicate check excluding current invoice]
    D --> M[Lock old and new POs; recompute matches]
    M --> T[Replace allocations and quantities]
    T --> A[New revision + review_actions + audit_logs]
```

Lock the invoice before checking revision. Validate the complete corrected object,
not only the changed fields. Preserve request_id and original extraction evidence.
Store field changes and the resulting decision in one transaction; reject stale
submissions without side effects. A change from approval to review/rejection removes
the old PO contribution. Repeating a correction with the old revision returns 409.
A new extraction adds evidence instead of overwriting previous extraction_results.

### Decision Replay and Exception Brief

`POST /replay` reads the invoice revision and current PO and receipt data in
a repeatable-read, read-only transaction. The preview passes typed overrides
through the same duplicate, line matching and tolerance code that handles
posting. Proposed allocations carry `posted: false`. The server returns the
recorded decision alongside the hypothetical result and its expiration time.
Confirming invoice corrections uses the existing revision-checked n8n workflow.

Exception Brief is stored on the request with an invoice revision and brief
version. The dashboard endpoint checks both before saving. The audit entry
captures each change in the same transaction. Open review queues show the
brief for their current revision.

## 6. Three extraction pipelines

1. **pdfplumber only:** digital text and deterministic parsing; report completeness
   and arithmetic signals. At >= 0.70, continue without OCR.
2. **pdfplumber + Tesseract:** no usable text or low digital score triggers raster
   OCR at 300 dpi. Retain page evidence and normalized mean OCR confidence. At
   >= 0.75, continue without LLM.
3. **pdfplumber + Tesseract + LLM:** combined extraction score below 0.75 may
   invoke a configured provider. NVIDIA vision allows one bounded retry over
   55 seconds total. Anthropic retains its five-second timeout and 2,000-token
   cap. Validate all output.
   On failure, retain deterministic evidence and route insufficient confidence
   to review. The model cannot make business decisions or update the database.

Business matching signals are available from provisional read-only matches; final
transaction checks always run again. Disable OCR/LLM independently for comparing
pipeline quality against ground_truth.json. Scans have no text layer. Noisy-scan
expected_business_decision assumes correct extraction; actual OCR accuracy and
fallback routing must be measured when extraction services are implemented.

## 7. Security boundaries

Only FastAPI accesses application PostgreSQL. Next.js server routes keep service
keys private. n8n credentials are server-side. Enforce invoice authorization on
reads and corrections. Bound upload size, page count, render time, CPU and memory;
reject encryption and malformed PDFs before OCR. Use randomized private file
paths, disable executable upload serving, and avoid logging raw invoice text or
secrets. Treat embedded instructions as data; fixed system prompts, strict schema,
bounded output, and deterministic field validation constrain LLM extraction.
Do not expose arbitrary shell, SQL, or tool execution to model output. Configure
roles to prevent application users from editing/deleting historical audit rows.

## 8. Database transactions

The bootstrap is atomic and intended for a fresh database, not repeated migrations.
Use PostgreSQL 14+ with gen_random_uuid(); no UUID extension install is needed.

Final posting/revalidation protocol:

1. BEGIN ISOLATION LEVEL SERIALIZABLE. Lock the request and canonical invoice;
   verify stage ownership/revision. Acquire an advisory transaction lock derived
   from file_hash before hash lookup/canonical insert. Hash matches must include
   pending canonical invoices; settle these before processing another identical
   upload. UNIQUE(vendor_id, normalized_invoice_number) remains the final guard.
2. Re-run validation and duplicate lookup, excluding self on resume/revalidation.
   For a new invoice, use a savepoint around insertion. On 23505, roll back to the
   savepoint and resolve the canonical row, or restart the transaction when its
   serializable snapshot cannot see the winner. Do not swallow unrelated errors.
3. Lock the union of all old/new PO rows in ascending UUID order with FOR UPDATE,
   then PO lines in (po_id,line_num) order. Validate vendor/currency/PO state.
4. Remove this invoice's old contribution from the evaluation baseline. Calculate
   unrounded deviations for each new allocation against original authorized amounts.
   Check cumulative received quantities and all business gates.
5. If all gates allow approval, replace allocations and apply new-minus-old deltas.
   Otherwise remove old allocations and contributions. Sum allocated tax/lines
   exactly to invoice total before posting. Update PO statuses consistently.
6. Write canonical decision, business flag, revision (on review), extraction evidence
   if new, review_actions and audit_logs, and final request response; COMMIT.

No independent check_and_update_po_cumulative helper is provided: a PO-only update
would miss duplicate protection, quantity checks, multiple POs, and revalidation
reversal. Application posting must own the complete unit of work. Savepoints are
for local statement recovery; a 40001 serialization failure or 40P01 deadlock
requires rollback and bounded whole-transaction retry (up to ten attempts with jitter).
Concurrent multi-connection behavior needs integration tests on full PostgreSQL;
PGlite validates schema/functions but cannot prove concurrency safety.

## 9. Deployment contract

Docker Compose is planned for the runtime phase; no compose.yml or service stubs
are included in Day 1.

| Service | Local port | Health check | Persistent mount |
|---|---|---|---|
| n8n | 5678 | GET /healthz | /home/node/.n8n (dedicated n8n data) |
| FastAPI | 8000 | GET /healthz, GET /readyz checks database | private /app/uploads |
| PostgreSQL | 5432 (development only) | pg_isready | /var/lib/postgresql/data |
| Next.js | 3000 | GET /api/health | stateless |

Use a private Compose network, environment-based secrets excluded from source,
health-based dependency ordering, database backups, and resource limits. Initialize
DATABASE_SCHEMA.sql once on a fresh volume; use versioned migrations thereafter.
Install Poppler and Tesseract in the extraction image. Mount fixtures read-only for
tests. Production exposes authenticated HTTPS entry points, with PostgreSQL and
internal stage APIs private. The planned health endpoints are operational additions
to the six business API contracts above.


## Day 5 dashboard

The Next.js dashboard is the fourth local Compose service (3000). Browser requests
go to same-origin route handlers; only those server handlers attach the workflow
credential to FastAPI (8000) or n8n (5678). Reviewer HTTP Basic authentication
guards pages and API access, and mutations check Origin/Host. PDF.js uses proxied
PDF bytes and a local worker, with extraction evidence scaled by page dimensions.

Dashboard read models query request attempts rather than only canonical invoices,
so unknown vendors and rejected duplicates remain visible. History supports server
filters, sorting, and pagination. Audit-based status exposes eight processing
stages with cached/error states and measured event intervals. Review submissions
use the existing signed callback, optimistic revisions, and idempotent review IDs.

Analytics rates use original automatic decisions. Duplicate values are grouped by
currency and count blocked submission attempts. End-to-end timing spans persisted
WEBHOOK/NOTIFY events. Provider billing costs are not stored, so AI cost remains
null/Unavailable. No hypothetical cost is displayed. See dashboard/README.md for
contracts, the Next.js security patch version, and isolated browser tests.


## Day 6 lifecycle and deployment refinement

Extraction lease reserve/finish transactions now use READ COMMITTED under their
per-request UUID advisory and row locks. These operations touch only that request
row and its lease; unrelated extraction workers need not form serializable
dependencies. Business decisions and revalidation retain SERIALIZABLE isolation,
sorted hash/business/PO locks, and atomic allocation replacement. Serialization
retries use bounded 50 ms jitter and a 20-attempt budget; other retryable database
errors retain the previous longer backoff. See DAY6_VALIDATION.md for measured
load results and retained failure measurements.

The production Compose file uses mounted credentials, non-root users, read-only
root filesystems, limited tmpfs/volumes, resource/log limits, and Node.js 24 LTS for
the dashboard. The original 15 main records and n8n encryption key are preserved.
A PostgreSQL/files backup and a disposable restore drill are implemented.
