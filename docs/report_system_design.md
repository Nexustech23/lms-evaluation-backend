# Report system design for fast dashboards

Status: proposed architecture. Date: 30 November 2026.

Implementation progress: [phase 1 performance baseline and stream delivery](report_performance_phase1.md), [phase 2 durable attainment snapshots](report_performance_phase2.md) and [phase 3 dedicated report worker](report_performance_phase3.md) are implemented locally. Later phases add automatic invalidation, incremental calculations and migration of the remaining report families; their implementation status is recorded below.

1 December update: [phase 4 automatic-update implementation](report_performance_phase4.md) has incomplete live verification. [Phase 5 reusable calculation implementation](report_performance_phase5.md), [Phase 6 shared saved views](report_performance_phase6.md) and [Phase 7 background snapshot exports](report_performance_phase7.md) are added behind disabled rollout flags. [Phase 8 offline verification](report_performance_phase8.md) is authorized and records tests, browser/PDF checks and the staged rollout gates. The server remains stopped, so live acceptance is deferred. The full frontend production build is blocked by a missing local editor dependency; this implementation is not signed off for deployment.

The Reports section should read published results when a page opens. Background workers should calculate those results after the underlying data changes. The target is a fast, predictable read path for all report pages, with explicit freshness and coverage information. A fresh calculation of an entire institution remains background work.

2 December update: [Targeted live checks](report_live_verification_2026_12_02.md) passed against real MongoDB and isolated report/export workers. The frontend production build passed with isolated copies of the declared dependencies. Saved-read samples were about 1.4 seconds at 10 concurrent readers from this local-to-remote setup; production latency targets, configured application Redis availability and general rollout are not yet signed off.

This design uses the existing Next.js frontend, FastAPI backend, MongoDB, Redis and ARQ. It introduces a worker dedicated to deterministic report calculations. It does not call grading, OCR or question-generation models.

## Current bottlenecks

| Current behavior | Consequence |
| --- | --- |
| Several report builders call `load_scope`, which fetches broad institution data before applying some filters in Python | Small filtered reports can still load many unrelated documents |
| `subject_attainment` fetches exams, answers and programme targets for each course | Many sequential remote database round trips |
| CO calculations construct temporary openpyxl workbooks | Report reads pay formatting and workbook-construction costs |
| Committee scorecard builds overview and attainment again | Visiting another report repeats expensive work |
| Attainment results exist only in Redis for 15 minutes | Cache expiry can turn an ordinary visit into a full rebuild |
| Refresh requests force a new calculation | Multiple visitors can duplicate work |
| The installed gzip middleware buffers event-stream chunks | A calculation can run while the UI receives no progress |
| Administrator-to-institute resolution makes repeated database reads before cache access | A Redis hit alone does not make the request fast |

The project already has useful foundations: result-source revisions and transactions in `app/services/result_revision.py`, an ARQ abstraction in `app/core/queue.py`, Redis account-state caching, and immutable issued report packs. The design extends these instead of replacing them.

## Architecture

```mermaid
flowchart TD
    UI[Reports UI] --> API[Authorized report read API]
    API --> Cache[Redis cache of published results]
    Cache -->|miss| Models[MongoDB published report models]
    Models --> Cache
    Cache --> UI
    Changes[Marks, reviews, transcripts, rules and hierarchy changes] --> Commit[Source transaction and revision update]
    Commit --> Outbox[Durable report outbox in MongoDB]
    Outbox --> Dispatch[Outbox dispatcher]
    Dispatch --> Queue[Dedicated reports queue]
    Queue --> Worker[Deterministic report worker]
    Worker --> Facts[Course and student result facts]
    Facts --> Candidate[Candidate report generation]
    Candidate --> Fence[Validate source revisions and completeness]
    Fence --> Publish[Publish manifest with atomic pointer update]
    Publish --> Models
    Publish --> Cache
    UI --> Exports[Export request for a published manifest]
    Exports --> ExportQueue[Report export worker]
    ExportQueue --> Files[PDF and Excel artifacts keyed by manifest]
```

MongoDB owns source records and durable published report results. Redis accelerates reads and carries jobs; losing a Redis cache entry must not erase the last completed report. The reporting worker runs separately from the API process, so closing a tab or restarting the API does not discard a report build.

## Separate report families

| Report | Read model and update policy |
| --- | --- |
| Overview | Published semester and cohort summaries, with counts, grade distributions and coverage |
| Result analysis | Published student-course result facts and subject/programme aggregates |
| Backlog and at-risk | Indexed student history and latest CGPA, plus roster links; preserve the distinction between historical failures and confirmed pending backlogs |
| CO and PO attainment | Versioned course attainment facts and programme/batch roll-ups |
| Data check | Readiness facts and exception counts, with indexed lists of affected records |
| Evaluation board | Separate operational status model updated frequently; it does not wait for academic attainment calculations |
| Committee scorecard | Compose published overview and attainment dependencies; do not recalculate either during the request |
| Evidence packs and weekly summaries | Reference published manifests; issued packs retain their existing immutable versions and hashes |

Related academic reports should identify the same published generation and their dependency revisions. Operational board counts have their own freshness timestamp. A newly changed answer sheet and an older published transcript must not silently be presented as equally current.

## Fast page opening

1. Validate the session, role and institution.
2. Normalize the requested scope: report type, programme, batch, semester mode and explicit semester number.
3. Read the small report head from Redis. On a miss, read the indexed MongoDB head and repopulate Redis.
4. Return summary cards, chart series, coverage and generation metadata.
5. Fetch course or student rows through a paginated endpoint. Load expanded calculation details only when requested.

`All semesters`, `Latest semester` and an explicit semester are different scopes. The report type must be part of the key because the current attainment page treats an omitted semester differently from several other reports.

Keep the current completed view visible while the same scope updates, with an updating badge. Do not display a previous scope's figures under new filters. Clear client report data when the account or institution changes, and on logout.

## Durable report storage

Use small manifest documents and separate row collections. Do not put an unbounded institution-wide list into one MongoDB document.

| Collection | Responsibility |
| --- | --- |
| `report_source_revisions` | Versions of reporting inputs, including sources without a transcript batch |
| `report_outbox` | Committed changes waiting for reliable dispatch |
| `report_builds` | Generation state, progress, attempts, lease owner and failure metadata |
| `report_course_facts` | Immutable course attainment/readiness facts keyed by input and rules versions |
| `report_student_facts` | Tenant-scoped result and risk facts; names remain restricted |
| `report_manifests` | Completed generation metadata, summary values, chart series, coverage and dependency references |
| `report_rows` | Course/subject rows belonging to a generation, suitable for pagination |
| `report_heads` | The currently published manifest for a normalized report scope |
| `report_artifacts` | Export status and file references for an exact manifest and export format |

A manifest records `institute_id`, `report_type`, `scope_key`, `generation`, `rules_version`, dependency revisions, calculation start/completion times, data coverage and publication status. Return these fields consistently from every report API.

Example cache keys:

```text
reports:v2:{institute_id}:{report_type}:{scope_hash}:head
reports:v2:{institute_id}:{manifest_id}:summary
reports:v2:{institute_id}:{manifest_id}:charts
```

Redis TTL is an eviction policy for acceleration, not a freshness rule for academic data. Retain the last completed manifest durably and invalidate freshness when relevant inputs change. Apply explicit retention policies to superseded generations and export files. Issued evidence packs follow their own retention rules.

## Reliable updates and invalidation

Write a report-outbox event and advance the relevant source revision in the same transaction as the source change. This extends the existing revision-fence approach. The deployment must support the MongoDB transactions already required by the result-mutation code.

| Change | Recompute or invalidate |
| --- | --- |
| Marks saved, imported, adjusted, reviewed or restored | Affected course facts, affected result facts and dependent scope summaries |
| Attendance or malpractice status changed | CO inputs, result eligibility and operational/readiness summaries |
| Exam weight, category or archive status changed | Affected course attainment and downstream roll-ups |
| CO allocation or CO-PO matrix changed | Affected course attainment and PO roll-ups |
| Programme level bands or course CO target changed | All affected course facts using that rule |
| Institution comparison target changed | Target comparisons and status; reuse underlying attainment facts where possible |
| Transcript published or marked stale | Semester/result summaries, cumulative risk and dependent scorecards |
| Course, programme, batch or student membership changed | Both the old and new scopes, including identity links and coverage |
| Student deleted or identity corrected | Restricted student models and relevant cached views, subject to retention and access policy |
| Bulk update undone or data restored | A new source revision and new events; never roll revision numbers backward |

Audit every write path during implementation. Existing batch revisions alone do not cover matrix changes, programme targets, hierarchy changes or non-batch courses. A periodic reconciler detects missed events or direct database maintenance and schedules repair builds.

The outbox dispatcher retries unconfirmed delivery. Workers are idempotent: the same event can safely arrive more than once. Debounce bursts of updates, coalesce jobs for the same affected entities, and attach later changes to a subsequent revision instead of running one full rebuild per answer sheet.

Use a dedicated `reports` queue and report-only worker registry. Do not enable or drain the general grading queue as part of this migration. Report retries invoke only deterministic calculations. Redis queue persistence and the MongoDB outbox jointly support recovery after restarts.

## Correct publication

1. Claim a bounded build with an ownership token and input revisions.
2. Fetch input documents in batches using MongoDB filters and projections. Capture related inputs consistently using short snapshot reads where appropriate; do not hold a database transaction while doing a long calculation.
3. Calculate course facts outside the transaction.
4. Verify the source revisions before accepting those facts. Discard or reschedule results whose sources changed.
5. Assemble candidate roll-ups from an explicit set of fact revisions.
6. Publish only a complete manifest, using a database compare-and-set that prevents an older worker from replacing a newer generation.
7. Update the Redis head after durable publication.

A lease avoids duplicate work, but database version checks enforce correctness even if a lease expires. A failed job retains the last successful generation. A completed generation can have missing-data exclusions; its coverage must say so. An unfinished calculation must not publish its partial totals as final.

## Calculation engine

Extract a shared deterministic calculation layer from `co_excel.py` and `reports_attainment.py`. Both the dashboard and Excel generator consume its results. Workbook creation becomes an export concern.

Preserve exam-category grouping, exam weights, programme level bands, CO targets, attendance exclusions, review rules and mapping-weight calculations. Preserve real zeroes and unavailable results as distinct states. Compare CO scores to their own configured targets. Keep programme-specific PO meanings separate when presenting or counting outcomes.

For PO roll-ups, add attained mapping weights and total mapping weights before dividing. Store the numerator and denominator so removing or updating a course does not require averaging already-rounded percentages.

Initially reuse the existing calculation path inside the background worker. Replace workbook-based calculations only after hand-worked and golden-data tests demonstrate equivalence. Deploy the faster read path before taking on this mathematical refactor.

## API contracts

| Endpoint | Behavior |
| --- | --- |
| `GET /reports/v2/{type}/summary` | Published summary, freshness, coverage and manifest reference; no course calculation |
| `GET /reports/v2/{type}/charts` | Small chart payload for the same manifest |
| `GET /reports/v2/{type}/rows` | Scoped, filtered, paginated rows for that manifest |
| `GET /reports/v2/{type}/rows/{id}` | Authorized calculation details within the same institution and manifest |
| `POST /reports/v2/{type}/rebuild` | Accept or reuse one background rebuild; return its job reference immediately |
| `GET /reports/v2/builds/{id}` | Small progress response with institution/owner authorization |
| `POST /reports/v2/{type}/exports` | Accept or reuse generation-specific export work |
| `GET /reports/v2/exports/{id}` | Export status or an authorized download |

Keep existing routes compatible during migration. A first visit with no published generation returns an explicit `not_ready` state; the UI can request an idempotent build. Routine GET requests do not start expensive calculations.

Use a response envelope containing `manifest_id`, `generation`, `source_revision`, `freshness`, `calculated_at`, `coverage` and `data`. Freshness distinguishes `current`, `updating`, `stale` and `not_ready`; build failure is separate metadata. A successfully processed report with incomplete source data is not the same as a failed build.

## Progress and refresh behavior

Browser reload reads the latest published result. A deliberate recalculation action queues work and leaves the current result visible with its timestamp. Several users requesting the same rebuild reuse the job.

Use short status polling initially, with bounded backoff and polling paused in hidden tabs. Progress delivery is independent of job execution. If SSE is retained, exclude event streams from gzip buffering, send an initial preparation event promptly, and test the real API-to-Next.js-to-browser path. Closing the browser does not cancel a queued report build.

## Report exports and evidence

Generate PDF and Excel from a specified published manifest. Key export reuse by institution, manifest, format, export options and renderer version. Search/list filters must be explicit in the export contract; the UI must state whether a download covers the selected scope or a filtered list.

Run first-time rendering in a separate export queue so Chromium and workbook work cannot slow summary reads or academic recomputation. Reuse completed files for repeat downloads. Retain exact generation references, targets, coverage and calculation definitions.

Preserve immutable issued evidence packs and their hashes. Later marks changes can create a newer report generation, but must not rewrite an issued pack. Fresh official issue actions require a defined freshness policy rather than silently accepting an outdated working report.

## Query and cache efficiency

- Push institute, course, batch and semester restrictions into MongoDB queries instead of loading the full institution and filtering in Python.
- Fetch exams for a bounded set of courses together, answers for those exams together, and programme targets once per unique programme. Preserve supported historical answer-link formats during migration.
- Cache a small authorized institution context to remove duplicate profile reads. Invalidate it on account, role, institution or access changes; retain session revocation checks.
- Keep summaries and chart responses small. Use pagination and projections for course/student lists and load expanded details on demand.
- Use a shared frontend report hook keyed by account, institution, normalized scope and generation. Preserve same-scope data during updates and reject late responses for earlier filters.

Candidate indexes include unique report-head keys `(institute_id, report_type, scope_key)`, versioned course facts `(institute_id, course_id, input_version, rules_version)`, row retrieval `(institute_id, manifest_id, sort_key, _id)`, outbox dispatch `(state, next_attempt_at)`, and artifact identity `(institute_id, manifest_id, format, options_hash, renderer_version)`.

Source-query indexes should support actual course, exam and answer lookups. Validate them with execution plans before adding them. Arbitrary substring search is not made fast merely by putting a normal index on a course-name field; preserve current search semantics during the first migration and benchmark bounded row searches before adding a token index.

## Access and failure behavior

Every cache key and query is institution-scoped. A supplied institution ID never establishes authorization. Authorize each manifest, job and export access. Restricted named-student views retain their existing access-log requirement; a cache hit must not bypass logging. Do not put authenticated report responses in a shared public browser or CDN cache.

| Failure | Response |
| --- | --- |
| Redis cache unavailable | Read the indexed durable report; do not recalculate all courses |
| Report worker unavailable | Show the last completed result and its age; show update status |
| No completed report | Explicit preparation/error state with a bounded retry path |
| Sources change during a build | Reject obsolete publication and schedule the newer revision |
| Export renderer fails | Preserve the report and show export retry status |
| Source marks are incomplete | Show exclusions and readiness actions without inventing zeroes |
| A process restarts after source commit | Recover pending outbox work and unfinished report jobs |
| Student access log cannot be written | Fail closed for the named-student report, as the existing application requires |

## Performance targets and measurement

These are initial engineering acceptance targets for a production build on suitable infrastructure, not measured guarantees.

| Operation | Initial target |
| --- | --- |
| Warm summary/chart API | P95 at or below 150 ms server time |
| Useful report content visible | P95 at or below 700 ms for warm navigation on the agreed test network |
| Typical paginated row read | P95 at or below 250 ms server time |
| Rebuild acceptance and status read | P95 at or below 200 ms server time |
| Source update visible in academic reports | Start with a 30-60 second freshness objective for routine changes; measure large imports separately |
| Operational evaluation-board update | Start with a 2-5 second freshness objective |
| First full institution build or first PDF render | Background work with measured progress; not a millisecond promise |

Measure cold and warm requests separately. Record server latency, network latency, browser rendering time, payload bytes, database calls, cache hit ratio, outbox age, queue wait, calculation duration, publication conflicts and export duration. Test 500 and 5,000 course offerings with 1, 10 and 50 concurrent readers, and report P50/P95/P99 rather than the fastest request.

## Migration and implementation files

| Stage | Concrete work | Completion condition |
| --- | --- | --- |
| 1 | Fix SSE compression and instrument current report reads | Real streamed progress reaches the browser; baseline timings recorded |
| 2 | Add `report_store.py`, report manifests/heads and indexes | Completed reports survive cache eviction and API restarts |
| 3 | Add a report-only queue and worker with coalescing and recovery | Cold builds run outside page requests and repeat requests reuse work |
| 4 | Add outbox dispatch and extend revision hooks in `result_revision.py` and all reporting-input mutation paths | Relevant writes reliably invalidate affected reporting inputs; replay is safe |
| 5 | Add course/student facts and bounded bulk input loading; migrate attainment first | A one-course change does not rebuild unrelated course facts |
| 6 | Migrate report pages to shared published models and the shared frontend read hook with paginated detail APIs | Cross-report figures agree, scope/account changes remain isolated and scorecard reads do not recalculate attainment |
| 7 | Add generation-specific export jobs and artifact reuse | Downloads match the selected completed report and repeat downloads reuse files |
| 8 | Complete shared-calculation parity checks, shadow comparison, benchmarking and staged rollout | Math equivalence, freshness, restart recovery and latency targets verified before switching each report |

Suggested new modules are `app/services/report_store.py`, `report_outbox.py`, `report_materializer.py`, `report_calculations.py`, `app/report_worker.py` and `app/api/routers/reports_v2.py`. Existing report builders become calculation adapters during migration. Existing issued-pack storage is retained.

Roll out behind per-report feature flags. Build one baseline generation per existing institution before routing normal reads to the new API. Compare new and existing outputs using frozen fixture inputs. A rollback switches the read flag to the existing implementation; it does not roll back source marks or delete published evidence.

## Required verification

- Golden checks for marks, CO/PO weighting, level boundaries, missing targets, genuine zeroes and suppression rules.
- Duplicate/reordered events, worker retries, lease expiry and old-worker publication rejection.
- Source mutation during calculation, matrix/target changes, membership moves, archive/unarchive and bulk-update undo.
- Redis eviction, dispatcher interruption, worker/API restart, pending outbox repair and export-render failures.
- Tenant isolation, account changes, deleted students, report-access logging and export authorization.
- All course rows and exported totals reconcile to one manifest; incomplete data is disclosed.
- Browser navigation, scope changes, stale responses, progress, accessibility and responsive layouts.
- An explicit test guard prevents report workers from invoking any external model client.

## Technical references

- [MongoDB materialized views](https://www.mongodb.com/docs/manual/core/materialized-views/) explain storing precomputed aggregation results for faster reads. This design also uses application-generated report models where calculation rules are not a simple aggregation pipeline.
- [MongoDB transactions](https://www.mongodb.com/docs/manual/core/transactions/) support committing related source and outbox writes atomically on the required deployment topology.
- [ARQ documentation](https://arq-docs.helpmanual.io/) documents its Redis-backed job execution and the requirement that jobs tolerate repeated execution.
- [Redis distributed lock patterns](https://redis.io/docs/latest/develop/clients/patterns/distributed-locks/) inform lease ownership; database revision checks remain the publication guard.

The design requires no paid AI calls. A separate report worker consumes CPU and memory, so hosting capacity must be checked during deployment rather than assuming additional compute is free.
