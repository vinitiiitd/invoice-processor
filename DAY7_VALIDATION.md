# Day 7 — submission verification

Date: November 27, 2026. All observed checks below are local unless explicitly
marked otherwise. Public deployment and coordinator delivery are not complete.

## Deliverables

| Deliverable | Evidence / state |
| --- | --- |
| Submission README | Architecture Mermaid, policies, 15-case outcomes, current measured accuracy/cost, limits, Docker instructions |
| Interview preparation | demo/demo_script.md, demo/qa.md; exact fixture order and policy explanations |
| Recording | Completed three automated rehearsals; MP4 270.5s, six chapters, H.264/AAC; synthesized narration |
| Registry handoff | Manual GitHub Actions workflow; API/dashboard Dockerfiles plus portable n8n image |
| Public deployment | Pending hosting project/account and dedicated submission repository |
| External E2E | Pending actual deployed origins and isolated acceptance database |
| Email | Concrete text in demo/submission_email.md; actual URLs and coordinator address missing; not sent |

## Checks in this session

Final full backend run after every auxiliary stack stopped: **141 passed,
14 optional checks skipped in 94.17s**. Dashboard: **5 passed + TypeScript**.
Fresh local acceptance: **9 passed in 104.39s**. Public acceptance remains pending.


- Dashboard: `npm test` — five tests passed and TypeScript passed.
- Backend with demo running: 140 passed, one failed, 14 skipped (148.56s).
  Different-PO throughput 2.35/s missed the >5/s performance assertion; all ten
  decisions were approved and allocation invariants passed.
- Backend with demo stack stopped: 140 passed, one failed, 14 skipped (96.42s).
  Different-PO throughput 4.53/s missed the same assertion; other checks passed.
- Focused concurrency recheck, no other test/demo process: three passed (6.27s).
  Same-PO 9.48/s, different-PO 6.67/s, split-with-retries 4.21/s. The retry-heavy
  case includes mandatory polling waits and has no >5/s assertion.
- These samples show host-sensitive throughput; the later full passing run does
  not erase the earlier threshold misses. All samples
  remain in extraction-api/concurrency_metrics.json, including failed ones.
- Optional external/live tests remain opt-in. The prior Day 6 full pass of
  141/5/9 is retained as historical evidence, not substituted for these reruns.
- `pytest --url=javascript:bad --collect-only -q` from extraction-api rejects the
  origin with usage exit 4. The valid `--url` option enables external browser
  collection before its skip marker is computed.
- Portable n8n Dockerfile built successfully with the pinned 2.49.7 base and
  bundled workflows/bootstrap; registry publication has not been attempted.
- Source archive exported without credentials, dependencies, backups or runtime
  state. In an extracted clean copy, both secret-generation steps succeeded and
  production Compose configuration validation returned zero. This validates the
  clean-source configuration, not a clean image rebuild or public deployment.
- Fresh local external suite: `pytest test_e2e.py --url=http://127.0.0.1:3001 -xvs`
  — nine passed in 104.39s. All 15 PDFs were actually uploaded through the UI,
  initial decisions matched, unknown vendor corrected to APPROVED, review actions
  passed, and audit/analytics reconciled with read-only PostgreSQL queries.
  The services used an extracted source copy, newly generated credentials and
  fresh isolated volumes, reusing the existing verified production images.
  No public-host or clean-image-build claim is made. Acceptance services were
  stopped afterward; volumes were retained.

## Demo recording scope

The first rehearsal reached four expected decisions, then the noisy scan hit
`OCR_TIMEOUT` (HTTP 503) while the backend suite was also running. That project's
volumes are retained, and the failed attempt is recorded. Subsequent rehearsals
use separate fresh projects sequentially with the test suite stopped. Automated
rehearsals validate the flow; they are not a claim that the candidate personally
rehearsed a live narration three times.

Completed automated runs took 37.81s, 36.03s and 270.10s; the third was captured.
The final MP4 is 270.5s, 1440×1000 H.264 video with 48 kHz mono AAC narration and
six chapter markers. Full audio/video decoding passed. Representative frames
were visually inspected for fields, PDF highlights, the unposted 3% proposal,
noisy scan and analytics. Audio mean was -20.2 dB and peak -0.5 dB. A real frame
of the scanned PDF is held during seconds 180–190 for readability; narration and
chapter timing are retained. See demo/video_verification.json for the file hash.
No shared public video URL has been created.
The recording preceded the final full backend rerun, which later passed; its
spoken warning about observed throughput variation remains valid.

The noisy scan demonstrates OCR success and conditional fallback
behavior. There are no live Claude calls in the accuracy report, and no measured
Claude improvement is asserted.

## External prerequisites still missing

GitHub account access was confirmed for vinitiiitd. No invoice submission repo was
found there. The parent local repository belongs to an unrelated project and was
left untouched. Hosting and email integrations were discovered but no connection
or target details have been confirmed. No hosting resources were purchased,
images published, public URL verified, email sent or receipt confirmation seen.

See deployment/PUBLIC_DEPLOYMENT.md for a concrete image/deployment contract and
demo/submission_email.md for the prepared submission message. External E2E must
run against fresh acceptance data; its SQL oracle requires private connectivity
to that acceptance database. Local test results cannot verify a public service.

Final recorded throughput: same PO 7.71 uploads/s; different POs 6.53 uploads/s; split with retries 4.59 uploads/s. No threshold was lowered.
The four main services remained healthy, and the main deployment retained its
original 15 request records. Rehearsal and acceptance services were stopped with
their volumes retained. The default Docker context was not changed.

## December 1 NVIDIA integration follow-up

NVIDIA vision fallback is configured locally with
`nvidia/nemotron-3-nano-omni-30b-a3b-reasoning`. The original uploaded scanned
invoice was submitted through the dashboard upload, n8n, extraction and decision
pipeline as request `4bc92921-748d-4bfb-85d5-2665c9895fab`.
It recovered vendor StripesShop, invoice number 9000000001, five items, USD total
162.37, discount 14.10 and shipping 25.00. The decision was NEEDS_REVIEW with no
allocation: unknown vendor and unverified invoice date/unit prices need review.
The printed Order Date is not accepted as proof of an invoice date.

The full upload took 69.41 seconds, including a 16.69-second NVIDIA call.
Provider token usage is recorded; billed cost is unavailable. This proves one
real document flow, not general accuracy across unseen layouts.

Final backend regression: 152 passed, 14 optional skipped. Dashboard: five tests
and TypeScript passed. Production API and dashboard images built; mounted-secret
hardening checks passed. The previous nine-browser E2E result was not rerun for
this integration. Public deployment and submission remain outstanding.

## December 1 local feature completion

- Decision Replay tests the current invoice revision against live procurement
  data with hypothetical invoice, PO or receipt changes. The split PO kept its
  recorded review decision and 6,600 posted. A hypothetical 10,300 authorization
  alone still required review. A total of 103 received units cleared the second
  blocker and the preview approved with no posted allocation.
- Exception Brief saves the owner, due date and next action for a review revision.
  Integration tests checked stale save rejection and audit before/after data.
  Browser tests verified PDF evidence, the review queue and a prefilled invoice
  correction flow.
- The fresh isolated production Compose run matched all 15 manifest decisions
  and passed all 10 browser and acceptance checks in 86.39 seconds. The
  correction workflow, audit trail and analytics reconciled with PostgreSQL.
  The test services were stopped with their volumes retained. Main local
  services are healthy and use the updated images.
- Final backend run with PostgreSQL: 156 passed, 15 opt-in checks skipped.
  Dashboard unit checks: five passed, with TypeScript and both production image
  builds successful. The different-PO load case measured 4.96 uploads/s during
  a concurrent build and 7.84 uploads/s in the isolated rerun. Same-PO measured
  12.42 uploads/s. The split retry case measured 4.45 uploads/s including polling.
  All three reported zero double allocations. The target remained unchanged.
- The candidate still needs to record the final narration and publish the demo
  link. Public deployment, hosted acceptance and coordinator submission remain
  separate steps.
