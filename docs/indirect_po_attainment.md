# Indirect PO Attainment

Route: `/admin/reports/indirect-po`. API: `/api/reports/indirect-po`.

This report reads explicit questionnaires and aggregate response evidence, independently of direct assessments. No provider calls, assessment marks, student names, final PO blending, or inferred survey scores are used. It is a report and scoring adapter, not a survey-collection application. An institute with no configured questionnaire sees setup guidance rather than invented attainment. Existing course-exit assessment records are counted separately and excluded: their question/CO marks cannot safely be assumed to be Likert ratings.

## Input contract (version 1)

`indirectSurveys` requires ObjectId `_id`, `institute_id`, `programme_id`, `batch_id`; optional integer `semester`; text `title`, `period`, `category` (e.g. graduate, employer, alumni). The programme and batch must belong to the institute and to one another. `eligible_count` is the invited eligible population, not inferred enrolment. Missing/inconsistent populations make coverage unknown and results provisional.

Example questionnaire (IDs below are illustrative, not inserted into any live dataset):

```json
{
  "title": "Graduate exit feedback",
  "period": "2026-27",
  "category": "graduate",
  "eligible_count": 50,
  "scoring": {
    "version": 1,
    "normalization": "linear_range",
    "aggregation": "question_mean",
    "minimum_responses": 10,
    "minimum_response_rate": 50
  },
  "questions": [{
    "id": "Q1",
    "text": "I can apply engineering knowledge",
    "minimum": 1,
    "maximum": 5,
    "step": 1,
    "reverse": false,
    "po_weights": {"PO1": 3, "PO2": 1}
  }]
}
```

Each question has a unique stable ID, text, explicit finite minimum/maximum/step, a boolean reverse flag and explicit 0–3 mapping weights. PO codes must exist in the programme's documented PO definitions. PSO and undeclared codes are rejected. At least one positive mapping is required per question. Scales support at most 21 rating levels. Questionnaires support at most 100 questions; bounded report builds support 1,000 surveys and 100,000 response records per survey. Limits fail explicitly rather than silently truncate.

`indirectSurveyResponses` requires ObjectId `institute_id` and `survey_id`, `status: "submitted"`, `eligible: true`, a non-empty pseudonymous `respondent_key`, and `ratings: {"Q1": 4}`. Do not use names/emails as respondent keys. Keys are used only to detect duplicates and unique response counts and never stored in report snapshots. All duplicate submitted records for a key within a survey are excluded. Deleted records are excluded from the source query. Drafts, missing keys, unconfirmed eligibility, missing answers and invalid/out-of-range/off-step ratings have separate exclusion reasons. Unknown answer fields are ignored.

The two collection names are registered with the existing report source invalidation layer. Every document must carry `institute_id` so tenant ownership can be captured for inserts, edits and deletions. Import through the application's database wrapper; external imports bypassing the wrapper must explicitly invalidate the institute's source revision or request a rebuild. Recommended import-side indexes: surveys `(institute_id, programme_id, batch_id)` and responses `(institute_id, survey_id, status)`. The report intentionally does not create or modify production survey data or indexes on read.

## Formula and boundaries

For a valid rating `x`, score = `100 * (x-min)/(max-min)`; reverse scoring = `100-score`. A minimum rating is a real zero, unlike a missing answer. Question score is the mean of valid normalized ratings. Survey PO score is `sum(question score * positive PO weight) / sum(positive PO weights)`.

Example: Q1 mean rating 5 on 1–5 gives 100%; reverse Q2 mean rating 2 gives 75%. Weights 3 and 1 produce PO1 = 93.75%. These are feedback scores, not direct CO target attainment levels or an accreditation-standard formula.

All required mapped question means must be publishable before a PO score is released. This prevents exposing a suppressed question by subtracting overlapping PO results. Every mapped question must meet the explicitly configured minimum responses and response rate before a target verdict is issued. Unknown population or insufficient coverage keeps scores provisional. No implicit cross-survey aggregation exists: survey, respondent category, period and programme remain distinct, even when PO codes match. A configured cross-survey policy and a legacy CO-proxy adapter remain separate future extensions; neither is guessed or applied here.

Privacy uses existing report policy: under 10 valid respondents hides scores and counts; 10–39 is flagged low-number. A histogram is entirely hidden if any populated rating bin is below 10, including complementary bins. Names, keys, raw individual responses and free text do not enter the saved payload. Exclusion counts are shown only for a survey with at least 10 valid submissions. Counts of survey submissions must not be labelled unique institute students.

The institute target is `reportTargets.kpi = indirect_po_attainment`, using the existing `/reports/targets/{kpi}` administration endpoint. No default target is guessed; a missing target yields no met/not-met verdict. It is separate from PO/PSO targets and the committee's six measures. Final direct/indirect blend weights do not apply to this report.

## Saved report and UI

The dedicated report worker builds kind `indirect-po`, fenced by source revision and lease, then publishes via the existing immutable/chunked snapshot store. No dependency on consolidated CO or direct PO. Scope is programme/batch/optional semester. Period/category/survey/search/page filter the saved snapshot without recomputation. Account changes cancel outstanding requests; the UI does not reuse a previous account's response. First load, updating, failed-build, stale snapshot and empty-data states are explicit.

The UI includes aggregate cards, survey × PO heatmap, selected-survey PO bars with target marker, coverage panel, expandable question distributions and exclusions. Eight surveys per page keep scrolling bounded; all matching surveys are available across pages and in exports. Heatmap shades represent score ranges, independently of the configured target verdict. On narrow screens the matrix scrolls within its card rather than widening the page.

Excel/PDF require the exact tenant/scope/kind-bound snapshot ID. Exports ignore pagination and retain all matching survey PO results, question scales/weights/distributions, coverage, exclusions, target record, method and source provenance. PDF rejects over 2,000 question rows rather than truncating; Excel is the fallback. Spreadsheet labels are literal strings and PDF text is escaped.

## Validation

Tests cover known weighted/reverse math, several scales, true zero, missing/invalid items, duplicates, per-question coverage, suppression and histogram inference, explicit configuration, indirect-only data, tenant/kind isolation, complete exports and safe strings. Browser QA uses synthetic in-memory fixtures through production routers, without application startup or AI workers. Live dataset verification is read-only and records aggregate availability only.
