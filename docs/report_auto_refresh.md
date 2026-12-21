# Automatic report freshness

Implemented 16 December 2026. Report calculations and source marks are unchanged.

## Repairs

- Core deterministic report families are no longer skipped by the optional `REPORT_VIEWS_ENABLED` gate. That flag still controls the six optional saved dashboard views.
- Source writes retain the transactional revision/outbox mechanism. The dedicated worker consumes events, coalesces jobs and rebuilds dependent CO → PO/PSO reports using the existing dependency and publication-fence checks.
- Opening an unpinned heatmap repairs a missing dispatch for a stale or absent snapshot. Pinned evidence and exports never enqueue updates.
- A bounded background head sweep repairs consumed-event failures without requiring a page to stay open. Terminal failures at the same revision have a five-minute retry cooldown; new revisions can retry immediately. Worker claims, leases, heartbeat, retries and stale-write fencing are shared with the existing ARQ implementation.
- `REPORT_QUEUE_TRANSPORT=mongo` is the default: the existing durable Mongo job collection is claimed by an independent report-only polling worker. Redis mode remains available with `REPORT_QUEUE_TRANSPORT=redis`. AI/PDF/transcript queues and email delivery settings are unaffected.
- The Docker report worker is now a default service, rather than an optional profile that could be forgotten. Its entry point chooses the configured transport. Multiple instances retain atomic Mongo claims and per-process `REPORT_WORKER_MAX_JOBS` limits.

## Running

`python -m app.report_worker` runs the configured dedicated worker. With Mongo transport, `python -m app.report_mongo_worker --institute <id>` restricts processing and recovery to one institute. Scoped mode deliberately skips global reconciliation/bootstrap. The normal unscoped service retains the existing reconciliation for maintenance writes that bypass application hooks.

`docker compose up -d --build lms-backend-fastapi lms-report-worker` runs the API and required worker. The default Mongo transport needs no Redis transport for report builds. If Redis transport is explicitly selected, a real reachable Redis service and the worker must be running.

Local verification uses the DU-scoped Mongo worker. Logs/process metadata are under `C:\Users\vimal\Downloads\report-auto-refresh-20261216`; no credentials are stored in those artifacts. Worker/API processes were left running for manual testing. Local `.env` selects Mongo report transport; general `QUEUE_MODE` remains `inline`.

## Browser behavior

The heatmap rechecks current data every 15 seconds while visible, every 3 seconds during queued/running calculation and every 60 seconds while hidden. Returning to the tab checks immediately. In-flight requests do not overlap; account/scope changes abort old requests. New report IDs/revisions close old evidence drawers. Network errors retain saved values but remove current target verdicts and neutralize their cell colouring until verification recovers. New snapshots replace the page automatically.

Freshness is asynchronous: data-save commits invalidate snapshots, bounded quiet-time batching and calculation can take time, and the page clearly shows Updating meanwhile. Old values are never relabelled as current. Immediate synchronous recalculation on every write is not promised.

## Verification

- 164 backend tests covering jobs, outbox, store, source calculations, source dependencies, tenant/pinned-read checks and the heatmap.
- 27 frontend checks covering heatmap semantics, unknown/zero/stale/offline states, loading and overview regressions.
- Controlled browser revision changes prove that a fresh page detects a later change, shows Updating, replaces results without navigation and recovers from a temporary network error without showing false current verdicts.
- Live DU recovery began at source revision 997 with old core snapshots at 995 and 190 pending outbox events. The events were drained; all existing CO/PO/PSO head scopes reached 997 and active jobs reached zero. No marks, mappings or student profiles were modified for verification.
- Build and live API/browser evidence are recorded alongside the local artifacts. No AI grading, paid provider call, SMTP send, push, merge or deployment was performed.
