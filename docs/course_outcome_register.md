# Course Outcome Register

Institute Admin → Reports → Course Outcome Register (`/admin/reports/course-outcome-register`).

The register reads existing subject CO codes and descriptions. Its optional maintenance panel edits only CO ownership, review dates and metadata; it does not call AI, read answer sheets or recalculate attainment. CO statements continue to be edited through the existing subject editor. The API is limited to institute admins of colleges and validates programme, department and batch ownership and compatibility. Deleted subjects are excluded; courses without exams remain visible.

The always-visible stacked coverage chart shows the proportion of offerings with complete CO records, incomplete records and missing COs. Text labels preserve exact counts, including small segments and empty scopes. Completeness checks are not academic approval or student attainment.

A neighbouring attention list shows up to five missing/incomplete offerings (missing first), with an explicit total and a link to filter the explorer to all attention items. It follows the academic scope, not search/status, so searching cannot hide scope issues.

Programme, department, batch and semester control the academic scope. Search and documentation status affect the explorer and downloads. Active-filter labels remain visible and removable. The explorer groups courses by case-insensitive name within a programme, preserving each offering's original CO statements. Nameless entries remain distinct. The UI requests `grouped=true` and six groups per page; grouping occurs before pagination so a course's matching batches are never split across pages. Groups are navigational, not merged academic records. CO details open in a keyboard-accessible modal panel.

The additive `course_groups` response contains group items and separate group pagination. Existing flat `courses` pagination remains available for compatibility; its total counts matching offerings. `status=attention` selects both incomplete and missing offerings. Downloads continue to include every matching offering, independently of group pagination. Requests are cancelled on scope/account changes and stale rows are hidden. English, Hindi and Bengali labels are provided.

Endpoints:

- `GET /reports/course-outcome-register`: projected catalogue reads; default 25 courses per page, maximum 100.
- `GET /reports/course-outcome-register/export`: all matching outcome rows in Excel, including missing-CO course rows; maximum 20,000 rows.
- `GET /reports/course-outcome-register/pdf`: same filters, maximum 1,000 outcome rows; choose a smaller scope or Excel for larger exports.

Responses are private/no-store. Downloads read current records at request time, not an immutable copy of an earlier page. Excel strings are stored as text; PDF fields are HTML escaped. This lightweight catalogue endpoint operates independently of the optional saved-attainment/export rollout flags. It uses the shared database connection; the existing global reporting wrapper is retained.


## Ownership, metadata, reminders, comparisons and history

The details drawer has four views: COs & details, Manage, Compare and History. Ownership defaults to the existing teaching-faculty assignment, resolved against institute-owned staff. An explicit CO coordinator is independent of teaching allocation. Bloom level, topic and unit are optional and attached only to unique existing CO codes. Dates are stored as ISO calendar dates; future last-review dates and due dates preceding last review are rejected.

Review reminders are on-page indicators, not emails or approval steps. The academic-scope summary counts overdue, due within 30 days (including today), up to date and unscheduled offerings using the Asia/Kolkata calendar date. `review` filters the explorer and exports. Missing review dates remain unscheduled. The Excel export includes a CO maintenance sheet.

`GET /reports/course-outcome-register/courses/{subject_id}` returns institute-owned details, eligible faculty, review state, recent history and up to 100 same-name/programme comparison choices. Hierarchy labels are bulk-loaded. `PUT` to the same path accepts a strict maintenance schema and the current fingerprint token. A compare-and-set update atomically stores new settings and the history entry; stale forms get 409. Foreign courses/staff are rejected. There are no approval fields.

Future CO-list edits through the existing institute subject update endpoint use the same version journal. Each entry stores the before/after COs and settings, actor display name, UTC timestamp and optional change note. The latest 20 entries are retained, with a monotonic total version count. No history is written on reads, unchanged snapshots do not create versions, and legacy change history is not reconstructed. Raw database edits or uninstrumented external writers are outside this journal. Large history entries are rejected before writing to keep the single document bounded.

Batch comparison aligns statements by CO code, retains duplicate entries and labels added/removed/changed/unchanged statements. Grouping by name is navigational and does not assert that two offerings are academically equivalent. Related links reuse the existing CO?PO matrix and CO/PO attainment report with academic context and the exact course ID. The matrix API/export honours `course`; the attainment course list honours the linked ID and can be cleared. This does not add student-wise attainment or duplicate its calculation pipeline.
