# PSO Attainment — Direct assessment

Institute Admin → Reports → PSO Attainment (`/admin/reports/pso-attainment`). This is the tenth implemented report from the thirteen-report list. It evaluates programme-specific outcomes from internal and external assessments. Survey/indirect blending is deliberately excluded and labelled accordingly.

## Sources and calculation

- PSO definitions use the existing programme `pso` list. Explicit PSO-prefixed definitions in the legacy `po` list are also recognised by the existing definition validator. PO definitions are never renamed or substituted for PSOs.
- CO–PSO weights come from explicit PSO-prefixed entries in the existing `subjectDetails.co_po_matrix`. The selector ignores unrelated PO-only entries and unknown PO-only rows. Unknown COs carrying PSO weights, malformed rows, missing PSO pairs, invalid 0–3 weights, normalized duplicates and undefined PSO references remain configuration gaps. A valid explicit zero is non-correlation, not missing data.
- Programme definitions stay programme-wide. Department filters select owned course offerings; no department-specific PSO definitions or targets are inferred. Identical PSO codes in different programmes remain separate groups with their own definitions and results.
- The existing Direct PO engine is parameterized for outcome family `PSO`, retaining its default `PO` behavior. A CO reaching its saved CO target contributes its positive CO–PSO mapping weight to the numerator. Direct PSO % = attained mapping weight / applicable positive mapping weight × 100. Course percentages use two decimals; programme totals sum weights before division and use one decimal. The existing derived 0–3 display level is retained. Course percentages are not simply averaged.
- Positive-weight CO evidence must be usable. Missing results remain null; genuine 0% remains visible. A PSO with no positive weights is not mapped, not a failed 0%. Incomplete programme coverage produces a labelled provisional percentage and no official target-met verdict.

## Separate target

The target is the explicit institute-level `reportTargets` record with key `pso_attainment`. The report never falls back to `po_attainment`. Missing target means percentages can be shown but achievement is unknown.

The new collapsed target form reuses GET `/reports/targets` and PUT `/reports/targets/pso_attainment`, with the existing institute-admin authorization, target history and source invalidation. The scorecard target service accepts this target-only key; the six committee-scorecard measures and their formulas remain unchanged. No separate approval workflow was added.

Target editing is bound to the current account, cancels requests on unmount, does not preload a default percentage and requests a replacement report after saving. A completed older snapshot retains its original target and evidence. The shared global database wrapper is unchanged.

## Saved-report pipeline

The dedicated report queue handles kind `pso-attainment`, independently from the generic saved-view feature flag. It uses the existing lease ownership, coalescing, bounded dependency wait, source-revision fence, transactional publication and tenant-bound immutable storage.

The worker first validates the mapping/definition configuration. If no course has usable PSO configuration, it publishes a **configuration-only snapshot** directly: CO scores and targets are explicitly unavailable, assessment marks are not read, and dependency state is `not_required` with a reason. No fictitious CO report ID or assessment calculation is created.

When usable configuration exists, the worker waits for a completed Consolidated CO snapshot of the same academic scope and source revision. Mapping, target and CO inputs cannot publish together if the source revision changes. Only aggregate course/CO evidence is copied; no `_students`, names, roll numbers, answer text or private student evidence enters the PSO snapshot.

Shared helpers in `report_direct_po.py` supply filtering, course evidence, weighted roll-ups and exports. Existing Direct PO calculations, snapshot kind, URLs and labels retain their default behavior. The shared React components use an outcome-report context whose default remains Direct PO; PSO supplies its own namespace and API URL. The PSO evidence view links to PSO definitions in the existing Programme Outcome Register, rather than misleadingly opening the PO-only matrix report.

## API and user interface

- GET `/reports/pso-attainment`: preparing/updating/ready/failed envelope; catalogue filters, saved summary, PSO bars, per-programme heatmap preview and paginated course list.
- POST `/reports/pso-attainment/rebuild`: request/coalesce an updated academic-scope snapshot.
- GET `/reports/pso-attainment/course?report_id=…&course=…`: exact frozen CO–PSO contributions with scope, tenant and course checks.
- GET `/reports/pso-attainment/export?report_id=…`: all matching course/PSO contributions, CO evidence, programme summaries, configuration gaps and provenance. Formula-like strings remain literal spreadsheet values.
- GET `/reports/pso-attainment/pdf?report_id=…`: all matching course results and compact CO×PSO evidence matrices. Maximum 1,000 offerings and 3,000 evidence entries; the UI explains scope limits and Excel remains available.

External outcome filter: `pso=PSO1`. Academic scope: programme/batch/semester, plus department/exact course/PSO filters. Search and status narrow the course explorer and matching course/evidence downloads; programme summaries retain the labelled academic chart scope. For compatibility with the reused internal outcome DTO, generic outcome dictionaries/options retain the internal `po`/`po_options` keys and carry `outcome_family: PSO`; every actual outcome code is PSO-prefixed.

Four cards show courses included, PSOs assessed, complete PSO targets met and courses needing attention. Included/attention counts may overlap when a course has both usable and incomplete outcomes. Graphs keep programme definitions separate. Missing values use dashes. The course dialog shows the exact mapping numerator/denominator, CO levels/targets and reasons; mobile uses readable CO cards. Every response is no-store.

## Verification — 4 December 2026

- 114 backend checks passed across PSO, Direct PO, mappings, scorecard targets and snapshot/job infrastructure. PSO cases cover family isolation, legacy definitions, invalid/missing/duplicate mappings, zeros, target separation/history, programme separation, old-snapshot stability, role/tenant isolation, worker publication and configuration-only builds without assessment dependencies.
- 34 frontend checks passed; production frontend build passed. Command-driven browser checks covered programme selection, PSO bars/heatmaps, CO evidence, missing configuration, Excel/PDF, target edits, old snapshots, Escape close and 390px mobile. No page errors or API failures were observed.
- In the synthetic target-edit test, PSO changed from 60% to 70%; the separate PO target stayed 85% and the original report snapshot stayed at 60%. All such writes were in an isolated in-memory database.
- Sample exports include **13 offerings, 38 course/PSO rows and 190 CO evidence entries**, including offerings beyond the first page. All 13 names were found in the PDF and the workbook headers were checked as PSO-specific. No student records were present.
- The actual DU read-only audit found **500 offerings, zero declared PSO definitions, zero CO–PSO matrices and no PSO target**. The configuration-only UI was verified from those records without loading assessment marks. DU is not currently ready for actual PSO attainment results; its data was not filled or changed automatically.
- Production Redis transport/deployment was not exercised. Existing worker behavior was verified offline; no app/AI worker startup or paid model calls were used. No push, merge or deployment was performed.

Previews, build/test logs and the live read-only audit are in `D:/LMS github/output/pso-attainment-20261204/`.
