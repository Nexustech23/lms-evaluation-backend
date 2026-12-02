# Phase 8: offline verification and rollout readiness

Date: 1 December 2026. Original status: offline verification completed; live acceptance and
deployment remained blocked. The user confirmed that the server was still stopped
and authorized offline checks only. No paid model calls or live MongoDB/server
checks were performed. No deployment, push, merge or source-mark changes occurred.

2 December update: MongoDB is available again. [Targeted live verification](report_live_verification_2026_12_02.md)
records successful real transactions, dedicated workers, exports, access logs,
revocation, recovery, cache eviction and synthetic scale samples. The full frontend
production build also passed after the declared missing dependency was restored
in isolated QA dependencies. The original
offline evidence below is retained; production acceptance and rollout remain open.

## Evidence

| Check | Result |
| --- | --- |
| Existing report suite before additional coverage | 439 passed |
| Final report suite, including Phase 5–7 coverage | 484 passed; `output/report-performance/phase8-final-tests.log` |
| Additional worker registry and file/row boundary checks | 3 passed; `output/report-performance/phase8-boundary-tests.log` |
| Frontend report logic, UI rendering and modified-module compilation | 16 passed |
| Actual PDF generation and artifact reuse | Passed for attainment, results, data check and scorecard |
| Local browser at the real 15-second freshness interval | Passed with mocked responses; no JavaScript errors |
| Local browser cold saved-view loading and queued/cached downloads | Passed with mocked responses; file hashes matched |
| Full isolated production build with both new frontend flags enabled | Initially blocked; passed on 2 December with isolated dependencies; see live report |
| Real replica-set transactions, Redis recovery and live performance | Targeted checks passed on 2 December; production acceptance remains open |

Paths above are relative to the shared `D:/LMS github` workspace, except this
repository's documentation. This is not a live-data latency benchmark.
The two final backend runs cover 487 unique passing tests. Frontend evidence is
in `output/report-performance/phase8-frontend-tests.log`; browser evidence is in
`phase8-ui-real-timers.json` and `phase8-export-ui.json` in that directory. The
temporary port-3008 QA frontend was stopped afterward; the pre-existing local
dev app was left alone.

## Coverage added

`tests/test_report_materialization.py` exercises the new paths using an async
mongomock adapter:

- Old calculator versus bulk course inputs across all four question-array
  aliases and three answer/exam link fields.
- Attendance exclusions, review flags, missing targets/matrices and genuine
  zero marks; calculations retain the existing academic rules.
- Identical inputs reuse course facts; a one-course change recalculates only its
  fact; a corrupt fact is rejected rather than reused.
- A synthetic 500-course case checks bounded source reads and zero recalculations
  on a warm fact read. This is a query-count check, not a speed measurement.
- Completed report publication in the dedicated worker, family/tenant/scope
  isolation, and observation of explicit refreshes even at the same revision.
- Scorecard composition from saved overview/attainment without calling the live
  attainment builder again.
- Saved student page/export parity for segment, escaped substring search and
  chart filters, including full lists beyond the displayed page.
- Export request coalescing, exact-byte file reuse after source changes,
  cross-admin/tenant denial, expired leases, bounded retries and old-owner rejection.
- Missing/corrupt rows and file parts fail closed.
- Actual HTTP router handling for student downloads: logging occurs on every
  cache hit; logging failure prevents bytes; wrong roles and school accounts are
  refused.
- Actual workbook cells and actual rendered PDF titles, author, saved reference
  and file reuse. PDF checks require local Chromium and PyMuPDF; they ran here.

`tests/report_offline_guard.py` is an opt-in pytest plugin that refuses tests
using the real `test_db` fixture, blocks external Python socket connections and
real requests/httpx transports. Local Windows asyncio socket pairs remain
available. The tests use fake Redis and in-memory Mongo collections, not the
database configured in `.env`.

`scripts/test-report-loading.mjs` adds frontend checks for saved-generation
delivery, explicit refresh, cancellation, failed-update behavior, pinned export
requests, omission of pagination from whole-list exports, failure/mismatch
handling and legacy-route rollback. It also compiles the changed report JSX/hook
modules. The existing seven attainment UI/stream/language checks also pass.

## Fixes found during verification

1. A failed update could hide the last completed snapshot when opening a page.
   The loader now emits that snapshot before reporting failure. Dashboard and
   student support retain it with the existing error/retry feedback. Account and
   scope isolation remain enforced. A regression test covers snapshot delivery.
2. PDF inspection found a one-line privacy note alone on a second page in the
   short attainment fixture. Slightly tighter section-heading spacing keeps the
   fixture on one page without dropping content or reducing font size. The
   export renderer version was advanced to `reports-export-2026-12-v2` so cached
   files from an older renderer cannot be mistaken for new renders.

PDF files and rendered page PNGs were inspected under `output/pdf/phase8`.
The four small fixtures are readable, with intact tables, reference/footer and
working-copy notices. Large-institution page breaks and supported non-English
fonts still need representative deployment fixtures; small sample success is
not a universal pagination guarantee.

## Browser checks and build limitation

A temporary localhost-only Next dev instance used the new view/export flags,
mocked API routes and an outbound-network guard. It did not connect to the real
backend. The saved-view test observed preparation, displayed its saved snapshot,
requested an export for that ID, waited for completion and downloaded matching
bytes twice. The second request reused the completed artifact path.

The real-timer test now accounts for development Strict Mode's initial effect
replay rather than assuming exactly one initial request. It uses the actual
15,000 ms application interval, with Chromium background throttling disabled in
the harness. Automatic revision refresh, last-good display, no repeated rebuild
after completion and explicit manual refresh all passed. This resolves the
earlier fixture-only observation failure; it does not verify live change dispatch
or real-world background-tab timing.

The isolated production build used `.cache/phase8-next`, preserving the existing
local dev output. `scripts/offline-fonts.cjs` supplied local font fixtures instead
of downloading Google Fonts, and `scripts/offline-network-guard.cjs` blocked
external Node HTTP/fetch/socket destinations. These are verification helpers,
not normal production font configuration. `NEXT_DIST_DIR` is optional; ordinary
builds still use `.next`.

That build stopped on missing imports from `mathjax-full/js/...` in the existing
question-paper editor's `src/lib/equation.js`. The dependency is declared in
`package.json`, but absent from local `node_modules` and the checked local npm
cache. No internet install was attempted and no editor code or lockfile was
changed. Restore the declared dependency and rerun the real production build
before claiming build readiness. Report-module compilation and dev-browser
success are narrower evidence than a successful application production build.

## Staged rollout gate — not executed

All new backend defaults remain false: `REPORT_COURSE_FACTS_ENABLED`,
`REPORT_VIEWS_ENABLED`, `REPORT_EXPORTS_ENABLED`. The public frontend flags remain
unset in environment files. Their temporary true values were confined to the
isolated verification processes, not deployed configuration.

When the server is available, complete these gates in a staging/test institution:

1. Restore dependencies and get a clean full frontend production build, using
   actual production fonts, both report flags and the intended renderer image.
2. Verify real MongoDB transactions, majority acknowledgements, row/part indexes,
   source mutation plus outbox atomicity and publication fencing. The Phase 4
   database wrapper affects source writes and is not disabled by the new
   read/export flags; those flags alone are not a rollback for that write boundary.
3. Shadow old/new calculations on representative frozen data. Check target and
   matrix changes, genuine zeroes, exclusions, transfers and all-row export totals.
4. Exercise Redis eviction/outage, API/report/export-worker restarts, expired
   leases, duplicate events, interrupted outbox dispatch and source changes during
   builds. Mongomock rollback/lease tests cannot prove actual server durability.
5. Verify revocation, institution moves, account switching and fail-closed named
   student logging with real authentication/middleware.
6. Measure cold/warm response and first/reused export times, payload sizes,
   database query plans, CPU/RAM, queue delays and P50/P95/P99 at the agreed
   500/5,000-course and concurrent-reader loads. Compare to the design targets;
   do not label local fixture timings as production results.
7. Enable reusable course facts and baseline generations for one test institution,
   then saved views, then exports. Start only the required dedicated workers.
   Verify the baseline before each next gate. Keep general AI queues separate.
8. Rebuild the frontend with the corresponding public flags. Monitor failures,
   freshness, queue age and access logs before expanding the rollout.

Rollback of the read/export migration disables the corresponding frontend flags
and rebuilds the frontend, then disables the backend feature flags. Keep issued
evidence packs and completed artifacts. Do not revert source marks. Review Phase
4 source-write capture separately; any rollback there needs the known previous
backend version and a transaction/topology decision, not just a UI flag change.

Phase 8 is **not signed off for production** until the build and live gates above
pass. There is no verified millisecond-load or live freshness claim at this stage.
