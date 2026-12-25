# CO PSO mapping editor Phase 1

Faculty open **Subjects → subject CO editor → Programme Specific Outcomes (PSO)**.
The existing editor at `/faculty/subjects/co?subject=<id>` now loads both PO and
PSO definitions from the course's own programme. Separate tabs edit the existing
`co_po_matrix` field; no second storage format or duplicated attainment formula
was introduced. Explicit legacy PSO definitions in the generic programme PO list
are recognized by the same definition reader used by the PSO report.

## Save and data rules

- New scoped GET/PUT `/subject/{id}/outcome-mapping` accepts institute admins or
  the assigned faculty member, using the existing subject report access guard.
  Faculty cannot use it to edit credits, allocations or institute metadata.
- The payload includes CO definitions, the complete mapping draft and an opaque
  optimistic token covering mappings, COs, programme definitions and assignment.
  Stale edits return 409; malformed/undefined mappings return 422.
- Only integer 0, 1, 2 or 3 is accepted. An omitted cell stays missing; zero is an
  explicit recorded absence of correlation. Missing input never becomes zero.
- Refreshing rows preserves PO and PSO values. Renaming a CO carries its mapping;
  removing a CO removes that row from the submitted draft. Invalid saved outcome
  columns remain visible for correction rather than being silently discarded.
- Excel import supports defined PSO columns alongside POs. Blank spreadsheet
  cells preserve saved values; zero records no mapping. Clearing a cell to
  missing is available explicitly in the editor dropdown.
- Actual saves pass through the existing reporting database wrapper and outbox;
  unchanged saves do not write or invalidate reports. CO statement changes retain
  the existing bounded register history. This does not add CO approval.
- The shared sidebar has an opt-in responsive fix for this editor route only;
  its desktop sidebar no longer consumes the phone viewport.

## Verification

Offline backend: 62 checks passed across the new mapping service and existing
direct PO/PSO report suites. Frontend: 32 mapping/import checks passed, plus 12
login/email regressions. A production build passed; final responsive changes are
also included in the final build verification.

A real Chromium editor was connected to the real FastAPI handlers backed by
fake Mongo collections on loopback. An assigned teacher entered fresh PSO
weights, saved, reloaded and produced the expected 75% PSO result through the
existing calculation engine. PO mappings were preserved. Explicit zero remained
recorded; removing one required pair produced an unavailable result. Desktop and
phone captures are in `D:/LMS github/output/co-pso-phase1/` with request evidence.

No actual university data, SMTP, paid AI calls or production deployment was used.
Live Mongo/Redis worker delivery is not claimed by this fixture verification.
