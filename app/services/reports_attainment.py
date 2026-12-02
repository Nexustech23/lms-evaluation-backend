# ============================================================
# CO / PO Attainment summary for the Reports dashboard: for every course in the scope, how far each course outcome (CO) was
# attained, and from that how far each programme outcome (PO) was attained, rolled up by programme and by batch.
# Read-only, college institutes only, no AI, no student named.
#
# THE MATHS IS NOT RE-INVENTED. A course's CO scores come from the same building blocks as the per-course Excel report
# (services/co_excel.py): the same exam fetch (absent and malpractice students left out), the same programme level bands
# and CO target, the same grouping of exams into categories with their weights, and the same per-category and final CO
# sheets, run on a throwaway workbook so the numbers cannot drift from the Excel report. PO attainment repeats the Excel
# report's formulas: PO % = sum of the CO-PO weights of the COs that were attained / sum of all the weights for that PO.
#
# A course that cannot be worked out is listed with the reason (no answer sheets, review pending, no CO-PO matrix, no
# programme level bands) and is left out of the roll-ups, never counted as zero.
# ============================================================

import asyncio
import logging
import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from bson import ObjectId
from fastapi import HTTPException
from openpyxl import Workbook

from app.services import co_excel
from app.services.reports_overview import institute_name_of, load_scope, scope_filters, scope_summary, scope_text
from app.services.reports_privacy import stamp
from app.services.reports_result_analysis import _text_cell, _write_table, scope_words

MAX_SUBJECTS = 40                       # bounded batch size, not a limit on the report scope
CONCURRENT_COURSES = 4
PO_LEVEL_SCALE = 3                      # the Excel report's PO level is the PO % on a scale of 0 to 3


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def final_co_scores(exams: List[Dict[str, Any]], targets: List[Dict[str, Any]], co_target: float,
                    matrix: Dict[str, Any], course: Dict[str, Any]):
    """The final CO attainment per CO, exactly as the per-course Excel report works it out (sync; run off the event loop)."""
    all_cos = sorted({co["co_code"] for exam in exams for student in exam.get("students", [])
                      for q in student.get("questions", []) for co in q.get("cos", [])})
    book = Workbook()
    book.remove(book.active)
    categories: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for exam in exams:
        category = co_excel.exam_category(exam)
        if category not in categories:
            categories[category] = {"members": [], "is_indirect": bool(exam.get("is_course_exit_summary"))}
            order.append(category)
        categories[category]["members"].append(exam)
    known = [label for _, label in co_excel._CATEGORY_PREFIXES]
    if "MOOCs" not in categories:
        categories["MOOCs"] = {"members": [], "is_indirect": False}
        order.append("MOOCs")
    order = sorted(order, key=lambda c: known.index(c) if c in known else 999)
    weights = {c: round(sum(m.get("weightage", 0) or 0 for m in categories[c]["members"]), 3) for c in order}
    reports = []
    for category in order:
        per_co, sheet = co_excel.build_category_sheet(book, category, categories[category]["members"], targets,
                                                      co_target, course.get("course", ""))
        reports.append({"category": category, "sheet_name": sheet, "weight": weights[category],
                        "is_indirect": categories[category]["is_indirect"], "per_co": per_co})
    scores, _ = co_excel.build_final_co_attainment_sheet(book, course, reports, all_cos, co_target, matrix)
    return all_cos, scores


def po_attainment(all_cos: List[str], scores: Dict[str, float], co_target: float,
                  matrix: Dict[str, Any]) -> Dict[str, Dict[str, float]]:
    """PO % and PO level, by the Excel report's formulas. A PO with no weights at all is left out."""
    result: Dict[str, Dict[str, float]] = {}
    for po in co_excel.po_codes_from_matrix(matrix):
        total = attained = 0.0
        for co in all_cos:
            weight = _number(((matrix.get(co) or {}).get(po)))
            if weight is None or weight <= 0:
                continue
            total += weight
            if (scores.get(co) or 0) >= co_target:
                attained += weight
        if total > 0:
            result[po] = {"percent": round(attained / total * 100, 2),
                          "level": round(round(attained / total * 100, 2) / 100 * PO_LEVEL_SCALE, 2),
                          "attained_weight": round(attained, 4), "total_weight": round(total, 4)}
    return result


async def subject_attainment(db, subject: Dict[str, Any]) -> Dict[str, Any]:
    """One course: its status, its COs against the target, and its POs."""
    sid = str(subject["_id"])
    matrix = subject.get("co_po_matrix") or {}
    row: Dict[str, Any] = {"id": sid, "name": subject.get("subject_name"), "code": subject.get("subject_code"),
                           "programme_id": subject.get("programme_id"), "batch_id": subject.get("batch_id"),
                           "semester": subject.get("semester"), "status": "ok", "co": [], "po": {}}
    try:
        exams = await co_excel.fetch_exams(db, sid)
    except HTTPException as exc:
        if exc.status_code == 409:                                    # a faculty review is still pending
            return {**row, "status": "pending_review"}
        raise
    if not any(exam["students"] for exam in exams):
        return {**row, "status": "no_data"}
    targets, co_target = await co_excel.fetch_targets(db, sid)
    if not targets:
        return {**row, "status": "no_targets"}
    course = {"course": subject.get("subject_name") or "", "course_code": subject.get("subject_code") or "",
              "semester": subject.get("semester") or "", "co_descriptions": {}, "branch": "", "faculty_display": ""}
    all_cos, scores = await asyncio.to_thread(final_co_scores, exams, targets, co_target, matrix, course)
    if not all_cos:
        return {**row, "status": "no_co_data"}
    row["co"] = [{"code": co, "score": round(scores.get(co) or 0, 2), "target": co_target,
                  "attained": (scores.get(co) or 0) >= co_target} for co in all_cos]
    if not matrix:
        return {**row, "status": "no_matrix"}
    row["po"] = po_attainment(all_cos, scores, co_target, matrix)
    if not row["po"]:
        row["status"] = "no_po_weights"
    return row


def _roll_up(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """A programme's or batch's PO % is the attained CO-PO weights of ALL its courses over the total of their weights
    (sum over sum), so a course that carries more weight counts for more. The old plain mean of the courses' percentages
    is kept as `mean_of_courses_percent`, only so the change can be shown side by side."""
    per_po: Dict[str, List[Dict[str, float]]] = {}
    attained = total = 0
    for r in rows:
        attained += sum(1 for c in r["co"] if c["attained"])
        total += len(r["co"])
        for po, value in r["po"].items():
            per_po.setdefault(po, []).append(value)
    po_out: Dict[str, Dict[str, Any]] = {}
    weight_attained_all = weight_total_all = 0.0
    for po, vals in per_po.items():
        weight_total = sum(v.get("total_weight", 0) for v in vals)
        weight_attained = sum(v.get("attained_weight", 0) for v in vals)
        percent = round(weight_attained / weight_total * 100, 1) if weight_total else None
        if percent is None:
            continue
        weight_attained_all += weight_attained
        weight_total_all += weight_total
        po_out[po] = {"percent": percent, "level": round(percent / 100 * PO_LEVEL_SCALE, 2), "subjects": len(vals),
                      "mean_of_courses_percent": round(sum(v["percent"] for v in vals) / len(vals), 1)}
    return {"subjects": len(rows), "co_attained": attained, "co_total": total, "po": po_out,
            "po_weight_attained": round(weight_attained_all, 4), "po_weight_total": round(weight_total_all, 4)}


def _po_finding(overall: Dict[str, Any], po_codes: List[str], target: Optional[float]) -> Optional[str]:
    """One sentence about the programme outcomes against the institute's target, from a fixed template."""
    values = {po: v["percent"] for po, v in (overall.get("po") or {}).items()}
    if not values:
        return None
    if target is None:
        return "No target is set for programme outcome attainment, so no gap is shown."
    below = [po for po in po_codes if po in values and values[po] < target]
    if not below:
        return f"All {len(values)} programme outcomes are at or above the {target:g}% target."
    worst = min(below, key=lambda po: values[po])
    return (f"{len(below)} of {len(values)} programme outcomes are below the {target:g}% target; the furthest is {worst} at "
            f"{values[worst]:g}% ({target - values[worst]:.1f} points below).")


async def prepare_attainment(db, institute_id, programme=None, batch=None, semester=None, lightweight=False):
    ctx = await load_scope(db, institute_id, programme, batch, semester,
                           with_exams=False, transcript_metadata_only=lightweight)
    # The report follows the semester only when the admin chose one; it does not default to the latest.
    subjects = [s for s in ctx["subjects"] if semester is None or s.get("semester") == semester]
    created = datetime.now(timezone.utc).isoformat()
    scope_line = scope_text({**ctx, "semester": semester}).replace("No semester with results", "All semesters")
    base = {
        "scope": {**scope_summary(ctx), "semester": semester, "semester_defaulted": False},
        "filters": scope_filters(ctx), "generated_at": created, "as_of": created,
        "stamp": stamp("CO / PO Attainment", scope_line, created, institute_name_of(ctx["institute"]),
                       note="Worked out live from the answer sheets when this report was created."),
        "limit": MAX_SUBJECTS, "subjects_in_scope": len(subjects),
    }
    return ctx, subjects, base


async def course_batches(db, subjects):
    """Bound both DB work and workbook threads. Cancellation cancels outstanding awaiters."""
    semaphore = asyncio.Semaphore(CONCURRENT_COURSES)

    async def one(subject):
        async with semaphore:
            try:
                return await subject_attainment(db, subject)
            except Exception:
                logging.exception("Attainment course calculation failed: %s", subject["_id"])
                return {"id": str(subject["_id"]), "name": subject.get("subject_name"),
                    "code": subject.get("subject_code"), "programme_id": subject.get("programme_id"),
                    "batch_id": subject.get("batch_id"), "semester": subject.get("semester"),
                    "status": "calculation_error", "co": [], "po": {}}

    for start in range(0, len(subjects), MAX_SUBJECTS):
        # A batch has at most four active course calculations.
        tasks = [asyncio.create_task(one(subject)) for subject in subjects[start:start + MAX_SUBJECTS]]
        try:
            for task in asyncio.as_completed(tasks):
                yield await task
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def assemble_attainment(db, institute_id, ctx, base, course_rows):
    batch_by_id, programme_name = ctx["batch_by_id"], ctx["programme_name"]
    rows = sorted(course_rows,
                  key=lambda r: (str(programme_name.get(r["programme_id"]) or ""), r["semester"] or 0, str(r["name"] or "")))
    usable = [r for r in rows if r["status"] in ("ok", "no_matrix", "no_po_weights")]
    po_rows = [r for r in rows if r["po"]]
    counts = {"in_scope": len(rows), "computed": len(usable), "with_po": len(po_rows)}
    for status in ("no_data", "pending_review", "no_matrix", "no_targets", "no_co_data", "no_po_weights", "calculation_error"):
        counts[status] = sum(1 for r in rows if r["status"] == status)

    def group(key: str, names) -> List[Dict[str, Any]]:
        out = []
        for gid in {r[key] for r in usable if r[key] is not None}:
            members = [r for r in usable if r[key] == gid]
            out.append({"id": str(gid), "name": names(gid), **_roll_up(members)})
        return sorted(out, key=lambda g: str(g["name"] or ""))

    from app.services.reports_scorecard import get_targets          # imported here: the scorecard imports this module
    targets = await get_targets(db, institute_id)
    programmes = group("programme_id", lambda g: programme_name.get(g))
    batches = group("batch_id", lambda g: (batch_by_id.get(g) or {}).get("batch_name"))
    po_codes = sorted({po for r in po_rows for po in r["po"]}, key=co_excel._po_sort_key)
    overall = _roll_up(usable)
    po_target = (targets.get("po_attainment") or {}).get("value")
    co_percent_target = (targets.get("co_attainment") or {}).get("value")
    programme_pos = [v for g in programmes for v in g["po"].values()]
    counts["attention"] = sum(r["status"] != "ok" or any(not c["attained"] for c in r["co"])
        or (po_target is not None and any(v["percent"] < po_target for v in r["po"].values())) for r in rows)
    counts["po_total"] = len(programme_pos)
    counts["po_met"] = sum(v["percent"] >= po_target for v in programme_pos) if po_target is not None else None
    return {
        **base, "too_many": False, "counts": counts, "po_codes": po_codes, "programmes": programmes, "batches": batches,
        "overall": overall, "po_target": po_target, "co_percent_target": co_percent_target,
        "processing": {"state": "complete", "processed": len(rows), "total": len(rows)},
        "findings": {"po": _po_finding(overall, po_codes, po_target)},
        "subjects": [{"id": r["id"], "name": r["name"], "code": r["code"], "status": r["status"], "semester": r["semester"],
                      "programme_id": str(r["programme_id"]) if r["programme_id"] else None,
                      "programme": programme_name.get(r["programme_id"]),
                      "batch": (batch_by_id.get(r["batch_id"]) or {}).get("batch_name"), "co": r["co"], "po": r["po"]}
                     for r in rows],
    }


async def build_attainment(db, institute_id: ObjectId, programme: Optional[str] = None, batch: Optional[str] = None,
                           semester: Optional[int] = None) -> Dict[str, Any]:
    ctx, subjects, base = await prepare_attainment(db, institute_id, programme, batch, semester)
    rows = [row async for row in course_batches(db, subjects)]
    return await assemble_attainment(db, institute_id, ctx, base, rows)


def build_workbook(report: Dict[str, Any], institute_name: str, generated_by: str) -> bytes:
    import io
    po_codes = report["po_codes"]
    book = Workbook()

    def po_table(ws, label: str, groups: List[Dict[str, Any]]):
        _write_table(ws, [label, "Courses counted", "COs attained", "COs total", *[f"{po} %" for po in po_codes]],
                     [[g["name"], g["subjects"], g["co_attained"], g["co_total"],
                       *[(g["po"].get(po) or {}).get("percent") for po in po_codes]] for g in groups])

    ws = book.active
    ws.title = "Programmes"
    po_table(ws, "Programme", report["programmes"])
    po_table(book.create_sheet("Batches"), "Batch", report["batches"])

    ws = book.create_sheet("Courses")
    words = {"ok": "Worked out", "no_matrix": "No CO-PO matrix", "no_data": "No answer sheets",
             "pending_review": "Review pending", "no_targets": "No programme level bands",
             "no_co_data": "No assessed CO marks", "no_po_weights": "No usable PO mapping weights", "calculation_error": "Calculation failed; retry required"}
    _write_table(ws, ["Course", "Code", "Programme", "Batch", "Semester", "Status", "COs (score / target)", *[f"{po} %" for po in po_codes]],
                 [[s["name"], s["code"], s["programme"], s["batch"], s["semester"], words.get(s["status"], s["status"]),
                   "; ".join(f"{c['code']} {c['score']}/{c['target']} {'attained' if c['attained'] else 'not attained'}" for c in s["co"]),
                   *[(s["po"].get(po) or {}).get("percent") for po in po_codes]] for s in report["subjects"]])

    counts = report["counts"]
    info = [
        ("Report", "CO / PO Attainment"), ("Institute", report["stamp"].get("institute") or institute_name),
        ("Scope", scope_words(report, "All semesters")),
        ("Courses in scope", counts.get("in_scope")), ("Courses worked out", counts.get("computed")),
        ("Data as of", report["as_of"] + " (worked out live from the answer sheets when the report was created)"),
        ("Report created (UTC)", report["generated_at"]),
        ("Report reference", f"{report['stamp']['run_ref']} | rules {report['stamp']['rules_version']}"),
        ("Status", report['stamp'].get("status") or "-"),
        ("Generated by", generated_by),
        ("CO attainment", "Same rules as the per-course Excel report: each exam's level comes from the share of students at or "
                          "above the threshold (level bands set on the programme), weighted by the exam weight; the final CO "
                          "score adds the direct categories and the course-exit (indirect) category by weight. A CO is "
                          "attained when its final score reaches the CO target."),
        ("PO attainment", "PO % = the CO-PO weights of the attained COs / all the CO-PO weights for that PO x 100. "
                          "Level = PO % / 100 x 3 (our own 0 to 3 scale; NBA does not define one). A programme's or batch's PO % "
                          "adds the attained weights of all its courses and divides by the total of their weights, so a course "
                          "with more weight counts for more."),
        ("Left out", "Absent and malpractice students; courses with no answer sheets, a pending review, no CO-PO matrix "
                     "(for PO) or no programme level bands. Courses left out are listed, never counted as zero."),
        ("PO target", report.get("po_target") if report.get("po_target") is not None else "Not set"),
        ("Coverage", f"CO: {counts.get('computed', 0)} courses; PO: {counts.get('with_po', 0)} courses; scope: {counts.get('in_scope', 0)} courses. Missing results are excluded, never zero."),
        ("Snapshot", report.get("report_id") or "Live calculation"),
        ("CO targets met", f"{report['overall']['co_attained']} of {report['overall']['co_total']}" if report['overall']['co_total'] else "Not available"),
        ("PO targets met", f"{counts['po_met']} of {counts['po_total']} programme-PO pairs" if counts.get('po_total') and counts.get('po_met') is not None else "Target not set or no assessed PO results"),
        ("Courses needing attention", counts.get('attention')),
        ("Limits", "No PO target is assumed. PO codes are programme-specific; compare them within their programme. No student is named."),
    ]
    ws = book.create_sheet("Report info")
    for r, (name, value) in enumerate(info, 1):
        _text_cell(ws, r, 1, name, bold=True)
        _text_cell(ws, r, 2, value)
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["B"].width = 100
    ws = book.create_sheet("CO details")
    _write_table(ws, ["Course", "Code", "Programme", "CO", "Score", "Target", "Target met"],
        [[s["name"], s["code"], s["programme"], co["code"], co["score"], co["target"], "Yes" if co["attained"] else "No"]
         for s in report["subjects"] for co in s["co"]])
    ws = book.create_sheet("PO weights")
    _write_table(ws, ["Course", "Programme", "PO", "Attained mapping weight", "Total mapping weight", "Attainment %", "PO target %"],
        [[s["name"], s["programme"], code, value["attained_weight"], value["total_weight"], value["percent"], report.get("po_target")]
         for s in report["subjects"] for code, value in s["po"].items()])
    ws = book.create_sheet("Summary")
    _write_table(ws, ["Programme", "CO targets met %", "Institute CO share target %"],
        [[g["name"], round(g["co_attained"] / g["co_total"] * 100, 2) if g["co_total"] else None, report.get("co_percent_target")]
         for g in report["programmes"]])
    if report["programmes"]:
        from openpyxl.chart import BarChart, Reference
        chart = BarChart()
        chart.title = "CO targets met by programme"
        chart.y_axis.title = "CO targets met (%)"
        chart.y_axis.scaling.min, chart.y_axis.scaling.max = 0, 100
        chart.add_data(Reference(ws, min_col=2, max_col=3 if report.get("co_percent_target") is not None else 2, min_row=1, max_row=ws.max_row), titles_from_data=True)
        chart.set_categories(Reference(ws, min_col=1, min_row=2, max_row=ws.max_row))
        ws.add_chart(chart, "E2")
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()
