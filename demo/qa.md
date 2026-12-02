# Interview Q&A

## Why separate extraction from the business decision?

A correctly read invoice may still be a duplicate, belong to an unknown vendor,
or exceed a PO. Extraction returns fields, evidence and confidence. Validation and
matching apply explicit policy. Review can correct fields and rerun that policy.
An LLM never authorizes a payment or writes allocations.

## Which decisions can a reviewer replay?

Replay checks a corrected invoice or a hypothetical PO amendment or receipt
quantity against the same rules as approval. The preview uses a read-only
snapshot of current procurement data. For the split PO, raising the authorization
from 10,000 to 10,300 clears the amount check, while 100 ordered and 100 received each block the proposed 103 units. Set both quantities to 103 in the preview to clear the remaining blockers.
The live PO stays at 6,600 posted. A real review revalidates against current
records before posting.

## How does the next team know what to do?

The Exception Brief suggests a team and next action from the reasons already
recorded by the decision engine. A reviewer can assign a different team, add a
due date and jump to PDF evidence. The active brief belongs to a decision revision
and changes appear in the audit history. This gives the next team a handoff they
can act on and keeps the approval policy in the decision engine.

## Why these tolerance boundaries?

They implement the exercise policy: cumulative spend within authorization is
APPROVED, up to 2% overage is approved with notes, above 2% through 5% needs review, and above 5% is
rejected. Under-invoicing is permitted for partial billing. Decimal comparisons
are continuous: 2.0001% goes to review. These thresholds should be configurable
per vendor or category in a production policy system.

## How does confidence normalization work?

Weights: completeness .25, arithmetic .20, vendor similarity .15, OCR .20 and PO
quality .20. Tesseract scores are divided by 100 and structural -1 entries are
excluded. For digital text, OCR is absent rather than zero, so the other weights
are renormalized over .80. Confidence is a heuristic signal, not a calibrated
probability. Extraction and business confidence remain separately visible.

## How do you prevent concurrent double allocation?

Matching, duplicate handling and revalidation run in serializable PostgreSQL
transactions. PO rows are locked with SELECT FOR UPDATE in a stable order.
Posting the invoice, allocations and cumulative amounts is atomic. Serialization
failures are retried with bounded jitter. Persistent request UUIDs and database
constraints prevent retries from becoming another invoice. Extraction leases use READ COMMITTED with request locks. Vendor onboarding uses a separate transaction and a normalized-name lock. PO posting uses SERIALIZABLE. Real PostgreSQL concurrency tests observed no double posting.

## What happens when split invoices exceed the PO?

3,300 and 3,300 post against a 10,000 authorization. A third 3,700 invoice would
bring cumulative billing to 10,300: a 3% proposal, so it needs review. Its goods
receipt quantity also needs attention. The posted total remains 6,600 while that
proposal is pending. Review is not an allocation or a manual policy bypass.

## What did the model cost, and did Claude improve accuracy?

Measured across 45 extraction runs: zero provider calls and $0 provider spend.
Text-only scalar F1 was .929; OCR-capable F1 was 1.000 on these 15 synthetic
fixtures. The conditional-Claude pipeline also scored 1.000, but made no Claude
calls. The noisy scan was already recovered by OCR. We cannot attribute any gain
to Claude or quote a measured paid-call price. Next, evaluate harder held-out
invoices with explicit live-call opt-in and record usage plus actual billing.

## Why a five-second fallback timeout?

It bounds the optional provider delay and returns a partial extraction for review
when the provider fails or times out. Structured tool output is validated against
the invoice schema. API failures must not turn incomplete fields into a confident
approval. A queued production worker could allow a longer asynchronous budget.

## How do revalidation and stale reviewer edits work?

The client submits invoice ID, expected revision, corrections, comment and action.
A stale revision conflicts instead of silently overwriting another review. The
current invoice is excluded from its own duplicate check. The system reruns
validation, duplicate detection and PO matching, and atomically replaces its
previous allocations. Before/after values and the review comment are audited.
Approve means approve after checks; invalid corrections still cannot pass policy.

## What protects against prompt injection?

Document text is untrusted data. The system prompt restricts extraction to invoice
fields, control characters are stripped, input is capped at 8,000 characters,
and structured responses undergo schema and deterministic validation. Regression
tests cover injected PDF text and malicious candidate output. Those tests do not
establish universal live-model resistance. No document gets access to database
tools, service credentials or payment actions.

## How are duplicate requests different from duplicate invoices?

The same request UUID and payload replays its original response. A UUID reused
with different input conflicts. A new UUID for an existing SHA-256 is an exact
invoice duplicate. Vendor plus normalized invoice number detects different files
for the same business invoice, retaining amount/date/content conflict flags.

## What did the NVIDIA vision fallback add?

Three fresh synthetic bills used different seller and reference headers. One was a scan and one omitted its issue date. OCR alone scored 0.000 F1 on seller name and 0.800 on invoice number. Adding NVIDIA raised both to 1.000 on those three documents. Mean extraction took 10.30 seconds with vision and 2.34 seconds with OCR. The three provider responses included token usage but no billed dollar amount. The model supplies fields for the same supplier and order checks used by every extraction path.

## How trustworthy is the accuracy claim?

It is reproducible against checked-in ground truth but limited to 15 synthetic,
English-language PDFs: thirteen digital and two image-only scans. Wrong nonempty
scalars count as FP and FN; missing fields count as FN. Complete line-item tuples
are compared as multisets. A larger real held-out dataset and confidence
calibration are needed before claiming production accuracy.

## Is the throughput end to end?

The latest full backend run measured 9.48 logical uploads/s on the same PO and 5.34/s on different POs. Each request includes extraction and transactional matching through FastAPI's in-process ASGI transport with real PostgreSQL. A separate run during a container build measured 3.93/s and 3.41/s. Both runs preserved allocation totals. The browser tests exercise the complete local n8n path, including a ten-file batch with OCR and a single-file retry.

## How would you scale it?

Queue CPU-heavy OCR behind admission control; use independent stateless API and
worker replicas, shared object storage for PDFs and managed PostgreSQL. Retain
database uniqueness, serializable posting and ordered PO locks. Partition work
by tenant/vendor where appropriate, monitor lock waits and retry budgets, and
introduce tenant-scoped authorization before serving multiple organizations.

## What is operationally incomplete?

Public deployment and its external E2E run need a hosting account. Real model
billing, a shared video URL, coordinator delivery/receipt, external notification
delivery and off-host encrypted backup storage need their respective accounts.
Local hardened services and the restore drill are verified. Basic demo auth needs
SSO/RBAC for production. These gaps should be stated during the interview.
