# Question Paper Quality dashboard

Implemented 13 December 2026. Location: Institute Admin → Reports → Question Paper Quality, `/admin/reports/question-paper-quality`.

## Six approved phases

1. Inspect existing saved papers, generation blueprints, exam paper versions and faculty question-to-CO allocations; audit DU read-only.
2. Preserve available structured question metadata during the existing save/edit flow, normalize sources and bind metadata to paper content.
3. Preview in the existing reports theme with marks, CO links, available Bloom/difficulty, metadata readiness and question evidence.
4. Implement scoped paper selection, graphs, chart-to-explorer selection, missing-field filters, eight-row pagination and a question drawer.
5. Add matching, source-pinned Excel/PDF exports with complete-paper summaries and filtered explorer rows.
6. Run isolated backend/browser checks, live DU read-only checks, production build and visual export/mobile review.

## What the report means

This describes paper design and recorded evidence, not an academic approval, accreditation decision or quality score. CO links are not CO attainment. Section Bloom settings and CO-level metadata never substitute for question-level Bloom tags. Intended difficulty labels are separate from observed difficulty based on student responses. This release does not calculate item discrimination, reliability or student-response difficulty. Complete syllabus coverage is withheld without a syllabus denominator and reviewed mappings; recorded unit labels can be graphed without implying full coverage.

Research basis: [CMU assessment/objective alignment](https://www.cmu.edu/teaching/designteach/design/assessments.html) and [University of Washington item analysis](https://www.washington.edu/assessment/scanning-scoring/scoring/reports/item-analysis/). No universal Bloom or difficulty distribution is imposed. Comparisons use only a valid saved blueprint.

## Sources and calculation rules

One course offering and paper are selected at a time. Programme/department/batch/semester filters reuse existing course catalogue validation. Both a locally owned subject and local faculty identity are required for paper selection, including legacy records without institute IDs. Explicit foreign-institute records, deleted papers and invalid scope references are excluded. A course is bounded to 200 saved papers and 200 exam records; a paper to 1,000 question rows and 1 MB of analysed editor content. Reads never load student profiles, answer scripts or transcripts, start extraction, queue reports or grade answers.

- **Saved generated paper:** use a bound `quality_metadata` blueprint. Preserve question label/text/marks, CO tags, Bloom and optional difficulty/topic/unit fields. Answers, working and diagrams are not copied into report metadata. Provenance is explicitly unconfirmed.
- **Legacy/stale saved paper:** recover only unambiguous explicit printed Q labels, `[n Marks]` and CO tags. Do not infer Bloom/difficulty or required attempt rules from wording. Ambiguous labels/marks remain missing. A changed metadata binding produces an explicit review warning.
- **Uploaded exam:** reuse `report_assessment_coverage.assessment`, including paper-version checks, saved choice rules and CO mark allocations. Stale rubrics publish no question allocations. Legacy unversioned rubric provenance remains visible. Question text is attached only when existing safe mapping resolution succeeds.

Graphs count offered questions and known offered marks; alternatives can therefore exceed required attempt marks. Required marks are computed only from valid structured attempt rules or a complete verified rubric. The header's declared total remains a separate field. Duplicate labels in a section withhold unreliable distributions; labels repeated in different sections remain distinct. Multi-CO tags without saved allocations never split marks equally or allocate the complete question to each CO. Explicit zero CO allocation remains zero and is not counted as a positive link. Missing question fields remain unknown; valid numeric zero is not replaced by missing. Metadata completeness requires marks, valid CO links, Bloom, difficulty, topic/unit and no validation issues; it is not approval.

Section planned marks appear only for valid percentage settings and matching non-choice required/offered totals. Out-of-blueprint Bloom tags are retained and flagged by count, rather than overwritten. Incomplete question marks are disclosed alongside graphs of known marks.

## Generation/save integration

`qualityMetadata.js` carries the available generation blueprint, planned sections and original generated HTML. `paper_quality_metadata.py` whitelists and bounds the payload, strips answer fields and stores a SHA-256 content binding. The existing editor loads/preserves this optional metadata on reopen. Faculty edits keep the original anchor, so new content cannot silently reuse old tags. The normal image-upload transformation remaps a valid original binding to the server-processed saved HTML; isolated tests cover this through real save/edit routes. Exact HTML binding also catches equation/superscript/layout edits; it can conservatively require review for formatting-only changes.

No full question-metadata editor, AI inference or new generation prompt is introduced. Large papers beyond the analysis limit can still use the normal save flow without optional report metadata. Original documents, grades and evaluation parameters are not modified by report reads.

## API and exports

- GET `/reports/question-paper-quality`: course/paper selection, complete paper summaries and question rows.
- GET `/reports/question-paper-quality/export` and `/pdf`: same academic/paper scope with observed report revision; changed content, rubric or metadata rejects with 409.

Existing college Institute Admin and tenant checks apply server-side. Search and missing-field controls affect the explorer and exported question rows; charts and summary sheets always describe the complete selected paper. Downloads label these scopes explicitly and include unknown values, source status, revision and method. Excel adds section, CO and metadata distribution tables and stores strings as literal text. PDF repeats table headers and escapes user content. A report revision is a deterministic content digest, not an assertion of institutional approval. This read-only bounded report does not need a new worker or global database wrapper change.

## DU readiness and verification

DU audit found 37 active course offerings and three saved papers. The exam lookup was capped at 401 rows for the audit and is not a complete institution-wide exam count. A selected Data Science saved paper has 35 readable rows, 50 offered marks, a header declaring 50 and links to five COs. Required attempt marks cannot be certified from its legacy content. All 35 rows lack usable question-level Bloom, difficulty, topic and unit metadata. The report displays those gaps; no tags or student data were fabricated.

Artifacts are in `C:\Users\vimal\Downloads\question-paper-quality-preview-20261213`. Synthetic fixtures demonstrate populated graphs and blueprint comparisons separately from real DU screenshots. Browser verification uses the production frontend plus actual API/service over both isolated synthetic data and a mutation-blocked adapter for real DU. It exercises graphs, chart selection, drawer, pagination, filters, matching Excel/PDF, legacy unknowns and mobile layout. No paid AI calls, live source writes or deployment are included.

Focused verification: 43 backend feature/coverage checks and 24 frontend shared-report/feature checks passed; production build generated 133 routes. Save/edit API tests stub document upload and generation so they incur no external calls.

Broader legacy tests are not all green: `test_question_paper.py` requests real `test_db` fixtures and was refused by the offline guard. `test_paper_versions.py` has 20 fixture errors referencing removed `gemini.increment_institute_gemini_tokens`; `test_paper_quality.py::test_the_download_contains_the_editors_edits_and_equations` uses `object()` as its DB fixture although the existing DOCX route reads institute type. That broader paper-quality/marks run had 63 passes and one fixture failure. These old test fixtures and the unrelated extraction/DOCX paths were not changed to disguise these limitations.

D: remains nearly full. Verification reused the existing C:-backed `.cache/outcome-trends-external` build directory with project and build-dependency `NODE_PATH` entries. This is local verification setup, not a deployment configuration change.
