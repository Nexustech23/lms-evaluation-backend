# ============================================================
# OBE "By View" engine, part 1: one course, student by student.
#
#   exam marks per CO  ->  Student CO %  ->  Student PO %           (this file)
#   course / section / program / batch roll-ups                     (services/obe_views.py)
#
# Student CO %  : the student's exact (continuous) CO %, the exam-weightage-weighted mean of obtained/max over the exams
#                 that tested that CO. Direct and Indirect (course-exit survey) exams are weighed separately and blended
#                 by the institute / programme weights; with no Indirect result a CO is 100% Direct.
# Student PO %  : sum(CO % x matrix weight) / sum(matrix weight), over the COs the student has a result for and whose
#                 weight is above 0. The 0-3 equivalent is PO % x 3 / 100. Nothing is banded per student.
# Cohort level  : % of students at or above the programme's comparison % -> programme band 0..3 (co_excel.get_co_level_info),
#                 the same rule as the per-course Excel report.
#
# The maths functions are pure. `compute_course` is the only part that touches the database; it reads, never writes.
# A number that cannot be worked out is None with a reason, never an invented 0.
# ============================================================

from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from bson import ObjectId
from fastapi import HTTPException

from app.services import co_excel
from app.services.answer_identity import answer_student_id
from app.services.attendance import counts_for_attainment
from app.services.obe_settings import combine

PO_LEVEL_SCALE = 3                          # PO level = PO % x 3 / 100
FAIL_GRADES = {"U", "F", "AB", "FAIL"}      # a course with one of these grades is not passed
DEFAULT_PASS_PERCENT = 40.0                 # only used when a student has neither a transcript grade nor a course grade
UNASSIGNED = "Unassigned"                   # the section of a student with no section on their enrolment
TRANSCRIPTS = "academic_transcripts"
RELATIONS = "StudentSubjectRelationModel"


def number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def norm_id(value: Any) -> str:
    return str(value).strip().casefold() if value is not None else ""


# ---- Student CO % and PO % (pure) --------------------------------------------------------------------------------------------

def weighted_percent(parts: List[Tuple[float, float]]) -> Optional[float]:
    """Mean of (weight, percent) pairs by weight. Weights that are all zero fall back to a plain mean."""
    if not parts:
        return None
    total = sum(w for w, _ in parts)
    if total <= 0:
        return sum(p for _, p in parts) / len(parts)
    return sum(w * p for w, p in parts) / total


def student_co_percents(exam_marks: List[Dict[str, Any]], weights: Dict[str, float]) -> Dict[str, Dict[str, Optional[float]]]:
    """One student's CO results. `exam_marks`: [{"weightage", "is_indirect", "co": {code: (obtained, max)}}].
    Returns {co: {"percent": blended, "direct": .., "indirect": ..}}; a CO with no usable Direct result is left out."""
    direct: Dict[str, List[Tuple[float, float]]] = defaultdict(list)
    indirect: Dict[str, List[Tuple[float, float]]] = defaultdict(list)
    for exam in exam_marks:
        bucket = indirect if exam["is_indirect"] else direct
        for code, (obtained, maximum) in exam["co"].items():
            if maximum and maximum > 0:
                bucket[code].append((exam["weightage"], obtained / maximum * 100))
    result: Dict[str, Dict[str, Optional[float]]] = {}
    for code, parts in direct.items():
        d, i = weighted_percent(parts), weighted_percent(indirect.get(code, []))
        result[code] = {"percent": combine(d, i, weights), "direct": d, "indirect": i}
    return result


def student_po_percents(co_percent: Dict[str, Dict[str, Optional[float]]], matrix: Dict[str, Any]) -> Dict[str, Dict[str, float]]:
    """PO % = sum(CO % x weight) / sum(weight) over COs with weight > 0 and a result. A PO nothing maps to is left out."""
    result: Dict[str, Dict[str, float]] = {}
    for po in co_excel.po_codes_from_matrix(matrix):
        top = bottom = 0.0
        for code, values in co_percent.items():
            weight = number((matrix.get(code) or {}).get(po))
            if weight is None or weight <= 0 or values["percent"] is None:
                continue
            top += values["percent"] * weight
            bottom += weight
        if bottom > 0:
            percent = top / bottom
            result[po] = {"percent": percent, "level": percent * PO_LEVEL_SCALE / 100}
    return result


def cohort_levels(per_student_co: List[Dict[str, Dict[str, Any]]], codes: List[str], targets: List[Dict[str, Any]],
                  co_target: float) -> Optional[Dict[str, Dict[str, Any]]]:
    """For each CO: share of students at or above the comparison %, its band level, and whether the target level is met.
    None when the programme has no level bands."""
    if not targets:
        return None
    out: Dict[str, Dict[str, Any]] = {}
    for code in codes:
        info = co_excel.get_co_level_info([(s.get(code) or {}).get("percent") for s in per_student_co], targets)
        if info and info["total"]:
            out[code] = {"achievement_percent": info["achievementPct"], "level": info["level"],
                         "students_above": info["studentsAbove"], "students": info["total"],
                         "comparison_percent": info["comparisionPct"], "attained": info["level"] >= co_target}
    return out


# ---- who passed (pure) ------------------------------------------------------------------------------------------------------

def pass_status(grade: Optional[str], percentage: Optional[float]) -> Tuple[Optional[bool], Optional[str]]:
    """(passed, basis). A grade decides; with no grade a complete percentage is judged against DEFAULT_PASS_PERCENT;
    with neither the result is unknown (None), which is neither a pass nor a fail."""
    if grade:
        return str(grade).strip().upper() not in FAIL_GRADES, "grade"
    if percentage is not None:
        return percentage >= DEFAULT_PASS_PERCENT, "percentage"
    return None, None


# ---- matching an answer sheet's id to a student (pure) ----------------------------------------------------------------------

class IdentityIndex:
    """Looks a free-text answer id up among students. `enrolled` (the course's own students) match on enrollment_no, then
    roll_no. `programme` (everyone else) match on enrollment_no only: roll numbers repeat between batches, so a roll number
    is trusted only for a student enrolled in the course (the same rule the Backlog report uses). A key that two students
    share is refused as ambiguous."""

    def __init__(self, enrolled: List[Dict[str, Any]], programme: Optional[List[Dict[str, Any]]] = None):
        self._levels = [(self._index(enrolled), ("enrollment_no", "roll_no")),
                        (self._index(programme or []), ("enrollment_no",))]

    @staticmethod
    def _index(students: List[Dict[str, Any]]) -> Dict[str, Dict[str, List[Dict[str, Any]]]]:
        index: Dict[str, Dict[str, List[Dict[str, Any]]]] = {"enrollment_no": defaultdict(list), "roll_no": defaultdict(list)}
        for student in students:
            for field, table in index.items():
                key = norm_id(student.get(field))
                if key:
                    table[key].append(student)
        return index

    def resolve(self, raw_id: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        key = norm_id(raw_id)
        if not key:
            return None, "missing_id"
        for index, fields in self._levels:
            for field in fields:
                hits = {str(s["_id"]): s for s in index[field].get(key, [])}
                if len(hits) == 1:
                    return next(iter(hits.values())), None
                if len(hits) > 1:
                    return None, "ambiguous"
        return None, "not_found"


# ---- one course, assembled from plain inputs (pure) ----------------------------------------------------------------------------

def build_course_result(subject: Dict[str, Any], exams: List[Dict[str, Any]], weights: Dict[str, float],
                        index: IdentityIndex, sections: Dict[str, Optional[str]], grades: Dict[str, Dict[str, Any]],
                        targets: List[Dict[str, Any]], co_target: float) -> Dict[str, Any]:
    """`exams`: [{"weightage", "is_indirect", "students": {raw_id: {"name", "co": {code: (obtained, max)}}}}].
    `sections`: student _id -> section. `grades`: normalised answer id -> {"grade", "percentage", "source"}."""
    matrix = subject.get("co_po_matrix") or {}
    per_raw: Dict[str, Dict[str, Any]] = {}
    for exam in exams:
        for raw_id, entry in exam["students"].items():
            row = per_raw.setdefault(raw_id, {"name": entry.get("name") or "", "marks": []})
            row["name"] = row["name"] or entry.get("name") or ""
            row["marks"].append({"weightage": exam["weightage"], "is_indirect": exam["is_indirect"], "co": entry["co"]})

    students: List[Dict[str, Any]] = []
    unmatched: List[Dict[str, str]] = []
    for raw_id, row in per_raw.items():
        record, reason = index.resolve(raw_id)
        if record is None:
            unmatched.append({"answer_id": raw_id, "reason": reason})
        co = student_co_percents(row["marks"], weights)
        grade = grades.get(norm_id(raw_id)) or {}
        passed, basis = pass_status(grade.get("grade"), grade.get("percentage"))
        sid = str(record["_id"]) if record else None
        students.append({
            "key": sid or f"id:{norm_id(raw_id)}", "student_id": sid, "answer_id": raw_id, "matched": record is not None,
            "name": (record or {}).get("name") or row["name"] or raw_id,
            "enrollment_no": (record or {}).get("enrollment_no"), "roll_no": (record or {}).get("roll_no"),
            "section": (sections.get(sid) if sid else None) or UNASSIGNED,
            "co": co, "po": student_po_percents(co, matrix),
            "grade": grade.get("grade"), "percentage": grade.get("percentage"), "passed": passed, "pass_basis": basis,
            "is_completed": (record or {}).get("is_completed"),
        })
    students.sort(key=lambda s: (str(s["roll_no"] or s["answer_id"]).casefold(), s["key"]))

    co_codes = sorted({code for s in students for code in s["co"]})
    return {
        "subject_id": str(subject["_id"]), "name": subject.get("subject_name"), "code": subject.get("subject_code"),
        "credits": number(subject.get("credits")) or 0.0, "semester": subject.get("semester"),
        "programme_id": subject.get("programme_id"), "batch_id": subject.get("batch_id"), "course_type": subject.get("course_type"),
        "status": "ok" if matrix else "no_matrix", "weights": weights,
        "co_codes": co_codes, "po_codes": co_excel.po_codes_from_matrix(matrix) if matrix else [],
        "co_target": co_target, "targets": targets,
        "cohort": cohort_levels([s["co"] for s in students], co_codes, targets, co_target),
        "students": students,
        "unmatched_students": unmatched,
        "duplicate_answers": sorted({d for e in exams for d in e.get("duplicates", [])}),
        "has_indirect": any(e["is_indirect"] and e["students"] for e in exams),
    }


# ---- loading (the only part that reads the database) ---------------------------------------------------------------------------

async def load_roster(db, institute_id: ObjectId, programme_id: Optional[ObjectId]) -> Dict[str, Any]:
    """The programme's students and every enrolment section, read once and shared by all of its courses."""
    query: Dict[str, Any] = {"institute_id": institute_id, "is_deleted": {"$ne": True}}
    if programme_id:
        query["programme_id"] = programme_id
    students = [s async for s in db["studentDetails"].find(query)]
    ids = [s["_id"] for s in students]
    by_subject: Dict[Any, Dict[str, Optional[str]]] = defaultdict(dict)
    if ids:
        async for rel in db[RELATIONS].find({"student_id": {"$in": ids}, "is_deleted": {"$ne": True}}):
            by_subject[rel.get("subject_id")][str(rel["student_id"])] = rel.get("section")
    return {"students": students, "by_id": {s["_id"]: s for s in students}, "sections_by_subject": by_subject}


async def _load_exams(db, subject_id: ObjectId) -> List[Dict[str, Any]]:
    """The course's exams with every counted answer sheet reduced to per-CO marks. Raises 409 while a review is pending."""
    evaluations = [e async for e in db["newsavedDocs"].find({"subject_id": subject_id})]
    if not evaluations:
        return []
    answers: Dict[Any, List[Dict[str, Any]]] = defaultdict(list)
    async for ans in db["answerDetails"].find({"exam_id": {"$in": [e["_id"] for e in evaluations]}}):
        answers[ans["exam_id"]].append(ans)
    exams = []
    for ev in evaluations:
        raw = answers.get(ev["_id"]) or await co_excel._try_find(db, "answerDetails", "exam_id", ev["_id"]) \
            or await co_excel._try_find(db, "answerDetails", "evaluation_id", ev["_id"]) \
            or await co_excel._try_find(db, "answerDetails", "newsaved_id", ev["_id"])
        students: Dict[str, Dict[str, Any]] = {}
        duplicates: List[str] = []
        for ans in raw:
            if not counts_for_attainment(ans):                       # absent / malpractice students are left out
                continue
            normalised = co_excel._normalise_answer(ans)             # raises 409 when a review is pending
            raw_id = answer_student_id(ans) or normalised["filename"]
            if raw_id in students:                                   # two sheets for one student: keep the first, say so
                duplicates.append(raw_id)
                continue
            students[raw_id] = {
                "name": normalised["student_name"],
                "co": {c: (v["obtained"], v["max"]) for c, v in co_excel.aggregate_by_co(normalised).items()}}
        exams.append({"weightage": co_excel._safe_float(ev.get("weightage", 0)),
                      "is_indirect": bool(ev.get("is_course_exit_summary", False)),
                      "students": students, "duplicates": duplicates})
    return exams


async def _load_grades(db, institute_id: ObjectId, subject: Dict[str, Any], raw_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """Each student's grade for the course: the transcript's (not stale) first, else the live course grade."""
    grades: Dict[str, Dict[str, Any]] = {}
    if not raw_ids:
        return grades
    query: Dict[str, Any] = {"institute_id": institute_id, "student_id": {"$in": raw_ids},
                             "semester_no": subject.get("semester"), "is_stale": {"$ne": True}}
    if subject.get("batch_id"):
        query["batch_id"] = subject["batch_id"]
    name = norm_id(subject.get("subject_name"))
    async for record in db[TRANSCRIPTS].find(query):
        for row in record.get("subjects") or []:
            if isinstance(row, dict) and norm_id(row.get("subject")) == name and row.get("grade"):
                grades[norm_id(record.get("student_id"))] = {"grade": row["grade"], "percentage": number(row.get("marks")),
                                                             "source": "transcript"}
    if any(norm_id(r) not in grades for r in raw_ids):
        from app.api.routers.subject_results import _get_subject_results     # imported here: routers sit above services
        try:
            result, code = await _get_subject_results(db, str(subject["_id"]), institute_id)
        except HTTPException:
            result, code = None, 0
        if code == 200:
            for entry in result["students"]:
                key = norm_id(entry.get("student_id"))
                if key in grades:
                    continue
                percentage = None if entry.get("is_partial") else number(entry.get("composite_percentage"))
                if entry.get("course_grade") or percentage is not None:
                    grades[key] = {"grade": entry.get("course_grade"), "percentage": percentage, "source": "course_grade"}
    return grades


async def compute_course(db, institute_id: ObjectId, subject: Dict[str, Any], weights: Dict[str, float],
                         roster: Dict[str, Any]) -> Dict[str, Any]:
    """One course's student-level result. A course that cannot be worked out comes back with a status and no students:
    "pending_review" (a faculty review is open) or "no_data" (no counted answer sheets). Read-only."""
    header = {"subject_id": str(subject["_id"]), "name": subject.get("subject_name"), "code": subject.get("subject_code"),
              "credits": number(subject.get("credits")) or 0.0, "semester": subject.get("semester"),
              "programme_id": subject.get("programme_id"), "batch_id": subject.get("batch_id"),
              "course_type": subject.get("course_type"), "students": [], "unmatched_students": [], "co_codes": [],
              "po_codes": [], "cohort": None, "weights": weights, "has_indirect": False,
              "duplicate_answers": []}
    try:
        exams = await _load_exams(db, subject["_id"])
    except HTTPException as exc:
        if exc.status_code == 409:
            return {**header, "status": "pending_review"}
        raise
    if not any(e["students"] for e in exams):
        return {**header, "status": "no_data"}
    targets, co_target = await co_excel.fetch_targets(db, str(subject["_id"]))
    sections = roster["sections_by_subject"].get(subject["_id"], {})
    enrolled = [roster["by_id"][ObjectId(sid)] for sid in sections if ObjectId(sid) in roster["by_id"]]
    index = IdentityIndex(enrolled, roster["students"])
    raw_ids = sorted({raw for e in exams for raw in e["students"]})
    grades = await _load_grades(db, institute_id, subject, raw_ids)
    return build_course_result(subject, exams, weights, index, sections, grades, targets, co_target)
