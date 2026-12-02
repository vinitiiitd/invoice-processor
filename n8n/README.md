# Day 4: n8n orchestration and human review

Three importable workflows target n8n **2.49.7**:

- `workflows/invoice_processing.json`: authenticated upload webhook, file validation,
  hash/idempotency lookup, extraction with retry/polling, local validation, advisory
  business duplicate lookup, atomic matching/decision, branching, persistence check,
  and durable notification.
- `workflows/invoice_review.json`: review webhook, signed submission validation,
  full `/revalidate`, status branching, persistence check, and notification.
- `workflows/email_intake.json`: optional IMAP email trigger (`AP Inbox (IMAP)`)
  that extracts PDF attachments, assigns UUID v4 `request_id` keys, and submits
  them to `/webhook/invoice-upload` (imported inactive by default; set
  `N8N_ENABLE_EMAIL_INTAKE=true` or activate in n8n after configuring `Invoice AP Mailbox`).

The exports contain no API keys. HTTP nodes reference the encrypted n8n credential
`Invoice Workflow API` with ID `invoiceWorkflowApi`. Audit nodes intentionally make
the exports larger: every processing stage has a separate durable audit write.

## Start the service stack

The Day 5 dashboard now adds a fourth service on port 3000; the three Day 4
services below keep the same contracts. See ../dashboard/README.md.

From the invoice-processor directory, with Docker Compose installed:

```bash
python3 deployment/generate_env.py
docker compose up --build -d --wait
docker compose exec fastapi python database.py --seed
```

The generator creates private `.env` secrets with mode 0600 and refuses to overwrite
an existing file. Run the demo seed exactly once on a fresh database. It includes
the 15 PO headers/lines and eight receipts; production deployments should load
their own references instead.

| Service | Local address | Readiness / persistence |
|---|---|---|
| n8n | http://localhost:5678 | `/healthz/readiness`; n8n data volume + PostgreSQL `n8n` schema |
| FastAPI | http://localhost:8000 | `/ready` checks Day 4 schema; private uploads volume |
| PostgreSQL | localhost:5432 | pg_isready; persistent database volume |
| Review queue | http://localhost:8000/review | reviewer login; request-backed queue |

n8n's first startup imports the credential and both workflows, publishes them, and
records a marker in its data volume. It then starts the normal editor/webhook server.
Complete n8n's local owner setup to edit workflows. The review page uses username
`reviewer` and REVIEW_PASSWORD from your private `.env` file. Do not publish that file.
All host ports bind to 127.0.0.1; the services share Compose's private default network.

### Current workspace: Colima

This workspace already has the three services running in the isolated Colima
`invoice` profile. The default Docker context is unchanged. Use the wrapper to
select that profile's socket and private Docker client configuration:

```bash
sh deployment/colima-compose.sh ps
sh deployment/colima-compose.sh up -d --wait
# Stop services while retaining their data volumes:
sh deployment/colima-compose.sh down
```

If the VM is stopped, run `colima start invoice --activate=false` before using the
wrapper. `colima stop invoice` stops the VM. The current database is already seeded
and contains the completed fixture validation run; do not seed it again. Run the
manifest integration tests against a separate fresh deployment. Earlier diagnostic
application schemas are preserved as `day4_initial_checks` and `day4_header_checks`.

Existing Day 3 databases need the additive migration before the new API starts:

```bash
docker compose exec -T postgres psql -U invoice -d invoice_processor < migrations/004_workflow.sql
docker compose exec -T postgres psql -U invoice -d invoice_processor < deployment/00-n8n.sql
```

Fresh PostgreSQL volumes use DATABASE_SCHEMA.sql automatically. Existing volumes
are not reset or silently reseeded. To reimport workflow changes intentionally,
set N8N_IMPORT_WORKFLOWS=always on the n8n service for that restart; default startup
preserves editor changes. If rotating WORKFLOW_API_TOKEN, also reimport its n8n
credential using deployment/import-config.cjs. Preserve N8N_ENCRYPTION_KEY across
restarts so stored credentials remain decryptable.

## Upload a PDF

The webhook accepts the requested shape:

```json
{"request_id":"18a18dc1-20f7-42cb-a4db-dc6a10538cb1","file_base64":"...","filename":"invoice.pdf"}
```

It requires `X-Workflow-Token`, using WORKFLOW_API_TOKEN. Load the generated values
into a local shell without printing them:

```bash
set -a
. ./.env
set +a
python3 - <<'PY' > /tmp/invoice-webhook.json
import base64, json, uuid
from pathlib import Path
pdf = Path('extraction-api/test_fixtures/invoices/inv_perfect_01.pdf')
print(json.dumps({'request_id':str(uuid.uuid4()),'filename':pdf.name,
                  'file_base64':base64.b64encode(pdf.read_bytes()).decode()}))
PY
curl --fail-with-body http://localhost:5678/webhook/invoice-upload \
  -H "X-Workflow-Token: $WORKFLOW_API_TOKEN" -H 'Content-Type: application/json' \
  --data-binary @/tmp/invoice-webhook.json
```

The result contains `status` (not `decision`), request/invoice IDs, revision,
reasoning, allocations, notification_id, and review_url when review is required.
APPROVED and APPROVED_WITH_NOTES share the approval branch. NEEDS_REVIEW enters the
durable review queue. REJECTED and REJECTED_DUPLICATE take the rejected branch.
The decision engine already commits invoice/PO/audit state atomically; the Store
node verifies that committed result instead of inserting another invoice.

## Human review

Open the returned review_url or the review queue. The page displays a rendered PDF
page and the original PDF link, extracted fields, editable line items, PO references,
comments, the current revision, and business reasons. Focus a field to highlight
its source coordinates; the page selector handles multi-page documents. Rendering
uses local Poppler, with no external PDF viewer/CDN dependency.

- **Approve after checks** submits corrections through n8n and reruns the complete
  decision pipeline. It cannot bypass duplicate, PO, tolerance, or receipt gates.
- **Request clarification** records the comment, retains a review hold, and removes
  any previous posting. A hard policy rejection still takes precedence.
- **Reject** records a manual rejection and reverses previous allocations.

The browser calls `/webhook/invoice-review` with request_id, optional invoice_id,
expected_revision, corrections, comment, action, review_id, and a signed review_token.
It never receives the workflow API credential. The token is bound to the request
and revision and expires after 24 hours. n8n verifies it with the API, then calls
`/revalidate` using the server credential. Unknown vendors can be reviewed by
request_id before they have an invoice_id. review_id makes retrying the same
submission return its original result; reusing it with changed contents fails.
Stale revisions return 409, requiring the reviewer to reload current state.

Reviewer attribution is `n8n:<execution ID>` as requested. This is service/execution
attribution, not individual identity management. Reviewer Basic Auth protects the
development form; production authorization should cover the API and n8n boundary.

## Retry, cache, and audit behavior

Extraction has at most three attempts: initial call, wait **5 seconds**, retry,
wait **15 seconds**, final retry. Only transient network/429/5xx failures retry.
A 202 response waits according to Retry-After, then checks persisted request state;
polls are bounded at 90. The workflow resumes from an existing extraction rather
than POSTing it again. An expired extraction lease can be reclaimed by the API.

Same request_id + same file returns the existing decision, skips extraction and
matching, and reuses the same notification. Same ID + different bytes returns
**409 IDEMPOTENCY_CONFLICT with the existing result included**, without processing
the new file. It never presents an old decision as approval of different bytes.
Exact-file duplicates with a new request ID are recorded as REJECTED_DUPLICATE
without repeating extraction. Advisory business checks do not replace the atomic
duplicate check inside /match-decide.

`POST /audit-log` accepts request_id, optional invoice_id, event_id, stage, action,
before_json, after_json, and user_id. It is protected by the workflow credential.
event_id deduplicates retried writes. Request-scoped events permit logging before
an invoice exists, including validation errors and unknown vendors. Once a canonical
invoice is available, preceding request events are linked to it. Core decision/review
events retain their detailed field snapshots; orchestration events store stage
summaries without base64 PDFs or review tokens.

Inspect request history via `GET /workflow/audit/{request_id}` with the workflow
credential, or invoice history via `/audit/{invoice_id}`. Cached/short-circuited
stages record SKIPPED_CACHED; they are not falsely reported as rerun. Retry/poll
events include attempt counters and actual wait durations. Audit persistence
failure stops the workflow rather than silently dropping the trail.

Notify writes an idempotent internal outbox record, unique by request, revision,
and status, to workflow_notifications. The webhook response and review queue are
the active notification surfaces. The optional email workflow processes every PDF attachment through the upload webhook and sends one status summary per originating message. Configure the IMAP credential on **AP Inbox (IMAP)** and the SMTP credential on **Reply with invoice status** in n8n. Set the verified sender address on that node and publish the workflow. For bootstrap imports use credential IDs `invoiceApMailbox` and `invoiceApSmtp`, `INVOICE_MAIL_FROM` and `N8N_ENABLE_EMAIL_INTAKE=true`. Existing installations import workflows only once by default. Export any editor changes before enabling `N8N_IMPORT_WORKFLOWS=always` for an upgrade, then restore its default. Delivery requires a working mailbox and SMTP account.
They can later consume this same upload contract/outbox without changing posting.

## Tests

The live integration script needs a **fresh, demo-seeded test deployment**. It never
deletes or resets data. Existing canonical fixtures will correctly be duplicates,
so reusing a populated deployment will not reproduce the fresh manifest decisions.

```bash
export WORKFLOW_WEBHOOK_URL=http://localhost:5678/webhook
export WORKFLOW_API_URL=http://localhost:8000
# WORKFLOW_API_TOKEN and REVIEW_PASSWORD were exported from .env above.
cd extraction-api
.venv/bin/pytest test_workflow.py -xvs
```

The live checks upload all 15 fixtures in order, assert manifest decisions, replay
a request without new extraction/match calls, check audit stage coverage, and
resolve the unknown vendor through the review webhook, including review replay.
Without the live URL variables, these four integration checks explicitly skip;
workflow graph and JavaScript-router checks still run.

Run backend regressions against an isolated PostgreSQL test database:

```bash
export TEST_DATABASE_URL=postgresql://postgres:password@localhost:5432/invoice_processor_test
.venv/bin/pytest -q
```

tests/fault_proxy.py is an optional test-only forwarding server (excluded from the
container). FAULT_EXTRACT_FAILURES=2 verifies actual n8n 5s/15s waits. Setting
FAULT_PROCESSING_RESPONSES=1 returns 202/Retry-After while a background real extraction
completes, exercising resume/poll behavior. Point a generated local workflow at
the proxy; do not enable this proxy in deployment.

The workflow generator is reproducible:

```bash
python3 n8n/build_workflows.py
python3 n8n/build_workflows.py --api-url http://127.0.0.1:8000 --output-dir /tmp/invoice-workflows
```

Native n8n 2.49.7 requires Node.js 24+. Compose supplies the runtime. The Docker
image built successfully, both workflows imported and published automatically,
and all three services passed their health checks. The final containerized live
run passed all six workflow tests, covering all 15 manifest decisions, request
replay, audit coverage, and unknown-vendor correction through human review.
Backend regression testing passed 121 tests with five explicit skips (the live
Claude check and four external workflow checks exercised separately).

Fault injection against native n8n verified actual extraction retry waits of 5s
and 15s, plus 202 polling using Retry-After. Desktop/mobile review UI was checked
in a browser, including source highlights and all three review actions; the final
Docker-served UI also passed desktop/mobile layout checks.

References: [n8n server CLI](https://docs.n8n.io/deploy/host-n8n/configure-n8n/use-the-command-line),
[HTTP Request options](https://github.com/n8n-io/n8n/blob/master/packages/nodes-base/nodes/HttpRequest/V3/Description.ts),
and the [Compose specification schema](https://github.com/compose-spec/compose-spec/blob/master/schema/compose-spec.json).


A local round-trip used a disposable stack and isolated IMAP and SMTP mailboxes. One incoming email contained two previously processed fixture PDFs. The sender mailbox received one reply with both filenames and both `REJECTED_DUPLICATE` results. Provider-specific deliverability still requires a configured external mailbox.
