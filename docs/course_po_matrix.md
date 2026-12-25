# Course PO Mapping Matrix

Institute Admin → Reports → Course–PO Mapping Matrix (`/admin/reports/course-po-matrix`).

This read-only report consolidates saved subject CO–PO mappings. No AI, grading, attainment calculation or source-data mutation is involved. College institute-admin access and programme/department/batch ownership are inherited from the Course Outcome Register catalogue loader. Deleted courses and foreign records are excluded. Courses without exams remain visible.

Each course/PO cell is the arithmetic mean of explicitly recorded valid weights for its registered CO entries. Zero is a valid explicit no-correlation value. Missing pairs and invalid weights are excluded from the mean and flagged; they are never imputed as zero. The cell exposes recorded/registered CO counts and a CO-level source breakdown. This is a descriptive mean, not an institution-approved mapping methodology or attainment result.

Matrices are grouped by programme, preserving different meanings of equally numbered POs. PSO columns are excluded. Undefined PO columns are retained and flagged. Orphan CO rows do not enter the mean. Duplicate code identities, malformed matrices, missing definitions and incomplete pairs are review issues. Unknown columns found in another course do not invalidate otherwise complete mappings.

Summary/chart totals cover the academic scope. Search/status filter the paginated table and every matching course in downloads. A saved matrix may still need review. Excel contains programme-specific matrix and CO-source sheets; PDF includes means with recorded/registered counts. Missing cells stay blank in Excel. Text is formula-neutralised and HTML escaped. Exports read current source data, not an immutable earlier page.

API: `GET /reports/course-po-matrix`, `/export`, `/pdf`. The catalogue loader limits very large outcome scopes; PDF also limits 300 courses and 18 PO columns per programme. Responses use no-store. Existing snapshot flags, global database wrapper and source records are unchanged.
