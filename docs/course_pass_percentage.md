# Course-wise Pass Percentage

Institute Admin → Reports → Course-wise Pass Percentage. College Institute role only. Read-only, no AI generation or paid calls.

Endpoints: `/reports/course-pass-percentage`, `/export`, `/pdf`. Academic filters: programme, department, batch, semester (blank = all). Search/status affect the table and all matching export rows; cards and lowest-12 comparison chart keep the academic scope. PDFs cap at 1,000 matching offerings; catalogue scope is bounded by the existing 20,000 offering export limit. Responses use `no-store`.

The source is saved `academic_transcripts`, not individual assessment scores. Pass percentage is `passed / (passed + failed) * 100`, rounded to one decimal. F/U fail; passing symbols use the existing report grade list and grade-point vocabulary. Unknown/blank grades remain unclassified. No attendance or enrolment denominator is inferred. The existing report benchmark is a comparison threshold, not a student passing mark.

Each saved subject offering remains separate. Transcripts must belong to the institute and the course's batch and semester. Match an explicit course ID first, otherwise a supplied course code, otherwise an exact case/whitespace-normalised name. A supplied invalid ID/code does not fall back to a name. A legacy name/code must identify exactly one offering, including sibling departments even when a department is filtered. Unmatched/ambiguous entries trigger a source-review notice and are excluded. Names are not matched fuzzily.

Each student contributes once per offering. Duplicate transcript documents for a student/batch/semester or duplicate matching subject entries are conflicts and excluded; no latest record is guessed. Stale records are excluded. These exclusions never count as failures. Missing student identifiers are unusable. Missing course results never produce a zero rate.

Fewer than 10 classified students: every student-derived course count and rate is suppressed consistently in JSON, charts, Excel and PDF, following the existing reporting privacy threshold. Course-level coverage counts remain visible. No student names, roll numbers, raw transcript records or per-student results are returned. Overall student totals are deliberately not published alongside suppressed course rows. A genuine 0% from a sufficiently large group remains numeric. Groups of 10–39 carry a limited-sample flag.

Excel includes all matching offerings and report methodology/scope. PDF includes matching offerings, academic context, counts, rate and source-review state. Formula-like strings are stored as literal Excel strings; HTML is escaped. This is a working report, not an issued evidence pack.

Verification covers source isolation, real zero/missing distinction, privacy across outputs, duplicate/stale/unknown handling, unique joins and cross-batch ambiguity, role guard, filters/pagination and safe exports. UI supports English, Hindi and Bengali. Report reads do not mutate production source data. Existing unrelated reporting calculations are unchanged.
