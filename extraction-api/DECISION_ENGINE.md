# Day 3 decision engine

The API now persists requests and decisions in PostgreSQL, rejects duplicates,
matches POs, posts approved allocations, and re-runs the full business pipeline
after reviewer corrections. Extraction-only mode remains available without DATABASE_URL.

## Setup

Use PostgreSQL 14+ and Python 3.12. Install the pinned dependencies and initialize
a **fresh** database using the authoritative Day 1 SQL. This is not a migration.

```bash
uv pip install --python .venv/bin/python -r requirements.lock -r requirements-dev.txt
export DATABASE_URL='postgresql+psycopg://invoice_app:password@localhost:5432/invoice_processor'
.venv/bin/python database.py --init
.venv/bin/python database.py --seed  # demo POs and receipts; run once only
.venv/bin/uvicorn main:app --reload
```

Alternatively apply ../DATABASE_SCHEMA.sql with psql. SQLAlchemy maps all eleven
tables, including database-generated invoice normalization and server timestamps.
Do not use Base.metadata.create_all(): it does not install the SQL functions,
CHECK constraints, policy seeds, or timestamp triggers. The CLI requires access to
the parent SQL file; containers should connect to an already-initialized database.

REFERENCE_DATA_DIR supplies the vendor allowlist. Purchase orders, line items,
receipts, cumulative balances, and current allocations used for business decisions
come from PostgreSQL. Extraction confidence still uses the configured reference
metadata as a provisional signal; actual PO/vendor/currency/quantity gates are
checked against the database inside the posting transaction.

## API

1. POST /extract with the Day 2 base64 payload. When DATABASE_URL is set, this claims
   the request ID, binds the SHA256 of the actual uploaded bytes, and persists the
   extraction. The response now includes file_hash.
2. POST /match-decide with `{"extraction": <complete, unmodified ExtractionResult>}`.
   The server loads its persisted snapshot and rejects tampering with fields,
   confidence, hash, or request ID. A decision can never be posted from an arbitrary
   client-generated ExtractionResult.
3. POST /revalidate with the canonical invoice ID (or request ID), expected_revision,
   corrections, and an optional comment. The server loads authoritative state;
   callers cannot supply previous balances, status, reviewer identity, or confidence.

Example decision response:

```json
{
  "request_id": "18a18dc1-20f7-42cb-a4db-dc6a10538cb1",
  "invoice_id": "9ea8ae41-6be9-4292-a071-413e5e99a76b",
  "existing_invoice_id": null,
  "revision": 1,
  "status": "APPROVED",
  "requires_review": false,
  "business_validation_passed": true,
  "escalation_path": null,
  "reasoning": [{"code":"PO_EXACT_MATCH","reference":"PO-2026-001","po_number":"PO-2026-001"}],
  "conflicts": [],
  "allocations": [{"po_id":"9fa83b48-a003-4ec2-9da4-6f160e1af980",
    "po_number":"PO-2026-001","amount":"3229.2000","deviation_pct":"0",
    "tier":"EXACT","posted":true,"line_quantities":[{"line_num":1,"quantity":"10"}]}]
}
```

Allocation entries on review/rejection describe proposals and have posted=false.
Only APPROVED and APPROVED_WITH_NOTES change balances. Unknown vendors have
invoice_id=null and NEEDS_REVIEW; extracted evidence remains in invoice_requests.
Resolve their vendor mapping with /revalidate using request_id, without inserting
a fabricated vendor into invoices. Rejected duplicate attempts return the existing
canonical ID in existing_invoice_id; they cannot be used to edit that invoice.

Full revalidation request:

```json
{
  "invoice_id": "9ea8ae41-6be9-4292-a071-413e5e99a76b",
  "expected_revision": 1,
  "corrections": {"invoice_number":"INV-2026-001"},
  "comment": "Confirmed invoice identifier"
}
```

Revalidation preserves the original request_id, checks required fields/arithmetic/
date/vendor/currency, excludes self from duplicate lookup, re-matches all lines,
recalculates tolerance and receipts, replaces allocations, and records corrections
and the new decision atomically. Repeating an old revision returns 409 STALE_REVISION.
A corrected business-key collision returns 409 DUPLICATE_CORRECTION and rolls back
all changes. Missing required fields or unresolved vendor changes on an existing
canonical invoice return 422 rather than violate its database constraints.

Read current state with GET /invoices/{invoice_id}. GET /requests/{request_id}
also supports unknown-vendor or failed attempts without a canonical invoice.
GET /audit/{invoice_id}?limit=50 returns chronological audit records with an opaque
next_cursor; pass it as cursor to continue. The cursor includes timestamp and UUID,
so records sharing a transaction timestamp are not skipped or duplicated.

Day 2's stateless correction helper moved to POST /revalidate-extraction. It never
posts or changes persisted data. The Day 2 extraction response still reports local
validation only; MatchDecisionResult is the authoritative business decision.

## Idempotency and transaction boundaries

An upload ID is bound to original file bytes, not a filename. Same ID/different
bytes returns 409 IDEMPOTENCY_CONFLICT. Completed same-ID uploads replay the original
extraction. Completed /match-decide calls replay their original decision snapshot;
they do not re-post or overwrite later review decisions. Use GET endpoints for the
latest revision. Failed extraction errors are persisted and replayed too.

Extraction runs outside posting locks. A PROCESSING upload returns 202 and Retry-After
while another extraction owns it. A timestamp lease permits retry after 120 seconds
without completion; finish checks the lease ID so an old worker cannot overwrite
a newer attempt. Very long extractions may outlive this lease and need a retry;
durable worker scheduling and lease heartbeats are not included in Day 3.

Each operation has its own async SQLAlchemy session and a SERIALIZABLE transaction.
The lock order is request advisory/row lock, file-hash advisory lock, sorted business
key advisory locks, invoice row, sorted PO rows, then sorted PO lines. Advisory locks
coordinate absent keys; unique constraints remain the final guard. PostgreSQL
SELECT FOR UPDATE protects every affected PO and line until commit.

On revalidation, lock the union of old and new POs and remove this invoice's old
contribution from the evaluation baseline. Apply new-minus-old amount/quantity
deltas, replace invoice_po_allocations, and write invoice state, review_actions,
audit_logs, and the request result in the same commit. If approval becomes review
or rejection, remove the previous posting. A failure rolls back the complete unit.

Serialization failures (40001), deadlocks (40P01), and known request/business-key
unique races restart the entire transaction, with a fresh snapshot and jitter,
up to ten attempts. Other unique constraints are not silently retried. A five-second
lock timeout or fifteen-second statement timeout fails with retryable 503. No OCR,
LLM, or external network call is made while posting locks are held.

## Matching and decision rules

- Resolve vendor/currency-compatible PO references exactly first, then by a unique
  high-scoring fuzzy match (>= 0.93 similarity and >= 0.03 margin). Infer missing
  references only from unambiguous line matches. Descriptions prefer exact matches;
  fuzzy descriptions require >= 0.90 similarity and >= 0.08 margin.
- Match every line to one PO line. Missing or ambiguous references/lines require
  review. Explicit line-level PO numbers support multiple POs. Closed POs, currency
  mismatches, and price differences greater than 0.01 cannot auto-post.
- Allocate the full total proportionally by line subtotals, which apportions tax and
  permitted arithmetic residuals. Four-decimal largest-remainder allocation makes
  amounts sum exactly to the invoice total without negative rounding remainders.
- Deviation is `(allocation - (authorized - baseline_invoiced)) / authorized * 100`.
  Never round before policy lookup. Negative/zero deviations approve partial invoices;
  `(0,2]` approves with notes; `(2,5]` requires review; `>5` rejects. Inactive/missing
  tolerance tiers fail closed to review.
- If receipts exist, derive received quantities from receipt line JSON and require
  prior billed quantity minus this invoice's old contribution plus proposed quantity
  to be <= received quantity. QUANTITY_EXCEEDS_RECEIVED escalates to review, while
  a major amount deviation remains rejected. Receipt ingestion must follow the same
  PO lock discipline; a separate receipt mutation API is not implemented here.
- Local validation failures reject; unknown vendors require review. Final extraction
  confidence below 0.75 requires review even when arithmetic and matching pass.

The split-PO fixture posts 3,300 then 3,300; the proposed third 3,700 reaches 103%
and needs review. Its balance stays 6,600, with 66 billed units. Reasoning includes
matching choices, baselines, authorization, unrounded deviations, tiers, and flags.

## Validation

Use a PostgreSQL database where the test user can create/drop schemas:

```bash
export TEST_DATABASE_URL='postgresql://postgres:password@localhost:5432/invoice_processor_test'
.venv/bin/pytest tests/test_database.py
.venv/bin/pytest tests/test_duplicate.py
.venv/bin/pytest tests/test_match_decide.py
.venv/bin/pytest test_decision.py -xvs
.venv/bin/pytest -q -s
```

Every integration test creates a unique schema, bootstraps the SQL, seeds POs/GRs,
and drops that schema afterward. Never point TEST_DATABASE_URL at a production
database. Without it, PostgreSQL tests explicitly skip; SQLite does not stand in
for row locking. Extraction-only tests clear DATABASE_URL and disable paid calls.

The full-pipeline test extracts all 15 PDFs, validates, checks duplicates, matches,
decides, and compares to manifest.json. Multi-connection tests cover ten concurrent
unique invoices, ten retries of one request, and competing invoices beyond PO
capacity. Other tests cover self exclusion, Unicode normalization parity, continuous
tolerance boundaries, split-PO receipts, tax rounding, multi-PO rollback, inactive
policies, stale reviews, allocation reversals, unknown vendor resolution, tampered
results, and current-state/audit endpoints.

## Container and operating boundaries

Build from extraction-api using `docker build -t extraction-api .`. The image now
includes SQLAlchemy/psycopg and all decision modules, plus Tesseract and Poppler.
Initialize PostgreSQL separately and inject DATABASE_URL at runtime:

```bash
docker run --rm -p 8000:8000 -e DATABASE_URL -e ANTHROPIC_API_KEY -e ANTHROPIC_MODEL extraction-api
curl --fail http://localhost:8000/health
```

DATABASE_URL must name a database reachable from the container; localhost refers
to the container itself. Docker build/run needs Docker and cannot be established
by Python tests alone. Health is process liveness, not a database readiness probe.

This remains a development API. Put authentication/authorization at the service
boundary before external use; reviewer attribution is currently the server identity
api-reviewer, not an authenticated human. Configure restricted database roles for
append-only audit access. No notification delivery, scheduler, payment execution,
or external messages are performed by the decision engine.

Implementation references: [SQLAlchemy async sessions](https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html)
and [PostgreSQL serializable isolation](https://www.postgresql.org/docs/17/transaction-iso.html).
