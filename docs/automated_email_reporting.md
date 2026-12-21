# Automated Email Reporting System

The Weekly Summary card now opens `/admin/reports/automated-email-reporting`.
The old URL remains an alias. Institute admins can save up to 20 weekly
schedules, select existing reports and programme/batch/semester scope,
prepare a preview without sending, and inspect frozen email content/history.
Delivery is to the current institute admin account only. No arbitrary
recipient, student/faculty names, attachments or AI-generated commentary.

## Deployment

Requires the existing Mongo replica set (transactions), Redis, and report
worker for missing outcome snapshots. Start the dedicated email worker:

```
docker compose --profile report-emails up -d --build lms-report-email-worker
```

Preview works with delivery disabled. Automatic sending additionally requires
`REPORT_EMAIL_DELIVERY_ENABLED=true`, valid `REPORTS_APP_URL` (frontend origin),
`SMTP_HOST`, `SMTP_FROM`, and the appropriate existing SMTP port/STARTTLS/login
settings. Never expose SMTP credentials through the API. New schedules default
to paused; saving an enabled schedule disables the legacy weekly digest for
that institute to prevent two scheduling systems sending the same summary.
Do not run the legacy digest CLI for institutes migrated to new schedules.

## Guarantees and limits

Preparation reads revision-matched saved snapshots or builds deterministic
catalogue snapshots on this queue. Delivery reads only frozen email payloads;
it never recalculates reports. Cached snapshots expire after 24 hours for
email preparation. Source revisions are fenced before publishing. Preview
jobs are separate and cannot be claimed by the delivery function.

Schedules use IANA timezones, weekly local wall time, first DST fold; a missing
DST time advances to the first valid minute. Occurrences more than a day late
are marked missed. Repeated ticks use one durable occurrence identity.
Preparation leases recover after worker failure. Explicit temporary SMTP
rejections retry up to three attempts. Ambiguous disconnect/timeouts and
abandoned sending leases become `unknown`, with no automatic resend. SMTP
acceptance is recorded as `accepted`, not inbox delivery. There is no provider
delivery webhook or manual resend endpoint in this MVP.

Editing/pausing a schedule invalidates pending work. Changing the admin email
invalidates a previously prepared recipient binding. Signed unsubscribe pauses
new schedules only when its user still owns the institute. History retention
is 90 days; previews seven days. Mongo TTL cleanup is asynchronous.

No real email was used for offline verification. Enable delivery only after
reviewing the preview and configuring a reachable authenticated application
URL and mail provider. PDF/Excel attachments and daily/monthly schedules remain
outside this first release.

## Verification

Offline verification on 10 December 2026:

- 81 backend checks passed: schedule/schema/tenant/role guards, occurrence
  identity, timezones/DST, stale snapshot replacement, aggregate privacy,
  frozen delivery, explicit SMTP failure handling and legacy unsubscribe.
- 26 frontend checks passed, including new page rendering and shared report
  navigation/loading regressions. Production webpack build passed.
- Headless Chromium with intercepted API fixtures passed schedule creation,
  scope/report selection, queued preview polling, enable/pause, mobile layout
  and the legacy URL. No browser errors and no real email was sent.

Browser screenshots and request evidence are under
`D:/LMS github/output/email-reporting-preview/`. These screenshots use UI
fixtures and synthetic figures, not a live email provider. Live Mongo/Redis
worker recovery and provider delivery have not been exercised by these tests.
