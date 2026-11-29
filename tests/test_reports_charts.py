"""The data behind the Result Analysis charts: the subject x semester heatmap and the marks distribution, with the REAL small-group
limits. A cell from under 10 students is hidden (never 0); marks are binned in fives and split into passing and failing grades; a scope
of fewer than 10 sends nothing."""
import asyncio

from app.services import reports_result_analysis as rra
from tests.golden_reports import world
from tests.test_reports_overview import BATCH, INSTITUTE, database
from tests.test_reports_result_analysis import rec


def run(coro):
    return asyncio.run(coro)


def analysis(db, **scope):
    return run(rra.build_result_analysis(db, INSTITUTE, **scope))


def cell(out, subject, semester):
    row = next(r for r in out["heatmap"]["rows"] if r["name"] == subject)
    return next(c for c in row["cells"] if c["semester"] == semester)


def test_the_heatmap_has_a_cell_for_every_subject_and_semester_with_the_hand_worked_numbers():
    out = analysis(world(), batch=str(BATCH))
    assert out["heatmap"]["semesters"] == [1, 2]
    maths1, physics1, maths2 = cell(out, "Maths", 1), cell(out, "Physics", 1), cell(out, "Maths", 2)
    assert (maths1["appeared"], maths1["failed"], maths1["pass_pct"]) == (48, 8, 83.3)            # golden: 40 of 48 pass
    assert (physics1["appeared"], physics1["failed"], physics1["pass_pct"]) == (48, 12, 75.0)
    assert (maths2["appeared"], maths2["failed"], maths2["pass_pct"]) == (45, 9, 80.0)
    assert cell(out, "Physics", 2)["state"] == "no_data" and cell(out, "Physics", 2)["appeared"] is None   # not taken: a dash, not 0


def test_a_cell_under_ten_students_is_hidden_not_zero():
    out = analysis(world(), batch=str(BATCH))
    seminar = cell(out, "Seminar", 1)                                                           # golden: a group of 7
    assert seminar["state"] == "suppressed" and seminar["appeared"] is None and seminar["failed"] is None and seminar["pass_pct"] is None


def test_the_heatmap_covers_every_semester_even_when_one_semester_is_selected():
    out = analysis(world(), batch=str(BATCH), semester=1)
    assert out["heatmap"]["semesters"] == [1, 2]


def test_a_scope_of_nine_students_sends_no_heatmap_and_no_marks():
    db = database([rec(f"S{i}", 1, [("Maths", "A", 80)], 8.0, batch=BATCH) for i in range(9)])
    out = analysis(db)
    assert out["heatmap"]["rows"] == [] and out["marks_distribution"] == {"state": "suppressed", "total": None, "bins": []}


def test_marks_are_binned_in_fives_and_split_by_passing_and_failing_grade():
    out = analysis(world(), batch=str(BATCH), semester=1)
    dist = out["marks_distribution"]
    assert dist["state"] == "normal" and len(dist["bins"]) == 20
    by_low = {b["from"]: b for b in dist["bins"]}
    # golden marks: Maths 30 (fail) x8 and 80 x40; Physics 28 (fail) x12 and 70 x36; Seminar 90 x7  (103 subject results)
    assert dist["total"] == 103
    assert (by_low[30]["failed"], by_low[30]["passed"]) == (8, 0) and (by_low[25]["failed"], by_low[25]["passed"]) == (12, 0)
    assert (by_low[80]["passed"], by_low[70]["passed"], by_low[90]["passed"]) == (40, 36, 7)
    assert sum(b["passed"] + b["failed"] for b in dist["bins"]) == 103


def test_a_mark_of_100_goes_in_the_top_bin_and_marks_outside_0_to_100_or_missing_are_left_out():
    records = [rec(f"S{i}", 1, [("Maths", "A", 100)], 9.0, batch=BATCH) for i in range(8)]
    records += [rec("X1", 1, [("Maths", "A", 150)], 9.0, batch=BATCH), rec("X2", 1, [("Maths", "A", None)], 9.0, batch=BATCH),
                rec("X3", 1, [("Maths", "B", 95)], 9.0, batch=BATCH), rec("X4", 1, [("Maths", "B", -3)], 9.0, batch=BATCH)]
    dist = analysis(database(records))["marks_distribution"]
    assert dist["state"] == "suppressed"                                                          # only 9 usable marks
    records += [rec("Y1", 1, [("Maths", "A", 99.5)], 9.0, batch=BATCH), rec("Y2", 1, [("Maths", "A", 100)], 9.0, batch=BATCH)]
    dist = analysis(database(records))["marks_distribution"]
    assert dist["total"] == 11 and dist["bins"][-1]["passed"] == 11                                # 100, 99.5 and 95 are all in 95-100


def test_the_findings_name_the_subject_with_most_failures_and_where_the_marks_gather():
    out = analysis(world(), batch=str(BATCH), semester=1)["findings"]
    assert out["fail_count"] == "Physics has the most failures (12 of 48 students); 20 failing results across 2 of 2 subjects."
    assert out["marks"] == "Most marks (38.8%) are between 80 and 85; 20 of 103 subject results have a failing grade."


def test_no_failures_is_said_plainly_and_a_hidden_scope_has_no_chart_sentences():
    ok = database([rec(f"S{i}", 1, [("Maths", "A", 80)], 8.0, batch=BATCH) for i in range(12)])
    assert analysis(ok)["findings"]["fail_count"] == "No student failed any of the 1 subjects shown."
    tiny = database([rec(f"S{i}", 1, [("Maths", "U", 20)], 4.0, batch=BATCH) for i in range(9)])
    out = analysis(tiny)["findings"]
    assert out["fail_count"] is None and out["marks"] is None
