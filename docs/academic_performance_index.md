# Academic Performance Index

Route: `/admin/reports/academic-performance-index`. Available to college Institute Admin accounts.
DU preview: append `?mode=demo&end_year=2027`. Institutional evidence is the default.

## Calculation and evidence

For each selected completion-year cohort, API = X × Y / Z. X is the mean saved final CGPA (0–10) or explicitly saved final percentage (0–100) of successful appeared students. Y is the successful count; Z is the appeared count. No CGPA-to-percentage conversion is inferred. The final semester transcript supplies the cumulative metric; semester SGPA is not substituted.

Annual API uses the full-precision mean and rounds once to two decimals with ROUND_HALF_UP. The three-year API averages the three rounded annual indices, then rounds two decimals. The supplied example gives 7.03, 6.77, 6.53 and average 6.78. All three consecutive years must be ready and share mode/basis/scale. Missing years and zero denominators are unavailable, never zero. Small nonzero groups under ten suppress aggregate figures.

Demo mode requires all source results explicitly marked synthetic. It assumes the current roster appeared and defines success as complete passing results in every programme semester. Future completion years are projections. This is not graduation certification.

Institutional mode needs an explicit dated appeared/outcome roster with a reference. The editor starts with no assumed attendance or success. Every current student must have one row; final outcomes require attendance; historical failed grades require explicit clearance confirmation for a successful outcome. All semester results/enrolments must still be complete and valid. Synthetic results cannot publish institutional API. Old failed records are not automatically interpreted as current backlogs or automatically cleared. No source grades, CGPAs, marks or attendance are modified by this report.

## Data flow and durability

The report reads tenant-bound programme/batch metadata, active student roster, student-course enrolments and academic transcripts. Missing completion years, ambiguous cohorts, unmatched identities, duplicate/stale/incomplete results or absent successful-student final metrics block the affected year's API. Multiple batches in one year require explicit selection; up to one cohort per year.

Institutional input is stored in `academicPerformanceEvidence`, keyed by batch and institute. Each revision stores appeared/outcome/clearance per student, grading basis, verification date, reference, actor and timestamp. Prior revisions are archived in `academicPerformanceEvidenceHistory`. Saving uses an exact roster/context token, revision CAS and a transaction fencing the report source revision. Batch evidence revision, write receipt, audit log and report invalidation are committed together. The existing application database wrapper stays intact.

Report snapshots use the existing durable `report_heads`, `report_manifests` and `report_rows` store, with tenant/scope-bound IDs, immutable generations and source-revision fencing. Warm requests reuse completed snapshots; a failed or stale build cannot replace the last published one. Computation runs off the event loop. No AI or external paid services are used.

Aggregate responses contain no student names. The student explorer and evidence editor log access before returning names. Named Excel also logs the exact snapshot and student filters; a failed audit blocks disclosure. Student rows include name, roll/enrollment, inclusion explanation, saved final metric and semester history. Exports pin the displayed snapshot; export is rejected after a source revision change until the user refreshes. Aggregate charts describe the full selected three-year scope; student search/year/status affect the explorer and optional named Excel sheet only.

## Verification and limitations

Focused tests cover the reference formula, rounding, scale separation, zero/small denominators, invalid metrics, missing years, stale/duplicate/incomplete inputs, exact evidence roster, future years, explicit failure clearance, source revision changes, publication fencing, tenant isolation, named access logging, CAS evidence writes and filtered/formula-safe Excel. Browser checks use an isolated API process with real DU academic sources guarded against writes; institutional editing is tested only against an isolated synthetic QA database.

DU has three synthetic sixty-student cohorts (2021–2025, 2022–2026, 2023–2027). The last cohort is projected as of 13 December 2026. Institutional appeared/outcome evidence is deliberately not invented. Final percentage is unavailable in DU; percentage mode correctly withholds API. Actual institutional eligibility definitions and final results must be confirmed before publishing an official report.
