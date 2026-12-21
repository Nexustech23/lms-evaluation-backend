# Phase 5 student project and dissertation pipeline

The source requirement is **Student Project and Dissertation Performance Report — project allocation, evaluation, individual and team performance**. This phase adds the source records and assessment editor needed to produce that report, rather than filling report cards with assumed data.

## Application entry points

- Institute Admin: Reports → Student Project and Dissertation Performance (`/admin/reports/student-projects`).
- Faculty: Projects & Dissertations (`/faculty/projects`). Faculty can manage only their assigned course offerings. Selecting a different guide does not give that guide access to another faculty member's course.

Select a course/batch offering, allocate an individual or team, choose an active institute guide, and save the project or dissertation. Optional dates, team name and a record note are retained. Only active students enrolled in the selected course/programme/batch are offered for allocation. Rubrics can be added after allocation.

The editor has three steps: Allocation, Rubric and Individual marks. Milestones have explicit weights totalling 100%; each criterion has a positive maximum and one registered course CO. Marks are entered separately for every student and criterion. Blank is not assessed; zero is a genuine recorded mark. There is no automatic shared team mark, default target, score bonus or rescaling when a maximum changes. Removing an allocated member or rubric criterion removes its associated marks on save, as explained in the editor.

## Results and reporting

- Student milestone percentage = sum obtained criterion marks / sum criterion maxima × 100.
- Student project percentage = sum(milestone percentage × milestone weight / 100). A missing required mark keeps the overall percentage unknown.
- Student project CO percentage uses the corresponding criterion marks within each milestone and weights only the milestones planned to assess that CO. Missing required CO evidence remains unknown; a course CO not mapped in the project also remains unknown.
- Team mean includes only fully evaluated members and always displays evaluated/allocated coverage. It is not copied back as each student's score.
- Allocation-only, assessment-in-progress and fully evaluated statuses are derived from actual record completeness. There is no approval workflow in this change.

The report has course selection, project/team/guide search, type/status filters, team comparison bars, paginated project list, individual name/roll/enrollment drilldown, milestone evidence and CO result bars. Longer member lists are expandable. Excel includes all matching project, individual, rubric and mark rows regardless of UI pagination. PDF contains matching project/team and individual CO results. Both pin the exact displayed snapshot.

Project assessment is a separate source of results. It does not automatically create examination answer sheets, change transcript grades, or add another contribution to institutional PO/PSO attainment. Existing CO–PO mapping and official exam calculations remain separate; this avoids counting an assessment twice. No AI service or paid call is used.

## Persistence, access and consistency

`studentProjects` stores allocation, rubric, individual marks, frozen outcome definitions, revision, creator/updater and timestamps. A unique institute/course/client allocation key supports safe create retries. Reusing that key with different data is rejected instead of creating a duplicate. Updates require the current project revision and allocation-context token. Server validation checks membership, guide ownership, CO references, unique milestone/criterion/mark identities, score limits and dates.

Writes use MongoDB transactions and a course-write guard that conflicts with concurrent reassignment, deletion or CO edits. A project-local source revision changes atomically with the record. Update audit writes participate in the transaction; an audit failure rolls back the allocation, marks and revision. Named context/detail/report disclosure and exports also fail closed if their access log cannot be written.

Reports use a distinct tenant/course-bound `student-projects` snapshot kind in the existing durable chunked store. Project revisions and the allocation-context fingerprint invalidate that report; the existing global source fence also protects academic metadata changes. Source changes during publication preserve the previous completed generation. Explicit old report IDs retain their original names and marks. Canonical course IDs share one generation.

The new `project_write_revision` course lock is bookkeeping, excluded from general report invalidation. Project edits invalidate the project snapshot through their own source revision instead of making every unrelated exam report stale. The database wrapper remains in place.

API routes:

- GET `/student-projects/courses`, `/student-projects/context?subject_id=…`.
- POST `/student-projects/{subject_id}`; GET/PUT `/student-projects/{subject_id}/{project_id}`.
- GET `/reports/student-projects?subject_id=…` and `/reports/student-projects/detail/{project_id}?subject_id=…&report_id=…`.
- GET `/reports/student-projects/{export|pdf}?subject_id=…&report_id=…` with the displayed search/type/status selection.

Limits: 30 members, 20 milestones, 20 criteria per milestone, 10,000 explicit mark cells and 500 KB per project; 200 projects and 30,000 mark cells per course report. Large exports are rejected rather than truncated. New collection indexes are created by normal backend startup. Transactions require the existing MongoDB transaction-capable deployment.

## Verification and delivery status

26 new backend checks cover allocation/save/reload, exact weighted results, partial team coverage, zero vs missing marks, idempotent creation, invalid/foreign references, stale edits, deleted access, frozen exports, source races, formula/HTML escaping, actual HTTP contracts, the reporting database wrapper and audit rollback. With the relevant earlier report regressions, 128 checks pass; the separate 27-check report-outbox suite also passes (**155 backend checks total**).

Four new frontend checks cover charts, names/rolls, missing vs zero results, removal of orphaned draft marks, page/editor/sidebar compilation, abort handling and snapshot-pinned downloads. Relevant report/dashboard regressions give **42 passing frontend checks**. The frontend production build passes.

Production-build browser verification uses an isolated fake database and actual project HTTP handlers. It exercises form allocation, rubric creation, saving zero and nonzero individual marks, reload/update, clearing a mark back to unknown, individual CO graphs, actual Excel/PDF downloads, mobile width and assigned-faculty editing. Desktop/mobile screenshots and the rendered PDF were visually inspected. Artifacts: `D:/LMS github/output/student-projects-phase5/`.

No real university data was mutated. No paid AI/SMTP calls, push, merge or deployment were performed. Live MongoDB/replica-set and real-user verification remain deployment checks. Phase 6 has not been started.
