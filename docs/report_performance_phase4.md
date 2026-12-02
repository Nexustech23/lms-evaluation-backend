# Report performance: phase 4

Date: 1 December 2026.

Status: implementation added; verification is incomplete. The university server is stopped for payment reasons. At the user's request, testing, builds, benchmarks and server connection retries are paused. This is not a production-readiness sign-off.

## Automatic updates

`app/db/reporting.py` provides the shared application database boundary. Report-relevant source writes capture projected before/after values and save reporting metadata in the same MongoDB transaction as the source change. Existing transaction callbacks are reused and their changes are combined before commit. Standalone relevant writes receive a transaction automatically. Credential-only updates keep their existing fast path.

The monitored sources include accounts/academic identities, hierarchy and course membership, exams, answers, evaluation parameters, transcripts, CO/PO mappings and targets, and grading settings. Source operations retain their normal return values. Their report metadata contains hashes, record references and institution identities, not answer text or passwords.

Each affected institution receives a monotonic source revision and a durable `report_outbox` event. Moves include old and new owners. Restoring earlier values creates a new revision rather than rolling a revision counter backward.

The report worker dispatches events into the existing dedicated report queue. It combines events for the same scope, skips snapshots already covering a revision and applies a short debounce. Replaying the same event does not repeatedly postpone queued work. Failed scope dispatch backs off while other queued work can continue. Deleted/moved programme or batch scopes are retired; restored valid scopes can be scheduled again.

Invalidation is intentionally conservative at institution level. Phase 5 adds reusable course results so a changed institutional revision does not require recalculating every course's maths.

## Preventing obsolete publication

The worker captures the institution's source revision before loading calculation inputs. Final publication checks that revision through a write in the short publication transaction, alongside the lease and completed-report pointer. Concurrent source changes therefore conflict with publication rather than allowing a stale snapshot read to pass.

An obsolete calculation keeps the previous completed report available and queues another attempt against current inputs. Input changes do not consume the ordinary calculation-failure retry budget. This remains deterministic calculation; no answer regrading or external model call is queued.

## Reconciliation

`report_reconcile.py` compares projected source hashes with durable write receipts. This catches direct database inserts, changes and deletions that bypass the application, including changes without timestamps. A normal hooked write already updates its receipt atomically and should not trigger a second invalidation during reconciliation.

The reconciler uses batches of 128 and a renewable lease. Its nominal interval is five minutes, plus scan/queue/calculation time. Initial rollout establishes receipts and invalidates prior unverified report generations. Raw database maintenance is eventually detected; it does not receive the immediate transaction fence provided by application writes.

Reconciliation still scans projected source records. Its resource use and interval need deployment benchmarking. It is not yet a change-stream-based maintenance service or an excuse to bypass application writes routinely.

## Open-page updates

The frontend reads lightweight freshness metadata about every 15 seconds while visible. It observes a new revision, active build or newly completed report without treating that observation as a manual rebuild. The last good report remains visible. Manual Refresh still explicitly requests a rebuild. Poll requests have a timeout and do not discard completed results on temporary connection failure.

The approved layout and theme are unchanged. The new endpoint is `/reports/attainment/freshness`. Existing immutable exports continue to identify their original saved report.

## Verification state and remaining work

Before the user paused testing, the saved regression log recorded 244 passing backend checks across reports, source/outbox behavior and bulk update/undo. The accelerated browser scenario passed automatic refresh, last-good display, no repeated rebuild of a current snapshot and explicit manual refresh. A production build was recorded before the pause.

These results do not validate later edits. The normal-interval browser scenario did not complete successfully and remains an investigation item; it must not be reported as passing. The real MongoDB transaction verification could not connect to the stopped server. The isolated verification script is ready and restricts its writes and cleanup to its named temporary test database.

When testing resumes, complete transaction/rollback checks against a real replica set, investigate the normal-interval polling scenario, verify publication under concurrent writes, review query plans and measure source-write/reconciliation overhead. MongoDB transaction support is required for the newly covered write paths.

Evidence and pending scripts are under `D:/LMS github/output/report-performance/`, including `phase4-tests.log`, `phase4-ui.json`, `phase4-ui-real-timers.log`, `phase4-build.log` and `verify_phase4.py`. No tests or server retries should be resumed until the user requests them.
