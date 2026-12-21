# Phase 2: CO assessment coverage

Open Reports → Consolidated CO → Assessment Coverage, or `/admin/reports/consolidated-co?view=coverage`. Select a course offering and academic scope. The existing attainment view remains separate.

## Evidence and interpretation

- Coverage comes from faculty-saved question-to-CO mark allocations, including assessments whose answer scripts have not been evaluated.
- Exam-level Covered CO declarations, AI drafts, student answers and student grades are not coverage evidence.
- A valid positive allocation establishes recorded coverage. Explicit zero allocations remain visible but do not establish coverage.
- Printed question labels are retained. Optional questions and internal choices are labelled. Offered allocated marks include alternatives and are not the maximum a student can earn or guaranteed student exposure.
- Missing, malformed, duplicate and stale rubrics are shown for review. Missing setup makes uncovered findings provisional. No saved evidence produces unknown coverage, not a fabricated zero percentage.
- Future faculty rubric saves record the current paper fingerprint. A mismatching fingerprint excludes stale evidence. Legacy rubrics without a fingerprint remain visible with unverified provenance; existing data is not migrated or rewritten.
- Mapping completeness is not academic approval or a measure of attainment.

## Implementation

The selected-course API reads course definitions, assessments and saved rubrics without calling student grading or attainment generation. Course ownership, institute, deletion flags and academic scope are checked. Source-revision-bound report snapshots are reused; publication uses a source fence to reject concurrent source changes. Excel and PDF exports use the exact displayed snapshot ID.

The page provides course search and filters, summary counts, a CO bar chart selectable by question count or offered marks, question evidence drilldown, assessment details, and Excel/PDF downloads. Assessment details are collapsed initially and question lists are paginated.

## Verification

- 26 new backend checks cover ownership, saved evidence, missing and invalid mappings, optional questions, paper versions, frozen exports, source races and HTTP contracts.
- The existing consolidated CO suite adds 35 passing checks.
- Frontend coverage, consolidated CO and loader suites: 20 passing checks (27 when including the Phase 1 mapping editor suite).
- Browser verification uses a dedicated fake-database API and confirms the coverage view makes no attainment request, CO drilldown works, optional marks are labelled, missing data stays unknown, and desktop/mobile views render without browser errors. Actual Excel and PDF downloads are verified.
- The frontend production build passes. The browser and download checks also pass against that production build; desktop/mobile screenshots and the rendered PDF were visually inspected.
- The existing paper-version suite has 20 setup errors from an obsolete mock of `gemini.increment_institute_gemini_tokens`; those checks could not execute. No AI or billing code was changed to bypass the fixture.

All verification uses fake data and provider network guards. No real university data, paid AI calls or SMTP sends are involved. No deployment is included.
