# Phase 6: shared saved report views

Date: 1 December 2026. Status: code added, rollout disabled, verification deferred.

The user has asked to avoid testing while the paid server is stopped. No tests,
builds, syntax/lint commands, benchmarks, server startup, database requests or
network checks were run for this phase. No paid model calls were made. This is
an implementation record, not a performance result or deployment sign-off.

## Implemented path

- `report_store.py` accepts a report family while preserving attainment as the
  default. Family is part of head identity, active-job identity and manifest
  authorization. An attainment download cannot read a student-support snapshot.
- `report_views.py` adapts overview, result analysis, data check, student support,
  evaluation board and committee scorecard to the existing dedicated worker.
  Page reads do not invoke the calculation builders. First reads can queue a
  durable job; repeated reads coalesce work.
- The worker retains lease ownership, source-revision fencing, transactional
  publication and recovery. The outbox dispatches the appropriate report family.
- Scorecards compose saved overview and attainment for the same source revision.
  Attainment uses the semester resolved by overview. Dependencies release the
  worker slot while waiting, and have a bounded wait/failure path. An explicit
  new scorecard request can retry previously failed dependencies once per parent.
- The evaluation board expires after five seconds when read again; scorecards
  after one hour; other views after one day, as well as on source-revision
  changes. These are rebuild policies, not verified freshness guarantees.

## Row storage and authorization

Student support is built once for everyone in an academic scope. Its full student
and mandatory-exam lists are staged in `report_view_sections` in batches of 256.
Board course rows and data-check detail sections use the same storage. Optional
uncapped builder arguments preserve legacy route defaults.

Only after row writes finish can the immutable manifest become complete. Reads
authorize the institution, report kind and original scope before querying rows.
The row index is `(institute_id, manifest_id, section, position)`. Page size is
bounded to 100. Rows have individual checksums and stored count checks; an
incomplete section fails instead of looking like a valid empty result. Unpublished
candidate rows after a failed publication remain unreachable. Their eventual
cleanup must preserve all referenced immutable generations.

Student segment, name/roll/enrollment search and chart filters query the saved
rows. Search escapes regex input and preserves substring matching. The index
bounds each search to one saved section; it does not make arbitrary substring
search constant-time. Deep offset pagination and filtered counts need measurement
before claiming large-population latency targets.

Every response disclosing student names, including paginated snapshot reads,
writes the existing access log first and fails closed if logging fails. Responses
use `Cache-Control: no-store`; no public browser/CDN cache is introduced.

## API

- `GET /reports/views/{kind}`: saved data plus ready/updating/preparing/failed
  status. A cold response is HTTP 202. Failed jobs do not restart on every poll.
- `POST /reports/views/{kind}/rebuild`: explicit durable rebuild/retry.
- `GET /reports/views/{kind}/{report_id}/rows/{section}`: immutable detail page,
  with the original programme/batch/semester query and bounded page/page_size.
- Existing build-status routes and legacy report/export routes remain available.

## Frontend

`src/lib/reportViews.js` provides abortable bounded polling and explicit rebuilds.
`useReportData` shares this path across result analysis, data checks, board and
scorecard; dashboard and student support use the same loader. Responses are
keyed by account, institution and selected scope. Scope changes hide earlier
figures and abort earlier requests. Dashboard analysis is withheld if its saved
source revision differs from the overview's revision. The approved theme and
layout have not been redesigned.

The student-support page uses its existing pagination controls. Board and
data-check initial payloads retain a bounded list; the immutable rows API exposes
the remaining sections without truncating stored data. Their existing UI
truncation notice remains; new table controls can be added without changing the
snapshot API. Result-analysis chart arrays remain intact because the current UI
uses them for comparisons.

## Rollout and remaining work

Backend `REPORT_VIEWS_ENABLED` defaults to false. Frontend
`NEXT_PUBLIC_REPORT_VIEWS_ENABLED` is opt-in and unset. No environment, deployment
or stored source data was changed. Keep both disabled until the deferred checks
and the export migration are complete. Legacy routes remain the rollback path.

Following update: [Phase 7](report_performance_phase7.md) adds background exports
pinned to these snapshots behind a separate disabled rollout flag. Existing
legacy exports still calculate through their legacy paths, so do not claim that
a legacy export is pinned to a saved page generation. Issued evidence packs and
user-specific weekly digest settings retain their existing workflows.

Phase 8 must verify math parity, snapshot/row tenant isolation, fail-closed access
logs, family separation, source changes during builds, dependency recovery,
worker restarts, account/filter changes, pagination/search, exports and actual
latency. Phase 4's unresolved normal-interval browser refresh check also remains
open. No millisecond-load result is claimed for Phase 6.
