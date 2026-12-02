# Phase 7: background exports from saved report generations

Date: 1 December 2026. Status: implementation added; disabled and unverified.

The user has paused testing because the server is stopped. No tests, builds,
syntax/lint checks, benchmarks, PDF rendering, server startup, database calls or
network checks were run for this phase. No paid AI calls were made. No environment
file, source marks, issued evidence pack or deployed service was changed.

## Resulting flow

1. The existing download button sends the exact completed page `report_id`,
   original scope, desired format and supported student-list filters.
2. The API authorizes the current Institute Admin and college, verifies the
   complete tenant/family/scope-bound snapshot, and accepts one durable export.
3. An export-only ARQ worker reads the immutable report and its saved detail rows.
   It uses the existing workbook/HTML renderers; it never invokes live report
   builders, grading, OCR, parameter generation or email sending.
4. File parts are stored durably before the job is marked complete. An owning
   worker lease is required to publish the completed artifact.
5. The client polls job status, then downloads the artifact. Later matching
   requests reuse the completed file rather than rendering it again.

This removes rendering from the new export HTTP request path. The first render
still takes time in the background. No measured latency or speed-up is claimed.

## Scope and formats

| Saved report | Formats |
| --- | --- |
| CO / PO attainment | Excel and PDF |
| Result analysis | Excel and PDF |
| Data check | PDF |
| Committee scorecard | PDF |
| Student support / backlog and at risk | Excel |

Overview and evaluation board do not gain new export buttons in this phase.
Issued evidence packs retain their existing immutable issue/download workflow;
weekly email settings and previews retain theirs. These artifacts remain working
report copies, not newly issued evidence packs.

## Identity, consistency and privacy

The deterministic export ID hashes institution, requesting user, captured author
name, report family, immutable report ID, format, supported filters, renderer
version and saved calculation-rules version. Identical simultaneous requests
coalesce via the unique job `_id`. Different admins cannot read each other's
cached artifact or status, even inside one institution. A changed author name or
renderer version produces a separate artifact. Old completed files remain tied
to the renderer version that produced them; queued work for an incompatible
renderer fails and requires a new request.

Every request, status read and download validates current authentication,
Institute Admin role, college membership, tenant, user ownership and the complete
manifest. Original scope and snapshot checksum are retained. A missing snapshot
never falls back to live data or the newest generation. Source revisions may
advance while rendering: that does not change the selected report's numbers.

Student exports use the same predicate builder as student-list reads: segment,
name/roll/enrollment substring search, failed-subject band, CGPA band and course.
Exports include every matching saved row, across pages, plus the same independent
mandatory-exam section used by the existing export. Stored row counts and row
checksums are checked. Hidden/suppressed aggregate values stay as stored; no marks
or academic calculations are recomputed.

Every successful student-file download, including cache hits, writes the existing
fail-closed access log before file bytes are returned. Its scope includes snapshot
and export IDs and the total number of named rows. Status does not expose student
names. Responses are `no-store`, authenticated files have fixed safe filenames,
and no public URL or CDN cache is introduced.

## Durability and worker isolation

- Mongo collection `report_exports` stores the durable job and published artifact
  metadata. `_id` coalesces duplicate requests. Due-state and expired-lease indexes
  support recovery.
- `report_export_parts` stores 1 MiB binary parts with a unique
  `(institute_id, export_id, attempt_id, part)` index. Each worker attempt uses
  private parts. A late worker cannot overwrite a replacement worker's bytes.
- Publication requires the current unexpired lease token in a short transaction.
  The completed artifact records bytes, part count and SHA-256. Downloads verify
  sequence, length and checksum before responding.
- Recovery redispatches queued or expired work every five seconds. Transient or
  renderer failures have up to three durable attempts with backoff; deterministic
  size/version failures stop immediately. A new explicit download can retry a failed
  job. Merely reading status does not restart failed work.
- Queue `arq:report-exports` is separate from `arq:reports` and the general AI
  queue. `app/report_export_worker.py` registers only export work, with one active
  job per process. Chromium/openpyxl do not take academic-calculation queue slots.
- Optional Compose profile `report-exports` defines `lms-report-export-worker`.
  It is not started by a plain Compose invocation, and was not started here.

Exports read detail rows with one bounded cursor in batches of 256, rather than
deep page offsets. The current limit is 50,000 rows per saved section and 64 MiB
per completed file. Exceeding a limit fails the export; it does not silently
truncate it. The existing renderers still hold the selected report/file in memory.
Downloads verify and buffer at most the supported file size; this is not an
unbounded streaming/object-store design.

Failed or superseded attempts can leave unreachable parts. A later retention
policy must remove only unreferenced attempts and must preserve every referenced
completed artifact and snapshot. No destructive cleanup was added or run.

## Frontend integration

`src/lib/reportExports.js` implements explicit export requests, bounded status
polling and authenticated blob downloads. `useDownload` shares this path across
the existing buttons. Result analysis, data check and scorecard now pass their
displayed snapshot ID; attainment already did. Student support uses the same
download helper and its displayed snapshot and filters. Navigation, account
changes, a newer download or unmount abort the client request; accepted background
work remains recoverable. Changing student search/chart/segment also aborts the
old client download. The existing busy/error feedback and approved page
design are retained.

## Flags and deferred verification

Backend `REPORT_EXPORTS_ENABLED` defaults to false. Frontend
`NEXT_PUBLIC_REPORT_EXPORTS_ENABLED` is opt-in and remains unset. Non-attainment
pages also require Phase 6 saved views so that a real snapshot ID exists. Roll out
the corresponding view/export flags together after verification; an enabled
background-export client rejects missing snapshot IDs instead of silently
recalculating a file. With export rollout disabled, existing export routes remain
the fallback behavior. Those legacy non-attainment routes are not generation-pinned.
The public frontend flags are embedded during its build; setting only a runtime
backend environment variable does not activate the frontend path. No build or
flag activation was performed here.

For a future verified deployment, the export-only entry point is
`arq app.report_export_worker.WorkerSettings`. Chromium and the existing PDF
dependencies must be installed in that worker image, and the MongoDB transaction
topology must support the publication step. This command has not been run here.

Phase 8 must cover:

- Workbook/PDF parity with the exact saved payload, full sections, real zeroes,
  suppression rules and source mutations during rendering.
- Cross-tenant and cross-admin status/download denial, scope/family mismatch,
  revoked access and fail-closed student download logging on cache hits.
- Duplicate requests, failed-render retry, renderer upgrades, expired leases,
  late owners, Redis interruption, worker restarts and missing/corrupt file parts.
- Student-filter parity, row/file limits, empty sections, navigation cancellation,
  correct filenames/MIME types and real PDF visual inspection.
- CPU/memory behavior, first-render and reused-file latencies under concurrent
  load, alongside the still-open Phase 4 normal-interval refresh check.

Keep the rollout disabled until these checks are complete. Code implementation
is not a production-readiness or millisecond-performance claim.
