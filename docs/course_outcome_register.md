# Course Outcome Register

Institute Admin → Reports → Course Outcome Register (`/admin/reports/course-outcome-register`).

The register reads existing subject CO codes and descriptions. It does not edit the records, call AI, read answer sheets or recalculate attainment. The API is limited to institute admins of colleges and validates programme, department and batch ownership and compatibility. Deleted subjects are excluded; courses without exams remain visible.

Three summary cards count courses in the academic scope, courses with saved CO entries and courses without entries. Programme coverage separates documented, incomplete and missing courses. Documented means every saved entry has a code and statement and codes are unique within the course; it does not mean approved. Malformed legacy entries remain visible as issues. Historical versions and approvals are not fabricated.

Programme, department, batch and semester control the academic scope. Search and documentation status affect the paginated course table and downloads; the cards and chart retain the academic scope totals. Full statements are expandable. Search is literal text, including CO statements. Requests are cancelled on scope/account changes and stale rows are hidden. The existing report frame/theme and English, Hindi and Bengali labels are used.

Endpoints:

- `GET /reports/course-outcome-register`: projected catalogue reads; default 25 courses per page, maximum 100.
- `GET /reports/course-outcome-register/export`: all matching outcome rows in Excel, including missing-CO course rows; maximum 20,000 rows.
- `GET /reports/course-outcome-register/pdf`: same filters, maximum 1,000 outcome rows; choose a smaller scope or Excel for larger exports.

Responses are private/no-store. Downloads read current records at request time, not an immutable copy of an earlier page. Excel strings are stored as text; PDF fields are HTML escaped. This lightweight catalogue endpoint operates independently of the optional saved-attainment/export rollout flags. It uses the shared database connection; the existing global reporting wrapper is retained.
