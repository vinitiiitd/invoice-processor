# Public deployment handoff — not yet executed

GitHub account access is available. A dedicated destination repository, hosting
account/project, approved resource budget and coordinator email are still needed.
The parent checkout remote belongs to an unrelated project; do not publish there.

## Image publication

Place this project at the root of its dedicated submission repository. The manual
`Publish submission images` GitHub Actions workflow builds API, dashboard and n8n
images, authenticates with the repository GITHUB_TOKEN, and publishes each under
`ghcr.io/OWNER/REPOSITORY-SERVICE:COMMIT_SHA`. Root and service Docker ignores
exclude local credentials and runtime data. The n8n image includes its workflow
bootstrap, so hosted services do not depend on local bind mounts.

This follows GitHub's [container publication documentation](https://docs.github.com/en/actions/tutorials/publish-packages/publish-docker-images).
The workflow has been prepared locally; registry publication has not been run.
Grant the hosting platform pull access to private packages or deliberately make
the submission packages public. Use the exact successful commit tag/digest rather
than a mutable deployment tag.

## Hosting contract

Create managed PostgreSQL and three container services on one private network.
Do not expose database or internal API credentials to the dashboard browser.

| Service | Required configuration |
| --- | --- |
| PostgreSQL | Apply DATABASE_SCHEMA.sql once to an empty application database; create n8n schema; retain backups |
| FastAPI | DATABASE_URL; WORKFLOW_API_TOKEN; REVIEW_PASSWORD; INTERNAL_API_AUTH=required; UPLOAD_DIR=/app/uploads; persistent writable uploads; port 8000; health /ready |
| n8n | DB_TYPE=postgresdb; DB_POSTGRESDB_HOST/PORT/DATABASE/USER/PASSWORD/SCHEMA=n8n; stable N8N_ENCRYPTION_KEY; same WORKFLOW_API_TOKEN; writable /home/node/.n8n; port 5678; health /healthz/readiness |
| Dashboard | WORKFLOW_API_URL=http://fastapi:8000; N8N_WEBHOOK_URL=http://n8n:5678/webhook; same WORKFLOW_API_TOKEN and REVIEW_PASSWORD; REVIEW_USERNAME=reviewer; port 3000; health /api/health |

To enable the same vision fallback as the local app, set `LLM_PROVIDER=nvidia`,
`NVIDIA_MODEL=nvidia/nemotron-3-nano-omni-30b-a3b-reasoning` and set
`NVIDIA_API_KEY` through the host's secret mechanism on FastAPI only. Verify
the fallback on a synthetic scanned invoice before promising it in the demo.

Environment secret values work alongside local *_FILE support. Configure n8n's
HTTPS public hostname/webhook URL, secure cookies and trusted proxy hop count for
the chosen provider. Configure FastAPI PUBLIC_API_URL and
PUBLIC_REVIEW_WEBHOOK_URL to the actual external routes. Seed reference data once
with `python database.py --seed` after schema initialization. Do not rebootstrap
or reset an existing database on each restart. Follow provider-specific identity,
storage ownership and memory settings; OCR needs CPU and temporary space.

The public TLS proxy and the dashboard Origin/Host check must agree: verify an
authenticated same-origin POST works through the real proxy before acceptance.
Do not weaken that check to allow arbitrary origins. Health-only checks do not
prove an upload or revalidation works. Keep basic reviewer credentials private.

## Acceptance and submission

Use a fresh isolated acceptance dataset and the ten-check command in
[the demo script](../demo/demo_script.md). Verify the dashboard, protected API,
n8n upload, all 15 original decisions, unknown-vendor correction, receipt/cumulative
review, Decision Replay, Exception Brief, audit completeness and SQL analytics
reconciliation. Record actual URLs,
timestamps and test output in DAY7_VALIDATION.md. Verify all services after a
restart to test persistence. Upload the MP4 to the chosen video host and inspect
its share permissions and playback. Only then replace email placeholders and
send to the supplied coordinator. Record delivery and any observed reply;
delivery is not proof of receipt confirmation.


## Restore into a fresh service stack

Use the backup's original n8n encryption key and private credentials. Choose fresh database, uploads and n8n volumes. Start PostgreSQL alone with an empty application database and skip the demo SQL bootstrap. Verify archive SHA-256s against the manifest. Restore the custom-format dump with `pg_restore --exit-on-error --no-owner --no-acl`. Extract `uploads.tar.gz` into the API uploads volume and `n8n-data.tar.gz` into the n8n data volume using the service users. Start the API, n8n and dashboard. Compare request, invoice, allocation and audit counts to the manifest. Retrieve an original PDF and check its file hash. Replay one saved webhook request ID and verify that the allocation count stays constant. Keep external email disconnected during a recovery drill.
