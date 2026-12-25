"""The seeded-results refresh: grades, SGPA and CGPA follow the app's own rules, the same seed gives the same numbers,
"(Demo)" leaves subject names, and real (non-synthetic) records are never picked up. No database, no network."""
from datetime import datetime, timezone

from app.services import seeded_results as sr
from app.utils.grade_points import GRADE_POINTS

NOW = datetime(2026, 12, 18, tzinfo=timezone.utc)
SUBJECTS = [("Engineering Mathematics I", "DS101"), ("Engineering Physics", "DS102"), ("Programming in Python", "DS103"),
            ("Data Structures", "DS104"), ("Communication Skills", "DS105"), ("Python Lab", "DS106")]


def transcript(student, semester, batch="B1", names=SUBJECTS, credits=4.0, co=False):
    subjects = []
    for name, code in names:
        row = {"subject": name, "subject_code": code, "credits": credits, "marks": 95.0, "grade": "A+",
               "gradePoint": 10, "creditPoints": credits * 10}
        if co:
            row["coBreakdown"] = {"CO1": {"obtained": 70.0, "max": 78.0, "percentage": 89.7}}
        subjects.append(row)
    return {"_id": f"{student}-{semester}", "student_id": student, "batch_id": batch, "semester_no": semester,
            "subjects": subjects, "sgpa": 10.0, "cgpa": 10.0, "is_synthetic_demo": True,
            "demo_seed": {"seed_id": "old", "synthetic": True}}


def cohort(students=60, semesters=8):
    return [transcript(f"S{i}", sem) for i in range(students) for sem in range(1, semesters + 1)]


def test_grade_bands_match_the_seeded_scale():
    assert [sr.grade_for(m) for m in (99.5, 90, 89.99, 80, 75, 70, 65, 60, 55, 50, 45, 40, 39.99, 18)] == \
        ["A+", "A+", "A", "A", "A-", "B+", "B", "B-", "C+", "C", "C-", "D", "U", "U"]
    assert all(grade in GRADE_POINTS for _, grade in sr.BANDS)


def test_grades_credit_points_sgpa_and_cgpa_follow_the_apps_rules():
    docs = [transcript("S1", 1), transcript("S1", 2)]
    changes = sr.refresh(docs, ["B1"], NOW)
    points = credits = 0
    for doc in docs:
        new = changes[doc["_id"]]
        for s in new["subjects"]:
            assert s["grade"] == sr.grade_for(s["marks"]) and s["gradePoint"] == GRADE_POINTS[s["grade"]]
            assert s["creditPoints"] == round(s["credits"] * s["gradePoint"], 2)
        total = sum(s["creditPoints"] for s in new["subjects"])
        assert new["total_credit_points"] == round(total, 2) and new["sgpa"] == new["tgpa"] == round(total / 24, 2)
        assert new["earned_credits"] == sum(s["credits"] for s in new["subjects"] if s["grade"] != "U")
        assert new["overall_total"] == round(sum(s["marks"] for s in new["subjects"]), 2)
        points, credits = points + total, credits + 24
        assert new["cgpa"] == round(points / credits, 2)          # fails stay in the denominator, as before
        assert new["updated_at"] == NOW and new["demo_seed"]["refreshed_by"] == sr.SEED
        assert new["demo_seed"]["synthetic"] is True


def test_the_same_seed_always_gives_the_same_numbers():
    assert sr.refresh(cohort(10, 2), ["B1"], NOW) == sr.refresh(cohort(10, 2), ["B1"], NOW)


def test_the_cohort_is_no_longer_flat():
    docs = cohort()
    rows = sr.summary(docs, sr.refresh(docs, ["B1"], NOW))
    passes = [r["pass_after"] for r in rows.values()]
    sgpas = [r["sgpa_after"] for r in rows.values()]
    assert len(set(passes)) >= 4 and max(passes) - min(passes) >= 5
    assert 6.0 <= min(sgpas) and max(sgpas) <= 9.0
    changes = sr.refresh(docs, ["B1"], NOW)
    failed_by_semester = [{d["student_id"] for d in docs if d["semester_no"] == sem
                           and any(s["grade"] == "U" for s in changes[d["_id"]]["subjects"])} for sem in range(1, 9)]
    assert len(set(map(frozenset, failed_by_semester))) > 1        # not the same students failing every time


def test_demo_is_taken_out_of_subject_names_only():
    doc = transcript("S1", 8, names=[("Final Year Data Science Project (Demo)", "DS801")], credits=8.0)
    new = sr.refresh([doc], ["B1"], NOW)[doc["_id"]]
    assert new["subjects"][0]["subject"] == "Final Year Data Science Project"
    assert sr.clean_name("Demography (Synthetic)") == "Demography" and sr.clean_name("Demography") == "Demography"


def test_co_breakdown_follows_the_new_marks_and_keeps_its_maximum():
    doc = transcript("S1", 1, co=True)
    for s in sr.refresh([doc], ["B1"], NOW)[doc["_id"]]["subjects"]:
        co = s["coBreakdown"]["CO1"]
        assert co["max"] == 78.0 and abs(co["percentage"] - s["marks"]) <= 20
        assert co["obtained"] == round(78.0 * co["percentage"] / 100, 2)


def test_only_synthetic_records_are_picked_up():
    assert sr.synthetic({"is_synthetic_demo": True}) and sr.synthetic({"demo_seed": {"synthetic": True}})
    assert not sr.synthetic({}) and not sr.synthetic({"demo_seed": {"synthetic": False}})
