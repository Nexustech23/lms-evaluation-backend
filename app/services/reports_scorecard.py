# ============================================================
# Committee scorecard: one page, six measures, each with its target, a plain status word, how much data stands behind it and
# (for pass %) an honest comparison with the previous semester. Read-only, college institutes only, no student named, and
# NO AI: every sentence comes from a fixed template filled with the numbers, so the sentence and the table cannot disagree.
#
# Rules that keep it honest (all are product rules, not accreditation rules):
#   * A target is whatever the institute has set. If none is set the value is shown with "Target not set" and no status
#     word; nothing is ever pre-filled. The old 60 % on the hub is a default, not a target of this scorecard.
#   * A measure built from part of the data says so ("Provisional: based on 38 of 45 courses") and gets no on/below-target
#     word; with fewer than half the data it is "Not enough data" and the value is a dash.
#   * A change is called clear only when both groups have 10 or more students and the 95 % interval of the difference
#     excludes 0. Otherwise: "No clear change (within normal variation)".
#   * A rate from fewer than 10 students is hidden (reports_privacy).
# ============================================================

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from bson import ObjectId
from fastapi import HTTPException

from app.services import reports_attainment
from app.services.reports_overview import build_overview
from app.services.reports_privacy import LOW_NUMBER, SMALL_GROUP, stamp
from app.services.reports_stats import newcombe_difference

TARGETS = "reportTargets"
REVIEW_DAYS = 365                         # a target is to be confirmed again after a year

KPIS = [
    {"key": "pass_percent", "label": "Pass %", "direction": "at_least",
     "definition": "Students with no failed subject / students who appeared, for the semester shown."},
    {"key": "co_attainment", "label": "Course outcomes attained", "direction": "at_least",
     "definition": "Course outcomes whose final score reached the CO target / all course outcomes of the courses worked out."},
    {"key": "po_attainment", "label": "Programme outcome attainment", "direction": "at_least",
     "definition": "Attained CO-PO weights / all CO-PO weights, over every course worked out (our own measure; NBA does not define one)."},
    {"key": "backlog_share", "label": "Students with a backlog", "direction": "at_most",
     "definition": "Students with at least one failed subject in any semester / students with results. Lower is better."},
    {"key": "evaluation_complete", "label": "Answer sheets reviewed", "direction": "at_least",
     "definition": "Answer sheets whose marking is final / all answer sheets of the exams in scope."},
    {"key": "data_readiness", "label": "Courses with CO-PO mapping", "direction": "at_least",
     "definition": "Courses that have a CO-PO matrix / all courses in scope."},
]
KPI_BY_KEY = {k["key"]: k for k in KPIS}

STATUS = {                                # status -> (words, a symbol that survives a black-and-white print)
    "on_target": ("On target", "(+)"), "below_target": ("Below target", "(-)"), "provisional": ("Provisional", "(~)"),
    "not_enough_data": ("Not enough data", "(?)"), "target_not_set": ("Target not set", "(.)"),
}
ORDERING = ("Measures below target come first, then the largest clear change, then the usual order. "
            "A dash means no value could be worked out; a measure from fewer than 10 students is hidden.")


# ---- targets ---------------------------------------------------------------------------------------------------------------

async def get_targets(db, institute_id: ObjectId) -> Dict[str, Dict[str, Any]]:
    """The current target of each measure: the newest record per measure. Older records are kept (nothing is overwritten)."""
    current: Dict[str, Dict[str, Any]] = {}
    async for doc in db[TARGETS].find({"institute_id": institute_id}).sort("set_at", 1):
        current[doc["kpi"]] = doc
    now = datetime.now(timezone.utc)
    out = {}
    for key, doc in current.items():
        review_by = doc.get("review_by")
        out[key] = {"value": doc["value"], "set_by": doc.get("set_by_name"),
                    "set_at": doc["set_at"].isoformat() if isinstance(doc.get("set_at"), datetime) else doc.get("set_at"),
                    "review_by": review_by.isoformat() if isinstance(review_by, datetime) else review_by,
                    "review_due": bool(isinstance(review_by, datetime) and review_by.replace(tzinfo=timezone.utc) < now)}
    return out


async def set_target(db, institute_id: ObjectId, user: Dict[str, Any], kpi: str, value: float,
                     review_by: Optional[str] = None) -> Dict[str, Any]:
    # PSO has its own report target; it is not an extra committee-scorecard measure.
    if kpi not in KPI_BY_KEY and kpi not in ('pso_attainment', 'indirect_po_attainment', 'final_po_attainment'):
        raise HTTPException(status_code=400, detail="Unknown measure")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 100:
        raise HTTPException(status_code=400, detail="A target is a percentage between 0 and 100")
    now = datetime.now(timezone.utc)
    if review_by:
        try:
            review = datetime.fromisoformat(review_by)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="The review date must look like 2027-06-30") from exc
        if review <= now.replace(tzinfo=None):
            raise HTTPException(status_code=400, detail="The review date must be in the future")
    else:
        review = (now + timedelta(days=REVIEW_DAYS)).replace(tzinfo=None)
    await db[TARGETS].insert_one({"institute_id": institute_id, "kpi": kpi, "value": float(value),
                                  "set_by": ObjectId(str(user["_id"])), "set_by_name": user.get("fullName") or "-",
                                  "set_at": now, "review_by": review})
    return (await get_targets(db, institute_id))[kpi]


# ---- one measure -----------------------------------------------------------------------------------------------------------

def _pct(part: float, whole: float) -> Optional[float]:
    return round(part / whole * 100, 1) if whole else None


def _measure(kpi: Dict[str, Any], counted: Optional[float], total: Optional[float], value_of: Optional[float],
             unit_word: str, targets: Dict[str, Any], hidden: bool = False, unavailable: Optional[str] = None,
             coverage: Optional[float] = None, shown: Optional[int] = None) -> Dict[str, Any]:
    """Build one KPI row. `value_of` is the percentage; coverage is the share of the data it stands on (None = complete)."""
    key = kpi["key"]
    target = targets.get(key)
    out: Dict[str, Any] = {"key": key, "label": kpi["label"], "unit": "%", "direction": kpi["direction"],
                           "definition": kpi["definition"], "value": None, "counted": None, "of": None, "basis": None,
                           "target": target, "change": None, "sentence": None, "reason": unavailable}
    if hidden:
        status, out["basis"], out["reason"] = "not_enough_data", f"Fewer than {SMALL_GROUP} students: not shown", "small_group"
    elif unavailable or value_of is None or not total:
        status, out["basis"] = "not_enough_data", (unavailable or "No data for this scope yet")
    else:
        cover = 1.0 if coverage is None else coverage
        out["value"], out["counted"], out["of"] = value_of, counted, total
        if cover >= 1:
            status, out["basis"] = "complete", f"Based on {unit_word}"
        elif cover >= 0.5:
            status, out["basis"] = "provisional", f"Provisional: based on {unit_word}"
        else:
            status, out["value"], out["basis"] = "not_enough_data", None, f"Not enough data: only {unit_word}"
        if status == "complete":
            if target is None:
                status = "target_not_set"
            else:
                good = value_of >= target["value"] if kpi["direction"] == "at_least" else value_of <= target["value"]
                status = "on_target" if good else "below_target"
    words, symbol = STATUS[status] if status in STATUS else ("Complete", "")
    if status == "target_not_set":
        words, symbol = STATUS["target_not_set"]
    out.update({"status": status, "status_word": words, "symbol": symbol,
                "state": "suppressed" if hidden else ("no_data" if out["value"] is None else
                                                      ("low_n" if shown is not None and shown < LOW_NUMBER else "normal"))})
    return out


def _change(current_s: int, current_n: int, prev_s: Optional[int], prev_n: Optional[int]) -> Dict[str, Any]:
    """Pass % against the previous semester: clear only if both groups are 10 or more and the 95 % interval excludes 0."""
    if prev_s is None or not prev_n or current_n < SMALL_GROUP or prev_n < SMALL_GROUP:
        return {"kind": "no_comparison", "previous_pct": None}
    diff = newcombe_difference(current_s, current_n, prev_s, prev_n)
    d, low, high = diff
    kind = "clear_rise" if low > 0 else "clear_fall" if high < 0 else "no_clear_change"
    return {"kind": kind, "delta_points": d, "interval": [low, high], "previous_pct": _pct(prev_s, prev_n),
            "previous_n": prev_n, "previous_passed": prev_s}


def _sentence(m: Dict[str, Any]) -> str:
    """The sentence under a measure, from a fixed template. It reads the same numbers the table shows."""
    if m["value"] is None:
        return f"{m['label']}: {m['basis']}."
    base = f"{m['label']} is {m['value']:g}% ({m['counted']:g} of {m['of']:g})"
    change = m.get("change") or {}
    if change.get("kind") in ("clear_rise", "clear_fall", "no_clear_change"):
        move = "up" if change["delta_points"] > 0 else "down" if change["delta_points"] < 0 else "level"
        base += (f", {move} {abs(change['delta_points']):g} points from {change['previous_pct']:g}% last semester "
                 f"({change['previous_passed']} of {change['previous_n']}). ")
        base += ("This is a clear change." if change["kind"] != "no_clear_change"
                 else "No clear change (within normal variation).")
    elif change.get("kind") == "mixed_cohorts":
        base += ". Last semester's figure mixes different batches, so no comparison is made; choose a batch to compare."
    else:
        base += "."
    if m["status"] in ("on_target", "below_target"):
        base += f" Target {m['target']['value']:g}%: {m['status_word'].lower()}."
    elif m["status"] == "target_not_set":
        base += " Target not set."
    elif m["status"] == "provisional":
        base += " Provisional, so no status is given."
    return base


# ---- the scorecard ---------------------------------------------------------------------------------------------------------

async def build_scorecard(db, institute_id: ObjectId, programme: Optional[str] = None, batch: Optional[str] = None,
                          semester: Optional[int] = None) -> Dict[str, Any]:
    overview = await build_overview(db, institute_id, programme, batch, semester)
    resolved = overview["scope"]["semester"]
    attainment = await reports_attainment.build_attainment(db, institute_id, programme, batch, resolved)
    targets = await get_targets(db, institute_id)
    return compose_scorecard(overview, attainment, targets)


def compose_scorecard(overview, attainment, targets):
    """Compose the same measures from already calculated, revision-matched inputs."""
    tiles, coverage = overview["tiles"], overview["coverage"]
    backlog_word = overview["labels"]["backlog"]
    by = {k["key"]: k for k in KPIS}
    measures: List[Dict[str, Any]] = []

    # pass %
    p = tiles["pass_percent"]
    n, passed = p["of"], p["passed"]
    students = coverage["students"]
    m = _measure(by["pass_percent"], passed, n, p["value"], f"{passed} of {n} students who appeared" if n else "",
                 targets, hidden=p["reason"] == "small_group", shown=n,
                 coverage=min(1.0, n / students) if (n and students) else None)
    if m["value"] is not None:
        # With no batch chosen, last semester's figure can mix different batches (cohorts), so it is not comparable.
        m["change"] = ({"kind": "mixed_cohorts", "previous_pct": None} if p.get("previous_mixes_batches")
                       else _change(passed, n, p.get("previous_passed"), p.get("previous_n")))
    measures.append(m)

    # course outcomes and programme outcomes
    if attainment.get("too_many"):
        note = "Choose a programme, a batch or a semester (too many courses to work out at once)"
        measures.append(_measure(by["co_attainment"], None, None, None, "", targets, unavailable=note))
        measures.append(_measure(by["po_attainment"], None, None, None, "", targets, unavailable=note))
    else:
        overall, counts = attainment.get("overall") or {}, attainment["counts"]
        in_scope = counts.get("in_scope") or 0
        co_total, co_att = overall.get("co_total") or 0, overall.get("co_attained") or 0
        measures.append(_measure(by["co_attainment"], co_att, co_total, _pct(co_att, co_total),
                                 f"{counts.get('computed', 0)} of {in_scope} courses", targets,
                                 coverage=(counts.get("computed", 0) / in_scope) if in_scope else None))
        w_total, w_att = overall.get("po_weight_total") or 0, overall.get("po_weight_attained") or 0
        measures.append(_measure(by["po_attainment"], w_att, w_total, _pct(w_att, w_total),
                                 f"{counts.get('with_po', 0)} of {in_scope} courses", targets,
                                 coverage=(counts.get("with_po", 0) / in_scope) if in_scope else None))
    # backlog share (lower is better)
    b = tiles["backlogs"]
    withres = b["of"]
    measures.append(_measure(by["backlog_share"], b["value"], withres, _pct(b["value"], withres) if withres else None,
                             f"{b['value']} of {withres} students with results" if withres else "", targets,
                             hidden=b["reason"] == "small_group",
                             shown=withres,
                             coverage=min(1.0, coverage["with_results"] / students) if (students and withres) else None))
    # answer sheets reviewed
    e = tiles["evaluation"]
    measures.append(_measure(by["evaluation_complete"], e["value"], e["of"],
                             _pct(e["value"], e["of"]) if e["of"] else None,
                             f"{e['value']} of {e['of']} answer sheets" if e["of"] else "", targets))
    # courses with CO-PO mapping
    d = tiles["data_checks"]
    total_courses = d.get("courses_total") or 0
    mapped = total_courses - (d.get("courses") or 0)
    measures.append(_measure(by["data_readiness"], mapped, total_courses, _pct(mapped, total_courses),
                             f"{mapped} of {total_courses} courses", targets))

    for m in measures:
        m["sentence"] = _sentence(m)
    order = {"below_target": 0}
    measures.sort(key=lambda m: (order.get(m["status"], 1),
                                 -abs((m.get("change") or {}).get("delta_points") or 0)
                                 if (m.get("change") or {}).get("kind") in ("clear_rise", "clear_fall") else 0,
                                 [k["key"] for k in KPIS].index(m["key"])))

    tally = {s: sum(1 for m in measures if m["status"] == s) for s in STATUS}
    headline = (f"Of {len(measures)} measures, {tally['below_target']} below target, {tally['on_target']} on target, "
                f"{tally['provisional']} provisional, {tally['not_enough_data']} without enough data and "
                f"{tally['target_not_set']} with no target set.")
    changes = [m["sentence"] for m in measures
               if (m.get("change") or {}).get("kind") in ("clear_rise", "clear_fall")][:3]
    gaps = [{"key": key, "count": count, "text": text} for key, count, text in (
        ("courses", d.get("courses") or 0, "courses have no CO-PO mapping"),
        ("exams", d.get("exams") or 0, "exams have no CO tags"),
        ("stale", d.get("stale") or 0, "results are out of date and left out"),
        ("pending", e.get("pending") or 0, "answer sheets are waiting for review")) if count]
    st = overview["stamp"]
    note = ("Course and programme outcomes are worked out live from the answer sheets when the report is created."
            if not attainment.get("too_many") else None)
    return {
        "scope": overview["scope"], "filters": overview["filters"], "generated_at": datetime.now(timezone.utc).isoformat(),
        "as_of": st["data_as_of"], "labels": {"backlog": backlog_word},
        "stamp": stamp("Committee Scorecard", st["scope"], st["data_as_of"], institute_name_of_overview(overview), note=note),
        "headline": headline, "changes": changes, "kpis": measures, "gaps": gaps,
        "rules": {"small_group": SMALL_GROUP, "low_number": LOW_NUMBER, "ordering": ORDERING, "review_days": REVIEW_DAYS},
        "targets_set": len(targets),
    }


def institute_name_of_overview(overview: Dict[str, Any]) -> Optional[str]:
    return (overview.get("stamp") or {}).get("institute")
