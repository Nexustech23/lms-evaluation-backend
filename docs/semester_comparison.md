# Semester-wise Academic Performance

Implemented 11 December 2026. Location: Institute Admin > Reports > Result Analysis > Semester comparison. URL: `/admin/reports/result-analysis?view=semesters`. This is a view inside Result Analysis, not another duplicated report catalogue card.

## Six approved phases

1. Read-only DU data audit and readiness checks.
2. Student identity, completeness, denominator and semester calculation rules; scoped snapshot API.
3. Compact dashboard design with separate pass-rate and SGPA scales, grade mix and coverage.
4. Dashboard implementation with batch/range/group selection and explicit missing-data gaps.
5. Audited student lists, name/roll history, subject evidence and pinned Excel/PDF.
6. Offline regressions, production build, browser workflow and visual export review.

## Data audit

The live DU audit reads source records directly without reserving or publishing a snapshot. Evidence is saved locally in `output/semester-comparison/du-read-only-audit.json`, without names or roll numbers.

DU currently has 111 batch-roster profiles and 427 transcript documents. Semesters 1-6 each have 60 complete valid results. Semester 5 also has 47 records requiring enrolment review, rather than duplicate records. Semester 7 has 20 results; Semester 8 has none. The all-available comparison gives S1-S6 pass rates of 96.67% and S7 of 95%, with their own denominators; these are synthetic demonstration results, not verified institutional outcomes. The same-student intersection has 19 students. The report makes no source corrections, fabricated results or silent denominator adjustments.

## Calculation and identity

- Select one active, institute-owned batch. A single available batch can be selected automatically. Multiple batches require explicit selection; never mix batch semesters in one line.
- Student aliases are unambiguous profile ID, user ID, enrollment or roll among the selected roster. Canonical identity is resolved before duplicate detection. Ambiguous/unresolved students are excluded and counted in source review. Current roster coverage is explicitly not historical intake.
- Expected courses are saved enrolments in credit-bearing offerings from the same batch/programme/semester. A curriculum containing alternative electives is not assumed to be each student's compulsory course list. Explicit zero-credit courses are outside the pass denominator; missing/invalid course credits require review.
- Exactly one non-stale transcript, one recognized result for every enrolled credit course and no ambiguous/unmatched credit-course entry is needed for a complete result. Duplicate transcripts are excluded even if identical. No record is automatically merged, deleted or selected by newest date.
- Pass percentage is students passing all enrolled credit courses / students with complete valid semester results x 100. Recognized grades use the existing course-pass report vocabulary; F/U are failed. Unknown grades, missing results and review records are never failures or zero scores.
- Average SGPA uses finite saved `sgpa` in 0-10, or legacy `tgpa` when SGPA is absent. CGPA is never substituted. Complete grade results can remain usable for pass percentage when SGPA is missing, while SGPA mean has a separate denominator.
- Grade distribution counts credit-course grades from complete student semesters, not students.
- Comparison can use all complete results per semester, or the common complete-result students across semesters with some complete results in the chosen range. Its SGPA trend uses a further fixed subset with a valid GPA in every compared semester. Entirely empty semesters remain gaps. Both common subset counts and the semester list are explicit. A subset trend is not a claim of cohort-wide or causal improvement.
- Academic aggregate counts, grades and rates are suppressed under 10 students; valid SGPA also needs 10 values. Zero from a valid publishable group stays zero. Named admin evidence is a separate access-logged disclosure.
- Historical failed subjects are not asserted to be outstanding backlogs; this view does not infer clearance or graduate status.

## API and storage

- GET `/reports/semester-comparison`: programme/department/batch; optional start/end/basis; explicit refresh.
- GET `/reports/semester-comparison/students`: pinned report ID, exact scope, semester, search/status and pagination.
- GET `/reports/semester-comparison/student/{student_id}`: pinned full semester history.
- GET `/reports/semester-comparison/{export|pdf}`: pinned displayed range/group. Excel optionally includes named history and subject evidence; PDF and default Excel are aggregate only. Named Excel includes all current-roster students in the selected range, regardless of table search or comparison group.

College Institute Admin and tenant/scope checks are enforced server-side. Anonymous overview JSON has no student names. Named access and named Excel fail closed if audit insertion fails. Strings in spreadsheets are literal and HTML is escaped.

The report has its own durable `semester-comparison` snapshot kind. Existing source revisions invalidate cached snapshots; a transactional publication fence prevents a stale build replacing the prior completed report. Exports and named reads pin the original names and results. Normal wrapper-based mutations maintain revisions; after any direct database edits an explicit refresh is needed. Bounded cold builds run directly for one batch; no Redis or report worker is required. The existing reporting database wrapper is retained, and the separately diagnosed Continuous Assessment worker/Redis issue is not changed by this work.

Limits: 2,000 course offerings, 5,000 programme profiles, 20,000 transcripts, 100,000 enrolments, 200,000 subject evidence entries and 20 semesters. Excess size is rejected without silent truncation. Publication uses the existing transaction-capable MongoDB deployment. Official transcript, grade, enrollment and student records are never written by this feature.

## Verification

18 new backend checks cover exact pass/GPA math, missing vs real zero, stale and duplicate exclusion, identity aliases, incomplete/ambiguous subjects, missing enrolments, invalid source shapes, zero-credit courses, legacy GPA, multiple-batch selection, fixed same-student grade/GPA denominators, source races, immutable snapshots, tenant/role isolation, audited named reads and escaped exports. Relevant existing result-analysis/course-pass/outbox regressions bring the total to **84 passing checks**. Four new chart/client checks plus loading/overview/login regressions give **32 passing frontend checks**.

The final production build passes compilation and all 130 static-page generation checks. Production browser verification passes using real HTTP handlers with an isolated fake database. It checks charts and gaps, programme/department/batch and semester-range filters, explicit refresh, no automatic named disclosure, duplicate-result review, full student history, common-group comparison, actual Excel/PDF downloads and mobile width. There are no browser errors. Desktop cards, grade/coverage sections, student history and mobile screenshots were inspected; the one-page landscape PDF was rendered and inspected. Build/browser artifacts are under `output/semester-comparison`, including `browser-verification.json`.

Source reads on live DU were verified separately by the read-only audit. Live MongoDB snapshot publication/transaction and deployment smoke checks remain pending; no production write was performed to obtain a passing verification result.

No paid AI/API call, SMTP send, production source-data mutation, push, merge or deployment is included.
