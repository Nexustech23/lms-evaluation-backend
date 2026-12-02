# Report live verification on 2 December 2026

MongoDB connectivity was restored by the user. Targeted live checks resumed under
the existing Phase 8 authorization. Application rollout flags and environment
files remain unchanged. No paid AI calls, source-mark edits, deployment, push or
merge were performed.

## Verified checks

The configured MongoDB connection responded successfully. The server reported a
writable replica set and session support. An initial connection/ping took about
894 ms; that includes establishing the connection and is not steady query time.

The transaction script wrote only the marked temporary database
`lms_reports_phase4_verification`, then removed it. It verified:

- A source write and its invalidation metadata roll back together.
- A successful source write emits an outbox event, dispatches a report job and
  produces a new saved generation.
- A source change during calculation rejects obsolete publication and preserves
  the last completed report.
- A subsequent current build completes.
- Reconciliation detects a raw database edit even without a timestamp update.

Evidence: `output/report-performance/phase4-transactions.json` and
`phase8-live-transactions.log` in the shared workspace. An intentional obsolete
publication logs `SourceChanged`; the script expects that rejection and passes.

The application-configured Redis connection did not respond. A private temporary
Redis instance on localhost port 6388 was used for queue checks. No existing
application Redis database was flushed or altered. The private instance was
stopped after verification.

The second script created a new marked database with prefix
`lms_reports_qa_20261202_` and isolated queue names. Actual report/export worker
processes used only that database and private Redis. Checks passed for:

- Duplicate authenticated rebuild requests coalesce into the same real ARQ job.
- The real worker publishes a snapshot that the actual report API can read.
- Student rows are paginated from saved data.
- The actual export worker creates the full filtered Excel file across pages.
- A second export request reuses the completed file byte-for-byte.
- Every student download, including a reused file, writes an access-log entry.
- A revoked test token is refused by the real authentication dependency.
- A freshly restarted worker recovers a persisted, deliberately expired lease.
  This combines a real process restart with a simulated dead-owner record; it is
  not a hard-kill-at-every-publication-step durability campaign.
- Clearing only the private Redis database does not remove the durable snapshot.

The temporary database was removed after the run and all QA worker processes
were stopped. Production/university source records were not modified. The report
worker's periodic reconciliation was disabled in this particular queue harness
to keep generated fixture writes stable; reconciliation was verified separately
by the transaction script above.

Evidence: `output/report-performance/phase8-live-results.json`, `phase8-live.log`,
`phase8-live-report-worker.log`, `phase8-live-export-worker.log`, and the guarded
scripts `verify_phase8_live.py` / `phase8_qa_worker.py` in that directory.

## Performance sample

| Synthetic offerings | First calculation | Median saved read, 10 concurrent requests | Maximum saved read |
| --- | ---: | ---: | ---: |
| 500 | 11.98 s | 1.374 s | 1.644 s |
| 5,000 | 84.75 s | 1.429 s | 1.713 s |

These were mostly unassessed synthetic courses plus one assessed course, not
thousands of answer-heavy real classes. Calculations used reusable course facts.
The API ran locally through HTTPX ASGI transport with the actual middleware and
authentication, remote MongoDB and private local Redis. Rate-limit capacity was
increased only in that QA process to avoid measuring throttling instead of reads.
The numbers exclude browser rendering and real HTTP network transfer. The larger
saved SSE response was about 1.12 MB.

This confirms reuse of saved results, but it does not prove the production
150-ms/P95 or subsecond browser targets. Remote database round trips contribute
to these local timings. Proper deployment measurements must cover fully assessed
datasets, colocated services, 1/10/50 readers, repeated samples, P50/P95/P99,
payload transfer, queue wait, memory and browser rendering.

## Read-only Demo University inventory

A separate read-only query inspected the existing Demo University records.
Only aggregate counts were recorded, not student names or contact information.

| Field group | Observed count |
| --- | ---: |
| Programmes | 4 |
| Programmes with nonempty PO definitions | 2 |
| Programmes with positive programme-level CO attainment target | 1 |
| Nondeleted subjects | 500 |
| Nondeleted subjects with a nonempty CO array | 498 |
| Faculty records | 16 |
| Faculty with a nonempty qualification field | 4 |
| Transcript records | 767 |
| Transcripts not explicitly marked stale | 720 |

Counts show field presence, not full correctness, approval, complete history or
official SAR compliance. A missing programme target may have a subject/default
fallback; the count alone does not establish that every such calculation is
wrong. These findings confirm that the earlier 16-report estimate was a schema
and calculation foundation, not a promise that all required institutional data
is complete. No missing values were filled or invented.

Evidence: `output/report-performance/phase8-demo-data-inventory.json`.

## Remaining acceptance gates

- The configured application Redis endpoint still needs availability verification;
  the successful queue checks used the private QA broker.
- Production-topology performance, representative answer-heavy parity/export
  checks, Redis outage/reconnect while work is active, and a broader crash/replay
  campaign remain before a general rollout.
- Confirm data completeness and applicable academic/accreditation calculations
  separately from performance acceptance. The new 76-report proposal is a
  distinct functional scope.

Keep the feature rollout disabled until the remaining gates pass. These targeted
live checks are stronger evidence than in-memory tests, but are not a blanket
production sign-off.

## Frontend production build result

The full production build subsequently passed with both new public report flags
enabled only in the verification process. Webpack compiled successfully, the
TypeScript step passed, all 103 pages were generated, and build tracing completed
with exit code 0. Evidence: `output/report-performance/phase8-live-build.log`.

The already-declared, lockfile version `mathjax-full@3.2.2` and its dependencies
were installed in `output/report-performance/build-deps` using `--ignore-scripts`,
then exposed through `NODE_PATH` for this verification build. No project package,
lock or environment file was modified. A normal clean deployment must still
install its declared dependencies rather than rely on this QA folder.

Output was isolated at frontend `.cache/phase8-live-next`, leaving normal build
output alone. Actual Google font downloads were permitted through a verification
allowlist; no font-response mock was configured. Other external HTTP/fetch/socket
destinations remained blocked by the build guard, and telemetry was disabled.
The optional font allowlist is off by default for offline checks. No paid model
calls were made, no artifact was deployed, and default feature flags remain off.
