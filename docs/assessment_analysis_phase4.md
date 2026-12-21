# Phase 4 assessment methodology and continuous assessment

This phase implements the two requirements in the source report document: **Outcome Assessment Methodology Report** (instruments, weights, targets and calculation methodology) and **Continuous Assessment Report** (mid-semester, assignment, project, presentation and other internal assessment performance).

## Application routes

- Reports → Outcome Assessment Methodology: `/admin/reports/assessment-methodology`.
- Reports → Continuous Assessment: `/admin/reports/continuous-assessment`.

Both are linked from the report catalogue. Programme, department, batch, semester, course search and course-offering selection retain the existing report theme. Reports can be switched without duplicating CO definitions or CO–PO mapping.

Methodology displays saved instrument weights on the full direct 100% basis, separately identifies excluded survey weights, shows the saved comparison percentage and CO target as different values, explains category pooling and weighted contributions, and retains saved cohort bands and instrument details. Setup errors are distinct from missing evaluation results. No default target, fabricated assessment or normalisation is applied.

Continuous Assessment displays each internal instrument separately with average assessed-mark percentage and a selected-instrument CO comparison chart. The instrument-type control filters the chart, while downloads include all internal instruments in the selected course. The graph is deliberately not a time trend. The detail list retains recorded dates and uses “Not recorded” when absent. Longer graphs and detail lists have expansion/pagination controls.

## Data and calculation

The existing consolidated-CO build now saves an anonymous `assessment_analysis` section per course, schema 1, under report rule `consolidated-co-v2`. It contains setup validation, bands, target, comparison percentage and instrument metrics. No additional worker, live query during chart filtering, marks update, model call or SMTP service is introduced. Source revision fencing, report leases and immutable snapshot publication remain in the existing pipeline.

Student assessment percentages are computed from valid, counted question CO allocations: sum obtained / sum maximum × 100 for each student in an instrument; the instrument mean averages those student percentages. Each CO's mean averages that CO's student percentages and exposes its own evidence count. These descriptive percentages are not final exam grades or category/cohort attainment levels. Missing CO evidence is not zero, weights are not applied to these means, and instruments are not silently averaged together.

Counted-false optional questions, deleted answers, absent and malpractice records are excluded. Pending faculty review, conflicting exam links, missing/duplicate student identities, undefined/repeated CO allocations and invalid marks block publication of that instrument's mean. Student-derived percentages and comparison counts are withheld for groups below 10, consistent with the reporting small-group boundary. Real zero means remain zero for sufficiently large valid groups. No student identifiers are returned by these report APIs or exports.

Internal metrics can be published before external assessment answers are available, and for a recorded zero-weight internal activity. Configuration gaps remain visible separately. Project, presentation, practical, seminar, activity, case-study and MOOC exam-type aliases are recognised conservatively by the report classifier; explicit saved component and course-exit flags take precedence. Folder names are not used to guess a component. This does not implement the later project/dissertation-management pipeline or modify grading.

## Saved reports and API

GET `/reports/assessment-analysis/{methodology|continuous}` reads the shared consolidated-CO snapshot and returns its state, filters, progress and an anonymous view. Existing v1 reports are served immediately with an explanation that instrument analysis needs a newer snapshot, while one coalesced existing CO-report build is requested. An explicit old report ID remains immutable and does not start a build.

GET `/reports/assessment-analysis/{kind}/{export|pdf}` requires `report_id`; the frontend also pins the selected course and academic scope. Excel/PDF contain instruments, applicable setup/bands, CO performance and calculation/source notes. Exports include all matching instruments, independent of chart/detail pagination. Large exports fail with an actionable scope error (2,000 combined detail rows for PDF, 50,000 for Excel) rather than truncating. Text is escaped in HTML and written as literal strings in Excel.

Institute Admin/college, tenant, snapshot, academic-scope and course checks are retained. Responses are no-store. Source data and student marks are never changed by these endpoints. A manual Refresh uses the existing consolidated-CO rebuild endpoint only.

## Verification

24 new backend tests cover saved configuration, aliases and component overrides, independent internal performance, zero weights, counted choices, pending review, invalid/duplicate marks, small groups, zeros, missing data, anonymous responses, frozen exports, role/scope checks and v1-to-v2 shared rebuild scheduling. With the consolidated CO, coverage and student-distribution regressions: **102 backend tests pass**.

Five new frontend tests cover methodology semantics, instrument/CO graphs, missing/small-group/zero states, compact lists, page compilation, abort handling, pinned exports and catalogue labels. With report/loader/dashboard regressions: **38 frontend tests pass**. The production build passes with both new routes.

Browser QA uses a dedicated fake-database FastAPI app and synthetic snapshots, exercising both production-build pages, graph selection/type filtering, a true zero, a small group, absent results, mobile width, course switching and actual Excel/PDF downloads. Results and screenshots are stored in `D:/LMS github/output/assessment-analysis-phase4/`.

No live university data is mutated, no paid AI/SMTP calls are made, and no push/merge/deployment is included. For real new data, the updated report worker must run and publish the v2 snapshot before the new instrument details are available.
