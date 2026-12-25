# Curriculum Structure Report

Institute Admin -> Reports -> Curriculum Structure (`/admin/reports/curriculum-structure`). Read-only, college institute admins only. No grades, student records, answer sheets or AI calls are needed.

The report reuses the existing curriculum-credit catalogue's institute ownership/compatibility validation and bounded reads. Source subjects are projected for `curriculum_category`, `course_type` and `delivery_mode`; both legacy/current deletion flags are excluded. Each record ID is one offering. Different programme, department and batch IDs remain separate even if their display labels match.

Explicit curriculum_category takes precedence over course_type. Only unambiguous, documented labels are normalised into programme core, elective, open elective, project, internship and dissertation. Unknown text is Other recorded category and needs review. Empty/invalid values are Not classified. Theory/lab/practical labels in course_type describe delivery, not curriculum category. Course names do not establish category. Raw saved classifications and their source remain visible in details and exports. This report does not create category data or assert degree requirements.

Visible graphs show semester-wise stacked counts and category counts for the academic scope (programme, department, batch, semester). Summary cards count offerings, represented valid semesters and offerings needing classification. Missing/invalid semesters remain a separate visible group. Search, category and issue filters narrow the explorer and matching downloads; they do not silently change scope charts. Bar/segment clicks update URL filters. Active filters are removable.

The explorer paginates programme/department/batch groups (four per page) and nests semester accordions. A group's semesters/courses stay together across pagination. Course details use a native modal, with Escape/close support, context credits (zero preserved), source classification, delivery and links to existing Credit Distribution and CO Register views. No credit analysis, approval workflow, student attainment or version-history pipeline is duplicated.

Endpoints:
- GET /reports/curriculum-structure: scope filters plus search, category, issue, page and page_size (1-20).
- GET /reports/curriculum-structure/export: all matching offerings across every group/page; workbook contains course details, scope/matching summaries, category counts, semester composition and report info.
- GET /reports/curriculum-structure/pdf: scope graphs and every matching semester/course group; capped at 1,000 matching offerings. Larger scopes can use Excel. Underlying catalogue is capped at 20,000 offerings and returns a scoped error rather than silently truncating.

Exports escape HTML/store spreadsheet strings literally. Responses are no-store. Downloads read current saved records, not an immutable snapshot of a previous screen. English, Hindi and Bengali labels are provided. No source-data migration is required. Records lacking classifications stay visibly unclassified until valid category data is added through the institution's data-management workflow.
