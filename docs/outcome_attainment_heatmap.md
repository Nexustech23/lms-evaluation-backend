# CO / PO / PSO attainment heatmap

Implemented 11 December 2026. This report displays existing saved attainment calculations; it is separate from the Course–PO Mapping Matrix, which displays correlation weights.

## Location and interface

Institute Admin → Reports → CO / PO / PSO Attainment Heatmap, at `/admin/reports/outcome-attainment-heatmap`.

The six implementation phases cover the data audit, source projection API, visual design, interactive report, exports and verification. Separate CO, PO and PSO tabs share programme, department, batch and semester filters. Search, outcome selection, status filtering, attention sorting and pagination keep the main matrix compact. Selecting a cell opens a course chart with independent target markers, outcome statements and calculation evidence. Numeric values and text statuses accompany colours. Missing data and empty selections have explicit states. The table scrolls locally on narrow screens.

## Existing sources, not new formulas

`outcome_heatmap.py` projects completed `consolidated-co`, `direct-po` and `pso-attainment` snapshots. CO core fields support consolidated-co-v1 and v2; PO and PSO use their existing v1 rules. Unknown rules do not receive a current target verdict. No answer extraction, grading, AI or additional academic calculation is invoked.

CO cells use each course's saved attainment level and scale. CO1 statements across courses are not equivalent outcomes and are never averaged together. PO/PSO cells use existing course-level direct attainment percentages. Explicit zero mapping means no correlation; it is not zero attainment. A missing target produces no target verdict. One programme is selected at a time.

## Authority, freshness and privacy

Every read checks institute ownership, active scope, source manifest and report revision. PO/PSO evidence uses the exact frozen CO dependency referenced by the saved source. Missing or incompatible dependencies withhold publishable values. Changed source revisions can leave historical values visible in grey but do not show them as currently meeting targets.

Cell requests and exports pin the source report ID, family, academic scope and the revision observed by the page. A revision change rejects the request with 409 rather than silently exporting a different result. Search, status, sort and outcome filters match the visible report; pagination does not truncate exports.

Values supported by fewer than ten eligible students, or unknown coverage, are withheld. Coverage uses distinct anonymous keys with ready, finite CO evidence in the frozen source. PO/PSO coverage is the minimum of applicable positive-weight CO groups, not a claim that their membership is identical. Names, rolls, individual marks and private student payloads are not returned or cached. Hidden results also withhold calculation evidence that could reveal them. Summary counts refer to cells, not students.

A process-local cache stores only the public projection and anonymous coverage: at most eight entries, five-minute TTL, four MB per entry. Tenant/scope/family/source IDs are part of its key; current manifest authority/hash and revision are still checked. This does not change the application's database wrapper.

## Endpoints and execution

- GET `/reports/outcome-heatmap`: filtered and paginated matrix.
- GET `/reports/outcome-heatmap/cell`: pinned course evidence.
- GET `/reports/outcome-heatmap/export` and `/pdf`: pinned exports.
- POST `/reports/outcome-heatmap/rebuild`: explicit delegation to the existing source report job.

Ordinary GET requests never queue work, grade answers or mutate academic data. Rebuild uses the existing reporting worker/queue; it requires that infrastructure to run. This feature does not start workers or repair stalled source jobs. The DU audit found an older stalled CO job alongside a usable, current saved source; the source notes distinguish the job from the saved result.

Excel includes numeric matrix cells, statuses/evidence and method/provenance. PDF splits wide matrices into groups of eight outcomes, with repeated course headers. Export limits prevent unbounded documents. User-provided text is escaped or stored as literal spreadsheet text.

## DU read-only verification

DU `du.admin@gmail.com` had 37 course offerings at source revision 995. Existing synthetic demo records were read without reseeding:

| Family | Columns | Defined cells | Target met | Below target | Not mapped |
| --- | ---: | ---: | ---: | ---: | ---: |
| CO | 5 | 183 | 178 | 5 | 0 |
| PO | 11 | 407 | 395 | 11 | 1 |
| PSO | 2 | 74 | 74 | 0 | 0 |

A standalone read-only API run measured cold CO at 20.89 seconds, PO at 1.58 seconds, PSO at 1.09 seconds and warm CO at 0.87 seconds. These are observed local/network measurements, not a millisecond latency guarantee. Cold loading of the large existing CO snapshot remains a limitation.

Validation: 128 backend tests across heatmap and existing source/outbox tests; 25 frontend tests across heatmap, overview and shared report loading; production build generated all 131 routes. Browser verification uses the production frontend with real DU snapshot reads behind a read-only database adapter, rejects non-GET requests and blocks external traffic. It exercises tabs, evidence, pagination, search, outcome filtering, empty states, Excel, wide PDF and mobile layout. Artifacts are under `D:\LMS github\output\outcome-heatmap`.

Final browser verification passed on 12 December 2026 with no browser errors. It also reproduces the rapid search-clear plus PO-to-PSO transition that initially exposed a stale debounce callback; query changes now cancel and reschedule that callback against the current tab. PSO desktop and mobile screenshots were visually inspected. The seven-page, eleven-column PO PDF was rendered and reviewed, and the filtered Excel numeric value was checked against its pinned source.

No deployment, paid AI calls, source-data edits or repository-wide test claim is included in this verification.
