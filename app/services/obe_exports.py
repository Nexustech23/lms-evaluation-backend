# ============================================================
# OBE "By View" exports. Each view is first turned into one plain table model (`Export`); the CSV and the PDF are both
# written from that model, so the two can never disagree with each other or with the JSON the screen shows.
#
# CSV : the view's primary table, UTF-8 with a BOM so Excel reads it, one row per student / section / CO / batch / course.
#       A text cell that starts with = + - @ (or a tab / return) is prefixed with ' so a name can never run as a formula.
# PDF : the institute, title, scope in words, who generated it and when, summary figures, a chart, the tables with the header
#       row repeated on every page, and how the numbers are worked out. Everything from data is HTML-escaped.
# The CSV also carries the 0-3 PO level beside each PO %; the PDF shows the PO % only, to fit the page.
# ============================================================

import csv
import io
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.services import reports_pdf as pdf

PDF_ROW_LIMIT = 1500                        # rows in one PDF; a bigger scope is asked to use the CSV or narrow down
RESULT_WORDS = {True: "Passed", False: "Failed", None: "Unknown"}
NAMED_NOTE = "This report names students. Share it only with people who are allowed to see individual results."

Table = Tuple[str, List[str], List[List[Any]]]           # (heading, columns, rows)


@dataclass
class Export:
    title: str
    scope: str
    named: bool
    tables: List[Table]                                   # the first one is the CSV
    summary: List[Tuple[str, Any, Optional[str]]] = field(default_factory=list)
    chart: Optional[Tuple[str, List[Tuple[str, float, bool]]]] = None
    notes: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def rows(self) -> int:
        return len(self.tables[0][2])


# ---- small helpers -------------------------------------------------------------------------------------------------------------

def _cols(prefix_columns: List[str], co_codes: Sequence[str], po_codes: Sequence[str], levels: bool) -> List[str]:
    out = [*prefix_columns, *[f"{c} %" for c in co_codes]]
    for p in po_codes:
        out += [f"{p} %", *([f"{p} (0-3)"] if levels else [])]
    return out


def _values(source: Dict[str, Dict[str, Any]], codes: Sequence[str], levels: bool, level_key: bool = True) -> List[Any]:
    out: List[Any] = []
    for code in codes:
        entry = source.get(code) or {}
        out.append(entry.get("percent"))
        if levels and level_key:
            out.append(entry.get("level"))
    return out


def _mean_chart(label: str, rows: List[Dict[str, Any]], po_codes: Sequence[str]) -> Optional[Tuple[str, List[Tuple[str, float, bool]]]]:
    items = []
    for p in po_codes:
        vals = [r["po"][p]["percent"] for r in rows if p in r["po"] and r["po"][p]["percent"] is not None]
        if vals:
            items.append((p, round(sum(vals) / len(vals), 2), False))
    return (label, items) if items else None


def _course_warnings(courses: List[Dict[str, Any]]) -> List[str]:
    reasons = {"pending_review": "a faculty review is still open", "no_data": "no answer sheets yet",
               "no_matrix": "no CO-PO matrix, so no PO values"}
    out = [f"{c['name']}: {reasons[c['status']]}." for c in courses if c.get("status") in reasons]
    unmatched = sum(len(c.get("unmatched_students") or []) for c in courses)
    if unmatched:
        out.append(f"{unmatched} answer sheet(s) could not be matched to a student record; they are still counted, by their id.")
    duplicates = sum(len(c.get("duplicate_answers") or []) for c in courses)
    if duplicates:
        out.append(f"{duplicates} student(s) had two answer sheets in one exam; only the first was used.")
    return out


BASE_NOTES = [
    "Student CO % is the exam-weight-weighted mean of marks obtained / maximum for that CO. It is not banded.",
    "Student PO % = sum(CO % x CO-PO weight) / sum(CO-PO weight), over the COs the student has a result for. "
    "The 0-3 level is PO % x 3 / 100.",
    "Where the institute uses an Indirect (course-exit survey) result, it is blended with the Direct result by the saved "
    "weights; a CO with no survey result is 100% Direct.",
    "Passed means the course grade is not U, F, AB or FAIL (the transcript grade, else the live course grade). "
    "A student with no result at all is Unknown, which is not a failure. Pass % = passed / (passed + failed).",
]


# ---- the six views -------------------------------------------------------------------------------------------------------------

def student_export(body: Dict[str, Any], labels: Dict[str, str], levels: bool) -> Export:
    co, po, rows = body["co_codes"], body["po_codes"], body["students"]
    table = [[s["roll_no"], s["enrollment_no"], s["name"], s["section"], s["grade"], RESULT_WORDS[s["passed"]],
              *_values(s["co"], co, False), *_values(s["po"], po, levels)] for s in rows]
    section = f" | Section {labels['section']}" if labels.get("section") else ""
    return Export(
        title="Student-wise CO and PO Attainment", scope=f"{labels['course']}{section}", named=True,
        tables=[("Students", _cols(["Roll no", "Enrollment no", "Name", "Section", "Grade", "Result"], co, po, levels), table)],
        summary=[("Students", len(rows), None)], chart=_mean_chart("Average PO % of these students", rows, po),
        notes=BASE_NOTES, warnings=_course_warnings([body]))


def section_export(body: Dict[str, Any], labels: Dict[str, str], levels: bool) -> Export:
    co, po = body["co_codes"], body["po_codes"]
    table, cohort, items = [], [], []
    for sec in body["sections"]:
        c = sec["counts"]
        table.append([sec["section"], c["total"], c["passed"], c["failed"], c["unknown"], c["pass_percent"],
                      *_values(sec["co"], co, False), *_values(sec["po"], po, levels)])
        items += [(f"{sec['section']} - {p}", v["percent"], False) for p, v in sec["po"].items() if v["percent"] is not None]
        for code, info in (sec["cohort"] or {}).items():
            cohort.append([sec["section"], code, info["students_above"], info["students"], info["achievement_percent"],
                           info["level"], "Yes" if info["attained"] else "No"])
    tables = [("Sections", _cols(["Section", "Students", "Passed", "Failed", "Unknown", "Pass %"], co, po, levels), table)]
    if cohort:
        tables.append(("Cohort attainment by section (share of students at or above the comparison %)",
                       ["Section", "CO", "Students at or above", "Students", "Achievement %", "Level (0-3)", "Target met"], cohort))
    return Export(title="Section-wise CO and PO Attainment", scope=labels["course"], named=False, tables=tables,
                  summary=[("Sections", len(body["sections"]), None)],
                  chart=("Average PO % by section", items) if items else None, notes=BASE_NOTES,
                  warnings=_course_warnings([body]))


def course_export(body: Dict[str, Any], labels: Dict[str, str], levels: bool) -> Export:
    counts, everyone, passed = body["counts"], body["all"], body["passed"]
    cohort = everyone["cohort"] or {}
    table: List[List[Any]] = []
    for code in body["co_codes"]:
        a, p, c = everyone["co"].get(code) or {}, passed["co"].get(code) or {}, cohort.get(code) or {}
        table.append(["CO", code, a.get("percent"), a.get("students"), p.get("percent"), p.get("students"), None,
                      c.get("level"), c.get("achievement_percent"), None if not c else ("Yes" if c["attained"] else "No")])
    for code in body["po_codes"]:
        a, p = everyone["po"].get(code) or {}, passed["po"].get(code) or {}
        table.append(["PO", code, a.get("percent"), a.get("students"), p.get("percent"), p.get("students"), a.get("level"),
                      None, None, None])
    chart = [(c, v["percent"], False) for c, v in everyone["po"].items() if v["percent"] is not None]
    return Export(
        title="Course-wise CO and PO Attainment", scope=labels["course"], named=False,
        tables=[("Course attainment: everyone, and only the students who passed",
                 ["Type", "Code", "All students %", "Students", "Passed only %", "Students (passed)", "Level 0-3 (all)",
                  "Cohort level (all)", "% at or above comparison", "Target met"], table)],
        summary=[("Students", counts["total"], None), ("Passed", counts["passed"], f"{counts['failed']} failed, {counts['unknown']} unknown"),
                 ("Pass %", counts["pass_percent"], None)],
        chart=("PO % across all students", chart) if chart else None,
        notes=[*BASE_NOTES, "Cohort level: the share of students at or above the programme's comparison % decides a band 0-3, "
               "the same rule as the per-course Excel report."], warnings=_course_warnings([body]))


def program_export(body: Dict[str, Any], labels: Dict[str, str], levels: bool) -> Export:
    po, rows = body["po_codes"], body["students"]
    table = [[s["roll_no"], s["enrollment_no"], s["name"], s["courses"], s["failed_courses"],
              "Yes" if s["completed"] else "No", s["completed_source"], *_values(s["po"], po, levels)] for s in rows]
    return Export(
        title="Program-wise PO Attainment (credit weighted)", scope=labels["programme"] + labels.get("extra", ""), named=True,
        tables=[("Students", _cols(["Roll no", "Enrollment no", "Name", "Courses", "Failed courses", "Completed", "Completion basis"],
                                   [], po, levels), table)],
        summary=[("Students", len(rows), None), ("Completed", sum(1 for s in rows if s["completed"]), None),
                 ("Courses", len(body["courses"]), None)],
        chart=_mean_chart("Average final PO % of these students", rows, po),
        notes=["Final PO = sum(PO % in course x course credits) / sum(course credits), over the courses where that PO is "
               "mapped for the student. A course with no credits weighs nothing.",
               "Completed: the flag on the student when one was set, otherwise 'has results and no failed course'.", *BASE_NOTES[:3]],
        warnings=_course_warnings(body["courses"]))


def batch_export(body: Dict[str, Any], labels: Dict[str, str], levels: bool) -> Export:
    po, rows = body["po_codes"], body["batches"]
    table = [[b["name"], b["start_year"], b["end_year"], b["students"], b["completed"], b["completion_percent"],
              *_values(b["po"], po, levels)] for b in rows]
    items = [(f"{b['name']} - {p}", v["percent"], False) for b in rows for p, v in b["po"].items() if v["percent"] is not None]
    return Export(
        title="Batch-wise PO Attainment (completed students)", scope=labels["programme"] + labels.get("extra", ""), named=False,
        tables=[("Batches", _cols(["Batch", "Start year", "End year", "Students", "Completed", "Completion %"], [], po, levels), table)],
        summary=[("Batches", len(rows), None)], chart=("Average PO % of completed students, by batch", items) if items else None,
        notes=["Each batch shows the average final PO % of the students who completed, so batches can be compared side by side.",
               "Final PO is credit weighted across the student's courses (see the Program-wise report)."],
        warnings=_course_warnings(body["courses"]))


def average_export(body: Dict[str, Any], labels: Dict[str, str], levels: bool) -> Export:
    po = body["po_codes"]
    table = [[c["name"], c["code"], c["credits"], c["counts"]["total"], c["counts"]["passed"], c["counts"]["failed"],
              c["counts"]["unknown"], c["counts"]["pass_percent"], *_values(c["passed_average"]["po"], po, levels)]
             for c in body["courses"]]
    prog = body["program"]
    table.append(["PROGRAM (completed students)", None, None, prog["students"], prog["completed"], None, None,
                  prog["completion_percent"], *_values(prog["completed_average"], po, levels)])
    return Export(
        title="Course and Program Averages (passed / completed students)", scope=labels["programme"] + labels.get("extra", ""),
        named=False,
        tables=[("Courses, then the program", _cols(["Course", "Code", "Credits", "Students", "Passed", "Failed", "Unknown", "Pass %"],
                                                    [], po, levels), table)],
        summary=[("Students", prog["students"], None), ("Completed", prog["completed"], None),
                 ("Completion %", prog["completion_percent"], None)],
        chart=("Average PO % of completed students", [(p, v["percent"], False) for p, v in prog["completed_average"].items()]) if prog["completed_average"] else None,
        notes=["Course rows average the PO % of the students who passed that course. The last row averages the final PO % of "
               "the students who completed the program; its Students / Passed / Pass % columns read Students / Completed / "
               "Completion %.", *BASE_NOTES[:1], BASE_NOTES[3]],
        warnings=_course_warnings(body["courses"]))


BUILDERS = {"student": student_export, "section": section_export, "course": course_export, "program": program_export,
            "batch": batch_export, "average": average_export}


# ---- CSV -----------------------------------------------------------------------------------------------------------------------

def _safe(value: Any) -> Any:
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return "" if value is None else value


def to_csv(export: Export) -> bytes:
    _, columns, rows = export.tables[0]
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow([_safe(c) for c in columns])
    writer.writerows([[_safe(v) for v in row] for row in rows])
    return b"\xef\xbb\xbf" + out.getvalue().encode("utf-8")


# ---- PDF -----------------------------------------------------------------------------------------------------------------------

def to_html(export: Export, institute: str, generated_by: str, generated_at: str) -> str:
    body = pdf.cards([(label, value, sub) for label, value, sub in export.summary])
    if export.chart and export.chart[1]:
        body += f'<h2>{pdf.e(export.chart[0])}</h2><div class="fig">{pdf.hbars(export.chart[1])}</div>'
    for heading, columns, rows in export.tables:
        body += f"<h2>{pdf.e(heading)}</h2>" + (
            pdf.table(columns, [[_shown(v) for v in row] for row in rows], numeric=_numeric_columns(rows))
            if rows else "<p>Nothing to show for this selection.</p>")
    if export.warnings:
        body += "<h2>Please note</h2><ul>" + "".join(f"<li>{pdf.e(w)}</li>" for w in export.warnings) + "</ul>"
    closing = NAMED_NOTE if export.named else "This report contains counts, averages and percentages only. No student is named."
    notes = "".join(f"<li>{pdf.e(n)}</li>" for n in export.notes)
    return (f'<!doctype html><html><head><meta charset="utf-8"><title>{pdf.e(export.title)}</title><style>{pdf.CSS}</style></head><body>'
            f'<div class="inst">{pdf.e(institute)}</div><h1>{pdf.e(export.title)}</h1>'
            f'<div class="meta">Scope: {pdf.e(export.scope)}</div>'
            f'<div class="meta">Generated {pdf.e(generated_at)} UTC by {pdf.e(generated_by)}</div><hr class="rule"/>'
            f'{body}<h2>How this report is worked out</h2><ul>{notes}</ul><div class="note">{pdf.e(closing)}</div></body></html>')


def _shown(value: Any) -> Any:
    return f"{value:g}" if isinstance(value, float) else value


def _numeric_columns(rows: List[List[Any]]) -> List[int]:
    if not rows:
        return []
    return [i for i in range(len(rows[0])) if all(isinstance(r[i], (int, float)) and not isinstance(r[i], bool) for r in rows if r[i] is not None)
            and any(r[i] is not None for r in rows)]
