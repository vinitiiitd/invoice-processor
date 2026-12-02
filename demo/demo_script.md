# Five-minute demonstration and three rehearsal runs

Target runtime: 4:30, leaving thirty seconds of margin. Use fixture data only.
Show real dashboard and workflow interactions. The original 15-fixture accuracy run made zero provider calls. The separate three-document layout evaluation made three live NVIDIA calls. For a vision example, show its field results and token usage from `extraction-api/evaluation/layout_holdout_results.json`.

## Prepare each run

Use a fresh isolated Compose project so uploads demonstrate first-time decisions.
Never delete or reset the existing main deployment. The helper targets the local
Colima profile and reuses the already built production images.

```bash
python3 deployment/dashboard-test-config.py --project invoice-demo-run1 \
  --compose-file docker-compose.prod.yml --output tmp/day7/run1-compose.json
sh deployment/colima-compose.sh --env-file .env -f tmp/day7/run1-compose.json \
  -p invoice-demo-run1 up -d --wait
sh deployment/colima-compose.sh --env-file .env -f tmp/day7/run1-compose.json \
  -p invoice-demo-run1 exec -T fastapi python database.py --seed
```

Open http://127.0.0.1:3001, sign in as reviewer using the private REVIEW_PASSWORD.
Load credentials through the recording launcher; never display `.env` on camera.
Use `down` without `-v` after a rehearsal. Runs 2 and 3 use their respective
project names and config filenames. Run them sequentially because the port set
is shared. Keep each run's request IDs and outcome log.

## Exact timeline

| Time | Action | Talking points / expected evidence |
| --- | --- | --- |
| 0:00–0:30 | Problem and architecture | Extraction alone does not prevent overpayment; workflow, policy, review and audit |
| 0:30–1:30 | Upload inv_perfect_01.pdf, then its detail page | Eight live workflow stages; APPROVED; reasons; click invoice number to highlight PDF evidence |
| 1:30–2:45 | Upload inv_split_po_11a.pdf, then 11b, then 11c. Open Decision Replay on 11c. | Preview PO-2026-008 at authorized 10,300. Both quantity checks still block approval. Set line 1 total received to 103, show the remaining order blocker, then set ordered quantity to 103. Preview approves, recorded result stays NEEDS_REVIEW, and posted amount remains 6,600. |
| 2:45–3:30 | Upload inv_scanned_noisy_08.pdf and inspect detail | APPROVED via Tesseract; OCR evidence. The NVIDIA fallback is conditional and this fixture normally does not call it. |
| 3:30–4:00 | Return to 11c and save its Exception Brief. Open the review queue. | Assign Receiving, record the next action and show the queue and audit trail. |
| 4:00–4:30 | Next work and evidence | 15-case result table; measured scope/limits; larger real corpus, paid-model comparison, SSO and queued workers |

If a stage completes too quickly to narrate live, inspect the completed stage
list and audit afterward. Do not invent a delay or simulate a different decision.
Never describe the scanned example as a successful Claude call. A provider
timeout or malformed-output test is a controlled test, not a live-model demo.

## Three rehearsals

Use the same exact five files in each fresh deployment, in the order above.

1. **Run 1 — correctness:** verify all five decisions, split deviation and real
   scanned extraction method; save IDs and screenshots. Learn the page positions.
2. **Run 2 — timing preflight:** repeat on a separate fresh project and measure
   the interactions. The automated check runs quickly; it does not claim a
   human rehearsal. Confirm that the operations fit the recording's time budget.
3. **Run 3 — final capture:** repeat on another fresh project and record the real
   browser interactions with narration. Inspect playback and verify duration,
   audio, readable decision reasons and the absence of credentials.

Execution evidence belongs in `demo/rehearsal_results.json`; a planned run is not
a completed rehearsal. The recorded clip may use local synthesized narration;
that should be disclosed rather than described as the candidate speaking live.

The historical recording below predates Replay and Exception Brief. Rehearse
the updated timeline before recording the final candidate narration.

Completed evidence: three automated runs passed (37.81s, 36.03s, 270.10s).
The third produced the local `invoice-processing-demo.mp4` (270.5s with audio).
The first two are accelerated interaction checks, not full narrated rehearsals.
The actual scanned-PDF frame at 179s is held for ten seconds for readability.
The failed initial attempt is retained alongside successes in the evidence file.
For another rehearsal, choose new project/config names: existing volumes contain
invoices, and replaying them should trigger duplicates. The automation refuses
to overwrite its completed-run report.

The final recording was assembled with:

```bash
python3 demo/render-video.py --run rehearsal3 --hold-scan-frame 179
```

This requires its retained raw browser capture under tmp/day7/rehearsal3 and macOS
`say`, ffmpeg and ffprobe. For a new capture, inspect the frame timestamp before
using the optional readability hold. Source export excludes recordings and raw
runtime data; deliver the final MP4 separately.

## Full acceptance run

Use another fresh isolated seeded deployment for all 15 manifest fixtures; the
five-file demo database is intentionally not a fresh full-suite target. Configure
the following privately in the process environment:

```bash
export DASHBOARD_LIVE=1
export DASHBOARD_URL=https://YOUR-DEPLOYED-DASHBOARD
export E2E_API_URL=https://YOUR-PROTECTED-API
# Set REVIEW_PASSWORD, WORKFLOW_API_TOKEN and E2E_DATABASE_URL privately.
# E2E_DATABASE_URL must reach this isolated acceptance database.
# Set PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH if using an installed Chromium/Chrome.
cd extraction-api
.venv/bin/pytest test_e2e.py --url="$DASHBOARD_URL" -xvs
```

The suite submits all fifteen files in manifest order, checks live stages and
request replay, corrects unknown vendor to Acme Corporation, exercises review
actions, previews the split PO, verifies the Exception Brief handoff, checks
layout, authentication and file-rejection checks, reconciles analytics and audits against PostgreSQL, then uploads a ten-file batch and retries one failed file. Database access is read-only for the reconciliation query.
Do not point this test at a production/customer dataset. Record the actual URL,
timestamp and results before claiming deployed verification.
