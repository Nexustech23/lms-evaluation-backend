# Report builds under load, cleanup and capacity (15 December 2026)

Three changes to the shared report pipeline. No report formula changed.

## 1. Reports finish while records keep changing

Every relevant write (marks, AI evaluation, students, courses) raises the institute's source
revision. Previously a build published only if the revision had not moved since it started, and a
"source changed" restart did not use an attempt, so during exam marking a large report could restart
forever and never publish.

Now (`app/services/report_jobs.py`):

- **Quiet wait.** If the institute's records changed in the last `QUIET_SECONDS` (20 s), a claimed
  build goes back to the queue until 20 s after that change, without using an attempt and without
  holding a worker slot. It never waits longer than `MAX_QUIET_WAIT` (120 s) after the request.
- **Publish anyway.** After `TOLERATE_AFTER_RESTARTS` (2) restarts caused by changed records, or
  `TOLERATE_AFTER_SECONDS` (600 s) after the request, the build publishes even if records changed
  during it (`report_outbox.fence(..., expected=None)`). The copy still records the revision it
  started from, so every page shows it as not up to date and the next view asks for a fresh build.
- **Dependencies.** In that mode `report_views.dependency(..., tolerate=True)` accepts the latest saved
  copy of Consolidated CO (for Direct PO and PSO) or of Direct and Indirect PO (for Final PO) from the
  last day, instead of waiting for one calculated from exactly the same records.

The job records `tolerate_changes` and `quiet_waits`; logs show `report.build.quiet_wait` and
`report.build.started` with `tolerate_changes`.

## 2. Old saved copies are removed

Every build stores a complete copy (`report_manifests` + `report_rows`). Nothing removed them; the
live test database already held 111 copies and 581 MB.

`report_store.cleanup` runs hourly in the report worker (`cleanup_job`, minute 17; a lock in
`report_maintenance` lets one worker run it per hour). It keeps a copy if any of these is true:

- it is the current copy of its report (`report_heads`);
- it is one of the 3 newest copies of that report and scope (`KEEP_LATEST`);
- it is younger than 7 days (`KEEP_DAYS`), so a page or export pinned to it still works;
- a report export points to it (`report_exports`);
- another kept copy was calculated from it, through chains of any length.

Copies that were never published are removed after 24 hours, and stored pieces without any copy
record after 24 hours. New copies record their sources in `depends_on`; for older copies the cleanup
reads them once (50 per run) and removes no published copy until all are known.

A dry run on a copy of the live data (nothing written): the first run removes the 45 copies that were
never published (324 MB); the second removes 15 old published copies; 111 copies and 581 MB become
51 copies and about 163 MB. No current copy and no source of a kept copy is removed.

## 3. Capacity

- `REPORT_WORKER_MAX_JOBS` (default 4, was a fixed 2) sets how many builds one report worker runs at
  once.
- Builds are claimed atomically, so several report workers can run side by side:
  `docker compose --profile reports up -d --scale lms-report-worker=3`.
- The cleanup lock and the existing job leases make extra workers safe.

## Deploy notes

- The report worker must be running (`--profile reports`); without it reports stay "preparing".
- Deploying the pending Consolidated CO rule change (v1 to v2) makes every college's CO copy out of
  date at once. Plan the first deploy outside marking hours, or with extra report workers for a day.
