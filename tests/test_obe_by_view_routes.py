"""OBE By View, step 3: the routes. A fake database answers; no network. Things that must hold: only an institute admin of a
college may ask, only about their own institute's courses, every view is access-logged (and withheld if the log cannot be
written), the cascading filters offer only what has something to report, and section assignment only touches existing
enrolments and says exactly which rows it could not apply."""
import asyncio

import pytest
from bson import ObjectId
from fastapi import HTTPException

from app.api.routers import reports_by_view as router
from app.core.rate_limit import reports_by_view_rate_limit
from app.services import obe_scope
from tests.test_obe_by_view_engine import MATRIX, TARGETS, sheet
from tests.test_reports_overview import ADMIN_USER, BATCH, INSTITUTE, OTHER_INSTITUTE, PROGRAMME, database

ADMIN = {"role": 2, "user_id": str(ADMIN_USER)}
PCT = {"CO1": 80, "CO2": 60}


def run(coro):
    return asyncio.run(coro)


def call(fn, **kwargs):
    kwargs.setdefault("identity", ADMIN)
    return run(fn(**kwargs))


def course(name="Maths", credits=4, semester=1, **extra):
    return {"_id": ObjectId(), "institute_id": INSTITUTE, "programme_id": PROGRAMME, "batch_id": BATCH, "semester": semester,
            "subject_name": name, "subject_code": name[:2].upper(), "credits": credits, "co_po_matrix": MATRIX,
            "is_deleted": False, **extra}


def student(enrollment, roll, **extra):
    return {"_id": ObjectId(), "institute_id": INSTITUTE, "programme_id": PROGRAMME, "enrollment_no": enrollment,
            "roll_no": roll, "name": f"Student {enrollment}", **extra}


def world(courses=1, with_answers=True):
    """courses Maths, Physics ...; students EN1 (section A, passes) and EN2 (no section, fails); one exam per course."""
    subjects = [course(["Maths", "Physics", "Chemistry"][i], credits=[4, 2, 2][i], semester=1 + i) for i in range(courses)]
    people = [student("EN1", "1"), student("EN2", "2")]
    exams = [{"_id": ObjectId(), "subject_id": s["_id"], "folder_name": "End", "weightage": 100} for s in subjects]
    answers = [sheet(e, sid, {"CO1": m, "CO2": m2}) for e in exams for sid, m, m2 in (("EN1", 80, 60), ("EN2", 30, 20))] \
        if with_answers else []
    relations = [{"student_id": p["_id"], "subject_id": s["_id"], "section": "A" if p["enrollment_no"] == "EN1" else None}
                 for s in subjects for p in people]
    transcripts = [{"institute_id": INSTITUTE, "student_id": sid, "batch_id": BATCH, "semester_no": s["semester"],
                    "subjects": [{"subject": s["subject_name"], "grade": grade, "marks": 70}]}
                   for s in subjects for sid, grade in (("EN1", "A"), ("EN2", "U"))]
    db = database(transcripts, subjectDetails=subjects, newsavedDocs=exams, answerDetails=answers, studentDetails=people,
                  StudentSubjectRelationModel=relations)
    db.c["programmeDetails"].docs[0].update({"targets": TARGETS, "coAttainmentTarget": 1.8})
    return db, subjects, people


# ---- who may ask --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("role", [1, 3, 4, 5, 6, 7, None])
@pytest.mark.parametrize("name,args", [("student_wise", {"course": "x"}), ("program_wise", {"programme": "x"}),
                                       ("get_filters", {})])
def test_only_an_institute_admin_may_use_the_views(role, name, args):
    db, _, _ = world()
    with pytest.raises(HTTPException) as error:
        call(getattr(router, name), identity={"role": role, "user_id": str(ADMIN_USER)}, db=db, **args)
    assert error.value.status_code == 403


def test_a_school_institute_is_refused():
    db, subjects, _ = world()
    db.c["instituteDetails"].docs[0]["institute_type"] = "school"
    with pytest.raises(HTTPException) as error:
        call(router.course_wise, course=str(subjects[0]["_id"]), db=db)
    assert error.value.status_code == 403


def test_every_route_is_rate_limited_per_user():
    assert any(d.dependency is reports_by_view_rate_limit for d in router.router.dependencies)


def test_another_institutes_course_is_not_found_and_bad_ids_are_refused():
    db, subjects, _ = world()
    db.c["subjectDetails"].docs[0]["institute_id"] = OTHER_INSTITUTE
    with pytest.raises(HTTPException) as error:
        call(router.course_wise, course=str(subjects[0]["_id"]), db=db)
    assert error.value.status_code == 404
    for bad in ("nope", ""):
        with pytest.raises(HTTPException) as error:
            call(router.course_wise, course=bad, db=db)
        assert error.value.status_code == 400
    with pytest.raises(HTTPException) as error:
        call(router.program_wise, programme="nope", batch=None, semester=None, db=db)
    assert error.value.status_code == 400


def test_an_unknown_programme_or_batch_is_not_found():
    db, _, _ = world()
    with pytest.raises(HTTPException) as error:
        call(router.program_wise, programme=str(ObjectId()), batch=None, semester=None, db=db)
    assert error.value.status_code == 404
    with pytest.raises(HTTPException) as error:
        call(router.program_wise, programme=str(PROGRAMME), batch=str(ObjectId()), semester=None, db=db)
    assert error.value.status_code == 404


# ---- the views ----------------------------------------------------------------------------------------------------------------

def test_student_wise_returns_each_student_and_can_narrow_to_a_section():
    db, subjects, _ = world()
    cid = str(subjects[0]["_id"])
    out = call(router.student_wise, course=cid, section=None, db=db)
    assert [s["name"] for s in out["students"]] == ["Student EN1", "Student EN2"]
    assert out["students"][0]["passed"] is True and out["students"][1]["passed"] is False
    assert out["students"][0]["po"]["PO1"]["percent"] == 75.0                    # (80x3 + 60x1) / 4
    only = call(router.student_wise, course=cid, section="A", db=db)
    assert [s["name"] for s in only["students"]] == ["Student EN1"]
    assert out["scope"] == {"course": cid, "section": None} and out["generated_at"]


def test_section_wise_course_wise_and_the_passed_only_split():
    db, subjects, _ = world()
    cid = str(subjects[0]["_id"])
    sections = {s["section"]: s for s in call(router.section_wise, course=cid, db=db)["sections"]}
    assert set(sections) == {"A", "Unassigned"} and sections["A"]["counts"]["passed"] == 1
    out = call(router.course_wise, course=cid, db=db)
    assert out["counts"] == {"total": 2, "passed": 1, "failed": 1, "unknown": 0, "pass_percent": 50.0}
    assert out["passed"]["po"]["PO1"]["percent"] == 75.0 and out["all"]["po"]["PO1"]["students"] == 2


def test_program_batch_and_average_views_cover_every_course_of_the_programme():
    db, _, _ = world(courses=3)
    scope = dict(programme=str(PROGRAMME), db=db)
    program = call(router.program_wise, batch=None, semester=None, **scope)
    assert len(program["courses"]) == 3 and {s["name"] for s in program["students"]} == {"Student EN1", "Student EN2"}
    en1 = next(s for s in program["students"] if s["name"] == "Student EN1")
    assert en1["po"]["PO1"]["percent"] == 75.0 and en1["completed"] is True
    batches = call(router.batch_wise, semester=None, **scope)["batches"]
    assert len(batches) == 1 and batches[0]["name"] == "CSE 2023" and batches[0]["completed"] == 1
    avg = call(router.averages, batch=None, semester=None, **scope)
    assert len(avg["courses"]) == 3 and avg["program"]["students"] == 2 and avg["program"]["completed"] == 1
    one = call(router.averages, batch=str(BATCH), semester=2, **scope)
    assert [c["name"] for c in one["courses"]] == ["Physics"]                      # semester filter


def test_a_course_with_no_answer_sheets_is_reported_as_no_data_not_an_error():
    db, subjects, _ = world(with_answers=False)
    out = call(router.course_wise, course=str(subjects[0]["_id"]), db=db)
    assert out["status"] == "no_data" and out["counts"]["total"] == 0


def test_the_programme_view_refuses_an_absurd_number_of_courses(monkeypatch):
    db, _, _ = world(courses=2)
    monkeypatch.setattr(obe_scope, "MAX_COURSES", 1)
    with pytest.raises(HTTPException) as error:
        call(router.program_wise, programme=str(PROGRAMME), batch=None, semester=None, db=db)
    assert error.value.status_code == 400


def test_a_programme_override_of_the_weights_is_used_for_its_courses():
    db, subjects, _ = world()
    db.c["programmeDetails"].docs[0]["attainment_settings"] = {"direct_weight": 60, "indirect_weight": 40}
    out = call(router.course_wise, course=str(subjects[0]["_id"]), db=db)
    assert out["weights"] == {"direct_weight": 60.0, "indirect_weight": 40.0, "source": "programme"}


# ---- access log ---------------------------------------------------------------------------------------------------------------

def test_every_view_is_written_to_the_access_log():
    db, subjects, _ = world()
    call(router.course_wise, course=str(subjects[0]["_id"]), db=db)
    call(router.program_wise, programme=str(PROGRAMME), batch=None, semester=None, db=db)
    log = db.c["reportAccessLog"].docs
    assert [(e["report"], e["action"], e["rows"]) for e in log] == [("by-view-course", "view", 2), ("by-view-program", "view", 2)]
    assert all(e["institute_id"] == INSTITUTE and e["user_id"] == ADMIN_USER for e in log)


def test_if_the_log_cannot_be_written_nothing_is_returned():
    db, subjects, _ = world()

    async def broken(doc):
        raise RuntimeError("down")
    db.c["reportAccessLog"] = type("Down", (), {"insert_one": staticmethod(broken)})()
    with pytest.raises(HTTPException) as error:
        call(router.student_wise, course=str(subjects[0]["_id"]), section=None, db=db)
    assert error.value.status_code == 503


# ---- the cascading filters ----------------------------------------------------------------------------------------------------

def test_filters_offer_only_courses_with_exams_and_the_batches_and_programmes_that_hold_them():
    db, subjects, _ = world(courses=2)
    db.c["subjectDetails"].docs.append(course("Empty Course"))                     # no exam -> not offered
    db.c["subjectDetails"].docs.append(course("Gone", is_deleted=True))
    out = call(router.get_filters, db=db)
    assert [c["name"] for c in out["courses"]] == ["Maths", "Physics"]
    assert [b["name"] for b in out["batches"]] == ["CSE 2023"] and [p["name"] for p in out["programmes"]] == ["B.Tech CSE"]
    assert out["courses"][0]["sections"] == ["A", "Unassigned"]


def test_filters_with_nothing_to_report_are_empty():
    db, _, _ = world(courses=0)
    assert call(router.get_filters, db=db) == {"programmes": [], "batches": [], "courses": []}


# ---- section assignment -------------------------------------------------------------------------------------------------------

def assign(db, course_id, rows):
    body = router.SectionAssignments(course=course_id, assignments=[router.SectionAssignment(**r) for r in rows])
    return call(router.put_sections, body=body, db=db)


def test_sections_are_set_trimmed_and_cleared_on_existing_enrolments_only():
    db, subjects, people = world()
    out = assign(db, str(subjects[0]["_id"]), [{"enrollment_no": " en2 ", "section": " B "}, {"enrollment_no": "EN1", "section": ""}])
    assert out == {"updated": 2, "not_updated": []}
    sections = {r["student_id"]: r["section"] for r in db.c["StudentSubjectRelationModel"].docs}
    assert sections[people[1]["_id"]] == "B" and sections[people[0]["_id"]] is None


def test_unknown_unenrolled_and_ambiguous_students_are_reported_not_guessed():
    db, subjects, people = world()
    db.c["studentDetails"].docs.append(student("EN3", "3"))                         # exists, not enrolled in the course
    db.c["studentDetails"].docs.append(student("EN3", "4"))                         # second record with the same number
    db.c["studentDetails"].docs.append(student("EN4", "5"))
    db.c["StudentSubjectRelationModel"].docs.clear()
    out = assign(db, str(subjects[0]["_id"]), [{"enrollment_no": "NOPE", "section": "A"}, {"enrollment_no": "EN3", "section": "A"},
                                              {"enrollment_no": "EN4", "section": "A"}, {"enrollment_no": "EN1", "section": "x" * 41}])
    reasons = {p["enrollment_no"]: p["reason"] for p in out["not_updated"]}
    assert out["updated"] == 0
    assert reasons["NOPE"] == "not_found" and reasons["EN3"] == "ambiguous" and reasons["EN4"] == "not_enrolled"
    assert "at most 40" in reasons["EN1"]
    assert db.c["StudentSubjectRelationModel"].docs == []                           # nothing was created


def test_section_assignment_is_limited_to_the_admins_own_courses_and_to_a_sane_size(monkeypatch):
    db, subjects, _ = world()
    with pytest.raises(HTTPException) as error:
        assign(db, str(ObjectId()), [{"enrollment_no": "EN1", "section": "A"}])
    assert error.value.status_code == 404
    monkeypatch.setattr(obe_scope, "MAX_ASSIGNMENTS", 1)
    with pytest.raises(HTTPException) as error:
        assign(db, str(subjects[0]["_id"]), [{"enrollment_no": "EN1", "section": "A"}, {"enrollment_no": "EN2", "section": "A"}])
    assert error.value.status_code == 400


def test_the_read_views_write_nothing_to_the_data():
    db, subjects, _ = world()
    cid = str(subjects[0]["_id"])
    call(router.student_wise, course=cid, section=None, db=db)
    call(router.program_wise, programme=str(PROGRAMME), batch=None, semester=None, db=db)
    assert all(col.updates == 0 for name, col in db.c.items() if name != "reportAccessLog")
