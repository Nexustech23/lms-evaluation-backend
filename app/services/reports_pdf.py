# ============================================================
# PDF versions of the Reports: Result Analysis, Data Check and CO / PO Attainment. These reports hold counts, averages and
# percentages only, never a student's name, so a PDF of them can be shared or printed for a meeting.
#
# Each PDF has the institute's name, the title, the scope in words, when it was generated and by whom, the numbers, a chart
# where the screen has one, the tables with the header row repeated on every page, "how this is worked out", and page
# numbers. Everything that came from data is HTML-escaped, so a subject or programme name can never inject markup.
# The HTML is rendered with the same renderer the transcripts use (services/pdf_render.py); no AI is involved.
# ============================================================

import html
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from app.services.reports_result_analysis import scope_words

FOOTER = ('<div style="font-size:8px;width:100%;text-align:center;color:#555;">'
          'Page <span class="pageNumber"></span> of <span class="totalPages"></span></div>')

def _when(value: Optional[str]) -> Optional[str]:
    """An ISO time as 'YYYY-MM-DD HH:MM' (UTC), or None."""
    return value[:16].replace("T", " ") if isinstance(value, str) and value else None


def footer_for(report: Dict[str, Any]) -> str:
    """The page footer: what the report is, how fresh its data is, and its reference, then the page numbers."""
    st = report.get("stamp") or {}
    if not st:
        return FOOTER
    left = (f"{html.escape(str(st.get('report') or ''))} | Data as of {e(_when(st.get('data_as_of')))} UTC | "
            f"Ref {e(st.get('run_ref'))} | ")
    return ('<div style="font-size:8px;width:100%;text-align:center;color:#555;">' + left +
            'Page <span class="pageNumber"></span> of <span class="totalPages"></span></div>')


CSS = """
@page { size: A4; }
body { font-family: "Segoe UI", "Noto Sans", "Noto Sans Devanagari", "Noto Sans Bengali", Arial, sans-serif;
       font-size: 10.5px; color: #111; line-height: 1.4; }
h1 { font-size: 20px; margin: 0 0 2px 0; }
h2 { font-size: 13px; margin: 18px 0 6px 0; break-after: avoid-page; }
.inst { font-size: 12px; font-weight: 600; color: #1d4ed8; }
.meta { color: #444; margin: 2px 0; }
.rule { border: 0; border-top: 2px solid #1d4ed8; margin: 8px 0 10px 0; }
.summary { display: flex; flex-wrap: wrap; gap: 8px; margin: 8px 0; }
.card { border: 1px solid #bbb; border-radius: 5px; padding: 6px 9px; min-width: 110px; break-inside: avoid; }
.card .l { color: #555; font-size: 9px; } .card .v { font-size: 16px; font-weight: 700; } .card .s { color: #555; font-size: 9px; }
table { width: 100%; border-collapse: collapse; margin: 4px 0 8px 0; }
thead { display: table-header-group; }
tr { break-inside: avoid; }
th, td { border-bottom: 1px solid #ddd; padding: 4px 6px; text-align: left; vertical-align: top; }
th { background: #eef2ff; font-weight: 600; border-bottom: 1px solid #99a; }
td.n, th.n { text-align: right; font-variant-numeric: tabular-nums; }
.note { color: #555; font-size: 9px; } .fig { break-inside: avoid; margin: 6px 0; }
ul { margin: 4px 0 4px 16px; padding: 0; } li { margin: 2px 0; }
"""

BLUE, RED, GREY = "#1d4ed8", "#dc2626", "#6b7280"


def e(value: Any) -> str:
    """Escaped text; a missing value is a dash, never an invented zero."""
    return "-" if value is None or value == "" else html.escape(str(value))


def _num(value: Any, suffix: str = "") -> Optional[str]:
    return None if value is None else f"{value:g}{suffix}" if isinstance(value, (int, float)) else str(value)


def _pct_note(value: Any, low: bool) -> Optional[str]:
    return None if value is None else f"{value:g}%" + (" (low number)" if low else "")


def table(columns: Sequence[str], rows: Iterable[Sequence[Any]], numeric: Sequence[int] = ()) -> str:
    head = "".join(f'<th class="{"n" if i in numeric else ""}">{e(c)}</th>' for i, c in enumerate(columns))
    body = "".join("<tr>" + "".join(f'<td class="{"n" if i in numeric else ""}">{e(c)}</td>' for i, c in enumerate(row)) + "</tr>"
                   for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def cards(items: Iterable[Tuple[str, Any, Optional[str]]]) -> str:
    return '<div class="summary">' + "".join(
        f'<div class="card"><div class="l">{e(label)}</div><div class="v">{e(value)}</div>'
        f'<div class="s">{e(sub) if sub else "&nbsp;"}</div></div>' for label, value, sub in items) + "</div>"


def hbars(items: Sequence[Tuple[str, float, bool]], target: Optional[float] = None, width: int = 640, value_column: bool = False) -> str:
    """Horizontal bars for percentages 0-100: (label, value, is_low). Labels and values are written out as text."""
    if not items:
        return ""
    row, left = 20, 190
    height = row * len(items) + 14
    scale = (width - left - 60) / 100
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" role="img">']
    for i, (label, value, low) in enumerate(items):
        y = 6 + i * row
        parts.append(f'<text x="{left - 6}" y="{y + 12}" font-size="10" text-anchor="end">{e(label)[:34]}</text>')
        parts.append(f'<rect x="{left}" y="{y + 2}" width="{max(value, 0) * scale:.1f}" height="13" fill="{RED if low else BLUE}"/>')
        value_x = width - 48 if value_column else left + max(value, 0) * scale + 4
        parts.append(f'<text x="{value_x:.1f}" y="{y + 12}" font-size="10">{value:g}%</text>')
    if target is not None:
        x = left + target * scale
        parts.append(f'<line x1="{x:.1f}" y1="2" x2="{x:.1f}" y2="{height - 6}" stroke="{GREY}" stroke-dasharray="4 3"/>')
    return "".join(parts) + "</svg>"


def columns_chart(items: Sequence[Tuple[str, float, bool]], width: int = 460, height: int = 150) -> str:
    """Columns for counts: (label, value, is_fail). Each column's count is written above it."""
    if not items:
        return ""
    top = max(v for _, v, _ in items) or 1
    slot = (width - 20) / len(items)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" role="img">']
    for i, (label, value, fail) in enumerate(items):
        h = (height - 40) * value / top
        x = 10 + i * slot + slot * 0.15
        parts.append(f'<rect x="{x:.1f}" y="{height - 22 - h:.1f}" width="{slot * 0.7:.1f}" height="{h:.1f}" fill="{RED if fail else BLUE}"/>')
        parts.append(f'<text x="{x + slot * 0.35:.1f}" y="{height - 26 - h:.1f}" font-size="9" text-anchor="middle">{value:g}</text>')
        parts.append(f'<text x="{x + slot * 0.35:.1f}" y="{height - 8}" font-size="9" text-anchor="middle">{e(label)[:10]}</text>')
    return "".join(parts) + "</svg>"


def document(title: str, institute: str, scope: str, generated_at: str, generated_by: str, body: str,
             definitions: Sequence[str], stamp: Optional[Dict[str, Any]] = None) -> str:
    notes = "".join(f"<li>{e(d)}</li>" for d in definitions)
    institute = (stamp or {}).get("institute") or institute            # the institute's name, not the admin's
    freshness = ""
    if stamp:
        freshness = (f'<div class="meta">Data as of {e(_when(stamp.get("data_as_of")))} UTC | Report created '
                     f'{e(_when(stamp.get("report_created")))} UTC | Ref {e(stamp.get("run_ref"))} | '
                     f'Rules {e(stamp.get("rules_version"))}</div>')
        freshness += f'<div class="meta">{e(stamp.get("status"))}</div>'
        if stamp.get("note"):
            freshness += f'<div class="meta">{e(stamp["note"])}</div>'
    return (f'<!doctype html><html><head><meta charset="utf-8"><title>{e(title)}</title><style>{CSS}</style></head><body>'
            f'<div class="inst">{e(institute)}</div><h1>{e(title)}</h1>'
            f'<div class="meta">Scope: {e(scope)}</div>{freshness}'
            f'<div class="meta">Generated {e(generated_at)} UTC by {e(generated_by)}</div><hr class="rule"/>'
            f'{body}<h2>How this report is worked out</h2><ul>{notes}</ul>'
            f'<div class="note">This report contains counts, averages and percentages only. No student is named.</div>'
            f'</body></html>')


def _stamp(report: Dict[str, Any]) -> str:
    return report["generated_at"][:16].replace("T", " ")


# ---- Result Analysis ---------------------------------------------------------------------------------------------------------

def result_analysis_html(report: Dict[str, Any], institute: str, generated_by: str) -> str:
    s, rules = report["summary"], report["rules"]
    low = s["lowest_subject"]
    tiny = s.get("state") == "suppressed"

    def size(row: Dict[str, Any]) -> Any:
        """A group's size, or the words that replace it when it is too small to show."""
        return ("<10" if row.get("state") == "suppressed" else "hidden" if row.get("state") == "suppressed_neighbour"
                else row["appeared"])

    body = cards([
        ("Appeared", "<10" if tiny else (s["appeared"] or None),
         f"{s['passed']} passed, {s['failed']} failed" if s["appeared"] else None),
        ("Pass %", _num(s["pass_pct"], "%"), f"{_num(s['previous_pass_pct'], '%')} last semester" if s["previous_pass_pct"] is not None else None),
        ("Average CGPA", _num(s["average_cgpa"]), f"Highest {s['highest_cgpa']:g}, lowest {s['lowest_cgpa']:g}" if s["highest_cgpa"] is not None else None),
        ("Lowest subject", low["name"] if low else None, f"{low['pass_pct']:g}% pass, {low['n']} students" if low else None),
    ])
    if tiny:
        body += (f"<p>Fewer than {rules['small_group']} students appeared in this selection, so no percentage, average or "
                 f"count is shown.</p>")
    elif not s["appeared"]:
        body += "<p>No results yet for this selection.</p>"
    else:
        subjects = [(x["name"], x["pass_pct"], x["pass_pct"] < rules["pass_target_percent"]) for x in report["subjects"] if x["pass_pct"] is not None]
        body += f'<h2>Pass % by subject, lowest first (target {rules["pass_target_percent"]:g}%)</h2><div class="fig">{hbars(subjects, rules["pass_target_percent"])}</div>'
        grades = [(g["grade"], g["count"], g["grade"] in rules["fail_grades"]) for g in report["grades"]["overall"]]
        body += f'<h2>Grade distribution</h2><div class="fig">{columns_chart(grades)}</div>'
        if report["programmes"]:
            body += "<h2>Programmes</h2>" + table(
                ["Programme", "Appeared", "Passed", "Pass %", "Average CGPA"],
                [[p["name"] + (" (below target)" if p["below_target"] else ""), size(p), p["passed"],
                  _pct_note(p["pass_pct"], p["state"] == "low_n"), _num(p["average_cgpa"])] for p in report["programmes"]],
                numeric=[1, 2, 3, 4])
        body += "<h2>Subjects</h2>" + table(
            ["Subject", "Appeared", "Passed", "Pass %", "Mean", "Median", "Highest", "Lowest"],
            [[x["name"], size(x), x["passed"], _pct_note(x["pass_pct"], x["state"] == "low_n"),
              _num(x["mean"]), _num(x["median"]), _num(x["highest"]), _num(x["lowest"])] for x in report["subjects"]],
            numeric=[1, 2, 3, 4, 5, 6, 7])
        if report["cgpa_distribution"]:
            body += "<h2>CGPA distribution</h2>" + table(["CGPA band", "Students"], [[b["label"], b["count"]] for b in report["cgpa_distribution"]], numeric=[1])
    return document("Result Analysis", institute, scope_words(report), _stamp(report), generated_by, body, [
        f"A student passes a semester when no subject has a failing grade ({', '.join(rules['fail_grades'])}). Pass % = passed / appeared.",
        "Subject pass % = students with a non-failing grade / students graded in that subject.",
        f"Groups under {rules['small_group']} students are hidden (the rate and the counts behind it are not printed). If only one "
        f"part of a total is hidden, the next-smallest part is hidden too so it cannot be worked out by subtraction. Groups of "
        f"{rules['small_group']} to {rules['low_number'] - 1} students are marked low number. A dash means no value exists.",
        "Results marked as needing regeneration, and subjects without a grade, are left out."], report.get("stamp"))


# ---- Data Check -------------------------------------------------------------------------------------------------------------

def data_check_html(report: Dict[str, Any], institute: str, generated_by: str) -> str:
    s = report["summary"]
    body = cards([
        ("Courses without CO-PO mapping", s["courses"]["count"] if report["checks_ran"] else None, f"of {s['courses']['of']}"),
        ("Exams without CO tags", s["exams"]["count"] if report["checks_ran"] else None, f"of {s['exams']['of']}"),
        ("Answer sheets waiting for review", s["evaluation"]["pending"] if s["evaluation"]["of"] else None, f"of {s['evaluation']['of']}"),
        ("Results to regenerate", s["stale"]["count"] if report["checks_ran"] else None, None),
    ])
    if not report["checks_ran"]:
        body += "<p>Nothing to check yet: there are no courses or exams in this scope.</p>"
    elif report["all_clear"]:
        body += "<p><b>Everything checked is complete.</b></p>"
    for key, heading, columns, row_of in (
        ("courses", "Courses without CO-PO mapping", ["Course", "Code", "Programme", "Batch", "Semester"],
         lambda c: [c["name"], c["code"], c["programme"], c["batch"], c["semester"]]),
        ("exams", "Exams without CO tags", ["Exam", "Subject", "Semester", "Faculty"], lambda x: [x["name"], x["subject"], x["semester"], x["faculty"]]),
        ("evaluation", "Answer sheets waiting for review", ["Exam", "Subject", "Semester", "Pending", "Total"],
         lambda x: [x["name"], x["subject"], x["semester"], x["pending"], x["total"]]),
        ("stale", "Results to regenerate", ["Batch", "Semester", "Students"], lambda x: [x["batch"], x["semester"], x["students"]]),
    ):
        section = report[key]
        if section["total"]:
            more = f' <span class="note">(showing the first {len(section["items"])} of {section["total"]})</span>' if section["truncated"] else ""
            body += f"<h2>{e(heading)} ({section['total']}){more}</h2>" + table(columns, [row_of(i) for i in section["items"]])
    return document("Data Check", institute, scope_words(report), _stamp(report), generated_by, body, [
        "A course with no CO-PO matrix cannot have CO and PO attainment worked out.",
        "An exam with no covered COs cannot count towards CO attainment. Archived exams are not checked.",
        "An answer sheet is waiting for review when marking is not final yet.",
        "A result marked as needing regeneration is left out of every number until it is regenerated."],
        report.get("stamp"))


# ---- CO / PO Attainment -------------------------------------------------------------------------------------------------------

def attainment_html(report: Dict[str, Any], institute: str, generated_by: str) -> str:
    counts, overall = report["counts"], report.get("overall") or {}
    words = {"ok": "Worked out", "no_matrix": "No CO-PO matrix", "no_data": "No answer sheets",
             "pending_review": "Review pending", "no_targets": "No programme level bands",
             "no_co_data": "No assessed CO marks", "no_po_weights": "No usable PO mapping weights", "calculation_error": "Calculation failed; retry required"}
    scope = scope_words(report, "All semesters")
    if report["too_many"]:
        body = (f"<p>This scope has {report['subjects_in_scope']} courses, more than the {report['limit']} that can be worked "
                f"out at once. Choose a programme, a batch or a semester.</p>")
    else:
        co_line = f"{overall['co_attained']} of {overall['co_total']} course outcomes" if overall.get("co_total") else None
        left = counts["in_scope"] - counts["computed"]
        body = cards([("Courses assessed", f"{counts['computed']} / {counts['in_scope']}", f"{counts['with_po']} with PO results"),
                      ("CO targets met", _num(round(overall["co_attained"] / overall["co_total"] * 100, 2), "%") if overall.get("co_total") else None, co_line),
                      ("PO targets met", f"{counts['po_met']} / {counts['po_total']}" if counts.get('po_total') and counts.get('po_met') is not None else None,
                       f"Target {report['po_target']:g}%" if report.get('po_target') is not None else "Target not set"),
                      ("Courses needing attention", counts.get('attention'), f"{left} without CO results")])
        body += f"<p class='note'>Coverage: CO results for {counts['computed']}/{counts['in_scope']} courses; PO results for {counts['with_po']}/{counts['in_scope']}. Missing results are excluded, never counted as zero.</p>"
        body += "<h2>CO targets met by programme</h2>" + hbars([
            (str(g['name'] or '-'), round(g['co_attained']/g['co_total']*100, 2),
             report.get('co_percent_target') is not None and g['co_attained']/g['co_total']*100 < report['co_percent_target'])
            for g in report['programmes'] if g['co_total']], target=report.get('co_percent_target'), value_column=True)
        body += "<p class='note'>Share of assessed COs meeting their own course targets. Raw attainment levels are not averaged across programmes. " + (f"Institute share target: {report['co_percent_target']:g}%." if report.get('co_percent_target') is not None else "Institute share target not set.") + "</p>"
        for group in report['programmes']:
            if group['po']:
                body += f"<h2>PO attainment - {e(group['name'])}</h2>"
                body += hbars([(code, value['percent'], report.get('po_target') is not None and value['percent'] < report['po_target'])
                               for code, value in group['po'].items()], target=report.get('po_target'), value_column=True)
                body += f"<p class='note'>PO target: {e(str(report['po_target'])+'%' if report.get('po_target') is not None else 'not set')}. Mapping-weighted values within this programme.</p>"
        po_cols = report["po_codes"]
        for key, heading, first in (("programmes", "By programme", "Programme"), ("batches", "By batch", "Batch")):
            if report[key]:
                body += f"<h2>{heading}</h2><p class='note'>Each cell shows the PO % and its level from 0 to 3.</p>" + table(
                    [first, "Courses", "COs attained", *po_cols],
                    [[g["name"], g["subjects"], f"{g['co_attained']} / {g['co_total']}",
                      *[(f"{g['po'][po]['percent']:g}% (level {g['po'][po]['level']:g})" if po in g["po"] else None) for po in po_cols]]
                     for g in report[key]], numeric=[1, 2])
        if report["subjects"]:
            body += "<h2>Courses</h2>" + table(
                ["Course", "Code", "Programme", "Batch", "Semester", "Status", "Course outcomes (score / target)"],
                [[c["name"], c["code"], c["programme"], c["batch"], c["semester"], words.get(c["status"], c["status"]),
                  "; ".join(f"{x['code']} {x['score']:g}/{x['target']:g} {'attained' if x['attained'] else 'not attained'}" for x in c["co"]) or None]
                 for c in report["subjects"]])
    result = document("CO / PO Attainment", institute, scope, _stamp(report), generated_by, body, [
        "CO scores are worked out the same way as the per-course Excel report: each exam's level comes from the share of students at or above the threshold (level bands set on the programme), weighted by the exam weight, with the course-exit (indirect) part added by weight. A CO is attained when its final score reaches the CO target.",
        "PO % = the CO-PO weights of the attained COs / all the CO-PO weights for that PO x 100. The level is the PO % on a scale of 0 to 3 (our own scale; NBA does not define one). A programme's or batch's PO % adds the attained weights of all its courses and divides by the total of their weights, so a course with more weight counts for more.",
        "Absent and malpractice students are left out. A course with no answer sheets, a pending review, or no programme level bands is listed with its reason and left out of the roll-ups, never counted as zero.",
        (f"The institute's PO target is {report['po_target']:g}%." if report.get('po_target') is not None else "The institute has no PO target set, so no target is assumed."),
        "PO codes are programme-specific. Compare them within their programme, not as interchangeable outcomes across programmes.",
        f"Snapshot: {report.get('report_id') or 'live calculation'}. Calculations read saved records over a period; they are not a transactional database snapshot."], report.get("stamp"))
    # Keep a short report's final privacy note from spilling onto an otherwise
    # empty second page. Table contents and calculation definitions are intact.
    result = result.replace('</style>', 'h2 { margin-top: 14px; }</style>')
    return result.replace('#1d4ed8', '#253b4f').replace('#eef2ff', '#fff1df').replace('#dc2626', '#df7e31')


# ---- Committee scorecard (one A4 page) -----------------------------------------------------------------------------------------

def scorecard_html(report: Dict[str, Any], institute: str, generated_by: str) -> str:
    """One page: a headline, what changed, the six measures with target, status in words and a symbol, and the data gaps."""
    rows = []
    for m in report["kpis"]:
        value = "-" if m["value"] is None else f"{m['value']:g}%"
        target = "Target not set" if not m["target"] else f"{'at most ' if m['direction'] == 'at_most' else 'at least '}{m['target']['value']:g}%"
        change = m.get("change") or {}
        if change.get("kind") in ("clear_rise", "clear_fall", "no_clear_change"):
            label = {"clear_rise": "Clear rise", "clear_fall": "Clear fall", "no_clear_change": "No clear change"}[change["kind"]]
            change_text = f"{label}: {change['delta_points']:+g} points (now {m['counted']:g} of {m['of']:g}; before {change['previous_passed']} of {change['previous_n']})"
        else:
            change_text = None
        rows.append([m["label"], value, m["basis"], target, f"{m['symbol']} {m['status_word']}", change_text])
    body = f"<p><b>{e(report['headline'])}</b></p>"
    if report["changes"]:
        body += "<h2>What changed</h2><ul>" + "".join(f"<li>{e(c)}</li>" for c in report["changes"]) + "</ul>"
    body += "<h2>The measures</h2>" + table(["Measure", "Value", "Based on", "Target", "Status", "Change"], rows)
    if report["gaps"]:
        body += ("<h2>Data gaps</h2><ul>" + "".join(f"<li>{e(g['count'])} {e(g['text'])}</li>" for g in report["gaps"]) + "</ul>")
    notes = [f"{k['label']}: {k['definition']}" for k in report["kpis"]]
    notes += [report["rules"]["ordering"],
              f"Groups under {report['rules']['small_group']} students are hidden. A target is shown only if the institute has set it; "
              "none is filled in for you. A change is called clear only when the 95% range of the difference excludes zero.",
              "Status symbols: (+) on target, (-) below target, (~) provisional, (?) not enough data, (.) target not set."]
    return document("Committee Scorecard", institute, report["stamp"]["scope"], _stamp(report), generated_by, body, notes,
                    report.get("stamp"))
