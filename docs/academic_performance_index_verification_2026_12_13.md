# Academic Performance Index verification

All six approved implementation phases are complete locally: source audit, explicit evidence/metric rules, comparison dashboard, durable calculation snapshots, named evidence and exports, verification.

DU live audit: three sixty-student synthetic cohorts, 1,440 transcripts and all eight programme semesters. Independently checked success counts: 55, 57 and 58 of 60; API 8.59, 9.14, 9.24; three-year average 8.99. The 2027 completion year is a projection. Source academic hashes were unchanged. Institutional API withholds results without genuine appeared/outcome evidence and rejects synthetic academic results. Missing final percentage does not trigger CGPA conversion.

Backend regression command: `pytest tests/test_academic_performance_index.py tests/test_semester_comparison.py tests/test_question_paper_quality.py tests/test_outcome_trends.py tests/test_outcome_heatmap.py -q -p no:cacheprovider -p tests.report_offline_guard`. 105 tests pass, including 28 API-specific tests. These are focused report checks, not the entire application suite.

Frontend regression command: `node --test scripts/test-reports-overview.mjs scripts/test-paper-quality.mjs scripts/test-outcome-trends.mjs`. All 18 checks pass. Production webpack build passes with 134 routes. The new report has a module/CSS loading boundary to prevent late protected-layout stylesheet hydration failures.

Production-browser checks pass for three cold loads, desktop charts, student/year/status filters, eight-semester detail, correctly filtered named Excel, the same-snapshot PDF, missing percentage evidence and 390px mobile layout. Institutional attendance/outcome editing is tested in an isolated synthetic QA database only. Attendance starts unconfirmed and every roster entry must be explicitly resolved before saving. Actor/tenant checks, named-access audit failure, evidence CAS, stale snapshot/export rules and source publication fences are covered by backend tests. No browser errors remain in the completed run.

Artifacts and reproducible local verification scripts: `C:\Users\vimal\Downloads\academic-performance-index-preview-20261213`. The guard blocks source mutations while allowing report artifacts and access logs; no AI services are called. Live measured uncached report generation was about 4.6 seconds and cached server-side reads about 0.9 seconds against remote MongoDB; these are observed samples, not an instant-load guarantee.
