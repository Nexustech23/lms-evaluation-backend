# ============================================================
# Evaluation board: where are the answer sheets stuck? One row per stage with how many sheets are in it and how long the
# open ones have waited, plus the same by course. Read-only, college institutes only, no AI.
#
# NO STUDENT IS NAMED and no faculty member is ranked: the unit is the answer sheet (counted) and the course. The owner of a
# stage is a ROLE ("the faculty of the course"), never a person. Wording is blame-free ("12 sheets have waited 8 days or more").
#
# Stages, from what an answer sheet record says:
#   uploaded           no marks yet                                   -> the evaluation has not run
#   waiting_review     marks are not final, a faculty review is open -> faculty owes a review
#   marks_final        marks are final from the AI evaluation         -> done (review is optional)
#   reviewed           a faculty member reviewed and finalised it     -> done
# Ageing only applies to the two open stages. The age of "waiting" is counted from when the sheet was evaluated; a re-grade
# overwrites that time, so ageing is approximate, and there is no per-sheet "published" time at all.
# The ageing limits (0-2, 3-7, 8+ days) are a starting point, not a standard; real limits should come from the 90th
# percentile of past times once there are a few dozen finished sheets.
# ============================================================

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from bson import ObjectId

from app.services.evaluation_review import pending_review
from app.services.reports_overview import (
    data_as_of, institute_name_of, load_scope, scope_filters, scope_summary, scope_text,
)
from app.services.reports_privacy import stamp

STAGES = [
    ("uploaded", "Uploaded, not yet evaluated", "Faculty of the course", "Run the evaluation for {n} uploaded sheets"),
    ("waiting_review", "Evaluated, waiting for faculty review", "Faculty of the course", "Review {n} evaluated sheets"),
    ("marks_final", "Evaluated, marks final", None, None),
    ("reviewed", "Reviewed by faculty", None, None),
]
BUCKETS = [("0-2 days", 0, 2), ("3-7 days", 3, 7), ("8 days or more", 8, None)]
COURSE_LIMIT = 100
OPEN = ("uploaded", "waiting_review")


def stage_of(answer: Dict[str, Any]) -> str:
    """Which stage an answer sheet is in, from its own record."""
    if answer.get("reviewed_by_professor") or answer.get("evaluation_status") == "faculty_reviewed":
        return "reviewed"
    if pending_review(answer):
        return "waiting_review"
    if answer.get("total_final_marks") is not None:
        return "marks_final"
    return "uploaded"


def _utc(value: Any) -> Optional[datetime]:
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def waited_days(answer: Dict[str, Any], stage: str, now: datetime) -> Optional[int]:
    """Whole days an open sheet has waited: since it was evaluated (waiting for review) or since it was uploaded."""
    start = _utc(answer.get("evaluated_at")) if stage == "waiting_review" else None
    start = start or _utc(answer.get("created_at"))
    if start is None:
        return None
    return max((now - start).days, 0)


def _bucket(days: int) -> str:
    for label, low, high in BUCKETS:
        if days >= low and (high is None or days <= high):
            return label
    return BUCKETS[-1][0]


def _course_name(exam: Dict[str, Any], subject_by_id: Dict[Any, Dict[str, Any]]) -> str:
    return (subject_by_id.get(exam.get("subject_id")) or {}).get("subject_name") or exam.get("exam_title") or "-"


async def build_board(db, institute_id: ObjectId, programme: Optional[str] = None, batch: Optional[str] = None,
                      semester: Optional[int] = None, limit=COURSE_LIMIT) -> Dict[str, Any]:
    ctx = await load_scope(db, institute_id, programme, batch, semester)
    now = datetime.now(timezone.utc)
    exams, answers, subjects = ctx["exams"], ctx["answers"], ctx["subjects"]
    exam_by_id = {e["_id"]: e for e in exams}
    subject_by_id = {s["_id"]: s for s in subjects}

    counts = {key: 0 for key, *_ in STAGES}
    ages: Dict[str, List[int]] = {key: [] for key in OPEN}
    unknown_age = {key: 0 for key in OPEN}
    by_course: Dict[str, Dict[str, Any]] = {}
    for answer in answers:
        stage = stage_of(answer)
        counts[stage] += 1
        exam = exam_by_id.get(answer.get("exam_id")) or {}
        name = _course_name(exam, subject_by_id)
        row = by_course.setdefault(name, {"name": name, "sheets": 0, "uploaded": 0, "waiting_review": 0, "oldest_days": None})
        row["sheets"] += 1
        if stage in OPEN:
            row[stage] += 1
            days = waited_days(answer, stage, now)
            if days is None:
                unknown_age[stage] += 1
            else:
                ages[stage].append(days)
                row["oldest_days"] = days if row["oldest_days"] is None else max(row["oldest_days"], days)

    stages = []
    for key, label, owner, action in STAGES:
        entry: Dict[str, Any] = {"key": key, "label": label, "count": counts[key], "owner_role": owner,
                                 "open": key in OPEN, "next_action": (action.format(n=counts[key]) if action and counts[key] else None),
                                 "buckets": None, "oldest_days": None, "age_unknown": 0}
        if key in OPEN:
            entry["buckets"] = [{"label": label_, "count": sum(1 for d in ages[key] if _bucket(d) == label_)}
                                for label_, *_ in BUCKETS]
            entry["oldest_days"] = max(ages[key]) if ages[key] else None
            entry["age_unknown"] = unknown_age[key]
        stages.append(entry)

    courses = sorted((r for r in by_course.values() if r["uploaded"] or r["waiting_review"]),
                     key=lambda r: (-(r["oldest_days"] if r["oldest_days"] is not None else -1), -(r["uploaded"] + r["waiting_review"]), r["name"]))
    total, open_total = len(answers), counts["uploaded"] + counts["waiting_review"]
    long_waits = sum(b["count"] for s in stages if s["open"] for b in (s["buckets"] or []) if b["label"] == BUCKETS[-1][0])
    if not total:
        headline = "No answer sheets in this selection yet."
    elif not open_total:
        headline = f"All {total} answer sheets are evaluated and final."
    else:
        headline = (f"{open_total} of {total} answer sheets still need work"
                    + (f"; {long_waits} of them have waited {BUCKETS[-1][0]}." if long_waits else "."))
    as_of = data_as_of(answers, exams)
    return {
        "scope": scope_summary(ctx), "filters": scope_filters(ctx), "generated_at": now.isoformat(), "as_of": as_of,
        "stamp": stamp("Evaluation Board", scope_text(ctx), as_of, institute_name_of(ctx["institute"]),
                       note="Ageing is approximate: a re-grade resets the evaluated time."),
        "total": total, "open": open_total, "headline": headline, "stages": stages,
        "courses": {"items": courses if limit is None else courses[:limit], "total": len(courses), "truncated": limit is not None and len(courses) > limit},
        "rules": {"buckets": [b[0] for b in BUCKETS], "limits_are_provisional": True,
                  "note": "No student is named and no faculty member is ranked. Owners are roles, not people."},
    }
