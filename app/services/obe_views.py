# ============================================================
# OBE "By View" engine, part 2: roll-ups of the student-level results from services/obe_student_attainment.py.
# Pure functions over plain dicts, so every view is testable with hand-worked numbers and none touches the database.
#
#   student_view  -> each student's CO % / PO % in one course
#   section_view  -> the same, averaged per section
#   course_view   -> averaged over everyone, and over the students who passed
#   program_view  -> each student's final PO across courses, weighted by credits
#   batch_view    -> final PO of the students who completed, batch against batch
#   averages_view -> course and program averages with exact student counts
#
# Counts: total = students with a result; passed / failed need a grade (or a complete percentage); a student with neither is
# `unknown`, which is not a failure. Pass % = passed / (passed + failed). A mean over nobody is None, never 0.
# ============================================================

import re
from collections import Counter, defaultdict
from typing import Any, Dict, Iterable, List, Optional

from app.services.obe_student_attainment import PO_LEVEL_SCALE, cohort_levels


def r2(value: Optional[float]) -> Optional[float]:
    return None if value is None else round(value, 2)


# ---- building blocks ------------------------------------------------------------------------------------------------------------

def counts(students: List[Dict[str, Any]], completed_key: str = "passed") -> Dict[str, Any]:
    passed = sum(1 for s in students if s[completed_key] is True)
    failed = sum(1 for s in students if s[completed_key] is False)
    return {"total": len(students), "passed": passed, "failed": failed, "unknown": len(students) - passed - failed,
            "pass_percent": r2(passed / (passed + failed) * 100) if passed + failed else None}


def averages(students: List[Dict[str, Any]], co_codes: Iterable[str], po_codes: Iterable[str]) -> Dict[str, Any]:
    """Mean CO % and PO % over the students who have a value for each; `students` says how many that was."""
    def block(codes, field, with_level):
        out = {}
        for code in codes:
            values = [s[field][code]["percent"] for s in students if code in s[field] and s[field][code]["percent"] is not None]
            if values:
                avg = sum(values) / len(values)
                out[code] = {"percent": r2(avg), "students": len(values),
                             **({"level": r2(avg * PO_LEVEL_SCALE / 100)} if with_level else {})}
        return out
    return {"co": block(co_codes, "co", False), "po": block(po_codes, "po", True)}


def _only(students: List[Dict[str, Any]], passed: Optional[bool]) -> List[Dict[str, Any]]:
    return [s for s in students if s["passed"] is passed]


def _cohort(cr: Dict[str, Any], students: List[Dict[str, Any]]):
    return cohort_levels([s["co"] for s in students], cr["co_codes"], cr["targets"], cr["co_target"]) if cr.get("targets") else None


def _course_head(cr: Dict[str, Any]) -> Dict[str, Any]:
    return {k: cr.get(k) for k in ("subject_id", "name", "code", "credits", "semester", "course_type", "status",
                                   "co_codes", "po_codes", "has_indirect")} | {
        "weights": cr["weights"], "unmatched_students": cr["unmatched_students"],
        "duplicate_answers": cr["duplicate_answers"]}


def _student_row(s: Dict[str, Any]) -> Dict[str, Any]:
    return {"key": s["key"], "name": s["name"], "enrollment_no": s["enrollment_no"], "roll_no": s["roll_no"],
            "section": s["section"], "matched": s["matched"], "grade": s["grade"], "passed": s["passed"],
            "co": {c: {k: r2(v) for k, v in vals.items()} for c, vals in s["co"].items()},
            "po": {p: {"percent": r2(v["percent"]), "level": r2(v["level"])} for p, v in s["po"].items()}}


# ---- 1. student-wise -------------------------------------------------------------------------------------------------------------

def student_view(cr: Dict[str, Any]) -> Dict[str, Any]:
    return {**_course_head(cr), "students": [_student_row(s) for s in cr["students"]]}


# ---- 2. section-wise -------------------------------------------------------------------------------------------------------------

def section_view(cr: Dict[str, Any]) -> Dict[str, Any]:
    groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for s in cr["students"]:
        groups[s["section"]].append(s)
    sections = [{"section": name, "counts": counts(members), **averages(members, cr["co_codes"], cr["po_codes"]),
                 "cohort": _cohort(cr, members)} for name, members in sorted(groups.items())]
    return {**_course_head(cr), "sections": sections}


# ---- 3. course-wise (everyone, and passed only) ------------------------------------------------------------------------------------

def course_view(cr: Dict[str, Any]) -> Dict[str, Any]:
    students, passed = cr["students"], _only(cr["students"], True)
    return {**_course_head(cr), "counts": counts(students),
            "all": {**averages(students, cr["co_codes"], cr["po_codes"]), "cohort": _cohort(cr, students)},
            "passed": {**averages(passed, cr["co_codes"], cr["po_codes"]), "cohort": _cohort(cr, passed)}}


# ---- 4. program-wise: a student's final PO across courses, weighted by credits --------------------------------------------------------

def program_students(results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Per student: Final PO_j = sum(PO_j,c x credits_c) / sum(credits_c) over the courses where PO_j is mapped for them.
    A course with no credits cannot weigh anything, so it is skipped and listed under `zero_credit_courses`."""
    acc: Dict[str, Dict[str, Any]] = {}
    for cr in results:
        for s in cr["students"]:
            row = acc.setdefault(s["key"], {"key": s["key"], "name": s["name"], "enrollment_no": s["enrollment_no"],
                                            "roll_no": s["roll_no"], "matched": s["matched"], "is_completed": s["is_completed"],
                                            "po_sum": defaultdict(float), "credit_sum": defaultdict(float),
                                            "batches": [], "courses": 0, "passed": [], "zero_credit_courses": []})
            row["courses"] += 1
            if row["is_completed"] is None:                   # the flag lives on the student, so any course row carries it
                row["is_completed"] = s["is_completed"]
            row["batches"].append(cr["batch_id"])
            row["passed"].append(s["passed"])
            if cr["credits"] <= 0:
                row["zero_credit_courses"].append(cr["name"])
                continue
            for po, value in s["po"].items():
                row["po_sum"][po] += value["percent"] * cr["credits"]
                row["credit_sum"][po] += cr["credits"]
    out = []
    for row in acc.values():
        po = {p: {"percent": row["po_sum"][p] / row["credit_sum"][p],
                  "level": row["po_sum"][p] / row["credit_sum"][p] * PO_LEVEL_SCALE / 100} for p in row["credit_sum"]}
        failed = sum(1 for p in row["passed"] if p is False)
        # completion: the flag on the student when someone set it, else "has results and no failed course"
        completed = row["is_completed"] if row["is_completed"] is not None else failed == 0
        batch = Counter(b for b in row["batches"] if b is not None)
        out.append({"key": row["key"], "name": row["name"], "enrollment_no": row["enrollment_no"], "roll_no": row["roll_no"],
                    "matched": row["matched"], "courses": row["courses"], "failed_courses": failed,
                    "completed": completed, "completed_source": "flag" if row["is_completed"] is not None else "derived",
                    "zero_credit_courses": row["zero_credit_courses"], "po": po,
                    "batch_id": min(batch, key=lambda b: (-batch[b], str(b))) if batch else None})
    return sorted(out, key=lambda r: (str(r["roll_no"] or r["name"]).casefold(), r["key"]))


def mean_final_po(students: List[Dict[str, Any]], po_codes: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """Mean of the students' final PO % (from program_students), per PO, over the students who have that PO."""
    out = {}
    for code in po_codes:
        vals = [s["po"][code]["percent"] for s in students if code in s["po"]]
        if vals:
            avg = sum(vals) / len(vals)
            out[code] = {"percent": r2(avg), "level": r2(avg * PO_LEVEL_SCALE / 100), "students": len(vals)}
    return out


def program_view(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    po_codes = sorted({p for cr in results for p in cr["po_codes"]})
    students = program_students(results)
    return {"po_codes": po_codes, "courses": [_course_head(cr) for cr in results],
            "students": [{**s, "po": {p: {k: r2(v) for k, v in vals.items()} for p, vals in s["po"].items()}} for s in students]}


# ---- 5. batch-wise: students who completed, batch against batch -----------------------------------------------------------------------

def batch_years(batch: Dict[str, Any]) -> tuple:
    """(start, end): the saved years, else read from a name such as "CSE 2022-26" or "2021-2025"; None when neither works."""
    start, end = batch.get("start_year"), batch.get("end_year")
    if start is None:
        match = re.search(r"\b((?:19|20)\d{2})\s*[-–/]\s*((?:19|20)?\d{2})\b", str(batch.get("batch_name") or ""))
        if match:
            start = int(match.group(1))
            tail = match.group(2)
            end = int(tail) if len(tail) == 4 else start // 100 * 100 + int(tail)
            if end < start:                                   # "1999-03" runs into the next century
                end += 100
    return start, end


def batch_view(results: List[Dict[str, Any]], batches: Dict[Any, Dict[str, Any]]) -> Dict[str, Any]:
    po_codes = sorted({p for cr in results for p in cr["po_codes"]})
    by_batch: Dict[Any, List[Dict[str, Any]]] = defaultdict(list)
    for s in program_students(results):
        by_batch[s["batch_id"]].append(s)
    rows = []
    for batch_id, members in by_batch.items():
        batch = batches.get(batch_id) or {}
        start, end = batch_years(batch)
        done = [m for m in members if m["completed"]]
        po = mean_final_po(done, po_codes)
        rows.append({"batch_id": str(batch_id) if batch_id else None, "name": batch.get("batch_name"),
                     "start_year": start, "end_year": end, "students": len(members), "completed": len(done),
                     "completion_percent": r2(len(done) / len(members) * 100), "po": po})
    rows.sort(key=lambda r: (r["start_year"] is None, r["start_year"] or 0, str(r["name"] or "")))
    return {"po_codes": po_codes, "batches": rows, "courses": [_course_head(cr) for cr in results]}


# ---- 6. course and program averages with exact counts ----------------------------------------------------------------------------------

def averages_view(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    courses = []
    for cr in results:
        passed = _only(cr["students"], True)
        courses.append({**_course_head(cr), "counts": counts(cr["students"]),
                        "passed_average": averages(passed, cr["co_codes"], cr["po_codes"])})
    students = program_students(results)
    done = [s for s in students if s["completed"]]
    po_codes = sorted({p for cr in results for p in cr["po_codes"]})
    return {"po_codes": po_codes, "courses": courses,
            "program": {"students": len(students), "completed": len(done),
                        "completion_percent": r2(len(done) / len(students) * 100) if students else None,
                        "completed_average": mean_final_po(done, po_codes)}}
