# Consolidated CO Attainment

Institute Admin → Reports → Consolidated CO Attainment (`/admin/reports/consolidated-co`). This is the eighth implemented report from the thirteen-report list. It combines internal/external assessment attainment; it does not duplicate CO definitions, CO–PO mapping, PO/PSO or direct/indirect reports.

## Calculation contract

- Sources: owned, non-deleted course offerings; their exams and eligible answer sheets; saved programme level bands, comparison percentage and explicit CO target; course CO definitions; owned roster/enrolment records. Programme target takes precedence over a course override, matching existing CO Excel precedence. There is no implicit 1.8 target in this report.
- Explicit `assessment_component` (internal/external/indirect) wins. Existing CT/CA, quiz/MCQ, assignment/laboratory, MOOCs and MSA/mid-term type aliases classify as internal; ESA/end-term aliases classify as external; CES/course-exit surveys are excluded. Matching uses token boundaries; unknown types require configuration, never a folder-name guess.
- Positive-weight assessment categories use `co_excel.build_category_sheet`: marks pool within a category, eligible students meeting the saved comparison threshold become a cohort achievement percentage, and the saved bands determine the category level. The existing engine's lowest-band fallback remains unchanged. No global grading or attainment engine was changed.
- Consolidated level = Σ(category level × category weight / 100), rounded once to three decimals. A category's weight is the sum of its included exam weights. Internal/external component levels divide their weighted contribution by their component weight; contributions remain on the full 100% basis. Only an explicit valid 100% included basis is accepted. Internal-only or external-only schemes are valid at 100%; the absent component is unavailable, not zero.
- Survey weight is not silently redistributed. A saved 80% direct + 20% survey scheme needs an explicitly configured 100% internal/external basis before this separate report is official.
- No CO level is published when configuration/marks are invalid, a positive-weight exam has no usable answers, a review is pending, a student has duplicate exam answers, question/CO entries repeat, per-exam question denominators disagree, or category rosters differ. An unassessed CO remains null. A legitimate zero remains zero. Absent/malpractice and deleted answers are excluded.
- Stable answer identities align renamed sheets. Enrolment/roll matching uses the existing IdentityIndex, limited to owned course/programme/batch roster context. Unmatched identities are visibly flagged; no guessed roll number is added.
- Student CO percentages reuse `student_co_percents`, with weighted per-exam percentages over assessments applicable to that CO. Missing required evidence remains null. These percentages are intentionally distinct from category-pooled cohort levels; no PO percentage is fabricated from them here.

## Saved reports and privacy

The existing dedicated report queue (`arq:reports`, `app.report_worker.WorkerSettings`) handles kind `consolidated-co`. It is explicitly registered independently of the older generic REPORT_VIEWS feature flag. Existing lease ownership, retries, recovery, source-revision fencing and transactional publication apply. Builds bulk-read source collections, process at most four course workbooks concurrently and cap answer inputs at 200,000; excess returns an error rather than truncating. Initial responses expose catalogue filters and progress. MongoDB and Redis/report worker must be available for real builds; no AI worker or model call is involved.

Course/department/search/status/page filtering reads the completed immutable snapshot. A changed source revision queues replacement work while retaining the last completed snapshot. Explicit recalculate retries a failed build. Stale snapshots are labelled. Source changes during a build cannot publish an inconsistent generation.

Private student/question evidence is stored inside the tenant-bound, chunked snapshot, never returned by overview, course-list, or public download endpoints. The dedicated paginated student endpoint verifies snapshot ownership/scope/course and writes the existing access audit **before disclosure**. Audit failure closes access. Frozen student evidence stays aligned to frozen course totals even after live marks change. All responses use no-store. There is no named student export in this release; Excel/PDF are course-level reports.

## API

- GET `/reports/consolidated-co`: ready/preparing/updating/failed envelope, saved report ID, progress, filters and safe public page. Scope: programme/batch/semester; display filters: department/course/search/status. Course explorer is eight rows per frontend page; charts summarize the academic scope (not text/status list filters).
- POST `/reports/consolidated-co/rebuild`: queues/coalesces a new report-only build for the academic scope.
- GET `/reports/consolidated-co/students?report_id=…&course=…`: audited name, roll, enrollment, student CO heatmap values and question evidence, ten rows per page; search/pagination do not recompute marks.
- GET `/reports/consolidated-co/export?report_id=…`: all matching CO rows, component levels/contributions, exam coverage, category calculations, issues and snapshot/method metadata. Spreadsheet strings are literal.
- GET `/reports/consolidated-co/pdf?report_id=…`: all matching course/CO results with component contributions, targets, assessment weights and configuration issues. Landscape PDF capped at 1,000 offerings; repeated table headers retain course context. Larger scopes use Excel.

## Verification, 4 December 2026

Offline tests cover Excel parity, zeros vs missing data, internal/external-only schemes, survey exclusion, invalid weights/targets/bands, review guards, marks schemas, duplicate/renamed identities, source ownership, durable kind separation, immutable evidence, audited disclosure and export parity. Browser QA covers the actual frontend/production routers with labelled synthetic data in an isolated in-memory database: desktop/mobile, course bars, student heatmap, question evidence, filters and downloads. The normal app/AI workers were not started. Production data was not modified.

Live DU validation could not run: the remote MongoDB read timed out. Real queue recovery, tenant data completeness and production performance must be checked when MongoDB/Redis are reachable. No millisecond latency claim is made from synthetic QA. Screenshots and build/export check artifacts: `D:/LMS github/output/consolidated-co-20261204/`.
