"""Evaluation board: where answer sheets are stuck. A fake database answers; no network, no AI. Things that must hold: each sheet
is in exactly one stage; only open stages age; ageing counts whole days from the right start time; no student and no faculty
member is named; another institute's sheets never count; a missing time is "age unknown", never 0 days; only an Institute Admin
may look."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId
from fastapi import HTTPException

from app.api.routers import reports_packs as router
from app.services import reports_board as rb
from tests.test_reports_overview import ADMIN_USER, INSTITUTE, OTHER_INSTITUTE, database
from tests.reports_fixtures import small_thresholds  # noqa: F401 (the sheets here are few)

NOW = datetime.now(timezone.utc)
IDENTITY = {"role": 2, "user_id": str(ADMIN_USER)}


def run(coro):
    return asyncio.run(coro)


def world(sheets, course="Maths"):
    subject = {"_id": ObjectId(), "institute_id": INSTITUTE, "subject_name": course, "co_po_matrix": {"CO1": {"PO1": 3}}}
    exam = {"_id": ObjectId(), "subject_id": subject["_id"], "exam_title": "End Sem", "semester": 1, "faculty_id": ObjectId()}
    answers = [{"_id": ObjectId(), "exam_id": exam["_id"], "student_name": "Secret Name", "student_id": "EN1", **s} for s in sheets]
    from tests.test_reports_overview import record
    db = database([record("S1", 1)], subjectDetails=[subject], newsavedDocs=[exam], answerDetails=answers)
    return db


def days_ago(n):
    return NOW - timedelta(days=n, hours=1)


UPLOADED = lambda n: {"created_at": days_ago(n)}                                                   # noqa: E731
WAITING = lambda n: {"created_at": days_ago(n + 1), "evaluated_at": days_ago(n), "evaluation_status": "pending_review"}  # noqa: E731
FINAL = {"created_at": days_ago(9), "evaluated_at": days_ago(8), "total_final_marks": 40.0, "evaluation_status": "evaluated"}
REVIEWED = {"created_at": days_ago(9), "total_final_marks": 38.0, "reviewed_by_professor": True, "evaluation_status": "faculty_reviewed"}


def board(db, **scope):
    return run(rb.build_board(db, INSTITUTE, **scope))


def stage(report, key):
    return next(s for s in report["stages"] if s["key"] == key)


def test_each_sheet_is_in_exactly_one_stage():
    report = board(world([UPLOADED(1), UPLOADED(5), WAITING(2), FINAL, REVIEWED, REVIEWED]))
    assert [stage(report, k)["count"] for k in ("uploaded", "waiting_review", "marks_final", "reviewed")] == [2, 1, 1, 2]
    assert report["total"] == 6 and report["open"] == 3 and sum(s["count"] for s in report["stages"]) == 6


def test_a_sheet_with_review_flags_waits_for_review_even_if_it_has_provisional_marks():
    flagged = {"created_at": days_ago(3), "evaluated_at": days_ago(2), "total_final_marks": 12.0,
               "questionwise_marking": [{"flags": {"needs_review": True}}]}
    assert stage(board(world([flagged])), "waiting_review")["count"] == 1


def test_only_the_two_open_stages_age_and_the_days_are_whole_days_from_the_right_start():
    report = board(world([UPLOADED(1), UPLOADED(5), UPLOADED(9), WAITING(0), WAITING(3), WAITING(20), FINAL, REVIEWED]))
    up, wait = stage(report, "uploaded"), stage(report, "waiting_review")
    assert [b["count"] for b in up["buckets"]] == [1, 1, 1] and up["oldest_days"] == 9
    assert [b["count"] for b in wait["buckets"]] == [1, 1, 1] and wait["oldest_days"] == 20      # from evaluated_at, not upload
    assert stage(report, "marks_final")["buckets"] is None and stage(report, "reviewed")["oldest_days"] is None


def test_a_sheet_with_no_time_is_age_unknown_never_zero_days():
    report = board(world([{"evaluation_status": "pending_review"}]))
    wait = stage(report, "waiting_review")
    assert wait["count"] == 1 and wait["age_unknown"] == 1 and wait["oldest_days"] is None
    assert [b["count"] for b in wait["buckets"]] == [0, 0, 0]


def test_the_headline_counts_open_sheets_and_those_that_waited_long_and_is_blame_free():
    report = board(world([UPLOADED(9), WAITING(2), FINAL]))
    assert report["headline"] == "2 of 3 answer sheets still need work; 1 of them have waited 8 days or more."
    assert board(world([FINAL, REVIEWED]))["headline"] == "All 2 answer sheets are evaluated and final."
    assert board(world([]))["headline"] == "No answer sheets in this selection yet."
    text = json.dumps(report).lower()
    assert "overdue" not in text and "late" not in text.replace("template", "")


def test_courses_are_listed_oldest_wait_first_and_only_those_with_open_sheets():
    db = world([UPLOADED(2), WAITING(6), FINAL])
    other_subject = {"_id": ObjectId(), "institute_id": INSTITUTE, "subject_name": "Physics"}
    other_exam = {"_id": ObjectId(), "subject_id": other_subject["_id"], "exam_title": "Mid", "semester": 1}
    db.c["subjectDetails"].docs.append(other_subject)
    db.c["newsavedDocs"].docs.append(other_exam)
    db.c["answerDetails"].docs.append({"_id": ObjectId(), "exam_id": other_exam["_id"], **FINAL})
    db.c["answerDetails"].docs.append({"_id": ObjectId(), "exam_id": other_exam["_id"], **UPLOADED(10)})
    items = board(db)["courses"]["items"]
    assert [c["name"] for c in items] == ["Physics", "Maths"] and items[0]["oldest_days"] == 10
    assert items[1]["uploaded"] == 1 and items[1]["waiting_review"] == 1 and items[1]["sheets"] == 3


def test_no_student_and_no_faculty_member_is_named_and_the_owner_is_a_role():
    report = board(world([UPLOADED(3), WAITING(4)]))
    text = json.dumps(report, default=str)
    assert "Secret Name" not in text and "EN1" not in text
    assert stage(report, "uploaded")["owner_role"] == "Faculty of the course"
    assert stage(report, "waiting_review")["next_action"] == "Review 1 evaluated sheets"


def test_another_institutes_sheets_never_count():
    db = world([UPLOADED(3)])
    db.c["subjectDetails"].docs[0]["institute_id"] = OTHER_INSTITUTE
    assert board(db)["total"] == 0


def test_the_stamp_names_the_institute_and_says_ageing_is_approximate():
    report = board(world([UPLOADED(1)]))
    assert report["stamp"]["institute"] == "Demo University" and "approximate" in report["stamp"]["note"]
    assert report["rules"]["limits_are_provisional"] is True and report["rules"]["buckets"][-1] == "8 days or more"


def test_the_route_returns_the_board_for_an_institute_admin_only():
    db = world([UPLOADED(3)])
    db.c["users"].docs[0]["fullName"] = "A. Admin"
    out = run(router.evaluation_board(programme=None, batch=None, semester=None, identity=IDENTITY, db=db))
    assert out["total"] == 1
    for role in (1, 3, 4, 5, 6, 7, None):
        with pytest.raises(HTTPException) as error:
            run(router.evaluation_board(programme=None, batch=None, semester=None,
                                        identity={"role": role, "user_id": str(ADMIN_USER)}, db=db))
        assert error.value.status_code == 403


def test_a_school_institute_is_refused():
    db = database([], institute_type="school")
    with pytest.raises(HTTPException) as error:
        run(router.evaluation_board(programme=None, batch=None, semester=None, identity=IDENTITY, db=db))
    assert error.value.status_code == 403
