"""OBE By View, step 2: the calculation engine. Hand-worked numbers, a fake database, no network. Things that must hold:
a student's CO % is the exact exam-weighted mean (never banded), Indirect blends in only when it exists, PO % follows the
CO-PO weights over the COs the student has a result for, the program-wise PO is weighted by credits, passed-only and
completed-only averages leave everyone else out, unmatched answer sheets are reported (never dropped), and nothing is written.

Worked example used throughout (weights 80 Direct / 20 Indirect):
  Exam A (weight 40): CO1 30/50 = 60%, CO2 40/50 = 80%      Exam B (weight 60): CO1 90/100 = 90%
  Direct CO1 = (40x60 + 60x90) / 100 = 78      Direct CO2 = 80
  Survey (Indirect): CO1 4/5 = 80%  ->  CO1 = 0.8x78 + 0.2x80 = 78.4      CO2 has no survey -> 80 (100% Direct)
  Matrix CO1: PO1=3, PO2=1   CO2: PO1=1   ->  PO1 = (78.4x3 + 80x1) / 4 = 78.8      PO2 = 78.4"""
import asyncio

import pytest
from bson import ObjectId

from app.services import obe_student_attainment as eng
from app.services import obe_views as views
from tests.test_bulk_update_apply import Db

INSTITUTE, PROGRAMME, BATCH, OTHER_BATCH = ObjectId(), ObjectId(), ObjectId(), ObjectId()
W = {"direct_weight": 80.0, "indirect_weight": 20.0}
DIRECT_ONLY = {"direct_weight": 100.0, "indirect_weight": 0.0}
MATRIX = {"CO1": {"PO1": 3, "PO2": 1}, "CO2": {"PO1": 1}}
TARGETS = [
    {"level": 3, "min_percentage": 70, "max_percentage": 100, "comparision_percentage": 60},
    {"level": 2, "min_percentage": 60, "max_percentage": 69.99, "comparision_percentage": 60},
    {"level": 1, "min_percentage": 40, "max_percentage": 59.99, "comparision_percentage": 60},
]


def run(coro):
    return asyncio.run(coro)


def approx(value, expected):
    assert value == pytest.approx(expected, abs=1e-6)


MARKS = [
    {"weightage": 40, "is_indirect": False, "co": {"CO1": (30, 50), "CO2": (40, 50)}},
    {"weightage": 60, "is_indirect": False, "co": {"CO1": (90, 100)}},
    {"weightage": 100, "is_indirect": True, "co": {"CO1": (4, 5)}},
]


# ---- Student CO % and PO % ------------------------------------------------------------------------------------------------------

def test_co_percent_is_the_exact_weighted_mean_blended_with_the_indirect_survey():
    co = eng.student_co_percents(MARKS, W)
    approx(co["CO1"]["direct"], 78.0)
    approx(co["CO1"]["indirect"], 80.0)
    approx(co["CO1"]["percent"], 78.4)
    approx(co["CO2"]["percent"], 80.0)                       # no survey for CO2: 100% Direct, not 80% of 80
    assert co["CO2"]["indirect"] is None


def test_with_direct_only_weights_the_survey_changes_nothing():
    approx(eng.student_co_percents(MARKS, DIRECT_ONLY)["CO1"]["percent"], 78.0)


def test_a_co_tested_only_by_the_survey_has_no_result():
    only_survey = [{"weightage": 100, "is_indirect": True, "co": {"CO1": (4, 5)}}]
    assert eng.student_co_percents(only_survey, W) == {}


def test_a_zero_max_is_ignored_not_divided_by():
    assert eng.student_co_percents([{"weightage": 50, "is_indirect": False, "co": {"CO1": (0, 0)}}], W) == {}


def test_all_zero_weights_fall_back_to_a_plain_mean():
    approx(eng.weighted_percent([(0, 60.0), (0, 80.0)]), 70.0)
    assert eng.weighted_percent([]) is None


def test_po_percent_and_its_0_to_3_level():
    po = eng.student_po_percents(eng.student_co_percents(MARKS, W), MATRIX)
    approx(po["PO1"]["percent"], 78.8)
    approx(po["PO1"]["level"], 78.8 * 3 / 100)
    approx(po["PO2"]["percent"], 78.4)


def test_po_leaves_out_cos_the_student_has_no_result_for_and_zero_weights():
    co = {"CO1": {"percent": 50.0}}                          # no CO2 result at all
    po = eng.student_po_percents(co, {"CO1": {"PO1": 2}, "CO2": {"PO1": 3, "PO2": 0}})
    approx(po["PO1"]["percent"], 50.0)                       # CO2's weight 3 is not in the denominator
    assert "PO2" not in po                                   # a PO that nothing maps to is left out, not 0


def test_cohort_level_is_the_share_of_students_at_the_comparison_percent():
    students = [{"CO1": {"percent": p}} for p in (80, 65, 50, 30)]   # 2 of 4 at or above 60 -> 50% -> band level 1
    out = eng.cohort_levels(students, ["CO1"], TARGETS, 1.8)["CO1"]
    assert (out["students_above"], out["students"], out["achievement_percent"], out["level"]) == (2, 4, 50.0, 1)
    assert out["attained"] is False
    assert eng.cohort_levels(students, ["CO1"], [], 1.8) is None


# ---- who passed ----------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("grade,percentage,expected", [
    ("A", None, (True, "grade")), ("u", 90.0, (False, "grade")), ("AB", None, (False, "grade")), ("FAIL", None, (False, "grade")),
    (None, 55.0, (True, "percentage")), (None, 39.9, (False, "percentage")), (None, None, (None, None))])
def test_pass_status(grade, percentage, expected):
    assert eng.pass_status(grade, percentage) == expected


# ---- matching an answer id to a student -------------------------------------------------------------------------------------------

def stu(enrollment, roll=None, **extra):
    return {"_id": ObjectId(), "enrollment_no": enrollment, "roll_no": roll, "name": f"S-{enrollment}", **extra}


def test_enrollment_no_wins_then_roll_no_ignoring_case_and_spaces():
    a, b = stu("EN001", "7"), stu("EN002", "8")
    index = eng.IdentityIndex([a, b])
    assert index.resolve(" en001 ")[0] is a
    assert index.resolve("8")[0] is b


def test_a_shared_key_is_ambiguous_and_an_unknown_one_is_not_found():
    index = eng.IdentityIndex([stu("EN1", "7"), stu("EN2", "7")])
    assert index.resolve("7") == (None, "ambiguous")
    assert index.resolve("zzz") == (None, "not_found")
    assert index.resolve("  ") == (None, "missing_id")


def test_students_enrolled_in_the_course_are_tried_before_the_whole_programme():
    enrolled, outsider = stu("EN1", "7"), stu("EN2", "7")
    index = eng.IdentityIndex([enrolled], [enrolled, outsider])
    assert index.resolve("7")[0] is enrolled                 # roll 7 is ambiguous programme-wide, not among the enrolled


def test_a_roll_number_never_matches_a_student_outside_the_course_but_an_enrollment_number_does():
    outsider = stu("EN9", "42")
    index = eng.IdentityIndex([], [outsider])
    assert index.resolve("42") == (None, "not_found")        # roll numbers repeat between batches
    assert index.resolve("en9")[0] is outsider


# ---- one course, assembled -----------------------------------------------------------------------------------------------------

def subject(**extra):
    return {"_id": ObjectId(), "subject_name": "Maths", "subject_code": "M1", "credits": 4, "semester": 1,
            "programme_id": PROGRAMME, "batch_id": BATCH, "co_po_matrix": MATRIX, **extra}


def course(entries, weights=W, sections=None, grades=None, targets=TARGETS, **subject_extra):
    """entries: {raw_id: marks list}. One synthetic exam per marks entry would blur the example, so each student gets
    the MARKS shape expanded back into exams."""
    exams = [{"weightage": m["weightage"], "is_indirect": m["is_indirect"], "students": {}} for m in MARKS]
    for raw_id, marks in entries.items():
        for exam, m in zip(exams, marks):
            exam["students"][raw_id] = {"name": raw_id, "co": m["co"]}
    people = [stu("EN1", "1"), stu("EN2", "2"), stu("EN3", "3")]
    index = eng.IdentityIndex(people)
    sec = {str(people[0]["_id"]): "A", str(people[1]["_id"]): "B"}
    return eng.build_course_result(subject(**subject_extra), exams, weights, index, sections or sec, grades or {}, targets, 1.8), people


def test_a_course_result_carries_each_student_with_section_grade_and_matching():
    result, people = course({"EN1": MARKS, "EN2": MARKS, "ghost": MARKS},
                            grades={"en1": {"grade": "A", "percentage": 80.0}, "en2": {"grade": "U", "percentage": 20.0}})
    by = {s["answer_id"]: s for s in result["students"]}
    assert by["EN1"]["section"] == "A" and by["EN2"]["section"] == "B"
    assert by["EN1"]["passed"] is True and by["EN2"]["passed"] is False and by["ghost"]["passed"] is None
    assert by["EN1"]["student_id"] == str(people[0]["_id"])
    assert result["unmatched_students"] == [{"answer_id": "ghost", "reason": "not_found"}]      # reported, not dropped
    assert by["ghost"]["matched"] is False and by["ghost"]["key"] == "id:ghost"                  # and still has numbers
    assert by["ghost"]["section"] == eng.UNASSIGNED
    approx(by["EN1"]["po"]["PO1"]["percent"], 78.8)
    assert result["status"] == "ok" and result["has_indirect"] is True


def test_a_course_with_no_matrix_still_has_co_results_and_says_so():
    result, _ = course({"EN1": MARKS}, co_po_matrix={})
    assert result["status"] == "no_matrix" and result["students"][0]["po"] == {}
    assert result["students"][0]["co"]["CO1"]["percent"] is not None


def test_a_course_with_no_level_bands_still_has_student_numbers_but_no_cohort_level():
    result, _ = course({"EN1": MARKS}, targets=[])
    assert result["cohort"] is None and result["students"][0]["po"]


# ---- the views -----------------------------------------------------------------------------------------------------------------

def varied(marks_pct, grade, raw_id, sec=None):
    """A student whose CO1 and CO2 are both `marks_pct`% in one direct exam."""
    return {"key": raw_id, "student_id": raw_id, "answer_id": raw_id, "matched": True, "name": raw_id, "enrollment_no": raw_id,
            "roll_no": raw_id, "section": sec or "A", "grade": grade, "percentage": None, "pass_basis": "grade",
            "passed": None if grade is None else grade not in ("U", "F"), "is_completed": None,
            "co": {"CO1": {"percent": marks_pct, "direct": marks_pct, "indirect": None},
                   "CO2": {"percent": marks_pct, "direct": marks_pct, "indirect": None}},
            "po": {"PO1": {"percent": marks_pct, "level": marks_pct * 3 / 100}}}


def cr_of(students, name="Maths", credits=4, batch=BATCH):
    return {"subject_id": name, "name": name, "code": name, "credits": credits, "semester": 1, "batch_id": batch,
            "programme_id": PROGRAMME, "course_type": None, "status": "ok", "weights": W, "co_codes": ["CO1", "CO2"],
            "po_codes": ["PO1"], "co_target": 1.8, "targets": TARGETS, "cohort": None, "students": students,
            "unmatched_students": [], "duplicate_answers": [], "has_indirect": False}


STUDENTS = [varied(80, "A", "s1", "A"), varied(60, "B", "s2", "A"), varied(20, "U", "s3", "B"), varied(50, None, "s4", "B")]


def test_course_wise_averages_everyone_and_separately_the_students_who_passed():
    out = views.course_view(cr_of(STUDENTS))
    assert out["counts"] == {"total": 4, "passed": 2, "failed": 1, "unknown": 1, "pass_percent": 66.67}
    everyone = out["all"]["po"]["PO1"]
    assert (everyone["percent"], everyone["students"]) == (52.5, 4)
    assert everyone["level"] == pytest.approx(1.575, abs=0.01)             # 52.5 x 3 / 100, shown to 2 places
    assert out["passed"]["po"]["PO1"]["percent"] == 70.0 and out["passed"]["po"]["PO1"]["students"] == 2


def test_the_passed_view_of_a_course_nobody_passed_is_empty_not_zero():
    out = views.course_view(cr_of([varied(20, "U", "s3")]))
    assert out["passed"]["po"] == {} and out["counts"]["pass_percent"] == 0.0


def test_section_wise_splits_the_course_per_section():
    sections = {s["section"]: s for s in views.section_view(cr_of(STUDENTS))["sections"]}
    assert sections["A"]["po"]["PO1"]["percent"] == 70.0 and sections["A"]["counts"]["total"] == 2
    assert sections["B"]["po"]["PO1"]["percent"] == 35.0 and sections["B"]["counts"]["unknown"] == 1
    assert sections["A"]["cohort"]["CO1"]["achievement_percent"] == 100.0           # both A students are at or above 60
    assert sections["B"]["cohort"]["CO1"]["achievement_percent"] == 0.0


def test_student_wise_lists_each_student_with_rounded_values():
    rows = views.student_view(cr_of(STUDENTS))["students"]
    assert [r["name"] for r in rows] == ["s1", "s2", "s3", "s4"]
    assert rows[0]["po"]["PO1"] == {"percent": 80.0, "level": 2.4}


def test_program_wise_final_po_is_weighted_by_credits():
    a = cr_of([varied(80, "A", "s1")], "A", credits=4)
    b = cr_of([varied(50, "B", "s1")], "B", credits=2)
    only = views.program_students([a, b])[0]
    approx(only["po"]["PO1"]["percent"], (80 * 4 + 50 * 2) / 6)                      # = 70
    assert only["courses"] == 2


def test_program_wise_averages_only_over_courses_where_the_po_is_mapped():
    a = cr_of([varied(80, "A", "s1")], "A", credits=4)
    b = cr_of([{**varied(50, "A", "s1"), "po": {}}], "B", credits=6)                  # PO1 is not mapped in course B
    approx(views.program_students([a, b])[0]["po"]["PO1"]["percent"], 80.0)


def test_a_zero_credit_course_weighs_nothing_and_is_listed():
    a = cr_of([varied(80, "A", "s1")], "A", credits=4)
    z = cr_of([varied(10, "A", "s1")], "Z", credits=0)
    row = views.program_students([a, z])[0]
    approx(row["po"]["PO1"]["percent"], 80.0)
    assert row["zero_credit_courses"] == ["Z"]


def test_completion_is_the_flag_when_set_else_no_failed_course():
    clean = cr_of([varied(80, "A", "ok"), varied(70, "A", "backlog"), varied(70, "A", "forced")])
    other = cr_of([varied(80, "A", "ok"), varied(20, "U", "backlog"), {**varied(20, "U", "forced"), "is_completed": True}], "B")
    rows = {r["key"]: r for r in views.program_students([clean, other])}
    assert rows["ok"]["completed"] and rows["ok"]["completed_source"] == "derived"
    assert not rows["backlog"]["completed"] and rows["backlog"]["failed_courses"] == 1
    assert rows["forced"]["completed"] and rows["forced"]["completed_source"] == "flag"


def test_batch_wise_compares_batches_using_only_students_who_completed():
    old = cr_of([varied(80, "A", "o1"), varied(60, "A", "o2"), varied(10, "U", "o3")], batch=OTHER_BATCH)
    new = cr_of([varied(90, "A", "n1")], "Maths", batch=BATCH)
    batches = {OTHER_BATCH: {"batch_name": "CSE 2021-25"}, BATCH: {"batch_name": "CSE 2022-26", "start_year": 2022, "end_year": 2026}}
    rows = views.batch_view([old, new], batches)["batches"]
    assert [r["name"] for r in rows] == ["CSE 2021-25", "CSE 2022-26"]               # oldest first
    assert rows[0]["students"] == 3 and rows[0]["completed"] == 2 and rows[0]["po"]["PO1"]["percent"] == 70.0
    assert rows[0]["completion_percent"] == 66.67 and rows[1]["po"]["PO1"]["percent"] == 90.0


@pytest.mark.parametrize("name,expected", [
    ("CSE 2022-26", (2022, 2026)), ("2021-2025", (2021, 2025)), ("Batch 1999-03", (1999, 2003)), ("no years", (None, None))])
def test_batch_years_are_read_from_the_name_only_when_not_saved(name, expected):
    assert views.batch_years({"batch_name": name}) == expected
    assert views.batch_years({"batch_name": name, "start_year": 2030, "end_year": 2034}) == (2030, 2034)


def test_averages_view_gives_course_and_program_counts_and_averages():
    out = views.averages_view([cr_of(STUDENTS)])
    assert out["courses"][0]["counts"]["total"] == 4
    assert out["courses"][0]["passed_average"]["po"]["PO1"]["percent"] == 70.0
    assert out["program"]["students"] == 4 and out["program"]["completed"] == 3     # s3 failed; s4 has no grade, so not a fail
    assert out["program"]["completed_average"]["PO1"]["students"] == 3


def test_views_of_a_course_that_could_not_be_worked_out_are_empty_not_errors():
    waiting = {**cr_of([]), "status": "pending_review", "targets": [], "co_codes": [], "po_codes": []}
    assert views.course_view(waiting)["counts"]["total"] == 0
    assert views.course_view(waiting)["all"]["po"] == {}
    assert views.averages_view([waiting])["program"]["completion_percent"] is None


# ---- the loader (fake database) ----------------------------------------------------------------------------------------------------

def sheet(exam, sid, marks, **extra):
    """An evaluated answer sheet: one question per CO, out of 100."""
    doc = {"_id": ObjectId(), "exam_id": exam["_id"], "student_id": sid, "student_name": sid, "evaluation_status": "evaluated",
           "questionwise_marking": [{"question_no": i + 1, "flags": {}, "cos": [{"co_code": co, "ai_marks": m, "max_marks": 100}]}
                                    for i, (co, m) in enumerate(marks.items())]}
    doc.update(extra)
    return doc


def world(answers=(), exams=1, transcripts=(), indirect=False):
    sub = subject()
    evals = [{"_id": ObjectId(), "subject_id": sub["_id"], "folder_name": f"E{i}", "weightage": 100 // exams,
              "is_course_exit_summary": indirect and i == exams - 1} for i in range(exams)]
    people = [stu("EN1", "1", institute_id=INSTITUTE, programme_id=PROGRAMME),
              stu("EN2", "2", institute_id=INSTITUTE, programme_id=PROGRAMME)]
    db = Db(subjectDetails=[sub], newsavedDocs=evals, answerDetails=[a(evals[0]) if callable(a) else a for a in answers],
            programmeDetails=[{"_id": PROGRAMME, "targets": TARGETS, "coAttainmentTarget": 1.8}],
            studentDetails=people, StudentSubjectRelationModel=[
                {"student_id": people[0]["_id"], "subject_id": sub["_id"], "section": "A"},
                {"student_id": people[1]["_id"], "subject_id": sub["_id"]}],
            academic_transcripts=list(transcripts))
    return db, sub, evals, people


def compute(db, sub, weights=DIRECT_ONLY):
    roster = run(eng.load_roster(db, INSTITUTE, PROGRAMME))
    return run(eng.compute_course(db, INSTITUTE, sub, weights, roster))


def transcript(sid, grade, subject_name="Maths"):
    return {"institute_id": INSTITUTE, "student_id": sid, "batch_id": BATCH, "semester_no": 1,
            "subjects": [{"subject": subject_name, "grade": grade, "marks": 70}]}


def test_the_loader_reads_students_sections_and_transcript_grades_and_writes_nothing():
    db, sub, evals, people = world(transcripts=[transcript("EN1", "A"), transcript("EN2", "U")])
    db.c["answerDetails"].docs = [sheet(evals[0], "EN1", {"CO1": 80, "CO2": 60}), sheet(evals[0], "EN2", {"CO1": 40})]
    result = compute(db, sub)
    by = {s["answer_id"]: s for s in result["students"]}
    assert by["EN1"]["section"] == "A" and by["EN2"]["section"] == eng.UNASSIGNED
    assert by["EN1"]["passed"] is True and by["EN2"]["passed"] is False and by["EN1"]["pass_basis"] == "grade"
    approx(by["EN1"]["po"]["PO1"]["percent"], (80 * 3 + 60 * 1) / 4)
    assert result["unmatched_students"] == [] and result["status"] == "ok"
    assert all(col.updates == 0 for col in db.c.values())


def test_a_stale_transcript_is_ignored_and_the_live_course_grade_is_used(monkeypatch):
    db, sub, evals, _ = world(transcripts=[{**transcript("EN1", "U"), "is_stale": True}])
    db.c["answerDetails"].docs = [sheet(evals[0], "EN1", {"CO1": 80})]

    async def live(_db, subject_id, institute_id):
        return {"students": [{"student_id": "EN1", "course_grade": "B", "composite_percentage": 66.0, "is_partial": False}]}, 200
    monkeypatch.setattr("app.api.routers.subject_results._get_subject_results", live)
    student = compute(db, sub)["students"][0]
    assert student["grade"] == "B" and student["passed"] is True


def test_with_no_grade_anywhere_the_student_is_unknown_not_failed(monkeypatch):
    db, sub, evals, _ = world()
    db.c["answerDetails"].docs = [sheet(evals[0], "EN1", {"CO1": 80})]

    async def nothing(_db, subject_id, institute_id):
        return {"error": "x"}, 404
    monkeypatch.setattr("app.api.routers.subject_results._get_subject_results", nothing)
    assert compute(db, sub)["students"][0]["passed"] is None


def test_absent_students_are_left_out_and_an_unmatched_sheet_is_reported():
    db, sub, evals, _ = world(transcripts=[transcript("EN1", "A")])
    db.c["answerDetails"].docs = [sheet(evals[0], "EN1", {"CO1": 80}), sheet(evals[0], "EN2", {"CO1": 10}, attendance_status="absent"),
                                  sheet(evals[0], "STRANGER", {"CO1": 50})]
    result = compute(db, sub)
    assert sorted(s["answer_id"] for s in result["students"]) == ["EN1", "STRANGER"]
    assert result["unmatched_students"] == [{"answer_id": "STRANGER", "reason": "not_found"}]


def test_a_second_sheet_for_the_same_student_in_one_exam_is_reported_not_silently_dropped():
    db, sub, evals, _ = world(transcripts=[transcript("EN1", "A")])
    db.c["answerDetails"].docs = [sheet(evals[0], "EN1", {"CO1": 80}), sheet(evals[0], "EN1", {"CO1": 20})]
    result = compute(db, sub)
    assert result["duplicate_answers"] == ["EN1"] and len(result["students"]) == 1


def test_a_pending_faculty_review_makes_the_course_pending_not_an_error():
    db, sub, evals, _ = world()
    db.c["answerDetails"].docs = [sheet(evals[0], "EN1", {"CO1": 80}, evaluation_status="pending_review")]
    assert compute(db, sub)["status"] == "pending_review"


def test_a_course_with_no_answer_sheets_is_no_data():
    db, sub, _, _ = world()
    result = compute(db, sub)
    assert result["status"] == "no_data" and result["students"] == []


def test_the_loader_blends_the_course_exit_survey_exam_as_indirect():
    db, sub, evals, _ = world(exams=2, indirect=True, transcripts=[transcript("EN1", "A")])
    db.c["answerDetails"].docs = [sheet(evals[0], "EN1", {"CO1": 70}), sheet(evals[1], "EN1", {"CO1": 100})]
    student = compute(db, sub, W)["students"][0]
    approx(student["co"]["CO1"]["percent"], 0.8 * 70 + 0.2 * 100)
