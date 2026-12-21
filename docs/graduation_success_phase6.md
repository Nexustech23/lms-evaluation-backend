# Graduation Success Rate - Phase 6

Implemented 11 December 2026. Institute Admin: Reports > Graduation Success Rate (`/admin/reports/graduation-success`).

## Evidence and calculation

Each batch has a separate admission and graduation ledger. The administrator records the verified original admission-register count, an exact stipulated completion deadline, an evidence reference, and student enrollment/roll, admission route, outcome and completion or verification dates. Existing current student profiles can populate a draft, but do not define the original intake. Historical admissions can be entered manually. A student without a batch profile is offered only when programme-owned course enrollments identify one unambiguous batch.

Success rate = on-time graduates / adjusted admissions x 100. Admissions include first-year, lateral, multiple-entry and separate-division routes. Only documented multiple-entry exits reduce the denominator; ordinary withdrawals do not automatically do so. All ledger entries must reconcile to the verified intake count. The deadline is inclusive, interpreted using India calendar dates. A final rate is available after the deadline date ends; a non-completion outcome needs verification strictly after that date. No date is inferred from a batch name.

Ongoing, incomplete and zero-denominator cohorts have no published rate. Missing evidence is not a failed student. A real complete 0% remains 0%. Passing available exam results or setting `is_completed` cannot establish graduation. The combined figure weights ready cohorts by their denominators; it is explicitly not the arithmetic mean of the last three cohorts.

Reference basis: [NBA UG Engineering Tier-I SAR, version 1 August 2024](https://www.nbaind.org/files/2-SAR-UG-EG-T1_1%20August%202024_revised_Format_20240801144723.pdf). Institutions must confirm the applicable programme/cohort definition. The application does not certify regulatory compliance or calculate an accreditation score.

## Dashboard and controls

- Programme, department and batch filters, readiness cards and cohort comparison bars.
- Selected-cohort outcome breakdown, exact deadline and denominator, and actionable missing-data reasons.
- Searchable, paginated ledger editor and separately audited named student evidence.
- Excel and landscape PDF exports pinned to the displayed snapshot. Exports distinguish unavailable and genuine zero rates.
- Mobile layout, cancelled stale requests, retries and scope/account isolation.

College Institute Admin access is enforced in the backend. All programme, batch and linked student IDs are checked within the institute. A context fingerprint and revision reject stale edits. Save, source revision and change audit participate in one MongoDB transaction; audit failure rolls back the save. Named disclosures and exports fail closed if access logging fails. Student names are absent from the summary API.

`graduationCohorts` uses the batch ObjectId as its unique key. `graduation_source_revisions` maintains institute-local revisions. The report uses its own durable `graduation-success` snapshot kind, metadata fingerprint, global and local publication fences, and an India-date cache key. The next calendar day invalidates a cached ongoing status even without a data edit. Previous completed generations survive publication races. `graduation_write_revision` is a bookkeeping lock excluded from general report invalidation; the existing reporting database wrapper remains.

Limits: 2,000 admissions per batch, 2 MB per ledger, 1,000 batch choices, 20,000 named entries per report/Excel export, and 1,000 per PDF. Oversized scopes are rejected rather than silently truncated. Production saves require transaction-capable MongoDB.

## API

- GET/PUT `/graduation-cohorts/{batch_id}`.
- GET `/reports/graduation-success` with optional programme/department/batch and pinned report ID.
- GET `/reports/graduation-success/students` with pinned report/batch, search and pagination.
- GET `/reports/graduation-success/{export|pdf}` with pinned report and the same scope.

## Verification

25 backend checks cover cutoff boundaries, denominator reconciliation, exits, zero/unknown distinction, invalid and duplicate rows, tenant/role checks, optimistic concurrency, frozen exports, daily cache rollover, ambiguous roster membership, publication races and audit rollback. The relevant six-phase/regression suite passes 200 checks; the frontend suite passes 53. Production browser verification uses real HTTP handlers with an isolated fake database, including edit/save/reload, historical entry, named evidence, exports and mobile width. See the final six-phase verification record for browser timing limitations and deployment status.

No real institute data, paid AI calls, SMTP sends, push, merge or deployment are part of this verification.
