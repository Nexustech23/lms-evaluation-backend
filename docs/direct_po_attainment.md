# Direct PO Attainment

Institute Admin → Reports → Direct PO Attainment (`/admin/reports/direct-po`). This is the ninth implemented report from the thirteen-report list. It is a read-only assessment report: internal and external examinations are both direct evidence; surveys, PSOs and final direct/indirect blending are outside this report.

## Calculation and coverage

The report reuses `reports_attainment.po_attainment`, with the validated **direct-only** Consolidated CO snapshot as its input. It deliberately does not feed the older mixed direct/indirect final score into a new report labelled direct.

For each course/PO:

`Direct PO % = sum(mapping weights from COs reaching their saved CO target) / sum(applicable positive mapping weights) × 100`.

A CO contributes its mapping weight once when its level reaches the saved target. This is the existing project's binary target/mapping formula, not an unapproved average of CO levels. A course's CO targets must agree with its consolidated configuration. Course percentages use two decimal places. The legacy PO display level is `percentage / 100 × 3`.

Programme/batch/semester roll-ups sum attained/applicable weights across eligible offerings before dividing, matching the existing sum-over-sum rule and one-decimal programme display. Course percentages are never simply averaged. Programme definitions remain separate: PO1 in one programme is never silently pooled with PO1 in another. Separate course offering IDs preserve batch/semester contexts.

The existing Course–PO Mapping service supplies normalized definitions, validated 0–3 weights and coverage checks. Missing/invalid/duplicate/unlisted mappings block a course's official result. An explicit zero is valid non-correlation. A valid PO with no positive weights is `not_mapped` with no attainment percentage; it is not a 0% failure. Missing positive-weight CO assessment evidence blocks that course/PO. Unassessed COs mapped with zero weight do not reduce another PO's result.

If some relevant courses are blocked, the available programme percentage is marked **provisional** with included, blocked and not-mapped counts. Its target-met verdict stays null, even if the available percentage exceeds the target. No institution-wide PO target is invented: the report reads the latest saved `reportTargets.po_attainment` measure. When absent, percentages remain available and achievement stays unknown. The dashboard links to the existing scorecard target settings.

## Persistence and API

The existing dedicated report queue handles kind `direct-po`. It reuses leases, retry/recovery, coalescing, tenant-bound immutable snapshots and transactional source-revision fencing. It does not run a model or start an AI worker. It is registered independently from the older generic REPORT_VIEWS feature flag.

A build waits for a completed `consolidated-co` dependency with the same academic scope and source revision. Waiting releases the worker slot through the existing dependency-pending retry mechanism. Only after that dependency is ready are matrices and PO targets read. If any watched source changes, the final publication fence rejects the mixed generation. Explicit recalculation can reuse unchanged CO evidence; it does not regrade answers. Dependency waiting is bounded to 30 minutes.

Endpoints, college Institute Admin only:

- GET `/reports/direct-po`: preparing/updating/ready/failed envelope; initial catalogue filters; completed safe summary, programme graph groups, six-row heatmap preview per programme and paginated course explorer.
- POST `/reports/direct-po/rebuild`: request/coalesce a report-only rebuild for programme/batch/semester.
- GET `/reports/direct-po/course?report_id=…&course=…`: exact frozen course/PO/CO calculation evidence, after tenant/scope/course checks.
- GET `/reports/direct-po/export?report_id=…`: all matching course contributions and CO evidence, programme summaries, issues, target and dependency metadata. Spreadsheet strings remain literal.
- GET `/reports/direct-po/pdf?report_id=…`: programme summaries, all matching course contributions and compact CO×PO evidence matrices with repeated context. Maximum 1,000 offerings and 3,000 CO/PO evidence entries; larger scopes receive a choose-smaller-scope/Excel error, never a truncated official PDF.

Academic programme/batch/semester, department, exact course and PO filters determine the chart scope. Search and result status narrow the explorer and matching course/evidence exports. Programme summary sheets retain the academic chart scope, explicitly labelled. All downloads require a completed snapshot ID and use the exact displayed generation. A changed live source cannot alter a previously downloaded snapshot's course evidence. Existing mapping/register/CO report links open their own current views; they do not imply those other pages are historical snapshots.

No student names, identifiers, answers or private `_students` collections are copied from the dependency into Direct PO snapshots or API responses. All responses use no-store. The existing global database wrapper was retained; no new approval workflow or source-data migration was introduced.

## Dashboard

Four cards: courses included, programme/PO pairs assessed, complete PO targets met and courses needing attention. An included course can still have other incomplete POs, so included/attention counts can overlap.

PO bars show the saved percentage target and use a distinct provisional colour. A graph programme selector keeps definitions separate; initially only six outcomes are shown, with an all-outcomes control. The secondary course heatmap opens course evidence directly. A compact eight-row explorer supplies every offering through pagination and filters. The native course dialog shows the exact numerator/denominator, target, CO levels, mapping weights and inclusion reasons. Missing values remain dashes; real zeroes remain visible. Graph heatmaps use continuous percentage shading rather than invented academic pass thresholds.

## Verification — 4 December 2026

- 89 backend checks passed across Direct PO, Consolidated CO, mappings and snapshot/job infrastructure, including weighted roll-up parity, missing/zero/unmapped distinctions, provisional verdicts, revision fencing, dependency waiting, tenant isolation and export consistency.
- 34 frontend checks passed, plus production frontend build. Browser command-driven screenshots cover two separate programmes, PO bars, course heatmaps, CO evidence, incomplete setups, search/filter navigation, Escape close, desktop and 390px mobile. No page errors or API failures were observed.
- Sample exports cover **13 offerings, 146 course/PO rows and 730 CO evidence entries**, including courses beyond the first explorer page. The PDF uses compact evidence matrices rather than hundreds of repetitive vertical rows.
- A read-only reconstruction from the actual DU database succeeded: **500 offerings; 5 with usable PO results; 495 needing configuration or assessment attention**. Ten programme POs had provisional available results. The saved PO percentage target was absent, so no target-met count was asserted. No DU source records, targets, snapshots or queued jobs were written by this verification.
- The cold read-only check included rebuilding CO inputs and took about 101 seconds. Pure in-memory filtering of the resulting 500-course Direct PO report had an observed median around 3 ms; that excludes MongoDB, HTTP, snapshot parsing and the initial CO calculation. It is not an end-to-end latency promise. A normal Direct PO build reuses a fresh saved CO dependency; live queue transport/recovery was not exercised against production Redis.

Artifacts and previews: `D:/LMS github/output/direct-po-20261204/`. No paid AI calls were made. No push, merge or deployment was performed.
