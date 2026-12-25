# Six report verification — 3 December 2026

Scope: Course Outcome Register, Programme Outcome Register, Course–PO Mapping Matrix, Curriculum Credit Distribution, Faculty Teaching Load, Course-wise Pass Percentage. Local working-tree implementation, not pushed or deployed.

## Verified

- 88 backend tests passed across the six report modules, with external-network/paid-HTTP guard enabled and in-memory Mongo-compatible fixtures.
- 63 frontend tests passed, including the six reports and shared report components. English/Hindi/Bengali keys and interpolation variables checked.
- Production webpack build passed; 117 pages generated, including all six report routes.
- All six browser scenarios passed against fixture-only API interception on the local app: search/status and applicable academic/type/faculty filters, pagination/drilldown where relevant, filter-preserving downloads, desktop and 390px mobile layout. No uncaught JavaScript errors in the scenarios. Faculty load initially encountered a transient `ERR_NETWORK_CHANGED`; the rerun passed.
- All six Excel workbooks generated and reopened successfully. Exported strings are literal cells, not executable formulas.
- All six PDFs rendered successfully. Seven rendered pages were visually inspected, including the two-page credit distribution export; headers/tables were readable with no clipping or orphaned standalone final row.
- Real zero values remain distinct from unavailable values. Pass-rate suppression applies to JSON, charts and exports. Duplicate/stale/unknown results do not become failures; foreign/ambiguous identity links are not guessed. Tenant/role checks and complete matching exports are covered in backend tests.
- Read-only live service queries eventually succeeded for all six reports. No university source data was changed and no paid model calls were made.

## Live Demo University data findings

| Report | Observed data |
| --- | --- |
| Course Outcome Register | 500 offerings; 498 documented, 2 missing CO entries |
| Programme Outcome Register | 4 programmes; 22 PO definitions, 0 PSO definitions; all 4 need definition review |
| Course–PO Mapping Matrix | 500 offerings; 52 have matrices, 448 missing; 6 partially covered |
| Credit Distribution | 500 usable positive-credit offerings; 1,703 recorded offering credits; no missing/invalid credit values |
| Faculty Teaching Load | 466 assigned offerings, 15 faculty, 34 unassigned; 1,619 assigned recorded periods; 6 recorded zero-period offerings |
| Course-wise Pass Percentage | 74 visible rates out of 500 offerings; 426 have no classified results; 6 have source-review flags; no unresolved joins |

These are saved-data gaps, not fabricated zeros or missing application features. Credit sums span course offerings, not approved degree requirements. Periods are not interpreted as weekly/delivered hours.

## Environment and limits

The C: drive reached zero free space. The first export run failed in the XML writer while creating temporary files. Repeating with this run's `TEMP`/`TMP` on D: passed all 88 backend tests. npm's C: cache also reported ENOSPC; the build passed using process-local temporary/cache paths on D:. No user files were deleted or project environment files changed.

Remote MongoDB was intermittent: initial reads timed out, then all six service reads succeeded on retry. Observed single-run service durations varied substantially (roughly 0.4–20 seconds for the first five, and 25 seconds including initial connection for the pass report). This is not a latency benchmark or proof of a production SLA. Live authenticated browser verification and repeatable load/performance measurement remain separate from fixture browser checks and read-only service verification. A local backend restart also encountered the existing 5-second MongoDB startup timeout during the unstable connection.

The local backend subsequently restarted successfully with temporary files on D:. The frontend proxy health check confirmed MongoDB connected, and the backend OpenAPI document confirmed the new pass-percentage route loaded. The app remains available at `http://localhost:3000`.

Evidence: `D:\LMS github\output\local-run\six-reports-backend-tests.log`, `six-reports-frontend-tests.log`, `six-reports-build.log`, `six-reports-browser-results.json`, `six-reports-live-read.json`, `six-reports-course-pass-live.json`; rendered export files and QA images in `D:\LMS github\output\six-reports-testing`.
