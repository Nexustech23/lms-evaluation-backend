# Phase 3: student CO score distribution

Open Reports → Consolidated CO Attainment → choose a course offering → Student distribution. The page reuses the saved consolidated-CO student evidence; opening or filtering it never starts grading, recalculates marks, changes targets or needs an AI call.

## Interpretation

The application already stores programme **cohort** attainment bands, but those classify the share of students meeting a comparison threshold. They must not be applied to one student's percentage as if they were an approved student-level policy.

This view therefore explicitly uses descriptive student score ranges: 0–<40%, 40–<60%, 60–<70%, and 70–100%. They are not pass/fail grades or institution-approved Level 1/2/3 labels. Exact boundary values begin the next band; 100% belongs to the final band. Missing, incomplete or invalid evidence stays Not assessed, while a genuine zero belongs to the first band. Existing saved percentages and cohort formulas are unchanged.

Each CO bar counts students with eligible evidence in that course offering's frozen snapshot, including unmatched identities. It does not pretend to include the entire enrolled roster. Deleted, absent and malpractice answers remain excluded by the original report engine. Internal/external/combined selectors read the corresponding saved percentages. A missing component remains Not assessed.

## Interaction

- A stacked horizontal graph shows each CO's distribution, counts and range legend. Six COs are shown initially; Show all retains access to longer lists.
- Selecting a graph segment filters the student list to that CO and range. Selecting the CO label clears its range restriction.
- Search supports name, roll number and enrollment number. Ten students per page keep the list compact. The graph always describes the whole selected course/component; search/range filters affect only the list.
- Every student shows name, roll and enrollment, with unmatched roster identities labelled. Selecting a score opens the original question-level marks for that CO and assessment component.
- Excel/PDF download all matching students, independent of pagination, using the exact displayed report ID and selection. They include the whole-course distribution separately, selection/method information, and the chosen CO's scores (all CO scores when no CO is selected).

## Backend and privacy

`report_student_co_distribution.py` is a pure presentation of saved evidence. Existing `/reports/consolidated-co/students` accepts `co`, `band` and `component` in addition to search/pagination. New `/students/export` and `/students/pdf` require a pinned report ID and course.

All routes retain institute-admin/college guards and tenant/scope/snapshot/course checks. Each student view/export writes the existing access log before disclosure; audit failure blocks the response. Export limits are 20,000 matching students for Excel and 1,000 for PDF. Text is escaped in HTML and stored literally in spreadsheets. The course dialog pins its snapshot at opening so a background report replacement cannot mix its course totals with a different student generation.

## Verification

17 new backend checks cover score boundaries, missing/invalid percentages, component isolation, comparison counts, stable filtering/pagination, export context/escaping, immutable snapshots, scope/role guards and audit failure. The consolidated-CO and assessment-coverage regressions also pass: 78 backend checks total. Frontend graph/table, existing report and loader suites pass: 21 checks.

Browser verification uses a dedicated fake-Mongo API and synthetic saved reports only. It checks clickable ranges, names/roll numbers, question evidence, component changes, search, pagination, mobile layout, no-evidence states and actual Excel/PDF downloads. No live university data or AI/SMTP services are used. Production build and final browser results are recorded in `D:/LMS github/output/student-co-phase3/verification.json`.

No push, merge or deployment is included. Phase 4 is outside this change.
