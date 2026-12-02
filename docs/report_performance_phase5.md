# Report performance: phase 5

Date: 1 December 2026.

Status: implementation added behind a disabled rollout flag. No Phase 5 tests, benchmarks, builds or server calls were run, following the user's request to continue implementation while testing is paused.

## Reusable course calculations

`app/services/report_facts.py` adds content-addressed course facts. A fact is keyed by institution, course, input hash, schema and calculation rules. The saved row contains derived course CO/PO results, not raw answer text. Identical inputs reuse a saved row; changed inputs produce a different key. Deleted courses simply disappear from the new scope's input list.

The existing `subject_attainment` calculator and its Excel-compatible helpers remain the calculator. Their read operations receive a small in-memory view of bulk-loaded inputs. The work changes input delivery and reuse; it does not introduce a new scoring formula or change weighted roll-up rules.

Transient `calculation_error` rows are not cached. Valid missing-data/review statuses can be reused only while their input hash still matches. A saved result checksum is checked before reusing a course fact. The phase 4 source fence continues to protect final report publication, including when a build reuses facts from an earlier generation.

## Bulk loading

- Read programme calculation targets once for the distinct programme identities in the build.
- Read exams for a bounded batch of courses together.
- Fetch their answers together across the existing primary and legacy answer-link fields.
- Preserve the existing helpers' ObjectId/string fallback and review/attendance behavior.
- Read matching course fact keys together and calculate only cache misses, with bounded concurrency.
- Use a metadata-only transcript projection for attainment scope/filter preparation, and push programme/batch restrictions into the source query for this optimized path.

The report still reads inputs to determine whether a fact matches. This is content-based incremental calculation, not yet an event-indexed dependency graph that avoids all unchanged input reads.

## Student fact support

A private, institution-bound transcript fact primitive is included for the result/risk report migration in phase 6. It preserves published result values and stale flags rather than recalculating grades. It does not add a public named-student endpoint and is not materialized by the attainment worker when unused.

## Rollout flag

`REPORT_COURSE_FACTS_ENABLED` defaults to `False`. The existing worker calculation path stays selected until this optimization is explicitly enabled after verification. With the flag enabled, the dedicated worker prepares fact indexes and indexes for the legacy answer lookup fields. No environment file was changed and no indexes were created during this paused-testing implementation step.

Before enabling it, check mathematical parity against existing outputs, mixed legacy answer links, course moves, attendance/review states, simultaneous source changes, cancellation, cache-key stability, tenant isolation, input sizes and query execution plans. Measure first-build and repeat-build behavior separately.

No speed percentage or latency improvement has been measured for this phase. The broader read models and report-page migration remain phase 6; export jobs remain phase 7; staged validation and rollout remain phase 8.
