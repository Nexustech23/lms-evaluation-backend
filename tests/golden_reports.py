"""A small SYNTHETIC college with hand-worked answers, for the Reports tests and for usability sessions with real admins.

Nothing here is real data. Every number in ANSWER_KEY was worked out by hand from the rules in the comments below, not by
running the code, so the tests that check the code against it are a real cross-check (a "golden dataset").

World (semester 1 unless said otherwise):
  Programme CSE, batch "CSE 2023": 48 students sit Maths and Physics.
      fail Maths if i % 6 == 0           -> i = 0, 6, ..., 42                 = 8 students
      fail Physics if i % 4 == 1         -> i = 1, 5, ..., 45                 = 12 students (no overlap: one is even, one odd)
      so 20 students fail something and 28 pass: pass % = 28 / 48 = 58.3
      Maths pass = 40 / 48 = 83.3, Physics pass = 36 / 48 = 75.0
      CGPA is 4.5 for a student who fails something and 7.5 otherwise: (20 x 4.5 + 28 x 7.5) / 48 = 6.25
      the first 7 students also sit "Seminar" (all pass): a group of 7, so it must be hidden
  Programme MBA, batch "MBA 2023": 9 students, 3 of whom fail: a group of 9, hidden everywhere.
  Semester 2 of CSE: 45 students (the last 3 left); i % 5 == 0 fails Maths (i = 0, 5, ..., 40 = 9 students), the rest pass:
      pass % = 36 / 45 = 80.0, up 21.7 points from semester 1.
  Courses: Maths and Physics have a CO-PO matrix, Seminar has none: 2 of 3 courses mapped = 66.7 %.
  Answer sheets (10): 4 uploaded and not evaluated (waiting 9, 9, 3 and 1 days), 3 evaluated and waiting for review (waiting 4, 4
      and 2 days), 3 with final marks.
"""
from datetime import datetime, timedelta, timezone

from bson import ObjectId

from tests.test_reports_overview import BATCH, INSTITUTE, OTHER_PROGRAMME_BATCH, database
from tests.test_reports_result_analysis import rec

NOW = datetime.now(timezone.utc)

ANSWER_KEY = {
    "sem1": {"appeared": 48, "passed": 28, "pass_pct": 58.3, "average_cgpa": 6.25, "failed_students": 20,
             "maths": (48, 40, 83.3), "physics": (48, 36, 75.0)},
    "sem2": {"appeared": 45, "passed": 36, "pass_pct": 80.0, "change_points": 21.7},
    "hidden": {"seminar": 7, "mba": 9},
    # students with a failed subject in ANY semester of CSE: the 20 of semester 1 plus semester 2's {0, 5, ..., 40}, of whom
    # {0, 5, 25, 30} were already counted: 20 + 9 - 4 = 25 of the 48
    "backlog": {"students": 25, "with_results": 48},
    "readiness": {"mapped": 2, "total": 3, "pct": 66.7},
    "board": {"uploaded": 4, "waiting_review": 3, "marks_final": 3, "open": 7, "longest_wait_days": 9},
}


def transcripts():
    records = []
    for i in range(48):
        subjects = [("Maths", "U" if i % 6 == 0 else "A", 30 if i % 6 == 0 else 80),
                    ("Physics", "U" if i % 4 == 1 else "B", 28 if i % 4 == 1 else 70)]
        if i < 7:
            subjects.append(("Seminar", "A", 90))
        fails = i % 6 == 0 or i % 4 == 1
        records.append(rec(f"CSE{i:03d}", 1, subjects, 4.5 if fails else 7.5, batch=BATCH))
    for i in range(45):
        fails = i % 5 == 0
        records.append(rec(f"CSE{i:03d}", 2, [("Maths", "U" if fails else "A", 30 if fails else 80)], 7.0, batch=BATCH))
    for i in range(9):
        records.append(rec(f"MBA{i:03d}", 1, [("Finance", "U" if i < 3 else "A", 25 if i < 3 else 75)], 6.0,
                           batch=OTHER_PROGRAMME_BATCH))
    return records


def world():
    """The golden database, ready for the report builders (admin name "A. Admin", institute "Demo University")."""
    maths = {"_id": ObjectId(), "institute_id": INSTITUTE, "subject_name": "Maths", "semester": 1, "batch_id": BATCH,
             "co_po_matrix": {"CO1": {"PO1": 3}}}
    physics = {"_id": ObjectId(), "institute_id": INSTITUTE, "subject_name": "Physics", "semester": 1, "batch_id": BATCH,
               "co_po_matrix": {"CO1": {"PO1": 2}}}
    seminar = {"_id": ObjectId(), "institute_id": INSTITUTE, "subject_name": "Seminar", "semester": 1, "batch_id": BATCH,
               "co_po_matrix": {}}
    exams = [{"_id": ObjectId(), "subject_id": s["_id"], "exam_title": "End Semester", "semester": 1} for s in (maths, physics)]
    ago = lambda d: NOW - timedelta(days=d, hours=1)  # noqa: E731
    sheets = []
    for age in (9, 9, 3, 1):
        sheets.append({"created_at": ago(age)})
    for age in (4, 4, 2):
        sheets.append({"created_at": ago(age + 1), "evaluated_at": ago(age), "evaluation_status": "pending_review"})
    for _ in range(3):
        sheets.append({"created_at": ago(10), "evaluated_at": ago(9), "total_final_marks": 40.0})
    answers = [{"_id": ObjectId(), "exam_id": exams[i % 2]["_id"], **s} for i, s in enumerate(sheets)]
    students = [{"_id": ObjectId(), "institute_id": INSTITUTE, "is_deleted": False, "name": f"Student {i}"} for i in range(57)]
    db = database(transcripts(), subjectDetails=[maths, physics, seminar], newsavedDocs=exams, answerDetails=answers,
                  studentDetails=students)
    db.c["users"].docs[0].update({"fullName": "A. Admin", "email": "admin@example.com"})
    return db
