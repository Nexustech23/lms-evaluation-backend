# Report performance: phase 1

Date: 30 November 2026. Scope: measure the current report path and fix buffered progress, preserving report mathematics and the approved frontend design.

## Changes

- `app/core/report_compression.py` adds a gzip exception for `/reports/attainment/stream`. Ordinary responses retain the installed gzip middleware, compression level and size threshold. The exception is intentionally limited to this report stream; it does not change other streaming features or require a dependency upgrade.
- `app/main.py` installs that middleware in the existing position. Authorization, rate limiting and CORS still wrap the stream.
- The stream response in `app/api/routers/reports_overview.py` sends `Cache-Control: no-store, no-transform`, retaining `X-Accel-Buffering: no`. The live check caught a second gzip buffer in Next.js's rewrite proxy; its installed compression middleware respects `no-transform`. Both layers must be addressed.
- `app/services/reports_attainment_runs.py` emits a preparation event before scope loading, then retains course progress, heartbeats and complete-only cache publication.
- Structured `report.attainment.started`, `report.attainment.prepared` and `report.attainment.finished` events record cache, preparation, course processing, aggregation and publication durations. Completed cache hits, errors and cancellation are distinguished. These events contain counts and timings, not report bodies or credentials.

Existing request and MongoDB command diagnostics provide the request ID, end-to-end server duration and database timings. They can be correlated with the new calculation events. Full query counts require detailed database logging; when only slow queries are logged, the count is a lower bound.

## Verification

128 backend tests passed across report compression, streaming/caching, proxy headers, attainment, overview, PDF and golden calculation fixtures. Seven frontend tests passed for report helpers, translations, progress parsing, split UTF-8 messages and interrupted streams. No frontend application files were changed for this phase.

The compression regression test inspects the first ASGI body chunk while the application is still running. A buffered HTTP test client alone would miss the original problem. A second test confirms large ordinary JSON responses remain gzip-compressed and non-HTTP traffic passes through.

The local live check uses existing saved Demo University data with 500 course offerings, one forced calculation and six subsequent cache reads per run. It exercises the real authenticated endpoint and the running Next.js `/api` rewrite proxy, with gzip accepted by the client. Credentials remain in memory; output artifacts contain timings, counts and request IDs only. It does not invoke any external model or change source marks, evaluation parameters or transcripts. Report and account caches can be populated by the normal read path.

## Baseline findings

Before the change, the first progress event arrived after **89.806 seconds** and the complete event after **89.821 seconds**. The stream was gzip-compressed and small progress events were buffered almost to completion.

The cold request logged **1,269 database commands**. Answer reads accounted for 620 commands, exam reads for 493 and programme reads for 74. Database command durations overlap because courses run concurrently; their sum is not request wall-clock time.

The six subsequent cache reads took approximately **0.38-0.81 seconds**. Most logged three MongoDB reads for administrator/institute resolution even though calculation results were already cached. These queries remain an input to later optimization phases.

## Final local results

| Measurement | Final observation |
| --- | --- |
| Initial preparation event through Next.js proxy | 473.83 ms |
| Scope loaded and course progress available | 9,303.84 ms |
| Full 500-course report complete | 107,404.02 ms |
| Subsequent cached reads, direct and proxy | 409.48-532.15 ms |
| Stream content encoding | None, including through the proxy |
| SSE events in cold run | 503, with progress arriving before completion |

The final cold request logged 1,202 database commands. Preparation took 8.824 seconds, course processing 97.911 seconds, aggregation 135 ms and publication 20 ms. On cached requests the report service itself took about 23-34 ms; authentication/institute lookup and HTTP delivery contributed the rest of the observed request time.

The full calculation was slower in the final observation than the baseline. Phase 1 makes no claim of reducing calculation time: it fixes delivery, adds measurement and exposes remote database work. The architecture's later phases address avoiding and reducing that work. Variation in query counts and timing between these unfrozen live runs must not be presented as a calculated speedup.

## Boundaries

This phase makes progress observable and establishes the baseline. It does not introduce persistent report models, a background report worker, automatic invalidation or incremental calculations. An uncached full-institution report still performs the existing calculation.

These are sequential local-development observations against the configured remote database, not production P95 measurements. The before and after cold requests also use different transport paths (direct backend versus frontend proxy); the proxy run verifies delivery rather than establishing an exact calculation-speed comparison. Production ingress/proxy behavior must be checked after deployment, including forwarding the existing `X-Accel-Buffering: no` header and avoiding additional SSE compression.

Local evidence is saved under `D:/LMS github/output/report-performance/`: `benchmark_phase1.py`, `summarize_phase1.py`, `before.json` and `after.json`.

`backend-only.json` preserves the intermediate check that exposed proxy recompression. It is diagnostic evidence, not the final result.
