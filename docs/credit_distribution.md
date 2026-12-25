# Curriculum Credit Distribution

Institute Admin → Reports → Curriculum Credit Distribution (`/admin/reports/credit-distribution`).

This read-only college institute-admin report uses projected programme, department, batch and subject metadata. It does not read marks, call AI, edit data or derive degree completion requirements. Ownership and cross-filter compatibility are checked. Deleted subjects are excluded; courses without exams remain included.

Each saved course offering is counted once by record ID. Repeated subject codes in different offerings/batches remain separate. The comparison groups by programme AND batch, never silently combining cohorts. All-batch semester totals explicitly sum selected offerings and are not an approved curriculum's required credit total.

Finite, non-negative numeric values are summed with Decimal arithmetic. Explicit zeroes are included and separately counted; they are not automatically review errors. Missing values and invalid values (including negative, boolean, non-finite and non-empty text) are excluded and counted. No usable values produces unavailable, not zero. Core/elective/project classification and contact hours are not inferred.

Cards, semester charts and programme–batch charts reflect academic filters. Search/status filter the paginated course table and its matching totals. Excel/PDF separately label full academic-scope totals and filtered matching totals. Excel contains every matching row, semester totals, programme–batch totals and report notes. Unknown/invalid credits remain blank numeric cells with their saved value available for review. Text is formula-neutralised and HTML escaped. Exports read current records.

Endpoints: `GET /reports/credit-distribution`, `/export` and `/pdf`. Responses use no-store. Defaults: 25 rows/page, maximum 100; Excel limited to 20,000 matching rows, PDF to 1,000 combined detail/summary rows. Existing report snapshot flags and the global database wrapper are unchanged.
