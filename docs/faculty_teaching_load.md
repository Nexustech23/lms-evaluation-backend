# Faculty Teaching Load

Institute Admin → Reports → Faculty Teaching Load (`/admin/reports/faculty-teaching-load`).

This is a read-only allocation report: course offerings, credits and recorded teaching periods. There is no AI call, source-data mutation, credit-to-hours conversion, FTE/weekly workload inference, delivered-hours calculation or overload judgement. All-batch totals are sums of saved allocations, including historical records; select an academic scope before interpreting them.

College institute-admin access and programme/department/batch compatibility use the existing credit catalogue loader. Faculty selection must belong to the institute's non-deleted roster. Canonical faculty-record IDs and unique legacy user-ID aliases resolve only inside that roster. Ambiguous, invalid, foreign and dangling links stay unresolved, without foreign names or raw reference IDs. Missing links stay unassigned. Inactive profiles remain visible for saved allocations. Missing names are not replaced with invented names; employee codes can identify the profile.

Numeric aggregation follows the credit report: finite non-negative recorded values only, Decimal sums, zero preserved, missing/invalid excluded. Unassigned/unresolved periods never contribute to faculty load totals. Missing or wrong-institute user metadata does not disclose a name. Credential/contact fields are not read.

Cards and charts use the academic scope. Faculty, search and allocation status filter the faculty summary, paginated course list and downloads. Only faculty with resolved matching course allocations are listed; absent assignments are not labelled underload. Allocation gaps remain visible in the course list. Excel/PDF preserve matching filters and label scope versus matching totals. Text is formula-neutralised and HTML escaped. Exports read current records.

API: `GET /reports/faculty-teaching-load`, `/export`, `/pdf`. Course pagination defaults to 25, maximum 100. The existing credit catalogue loader caps large export scopes; PDF also caps combined course/faculty rows at 1,000. Responses use no-store. Existing source records, global database wrapper and report snapshot flags are unchanged.
