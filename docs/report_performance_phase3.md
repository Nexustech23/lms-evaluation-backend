# Report performance: phase 3

Date: 30 November 2026. Scope: dedicated background calculation for the CO/PO Attainment stream, using phase 2's durable snapshots. Other report families migrate in phase 6.

## Request and worker flow

The web process observes reports; it no longer calculates them on the attainment streaming path. A normal visit reads the completed snapshot. A rebuild or first visit to a new scope creates a durable job in MongoDB. Redis carries that job to a separate ARQ process on `arq:reports`.

```mermaid
flowchart LR
    Page[Report page] --> API[Authorized API]
    API --> Saved[Last completed snapshot]
    API --> Jobs[Durable MongoDB job]
    Jobs --> Queue[Dedicated reports queue]
    Queue --> Worker[Report-only worker]
    Worker --> Publish[Lease-guarded publication]
    Publish --> Saved
    Jobs --> Progress[Progress observer]
    Progress --> Page
```

The new worker registers only `run_attainment_build` and report recovery. It does not import or consume the general AI job registry. The global `QUEUE_MODE` and existing grading/OCR job behavior are unchanged. Report calculation still uses the existing deterministic maths.

## Coalescing and durable recovery

`report_builds` stores the institution, scope, job ID, state, attempts, progress and lease. A unique sparse `active_key` index permits one active job per institution/report/scope. Parallel rebuild requests share that job. Completing or exhausting a job releases the key so a later explicit rebuild can create a new job.

The worker scans due jobs at startup and every five seconds. This repairs missed Redis dispatch, lost transport queue entries and expired worker leases. Transport jobs are hints; MongoDB is authoritative. Redis transport IDs are bounded dispatch buckets, and duplicate delivery is safe because only an atomic MongoDB claim can start an attempt.

Worker leases last 90 seconds and renew every 15 seconds. Attempts are limited to three calculations, with short backoff after ordinary failures. A killed process leaves an expiring lease; recovery can start a replacement after expiry. A graceful API restart or browser disconnect does not own or cancel worker execution.

If Redis is unavailable, new jobs remain queued in MongoDB and existing reports remain readable. Processing resumes when Redis and the dedicated worker return. A source database failure can prevent reads or progress updates; this phase does not make MongoDB optional.

## Publication and ownership

The worker writes bounded snapshot parts and a prepared manifest before publication. A short MongoDB transaction checks the current unexpired job lease, marks the job complete, makes its manifest readable and advances the completed-report pointer. The calculation itself never holds a transaction open.

An old owner cannot publish after another owner claims the job. Prepared candidates from interrupted or rejected attempts remain unavailable to report reads. Failures during the final transaction roll back job completion and pointer publication together. These transactions require the replica-set/sharded MongoDB topology already required by the project's result revision service.

This fence protects worker ownership and publication order. It does not detect marks, target or mapping changes during calculation; source-revision invalidation remains phase 4.

## API and frontend behavior

- `POST /reports/attainment/rebuild` returns HTTP 202 and the durable job status. A duplicate active request returns the same job ID.
- `GET /reports/attainment/build/{job_id}` returns institution-authorized status, progress and the completed report ID.
- The existing SSE endpoint remains compatible with the page and joins active work. It emits `snapshot` for a previous completed report, `progress` while queued/running, and `complete` for the new result. It queues work durably before emitting a saved snapshot.
- Closing the observer does not cancel the queued job. Polling is bounded to one job read every two seconds per active observer.
- The page retains same-account, same-institution, same-scope results while updating. It shows a small localized update status, preserves the last good report after an error, and hides old results when scope changes.
- Exports during an update continue to use the displayed completed snapshot. Newly completed results replace it once available.

The approved dashboard layout, theme and chart design remain intact. The frontend changes concern update behavior and status messages in English, Hindi and Bengali.

The legacy JSON summary and exports without `report_id` still use their existing live paths. They are outside this initial worker migration. The compatibility SSE GET can initiate a missing/rebuild job; the final split between read-only summary GETs and explicit rebuild POSTs belongs to later API migration.

## Running the worker

Run the backend, frontend and dedicated report worker when deploying this phase. Starting the backend alone will leave new report jobs queued.

```sh
arq app.report_worker.WorkerSettings
```

Docker Compose includes a separate `reports` profile:

```sh
docker compose --profile reports up -d --build lms-backend-fastapi lms-report-worker
```

Configure both processes with the same MongoDB database and Redis URL. This command selects the report worker explicitly and does not start the general `lms-worker` AI service. The report worker has no public port. Use a process supervisor or Compose restart policy in deployment.

Local Windows startup helpers are under `D:/LMS github/output/local-run/`. `start_report_worker.py` launches only this worker, with hidden process windows. Worker logs are `report-worker.stdout.log` and `report-worker.stderr.log`. Logs must be collected from the API and worker separately because calculation timings now originate in the worker process.

## Verification

Offline checks cover request coalescing, tenant-bound status, browser-observer disconnect, transport failure, lease expiry, retry exhaustion, obsolete owner rejection, transaction rollback, complete-only snapshot access and isolation from the general worker registry. Phase 1/2 calculation, cache, snapshot, PDF and golden checks remain part of the regression run.

The live local check used existing Demo University data:

| Check | Observation |
| --- | --- |
| Two simultaneous rebuild requests | HTTP 202, one shared job, approximately 942 ms combined acceptance time |
| API restart before worker start | The same queued job remained available |
| Saved report while job was pending/running | Returned through the frontend proxy in approximately 1.338 seconds |
| Full 500-course background update | Completed in one worker attempt; the observer waited approximately 150.623 seconds including startup/queue wait |
| Expired worker lease | A controlled simulation on an empty semester-20 scope completed on attempt 2 in approximately 10.017 seconds |

The recovery scenario deliberately inserted an expired lease on a report-only job; it was not a physical process-kill experiment. No source marks, rubrics or transcripts were changed. Existing last-good snapshots remain stored. These are local observations, not production latency percentiles or a claim that the numeric calculation itself is faster.

An actual browser check with intercepted deterministic streams verified last-good display during updates, last-good retention after failure, replacement on completion and hiding old data after scope change, with no JavaScript errors. The frontend production build passed. Evidence is under `D:/LMS github/output/report-performance/`: `phase3-results.json`, `phase3-ui.json`, `phase3-build.log` and the corresponding verification scripts.
