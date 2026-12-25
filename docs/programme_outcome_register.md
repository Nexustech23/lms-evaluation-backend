# Programme Outcome Register

Institute Admin → Reports → Programme Outcome Register (`/admin/reports/programme-outcome-register`).

This dashboard reads current programme definitions only. It does not read marks, perform attainment calculations, call AI or edit records. Institute-admin college access and ownership of programme/department filters are enforced. Deleted programmes are excluded, and programmes without outcomes remain visible.

The existing `programmeDetails.po` list supplies PO definitions. Explicit PSO-prefixed entries in this generic list are displayed as PSOs, never relabelled as POs. If a programme has an explicit `pso` list, its `pso_code`/description entries are read separately. This read support does not introduce a PSO editor, new schema write path or academic approval workflow. Missing PSOs are shown as missing; POs are never copied into PSOs. Department-level PSOs and historical versions are not inferred from programme-wide data.

The academic scope controls cards and per-programme PO/PSO count bars. Type, literal search and documentation status filter the paginated programme table and full downloads. A type is documented only when its entries have correctly typed codes, non-empty statements and no duplicate codes. For both types selected, documented requires both types; missing means both are absent; incomplete includes a missing counterpart. These are documentation checks, not academic approval.

API: `GET /reports/programme-outcome-register`, plus `/export` for Excel and `/pdf`. All exports preserve type/search/status/scope and include every matching programme, including explicit missing-family rows. Exports read current data on request. Spreadsheet strings are stored as text and PDF values are HTML escaped. Limits are 20,000 exported rows and 1,000 PDF rows. Responses use no-store. The optional attainment snapshot rollout flags and shared database wrapper are unchanged.
