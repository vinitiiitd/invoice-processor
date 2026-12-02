# Day 6 verification and hardened deployment

## Accuracy and LLM accounting

Run from extraction-api:

```bash
.venv/bin/pytest test_accuracy.py -xvs
```

The script executes all 15 PDFs through all three conditional pipelines and writes
`extraction_metrics.json`: per-field TP/FP/FN, micro precision/recall/F1, per-invoice
wall latency, extraction latency, fallback states, and provider-call telemetry.
Monetary values compare as Decimals. Arrays are multisets; a whole line item is one
scoring unit, so duplicate lines cannot silently disappear. Wrong populated values
count as both FP and FN. The older regression runner now writes its separate
`extraction_regression_metrics.json` so it cannot overwrite the Day 6 report.

The fixtures contain 13 digital PDFs and two scans. They are a small synthetic
corpus; these scores do not establish general production accuracy. The baseline
cannot read the two scans. On the initial macOS run, total F1 was 0.929 for
pdfplumber alone and 1.000 for both OCR-capable pipelines. The third pipeline made
zero provider requests because Claude credentials were absent; its unknown-vendor
fallback was recorded as disabled. No live Claude accuracy improvement is claimed.

`--run-llm` explicitly enables configured provider calls in the evaluator. Set
ANTHROPIC_API_KEY and ANTHROPIC_MODEL in the process environment first. Each attempt
records provider message ID, actual response token usage where available, outcome,
and latency, including failures/timeouts and non-improving candidates. Calls that
return no provider billing data retain null billed cost. Zero actual cost is used
only when no provider request was attempted. Token counts/list-price estimates are
not represented as invoiced charges. No Claude key or admin billing credential is
configured in this workspace, so the paid path and billed cost remain unverified.
The provider's [Usage and Cost API](https://platform.claude.com/docs/en/manage-claude/usage-cost-api)
requires separate access and provides billing aggregates; arbitrary per-invoice
charges cannot be inferred from those aggregates.

## Concurrency and performance

```bash
export TEST_DATABASE_URL=postgresql://invoice:password@localhost:5432/invoice_processor_test
.venv/bin/pytest test_concurrency.py -xvs
```

Tests use actual FastAPI extraction and decision routes through ASGI and independent
PostgreSQL transactions in isolated schemas. Each measured upload includes both
HTTP route calls and real PDF parsing. This measures the backend in process plus
PostgreSQL; it is not n8n webhook/network throughput. Test data never touches the
main application schema. Ten distinct invoices share one PO, ten more use different
POs, and ten retries race across the three split-PO fixtures. PO balances must equal
committed allocation sums; line quantities and request counts are also asserted.

The first dedicated run measured 8.72 uploads/s on one PO and 8.33 uploads/s on
different POs. An overlapping Docker build/n8n startup reduced these to 2.72 and
3.27 and failed the >5 gate. Measurements are retained in
`concurrency_metrics.json`, including history; contention is not presented as a
passing result. Run performance gates without competing builds. LOAD_MIN_RPS
(default 5) is configurable for explicitly different deployment budgets; it was
not lowered to pass this workspace's validation. The idle one-core database run
also missed the gate (5.01 same-PO / 4.94 different-PO). The final configuration
allows PostgreSQL the VM's two-core CPU budget and caps serialization retry sleeps
at 50 ms, retaining a bounded 20-attempt budget. Extraction reserve/finish operations
now use READ COMMITTED under per-request UUID advisory and row locks, avoiding
SSI dependencies between unrelated extraction leases. Matching, allocation,
duplicate decisions, and revalidation retain SERIALIZABLE isolation and their
existing lock order. An isolation regression verifies the lease setting does not
leak into subsequent business transactions. After this change the targeted load
run passed at 7.99 / 7.92 uploads/s, with no double allocations.

Split-PO concurrency does not impose request ordering. Any two compatible invoices
can approve first. The third requests review and does not post, leaving $6,600 or
$7,000 allocated. Posting $10,300 as suggested by the example would contradict the
existing approval-only allocation policy and receipt constraints. Revalidation can
later replace allocations atomically. Retry throughput includes real Retry-After
waits and is reported separately from the >5 gate for distinct uploads.

## Security and end-to-end checks

```bash
.venv/bin/pytest test_security.py -xvs
cd ../dashboard
npm test
```

Security checks embed the instruction payload in an actual PDF, preserve the literal
vendor/total, verify strict LLM request boundaries and rejection of an adversarial
structured candidate, reject damaged/encrypted/oversized files, and scan client
source/bundles for leaked keys. The adversarial LLM response is a controlled
transport test, not a live-model guarantee. Malformed PDF trailers/xref offsets are rejected before pdfminer can enter a
whole-file repair scan. Large-file tests also found and removed duplicate base64
bytes from n8n stage contexts; only the original webhook and the two consuming
HTTP nodes retain/access the upload. This avoids the observed 768 MB container
exhaustion on a 12 MB invalid PDF. Invalid PDFs return rejection metadata
with unreadable/password_protected/oversized reasons while retaining stable error
codes. The 20 MB file limit is now consistent at the dashboard and backend, with a
30 MB JSON-body cap. Next.js middleware's default 10 MB cloning limit is raised
to 30 MB, so permitted base64 PDFs are not truncated before reaching the route.
The dashboard also bounds streamed/chunked bodies and rejects
malformed JSON with 400; forged Content-Length cannot bypass the actual byte cap.

`npm test` runs real Web Request boundary tests, mounted-secret startup checks, and
TypeScript checking. The backend additionally tests mounted secrets and production
API authentication before body buffering/database access.

A fresh, isolated hardened stack exercises the entire browser flow:

```bash
# From the project root, after building the two application images:
python3 deployment/dashboard-test-config.py --project invoice-day6-test --compose-file docker-compose.prod.yml --output tmp/day6/test-compose.json
sh deployment/colima-compose.sh --env-file .env -f tmp/day6/test-compose.json -p invoice-day6-test up -d --wait
sh deployment/colima-compose.sh --env-file .env -f tmp/day6/test-compose.json -p invoice-day6-test exec fastapi python database.py --seed
set -a
. ./.env
set +a
export DASHBOARD_LIVE=1 DASHBOARD_URL=http://127.0.0.1:3001
export E2E_DATABASE_URL="postgresql://invoice:$POSTGRES_PASSWORD@127.0.0.1:5433/invoice_processor"
export DASHBOARD_TEST_OUTPUT="$PWD/tmp/day6/browser-tests"
# Install a Playwright browser once, or use an existing browser executable:
# export PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH=/absolute/path/to/chrome
extraction-api/.venv/bin/pytest extraction-api/test_e2e.py -xvs
sh deployment/colima-compose.sh --env-file .env -f tmp/day6/test-compose.json -p invoice-day6-test down
```

The suite uploads all fixtures through the UI, verifies manifest decisions and all
eight stages, retries without double extraction/posting, resolves the unknown
vendor, tests clarification/rejection, filters/sorts history, renders PDF.js and
source highlights, checks mobile overflow and browser errors, reads actual served
bundles for leaked secrets, and reconciles analytics and audit coverage directly
with PostgreSQL. It also tests corrupt/encrypted/oversized uploads through the real
Next.js/n8n path and verifies the protected FastAPI endpoint rejects a missing key.
The isolated project's volumes remain separate from the 15 existing main records.

## Hardened Compose

```bash
python3 deployment/generate_env.py  # new installations only; never overwrite an existing .env
python3 deployment/prepare-secrets.py
# Portable Docker:
docker compose -f docker-compose.prod.yml up --build -d --wait
# This workspace's isolated Colima daemon:
sh deployment/colima-compose.sh -f docker-compose.prod.yml up --build -d --wait
```

The standalone production file retains the existing invoice-processor project and
volume names. All four services run as explicit non-root UIDs, drop capabilities,
use no-new-privileges, restart unless stopped, and have CPU, memory, PID, health,
and rotating-log limits. Root filesystems are read-only. Writable application data
uses existing volumes; transient files and n8n's required frontend cache use tmpfs.
Both application images use multi-stage builds. The dashboard image now uses
Node.js 24 LTS and runs its unit checks during the build; the earlier Node.js 20
base has reached [end of life](https://nodejs.org/en/about/eol). PostgreSQL remains a pinned official
image. Host ports remain loopback-only; this is not a public TLS/SSO deployment.

Secrets are individual Compose file mounts, not build arguments or plaintext Compose
environment values. Python and Node entrypoints read the mounted files at startup;
n8n's entrypoint reads its mounted credentials before its CLI/server starts. The
host `.secrets` directory is mode 0700; its files are readable by the distinct service
UIDs when individually mounted. Compose file-backed secret uid/mode remapping is
not implemented, so host directory privacy is essential. Existing credential values
are preserved, including the n8n encryption key. `.env`, `.secrets`, and backup data
are ignored and excluded from application images. Server credentials still exist in
process memory as required by the libraries, and Docker/host administrators remain
trusted. See [Docker's secret mount contract](https://docs.docker.com/compose/how-tos/use-secrets).

Use the production file for subsequent starts to retain hardening. Starting plain
compose.yaml intentionally selects the earlier development configuration instead.

## Backup and restore strategy

```bash
python3 deployment/backup.py backup --directory backups/manual-backup
python3 deployment/backup.py verify --directory backups/manual-backup
```

Backups contain a PostgreSQL custom-format dump (including n8n metadata), retained
PDFs/previews, n8n data, checksums, and database counts. Directories are mode 0700
and files mode 0600. A restore drill creates a fresh temporary database, restores
with pg_restore --exit-on-error, compares counts/checksums, and drops only that
temporary database. It does not restore over or delete live data. Coordinate a
quiet upload/review window for a consistent database/files backup. The n8n data
archive can contain its encryption key and must be protected as a secret.

Keep seven daily and four weekly recovery points; encrypt and copy them to your
chosen off-host store, together with separately protected mounted credentials.
These are operational retention recommendations, not an installed schedule or a
claim of off-host replication. Test restoration regularly and before migrations.
Preserve the n8n encryption key to recover encrypted credentials. Restore volumes
and mounted credentials before starting workers; create the database role via the
PostgreSQL service before pg_restore on a replacement host.

The actual pre-hardening backup is `backups/day6-before-hardening`; its restore
check succeeded against the running PostgreSQL server. No off-host destination or
backup encryption recipient was provided, so no backup was sent externally.


The final end-to-end run passed all nine checks (47.94s), including the real
12 MB malformed upload, >20 MB rejection, backend authentication, audit coverage,
and database analytics reconciliation. Initial uploads used a fresh isolated
hardened stack; verification resumed the same saved request IDs after fixes. The
isolated volumes are retained and its services are stopped after verification.

The Node.js 24 dashboard image subsequently passed all nine end-to-end checks
again (38.81s), including the large-file path and the lease-transaction refinement.
Browser UI waits and shutdowns are bounded; the negative-authentication check uses
an independent request context, and test output redacts configured credentials.

The final serial-suite load measurements were **7.47 uploads/s** for one PO and
**7.69 uploads/s** across different POs, with zero double allocations. Split-PO
retries measured 4.46 uploads/s including their mandated Retry-After waits; that
path is reported separately. Both distinct-upload scenarios passed the unchanged
>5 uploads/s gate. Earlier misses remain in the measurement history.


## Final gates

- Backend `pytest -q`: **141 passed, 14 explicitly skipped**, 92.88s. Skips are
  the unconfigured paid Claude check and external workflow/browser checks run
  separately. No failures remain.
- Dashboard `npm test`: **5 passed**, followed by successful TypeScript checking.
  The Node.js 24 production build also ran those five checks successfully.
- Final-image end-to-end suite: **9 passed**, including all 15 original manifest
  outcomes, source evidence, review actions, SQL analytics/audit reconciliation,
  large malformed files, oversized rejection, and credential boundaries.
- All four production services are healthy; running container hardening and
  absence of baked `.env` files were inspected. Dashboard runtime: Node v24.22.3.
- Main submission count remains 15. Isolated test services are stopped; their
  volumes, metric history, screenshots, and the verified local backup are retained.

Live Claude accuracy and per-invoice billed charges remain unverified because no
provider credentials or billing access were configured. The report records zero
provider attempts for this corpus; no LLM improvement or hypothetical bill is
substituted.
