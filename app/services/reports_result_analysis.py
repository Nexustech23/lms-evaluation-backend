# ============================================================
# Result Analysis report: how a semester's results turned out, by programme, subject, grade and CGPA. Read-only, college
# institutes only, no AI. It uses the same scope and the same pass rule as the Reports overview, so the numbers match.
#
# Students are never named here: every row is a count, an average or a percentage. The Excel export carries the same
# numbers plus a "Report info" sheet that says what the numbers cover and how they were worked out.
# ============================================================

import asyncio
import hashlib
import io
import json
import logging
import re
import statistics
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from bson import ObjectId
from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

from app.models.institute import institute_type_of
from app.services import report_outbox, report_store
from app.services.reports_overview import (
    AT_RISK_MIN_CGPA, AT_RISK_MIN_FAILED_PAPERS, FAIL_GRADES, GRADE_ORDER, PASS_TARGET_PERCENT, _failed, _grades,
    _iso, _mean, _mean_cgpa, _number, _object_id, _pass_summary, _percent, data_as_of, institute_name_of, load_scope,
    scope_filters, scope_summary, scope_text,
)
from app.services.result_revision import transaction
from app.services.reports_privacy import LOW_NUMBER, SMALL_GROUP, group_state, hidden_indexes, hide_fields, stamp

CGPA_BANDS = [(0, 4), (4, 5), (5, 6), (6, 7), (7, 8), (8, 9), (9, 10)]
# The only transcript fields this report reads; fetching just these keeps the first calculation quick.
TRANSCRIPT_FIELDS = ("cgpa", "subjects.subject", "subjects.grade", "subjects.marks",
                     "updated_at", "created_at", "evaluated_at", "reviewed_at")
KIND = "result-analysis-page"
RULES = "result-analysis-v2"          # change it when the numbers are worked out differently: old copies are then recalculated
log = logging.getLogger(__name__)


def _grade_key(grade: str):
    return (GRADE_ORDER.index(grade) if grade in GRADE_ORDER else len(GRADE_ORDER), grade)


def _subject_rows(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One row per subject name: how many sat it, how many passed, and the spread of the marks."""
    by_subject: Dict[str, Dict[str, Any]] = {}
    for record in records:
        for subject in record.get("subjects") or []:
            if not isinstance(subject, dict):
                continue
            grade = str(subject.get("grade") or "").strip().upper()
            if not grade:
                continue
            name = str(subject.get("subject") or "").strip() or "-"
            entry = by_subject.setdefault(name, {"grades": {}, "marks": []})
            entry["grades"][grade] = entry["grades"].get(grade, 0) + 1
            marks = _number(subject.get("marks"))
            if marks is not None:
                entry["marks"].append(marks)
    rows = []
    for name, entry in by_subject.items():
        appeared = sum(entry["grades"].values())
        passed = sum(count for grade, count in entry["grades"].items() if grade not in FAIL_GRADES)
        marks = entry["marks"]
        pass_pct = _percent(passed, appeared)
        row = {
            "name": name, "appeared": appeared, "passed": passed, "pass_pct": pass_pct,
            "mean": round(sum(marks) / len(marks), 1) if marks else None,
            "median": round(statistics.median(marks), 1) if marks else None,
            "highest": max(marks) if marks else None, "lowest": min(marks) if marks else None,
            "small": appeared < LOW_NUMBER, "state": group_state(appeared, pass_pct), "grades": entry["grades"],
        }
        if appeared < SMALL_GROUP:                       # under 10: the rate and every count behind it are removed
            hide_fields(row, ("appeared", "passed", "pass_pct", "mean", "median", "highest", "lowest", "grades"))
        rows.append(row)
    return sorted(rows, key=lambda r: (r["pass_pct"] if r["pass_pct"] is not None else 101, r["name"]))


def _cgpa_distribution(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    values = [c for c in (_number(r.get("cgpa")) for r in records) if c is not None]
    bands = []
    for index, (low, high) in enumerate(CGPA_BANDS):
        last = index == len(CGPA_BANDS) - 1
        count = sum(1 for v in values if low <= v < high or (last and v == high))
        bands.append({"label": f"{low}-{high}", "from": low, "to": high, "count": count})
    return bands if values else []


MAX_HEATMAP_SUBJECTS = 40
MARK_BIN = 5


def _heatmap(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Subject x semester: how many sat it, how many failed. A cell from fewer than 10 students is hidden, never shown as 0."""
    cells: Dict[Any, List[int]] = {}
    for record in records:
        semester = record.get("semester_no")
        if not isinstance(semester, int):
            continue
        for subject in record.get("subjects") or []:
            if not isinstance(subject, dict):
                continue
            grade = str(subject.get("grade") or "").strip().upper()
            if not grade:
                continue
            name = str(subject.get("subject") or "").strip() or "-"
            entry = cells.setdefault((name, semester), [0, 0])
            entry[0] += 1
            entry[1] += 1 if grade in FAIL_GRADES else 0
    semesters = sorted({sem for _, sem in cells})
    names = sorted({name for name, _ in cells})
    rows = []
    for name in names[:MAX_HEATMAP_SUBJECTS]:
        row_cells = []
        for sem in semesters:
            appeared, failed = cells.get((name, sem), (0, 0))
            pass_pct = _percent(appeared - failed, appeared) if appeared else None
            cell = {"semester": sem, "state": group_state(appeared, pass_pct), "appeared": appeared or None,
                    "failed": failed if appeared else None, "pass_pct": pass_pct}
            if appeared and appeared < SMALL_GROUP:
                cell.update({"appeared": None, "failed": None, "pass_pct": None})
            row_cells.append(cell)
        rows.append({"name": name, "cells": row_cells})
    return {"semesters": semesters, "rows": rows, "truncated": len(names) > MAX_HEATMAP_SUBJECTS}


def _marks_distribution(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Marks in bins of 5, each split into subject results with a passing and a failing grade, so the place where passing begins and
    any pile-up just above it can be seen. Fewer than 10 marks: nothing is sent."""
    bins = [{"from": low, "to": low + MARK_BIN, "passed": 0, "failed": 0} for low in range(0, 100, MARK_BIN)]
    total = 0
    for record in records:
        for subject in record.get("subjects") or []:
            if not isinstance(subject, dict):
                continue
            marks = _number(subject.get("marks"))
            grade = str(subject.get("grade") or "").strip().upper()
            if marks is None or not grade or marks < 0 or marks > 100:
                continue
            index = min(int(marks // MARK_BIN), len(bins) - 1)          # 100 belongs to the top bin
            bins[index]["failed" if grade in FAIL_GRADES else "passed"] += 1
            total += 1
    if total < SMALL_GROUP:
        return {"state": "suppressed" if total else "no_data", "total": None, "bins": []}
    return {"state": "normal", "total": total, "bins": bins}


async def build_result_analysis(db, institute_id: ObjectId, programme: Optional[str] = None,
                                batch: Optional[str] = None, semester: Optional[int] = None) -> Dict[str, Any]:
    ctx = await load_scope(db, institute_id, programme, batch, semester, with_exams=False, with_subjects=False,
                           transcript_fields=TRANSCRIPT_FIELDS)
    records, previous = ctx["semester_records"], ctx["previous_records"]
    batch_by_id, programme_name = ctx["batch_by_id"], ctx["programme_name"]

    current, before = _pass_summary(records), _pass_summary(previous)
    graded = [r for r in records if _grades(r)]
    cgpas = [c for c in (_number(r.get("cgpa")) for r in graded) if c is not None]
    subjects = _subject_rows(records)
    ranked = [s for s in subjects if s["pass_pct"] is not None]
    overall_state = group_state(current["n"], current["pass_pct"])
    hidden = overall_state == "suppressed"                   # fewer than 10 students in the whole scope

    programmes = []
    for key in {(batch_by_id.get(r.get("batch_id")) or {}).get("programme_id") for r in graded}:
        if key is None:
            continue
        rows = [r for r in graded if (batch_by_id.get(r.get("batch_id")) or {}).get("programme_id") == key]
        summary = _pass_summary(rows)
        programmes.append({
            "id": str(key), "name": programme_name.get(key) or "-", "appeared": summary["n"],
            "passed": summary["passed"], "pass_pct": summary["pass_pct"], "average_cgpa": _mean_cgpa(rows),
            "small": summary["n"] < LOW_NUMBER, "state": group_state(summary["n"], summary["pass_pct"]),
            "below_target": summary["pass_pct"] is not None and summary["pass_pct"] < PASS_TARGET_PERCENT,
        })
    # Programmes split the students of the scope, so hiding one could be undone by subtraction from the shown total.
    # hidden_indexes hides every part under 10 and, when exactly one is hidden, the next-smallest part as well.
    for index in hidden_indexes([p["appeared"] for p in programmes]):
        small = programmes[index]["appeared"] < SMALL_GROUP
        hide_fields(programmes[index], ("appeared", "passed", "pass_pct", "average_cgpa"))
        programmes[index]["below_target"] = False
        programmes[index]["state"] = "suppressed" if small else "suppressed_neighbour"
    programmes.sort(key=lambda p: (p["pass_pct"] if p["pass_pct"] is not None else 101, p["name"]))

    overall: Dict[str, int] = {}
    for record in graded:
        for grade in _grades(record):
            overall[grade] = overall.get(grade, 0) + 1
    total_grades = sum(overall.values())
    order = sorted(overall, key=_grade_key)
    as_of = data_as_of(records)
    findings = {"subject_pass": None, "cgpa": None, "fail_count": None, "marks": None}
    if not hidden and ranked:
        below = sum(1 for s in ranked if s["pass_pct"] < PASS_TARGET_PERCENT)
        findings["subject_pass"] = (f"{ranked[0]['name']} has the lowest pass % ({ranked[0]['pass_pct']:g}%, {ranked[0]['appeared']} "
                                    f"students); {below} of {len(ranked)} subjects are below the {PASS_TARGET_PERCENT:g}% mark.")
    if not hidden and ranked:
        visible = [s for s in ranked if s["appeared"] is not None]
        failed_by = sorted(((s["appeared"] - s["passed"], s["name"], s["appeared"]) for s in visible), key=lambda x: (-x[0], x[1]))
        total_failed = sum(f for f, _, _ in failed_by)
        if failed_by and total_failed:
            top = failed_by[0]
            findings["fail_count"] = (f"{top[1]} has the most failures ({top[0]} of {top[2]} students); {total_failed} failing "
                                      f"results across {sum(1 for f, _, _ in failed_by if f)} of {len(failed_by)} subjects.")
        elif failed_by:
            findings["fail_count"] = f"No student failed any of the {len(failed_by)} subjects shown."
    bands = _cgpa_distribution(graded) if not hidden else []
    if bands and sum(b["count"] for b in bands):
        top_band = max(bands, key=lambda b: b["count"])
        findings["cgpa"] = (f"Most students ({_percent(top_band['count'], sum(b['count'] for b in bands)):g}%) have a CGPA "
                            f"between {top_band['from']} and {top_band['to']}.")
    marks = _marks_distribution(records) if not hidden else {"state": "suppressed", "total": None, "bins": []}
    if marks["bins"]:
        top = max(marks["bins"], key=lambda b: b["passed"] + b["failed"])
        failing = sum(b["failed"] for b in marks["bins"])
        findings["marks"] = (f"Most marks ({_percent(top['passed'] + top['failed'], marks['total']):g}%) are between {top['from']} and "
                             f"{top['to']}; {failing} of {marks['total']} subject results have a failing grade.")
    previous_shown = before["n"] >= SMALL_GROUP and not hidden
    if hidden:                                               # nothing from a scope of fewer than 10 students is sent
        order, overall, total_grades, cgpas = [], {}, 0, []
        graded_for_cgpa = []
    else:
        graded_for_cgpa = graded

    return {
        "scope": scope_summary(ctx),
        "filters": scope_filters(ctx),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "as_of": as_of,
        "stamp": stamp("Result Analysis", scope_text(ctx), as_of, institute_name_of(ctx["institute"])),
        "findings": findings,
        "summary": {
            "appeared": None if hidden else current["n"], "passed": None if hidden else current["passed"],
            "failed": None if hidden else current["n"] - current["passed"],
            "pass_pct": None if hidden else current["pass_pct"],
            "previous_pass_pct": before["pass_pct"] if previous_shown else None,
            "average_cgpa": _mean(cgpas),
            "previous_average_cgpa": _mean_cgpa(previous) if previous_shown else None,
            "highest_cgpa": max(cgpas) if cgpas else None, "lowest_cgpa": min(cgpas) if cgpas else None,
            "lowest_subject": ({"name": ranked[0]["name"], "pass_pct": ranked[0]["pass_pct"],
                                "n": ranked[0]["appeared"]} if ranked and not hidden else None),
            "state": overall_state,
        },
        "programmes": [] if hidden else programmes,
        "subjects": [] if hidden else [{k: v for k, v in s.items() if k != "grades"} for s in subjects],
        "grades": {
            "order": order,
            "overall": [{"grade": g, "count": overall[g], "percent": _percent(overall[g], total_grades)} for g in order],
            "subjects": [] if hidden else [{"name": s["name"], "counts": s["grades"]} for s in subjects],
        },
        "cgpa_distribution": _cgpa_distribution(graded_for_cgpa),
        "heatmap": {"semesters": [], "rows": [], "truncated": False} if hidden else _heatmap(ctx["records"]),
        "marks_distribution": marks,
        "rules": {"fail_grades": sorted(FAIL_GRADES), "pass_target_percent": PASS_TARGET_PERCENT,
                  "at_risk_failed_papers": AT_RISK_MIN_FAILED_PAPERS, "at_risk_min_cgpa": AT_RISK_MIN_CGPA,
                  "small_group": SMALL_GROUP, "low_number": LOW_NUMBER},
    }


# ---- saved copy ------------------------------------------------------------------------------------------------------
# Working the report out reads every result in the college, so the finished report is saved and reused until a result,
# course, batch or programme changes (the institute's source revision moves on). It holds counts only, no student names.

def scope_key(institute_id: ObjectId, programme: Optional[str], batch: Optional[str], semester: Optional[int]) -> str:
    return hashlib.sha256(json.dumps([str(institute_id), programme, batch, semester]).encode()).hexdigest()


async def read(db, institute_id: ObjectId, programme: Optional[str] = None, batch: Optional[str] = None,
               semester: Optional[int] = None, report_id: Optional[str] = None) -> Dict[str, Any]:
    """The report for one scope: its saved copy while the results behind it are unchanged, otherwise worked out again
    and saved. With report_id, that exact saved copy (so a download matches the page it came from)."""
    institute, revision = await asyncio.gather(db["instituteDetails"].find_one({"_id": institute_id}),
                                               report_outbox.revision(db, institute_id))
    if not institute:
        raise HTTPException(status_code=400, detail="Institute profile not found")
    if institute_type_of(institute) != "college":
        raise HTTPException(status_code=403, detail="Reports are available for colleges only")
    programme_id, batch_id = _object_id(programme, "programme"), _object_id(batch, "batch")
    key = scope_key(institute_id, str(programme_id) if programme_id else None, str(batch_id) if batch_id else None,
                    semester)

    wanted = report_id if isinstance(report_id, str) and re.fullmatch(r"[0-9a-f]{32}", report_id) else None
    if not wanted:
        wanted = await report_store.latest_id(db, institute_id, key, KIND)
    if wanted:
        try:
            saved = await report_store.load(db, institute_id, wanted, key, KIND)
            if saved.get("calculation") == RULES and (wanted == report_id
                                                      or saved["snapshot"].get("source_revision") == revision):
                return saved
        except HTTPException:                                 # gone, or for another scope: work it out afresh
            pass

    report = await build_result_analysis(db, institute_id, programme, batch, semester)
    report["calculation"] = RULES
    try:
        await db["report_source_revisions"].update_one({"_id": str(institute_id)}, {"$setOnInsert": {"revision": 0}},
                                                      upsert=True)
        generation = await report_store.reserve(db, institute_id, key, report["scope"], KIND)

        async def commit(advance, doc):
            async def publish(session):
                await report_outbox.fence(db, institute_id, revision, session)
                await advance(session)
            await transaction(db, publish)

        return await report_store.publish(db, institute_id, key, generation, report, commit=commit,
                                          source_revision=revision, report_type=KIND)
    except Exception:                                         # saving is only a speed-up: the page still gets its numbers
        log.warning("Result Analysis copy was not saved", exc_info=True)
        return report


# ---- Excel export ----------------------------------------------------------------------------------------------------

def _text_cell(ws, row: int, column: int, value: Any, bold: bool = False):
    """A cell holding text. It is always stored as a string, so a name that begins with = + - or @ can never run as a
    formula when the file is opened."""
    cell = ws.cell(row=row, column=column, value=value)
    if isinstance(value, str):
        cell.data_type = "s"
    if bold:
        cell.font = Font(bold=True)
    cell.alignment = Alignment(wrap_text=True, vertical="top")
    return cell


def _write_table(ws, headers: List[str], rows: List[List[Any]]):
    for column, header in enumerate(headers, 1):
        _text_cell(ws, 1, column, header, bold=True)
    for r, values in enumerate(rows, 2):
        for column, value in enumerate(values, 1):
            _text_cell(ws, r, column, "-" if value is None else value)
    for column, header in enumerate(headers, 1):
        width = max([len(str(header))] + [len(str(row[column - 1])) for row in rows if row[column - 1] is not None])
        ws.column_dimensions[ws.cell(row=1, column=column).column_letter].width = min(max(width + 2, 10), 40)
    ws.freeze_panes = "A2"


def scope_words(report: Dict[str, Any], no_semester: str = "No semester with results") -> str:
    """The scope in plain words, for the export and anywhere else a sentence is needed."""
    scope, filters = report["scope"], report["filters"]
    programme = next((p["name"] for p in filters["programmes"] if p["id"] == scope["programme"]), "All programmes")
    batch = next((b["name"] for b in filters["batches"] if b["id"] == scope["batch"]), "All batches")
    semester = f"Semester {scope['semester']}" if scope["semester"] else no_semester
    return f"{semester} | {programme} | {batch}"


def build_workbook(report: Dict[str, Any], institute_name: str, generated_by: str) -> bytes:
    summary = report["summary"]
    book = Workbook()

    def appeared(row):
        """The group size, or the words that replace it when the group is too small to show."""
        return "<10" if row["state"] == "suppressed" else ("hidden" if row["state"] == "suppressed_neighbour"
                                                           else row["appeared"])

    def note(row):
        return {"suppressed": "Hidden (under 10)", "suppressed_neighbour": "Hidden (protects a smaller group)",
                "low_n": "Low number", "no_data": "-"}.get(row["state"], "")

    ws = book.active
    ws.title = "Subjects"
    _write_table(ws, ["Subject", "Appeared", "Passed", "Pass %", "Mean marks", "Median marks", "Highest", "Lowest",
                      "Group size note"],
                 [[s["name"], appeared(s), s["passed"], s["pass_pct"], s["mean"], s["median"], s["highest"],
                   s["lowest"], note(s)] for s in report["subjects"]])

    ws = book.create_sheet("Programmes")
    _write_table(ws, ["Programme", "Appeared", "Passed", "Pass %", "Average CGPA", "Below target", "Group size note"],
                 [[p["name"], appeared(p), p["passed"], p["pass_pct"], p["average_cgpa"],
                   "Yes" if p["below_target"] else "No", note(p)] for p in report["programmes"]])

    ws = book.create_sheet("Grades")
    order = report["grades"]["order"]
    _write_table(ws, ["Subject", *order],
                 [[s["name"], *[(s["counts"].get(g, 0) if s["counts"] else "<10") for g in order]]
                  for s in report["grades"]["subjects"]])

    ws = book.create_sheet("CGPA bands")
    _write_table(ws, ["CGPA band", "Students"], [[b["label"], b["count"]] for b in report["cgpa_distribution"]])

    rules = report["rules"]
    st = report["stamp"]
    info = [
        ("Report", "Result Analysis"),
        ("Institute", st.get("institute") or institute_name),
        ("Scope", scope_words(report)),
        ("Students who appeared", "<10" if summary["state"] == "suppressed" else summary["appeared"]),
        ("Pass %", summary["pass_pct"]),
        ("Data as of", report["as_of"] or "-"),
        ("Report created (UTC)", report["generated_at"]),
        ("Report reference", f"{st['run_ref']} | rules {st['rules_version']}"),
        ("Status", st.get("status") or "-"),
        ("Generated by", generated_by),
        ("Pass rule", "A student passes a semester when no subject has a failing grade ("
                      + ", ".join(rules["fail_grades"]) + "). Pass % = passed / appeared."),
        ("Subject pass %", "Per subject: students with a non-failing grade / students graded in it."),
        ("Pass target", f"{rules['pass_target_percent']}% (programmes below it are marked)."),
        ("Small groups", f"Groups under {rules['small_group']} students are hidden: the rate and the counts behind it "
                         f"are not in this file. If only one part of a total is hidden, the next-smallest part is hidden "
                         f"too, so it cannot be worked out by subtraction. Groups of {rules['small_group']} to "
                         f"{rules['low_number'] - 1} students are marked Low number. '-' means no value exists."),
        ("Left out", "Results marked as needing regeneration, and subjects without a grade."),
    ]
    ws = book.create_sheet("Report info")
    for r, (label, value) in enumerate(info, 1):
        _text_cell(ws, r, 1, label, bold=True)
        _text_cell(ws, r, 2, value)
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["B"].width = 90

    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()
