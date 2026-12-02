# Day 5: Ledger / flow dashboard

A local Next.js App Router dashboard for the existing invoice workflow. It includes
PDF upload, eight live stages, paginated/filterable history, invoice detail,
PDF.js source highlights, the human review queue, and measured analytics.

## Run with Compose

From the invoice-processor root, with the existing private `.env` file:

```bash
docker compose up --build -d --wait
```

This workspace uses an isolated Colima profile, without changing the default
Docker context:

```bash
colima start invoice --activate=false
sh deployment/colima-compose.sh up --build -d --wait
sh deployment/colima-compose.sh ps
```

Open http://localhost:3000. Sign in with username `reviewer` and REVIEW_PASSWORD
from the root `.env`. Optionally set a separate DASHBOARD_PASSWORD for native
running; Compose uses the existing reviewer password. No credentials are included
in client bundles or NEXT_PUBLIC variables. All service ports bind to loopback.
Existing Day 4 records remain in place, including submissions already approved.
Uploading their PDFs again correctly blocks duplicates; use a fresh isolated test
stack to reproduce the original manifest outcomes.

The dashboard uses Next.js **15.5.29** in place of the plan's 14.x: the last 14.x
release is affected by current security advisories. This is the nearest patched
major release and retains the requested App Router and React architecture. See
[the upstream advisory](https://github.com/vercel/next.js/security/advisories/GHSA-pc58-hwjq-p385).
Dependency overrides patch transitive PostCSS packages. The initial dependency
installation passed npm audit with zero reported vulnerabilities.

## Native development

```bash
cd dashboard
cp .env.example .env.local
# Set WORKFLOW_API_TOKEN and REVIEW_PASSWORD from the private root .env.
npm ci
npm run dev
```

The server reads WORKFLOW_API_URL (FastAPI, default localhost:8000) and
N8N_WEBHOOK_URL (default localhost:5678/webhook) separately. In Compose these use
the internal service names. `src/lib/api.ts` is the typed browser client; its
same-origin `/api/*` routes add secrets on the server. `src/lib/server.ts` is marked
server-only. Authentication guards page and API routes. Mutations require a
matching Origin/Host. This is a local reviewer workspace using HTTP Basic auth;
use HTTPS and your organization's identity provider before remote exposure.

## Behavior and measurement

- Uploads accept PDFs up to 20 MB. A request ID is generated before the POST and
  reused by retries, preventing double allocation. A new file generates a new ID.
- Live status polls `/workflow/status/{request_id}` every two seconds while active.
  Its source is persisted n8n audit events, including retry/error/cached events;
  the n8n management API and its credentials are not exposed. The installed
  Socket.io client is reserved for a future push transport; there is no fake socket
  feed. The eight stages are upload, extract, validate, duplicate check, match,
  decide, store, and notify. Match and decide share one backend operation; their
  duration is shown once. Other timings are audit intervals, not CPU measurements.
- History counts submission attempts, including duplicate and unknown-vendor
  submissions that have no canonical invoice ID. Detail URLs use request IDs.
  Dates filter submission timestamps in UTC. Monetary fields remain decimal strings
  through corrections; amount filters compare stated amounts without conversion.
- PDF.js renders private, same-origin PDF bytes with a local worker. Evidence uses
  each record's page size, supporting OCR and digital coordinates. Selecting a
  field changes the PDF page and highlights its source.
- Review actions use the existing signed n8n callback, expected_revision and stable
  review_id. Approve reruns policy checks. Reject/clarification require comments.
  A stale revision returns 409 and offers a reload. Review decisions update the
  queue, history, detail, and analytics caches.
- Counts come from PostgreSQL. Auto-approval and review rates use original automatic
  decisions, so later approvals do not inflate automation performance. Duplicate
  blocked value sums rejected duplicate attempts, grouped by currency; repeated
  submissions of one obligation can appear multiple times. It is not an audited
  savings estimate. Processing time averages the first WEBHOOK to first completed
  NOTIFY audit interval for measured runs. AI cost displays **Unavailable** because
  provider billing amounts have not been recorded; no hypothetical price or zero
  is substituted. The API returns null and an explanatory note.

New authenticated backend endpoints: GET `/dashboard/invoices`,
`/dashboard/invoices/{request_id}`, `/dashboard/stats`, and
`/workflow/status/{request_id}`. They reuse the existing schema; no migration is
required. Existing workflow JSON and n8n editor configuration are preserved.

## Browser acceptance tests

The tests upload all 15 fixtures through the actual UI and n8n webhook, check all
manifest decisions and live stages, filter/sort history, render PDF/evidence,
resolve the unknown vendor, compare analytics to known fixture counts, check
credential boundaries, and inspect mobile overflow. They never delete/reset data.
Use a **fresh isolated deployment**, not the existing seeded/live database:

```bash
# From invoice-processor, after building the normal images:
python3 deployment/dashboard-test-config.py
sh deployment/colima-compose.sh --env-file .env -f tmp/day5/test-compose.json -p invoice-dashboard-test up -d --wait
sh deployment/colima-compose.sh --env-file .env -f tmp/day5/test-compose.json -p invoice-dashboard-test exec fastapi python database.py --seed
set -a
. ./.env
set +a
export DASHBOARD_LIVE=1 DASHBOARD_URL=http://127.0.0.1:3001
# Install the browser once using the dashboard dev dependency:
(cd dashboard && npx playwright install chromium)
# Optional: reuse an existing installation instead.
# export PLAYWRIGHT_NODE_MODULE=/absolute/path/to/node_modules/playwright
# Or use an installed Chromium/Chrome without downloading another browser:
# export PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH=/absolute/path/to/chrome
extraction-api/.venv/bin/pytest dashboard/test_dashboard.py -xvs
# Stop only the test project, retaining its volumes:
sh deployment/colima-compose.sh --env-file .env -f tmp/day5/test-compose.json -p invoice-dashboard-test down
```

Tests run in source order and share only their generated request IDs. To continue
an interrupted run with exactly those saved submissions, explicitly set
DASHBOARD_RESUME=1; other populated deployments are rejected. Rerunning the
upload test requires a new empty test project/volumes. Without DASHBOARD_LIVE=1,
the browser checks explicitly skip. Backend read-model regressions use isolated
PostgreSQL schemas via the existing TEST_DATABASE_URL fixture:

```bash
cd extraction-api
.venv/bin/pytest tests/test_dashboard_api.py -q
cd ../dashboard
npm run typecheck
npm run build
npm audit
```

The production image uses node:24-alpine, a multi-stage standalone build, a
non-root runtime, and `/api/health` readiness. The container health route confirms
the web server is alive; Compose separately waits for FastAPI and n8n readiness.

## Verified in this workspace

- The final dashboard Docker image built successfully; all four main Compose
  services passed their health checks. The isolated test project was stopped
  afterward, with its volumes retained.
- Backend regressions: 124 passed, five explicit skips (live Claude and external
  workflow tests). After the cached-stage fix, the affected read-model and workflow
  contract checks passed again (five passed, four external checks skipped).
- Browser acceptance: all seven checks passed in the final run (36.88 seconds).
  All 15 PDFs were uploaded through the UI into a fresh isolated database. Later
  verification resumed those same saved request IDs after fixes; no existing
  deployment was reset or its data deleted. The unknown vendor was corrected
  through the actual UI and n8n callback to APPROVED at revision 2.
- Request replay preserved one extraction and one match POST. The cached-stage
  audit flag no longer leaks into subsequent Store/Notify HTTP stages. The status
  reader also recognizes historical cached notification events as terminal.
- Production desktop/mobile browser QA reported no JavaScript/console errors and
  no document-level horizontal overflow. PDF.js rendering and source highlights
  were exercised. Production analytics still read the original 15 submissions.
- Type checking, Compose configuration, and npm audit passed; the production
  dependency audit reported zero vulnerabilities.

Local screenshots are in `../tmp/day5/production-*.png`; browser-test artifacts
are in `../tmp/day5/browser-tests/`. Both locations are ignored runtime artifacts.


Day 6 adds `npm test`, bounded streamed JSON reads, 30 MB middleware buffering for
the 20 MB PDF contract, and mounted-secret startup support. Use the hardened
`docker-compose.prod.yml` file for the running deployment. See
[DAY6_VALIDATION.md](../DAY6_VALIDATION.md) for the final security/load/browser tests
and verified backup/restore procedure.
