# PO / PSO Performance Trend

Implemented 12 December 2026. Institute Admin → Reports → PO / PSO Performance Trend. Frontend route: `/admin/reports/outcome-performance-trend`.

## Approved phases and delivered scope

1. Read-only DU audit of current direct PO/PSO sources and historical readiness.
2. Immutable assessment-period register and explicit period-registration flow. No historical dates are inferred from snapshot creation or batch names.
3. Dashboard design in the existing orange/navy/teal reports theme; synthetic four-cohort preview screenshots.
4. PO/PSO tabs, academic year lines, cohort comparison bars, outcome-period heatmap, selection evidence and filters.
5. Pinned Excel and PDF exports, including synthetic classification and unavailable values.
6. Offline backend/frontend checks, production build, real DU read-only calculation checks and isolated synthetic browser workflow.

## Data and provenance

`outcome_period_history` stores immutable aggregate documents with institution, programme, optional department, batch, semester, academic year, evidence date, classification, actor, capture timestamp, source snapshot/revision, frozen target, definitions and calculation fingerprint. It contains no student names, rolls or marks. Its deterministic `_id` makes exact retries idempotent. Revised captures append records; the latest capture for each batch/year is selected, and its revision count is visible. Earlier captures remain intact.

An admin must explicitly declare `YYYY-YYYY`, evidence date and `institution` or `synthetic_demo`, and confirm that dates describe the source assessment. Invalid/non-consecutive academic years and future evidence dates are rejected. This declaration is not an institutional approval or independent verification of the period.

Source capture accepts only current completed direct PO or PSO snapshots with a compatible frozen CO dependency and matching institution, programme and batch. One semester is mandatory. If only a cumulative source exists, only its courses in the selected semester are projected; its cumulative programme percentage is never relabelled as a semester result. The existing weighted roll-up is reused: sum attained mapping weights / sum applicable mapping weights. Course percentages are not averaged. Captures preserve observed source revision and refuse a changed revision. Ordinary report/candidate reads never queue a build or mutate data.

Incomplete/provisional, unmapped or suppressed outcomes publish no historical percentage or reconstructible aggregate weights. Small/unknown student coverage follows the existing heatmap rule of ten eligible assessed students. A missing PO/PSO percentage target produces no target verdict; a valid zero remains zero.

## Comparison semantics

One programme and semester per selection. Academic year mode uses one cohort per year, or an explicitly selected batch. If multiple cohorts share a year, a batch selection is required; overlapping snapshots are not averaged. Batch mode uses the latest selected academic year per batch, or the chosen common academic year. This allows four consecutive cohorts to be compared at the same semester without pretending they all reached it in the same calendar year.

Changes are percentage points. They require matching outcome statement/code, direct calculation rules, CO statements/targets/scales/category weights, course configuration/mappings, data classification and publishable evidence. An absent year blocks a year-to-year delta. Changed saved PO/PSO targets are displayed individually and annotated. Cohort changes are descriptive comparisons, not evidence of causal improvement or teaching effectiveness. Missing/invalid periods are gaps, never zero. A chart with incompatible comparisons does not draw a continuous attainment line.

The matrix and selected-period panel retain all outcomes, exact targets, inclusion/blocked course counts, weights, evidence dates, source IDs and comparison notes. Eight periods per page bound scrolling. The direct-report link opens the current report; the panel and exports preserve the archived values independently.

## API, storage and exports

- GET `/reports/outcome-trends`: history projection and filter metadata.
- GET `/reports/outcome-trends/candidate`: read-only source check for period registration.
- POST `/reports/outcome-trends/periods`: explicit immutable capture with source ID, expected revision and date confirmation.
- GET `/reports/outcome-trends/export` and `/pdf`: matching selected history revision; changed selections/history reject with 409.

All routes enforce existing college Institute Admin and tenant checks. Reads are bounded to 1,000 stored revisions per programme/department/semester/family; a compound lookup index is installed by normal startup. This report does not change the database wrapper, existing report formulas or background worker infrastructure. History survives current source invalidation because it is a separate aggregate archive, not the current report head.

Excel contains all matrix outcomes in the selected periods, evidence metadata and method. PDF contains the selected outcome's exact chart values, targets, comparisons and classification. Synthetic records receive an explicit PDF banner and per-row classification. Spreadsheet strings remain literal; HTML is escaped. Exports use the observed history revision and the same scope and view filters.

## DU readiness and verification evidence

Live read-only audit on 12 December found one DS 2023–2027 batch and zero dated history records. No new DU batches, marks, mappings or historical records were invented or inserted. The current cumulative source snapshots can provide a semester projection: Semester 6 has six included courses; PO1 is 97.2% against 70%, PSO1 is 96.2% against 60%, and PSO2 is 96.9% against 60%. These are existing synthetic DU demonstration results. A real period label must still be supplied before they become a dated history entry. Additional batches require their own existing source evidence before registration.

Artifacts: `D:\LMS github\output\outcome-trends`. DU audit and live-read JSON are separate from synthetic preview screenshots. Browser verification uses the production frontend and actual API/service against an isolated in-memory database with four clearly labelled synthetic cohorts; it exercises PO/PSO, year/batch charts, cell evidence, empty history, period check/save, Excel/PDF and 390px mobile. It does not write to live DU. No paid AI call is used. No deployment is included.

Verification results: 84 backend tests passed (18 feature tests and 66 existing heatmap/direct PO/PSO checks); 28 frontend checks passed. Tests cover weighted aggregation, zero versus absent values, privacy suppression, explicit dates, immutable retries, revised periods, inconsistent frozen weights, incompatible definitions/CO targets/mappings, tenant/role isolation and export revision guards. The final production build generated 132 routes and the isolated browser workflow passed without browser errors. Final desktop/mobile screenshots and the explicitly labelled synthetic PDF were visually reviewed.

The final build encountered a full D: volume. Automated safety review rejected recursive cache deletion, so no cache was deleted. Final verification uses `.cache/outcome-trends-external`, a local directory junction to the new isolated build directory `C:\Users\vimal\AppData\Local\Temp\gradelytics-outcome-trends-build-20261212`. Final preview artifacts are saved in `C:\Users\vimal\Downloads\outcome-trends-preview-20261212`. This is a local verification arrangement, not a deployment configuration change.

For the external verification build/runtime, `NODE_PATH` includes both the frontend's existing `node_modules` and `output/report-performance/build-deps/node_modules`, so the relocated compiled output can resolve Next.js. Normal in-project builds do not require the external-directory arrangement.

## Update 15 December 2026: current results and automatic yearly records

The report is now useful before anyone records history by hand.

- **Current results (read-only).** For the chosen programme it reads the latest saved Direct PO or PSO report (the batch's own report if there is one, otherwise the programme report) and shows:
  - one batch across all its semesters (default: the newest batch with results), and
  - every batch in the chosen semester.
  Values use the same weighted roll-up and small-group hiding as saved records. Partial results show with "N of M courses"; missing results show a reason, never 0. The academic year comes from the batch start year (two semesters a year, starting in July). Results older than the latest source change are shown with the date they were calculated and a link to rebuild. Nothing is written and no build is queued.
- **Automatic yearly records.** After a Direct PO or PSO build is published, `outcome_trends.auto_save` saves one record per batch and semester (`origin: automatic`, academic year from the batch start year, department from the batch). It is updated while its academic year runs and fixed from 1 July after the year ends. Future semesters, batches without a known start year, and results that are suppressed or incomplete are skipped. Demo batches or courses are labelled demo data. A failure never fails the report build.
- **Records saved by hand** still work, now default to real college data, and outrank an automatic record for the same batch and year.
- With no department selected, history includes every department's records; a department filter shows that department's records.
- Change counts are `null` (shown as "-") when no comparable pair exists, instead of 0.
