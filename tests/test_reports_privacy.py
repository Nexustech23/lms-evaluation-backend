"""Small groups and the report stamp, with the REAL limits (10 and 40; this file does not use the lowered test thresholds).
Things that must hold: a rate from fewer than 10 students is gone from the payload, the Excel and the PDF (not merely
labelled); a hidden part cannot be worked out from the shown whole; 10 to 39 students is flagged; a real zero is a zero and
a missing value is a dash; a programme's PO % is attained weight over total weight; every report carries an as-of date and
the institute's own name (never the admin's)."""
import asyncio
import io
import json
from datetime import datetime

from openpyxl import load_workbook

from app.services import reports_attainment as ra
from app.services import reports_data_check as rdc
from app.services import reports_overview as ro
from app.services import reports_pdf as pdf
from app.services import reports_privacy as rp
from app.services import reports_result_analysis as rra
from tests.test_reports_overview import BATCH, INSTITUTE, OTHER_PROGRAMME_BATCH, database
from tests.test_reports_result_analysis import rec


def run(coro):
    return asyncio.run(coro)


def students(n, batch=BATCH, semester=1, failing=0, prefix="S", subject="Maths"):
    """n students, the first `failing` of whom fail the subject."""
    return [rec(f"{prefix}{i}", semester, [(subject, "U" if i < failing else "A", 30 if i < failing else 80)],
                4.0 if i < failing else 8.0, batch=batch) for i in range(n)]


def analysis(db, **scope):
    return run(rra.build_result_analysis(db, INSTITUTE, **scope))


def numbers_under(value, keys):
    """Every value stored under the given keys, anywhere in a nested payload."""
    found = []
    if isinstance(value, dict):
        for key, inner in value.items():
            if key in keys:
                found.append(inner)
            found.extend(numbers_under(inner, keys))
    elif isinstance(value, list):
        for inner in value:
            found.extend(numbers_under(inner, keys))
    return found


# ---- the five states and the helpers ------------------------------------------------------------------------------------

def test_the_state_follows_the_group_size_and_tells_a_real_zero_from_a_missing_value():
    assert rp.group_state(0) == "no_data" and rp.group_state(None) == "no_data"
    assert [rp.group_state(n) for n in (1, 9)] == ["suppressed", "suppressed"]
    assert [rp.group_state(n) for n in (10, 39)] == ["low_n", "low_n"]
    assert [rp.group_state(n) for n in (40, 500)] == ["normal", "normal"]
    assert rp.group_state(25, 0) == "true_zero" and rp.group_state(25, 0.0) == "true_zero"
    assert rp.group_state(5, 0) == "suppressed"                              # a zero from 5 students is still hidden


def test_a_part_under_ten_is_hidden_and_so_is_its_smallest_neighbour_when_it_is_the_only_one():
    assert rp.hidden_indexes([5, 50, 60]) == {0, 1}                          # 5 hidden, so 50 hidden too
    assert rp.hidden_indexes([50, 60, 70]) == set()
    assert rp.hidden_indexes([4, 7, 60]) == {0, 1}                           # two hidden already: nothing more needed
    assert rp.hidden_indexes([5]) == {0}                                     # nothing to pair it with
    assert rp.hidden_indexes([0, 50]) == set()                               # an empty part is not a small group


# ---- Result Analysis ---------------------------------------------------------------------------------------------------

def test_a_scope_of_fewer_than_ten_students_sends_no_rate_and_no_count():
    out = analysis(database(students(9, failing=3)))
    assert out["summary"]["state"] == "suppressed"
    assert out["summary"]["pass_pct"] is None and out["summary"]["appeared"] is None and out["summary"]["passed"] is None
    assert out["summary"]["average_cgpa"] is None and out["subjects"] == [] and out["programmes"] == []
    assert out["cgpa_distribution"] == [] and out["grades"]["overall"] == [] and out["grades"]["subjects"] == []
    assert all(v is None for v in numbers_under(out, {"pass_pct", "appeared", "passed", "failed"}))


def test_ten_students_are_shown_with_a_low_number_flag_and_forty_are_not_flagged():
    ten = analysis(database(students(10, failing=3)))
    assert ten["summary"]["state"] == "low_n" and ten["summary"]["pass_pct"] == 70.0 and ten["summary"]["appeared"] == 10
    forty = analysis(database(students(40, failing=10)))
    assert forty["summary"]["state"] == "normal" and forty["summary"]["pass_pct"] == 75.0
    assert forty["subjects"][0]["state"] == "normal" and forty["subjects"][0]["small"] is False
    assert ten["subjects"][0]["state"] == "low_n" and ten["subjects"][0]["small"] is True      # older screens keep the flag


def test_one_small_subject_is_removed_while_the_rest_of_the_scope_stays_visible():
    records = students(12, failing=2) + [rec(f"T{i}", 1, [("Seminar", "U" if i == 0 else "A", 40)], 7.0) for i in range(5)]
    out = analysis(database(records))
    by_name = {s["name"]: s for s in out["subjects"]}
    assert by_name["Maths"]["pass_pct"] is not None and by_name["Maths"]["appeared"] == 12
    seminar = by_name["Seminar"]
    assert seminar["state"] == "suppressed" and seminar["small"] is True
    assert all(seminar[k] is None for k in ("appeared", "passed", "pass_pct", "mean", "median", "highest", "lowest"))
    grades = {s["name"]: s["counts"] for s in out["grades"]["subjects"]}
    assert grades["Seminar"] == {} and grades["Maths"]                       # its grade counts are gone too
    assert out["summary"]["lowest_subject"]["name"] == "Maths"               # a hidden subject is never "the lowest"
    assert "40" not in json.dumps(seminar, default=str)                      # not even its marks


def test_a_hidden_programme_also_hides_the_next_smallest_so_it_cannot_be_got_by_subtraction():
    records = students(30, prefix="A") + students(5, batch=OTHER_PROGRAMME_BATCH, prefix="B")
    out = analysis(database(records))
    states = {p["name"]: p["state"] for p in out["programmes"]}
    assert states == {"MBA": "suppressed", "B.Tech CSE": "suppressed_neighbour"}
    assert out["summary"]["appeared"] == 35                                  # the whole is shown
    for programme in out["programmes"]:
        assert programme["appeared"] is None and programme["pass_pct"] is None and programme["below_target"] is False


def test_two_programmes_of_ten_or_more_are_both_shown():
    out = analysis(database(students(12, prefix="A") + students(11, batch=OTHER_PROGRAMME_BATCH, prefix="B")))
    assert {p["appeared"] for p in out["programmes"]} == {12, 11} and all(p["pass_pct"] == 100.0 for p in out["programmes"])


def test_the_excel_replaces_a_hidden_group_with_the_words_not_a_number():
    records = students(12, failing=2) + [rec(f"T{i}", 1, [("Seminar", "A", 91)], 7.0) for i in range(5)]
    report = analysis(database(records))
    book = load_workbook(io.BytesIO(rra.build_workbook(report, "Demo University", "A. Admin")))
    subjects = {row[0]: row for row in book["Subjects"].iter_rows(min_row=2, values_only=True)}
    assert subjects["Seminar"][1] == "<10" and subjects["Seminar"][3] == "-" and subjects["Seminar"][8] == "Hidden (under 10)"
    assert subjects["Maths"][1] == 12 and subjects["Maths"][8] == "Low number"
    grades = {row[0]: row for row in book["Grades"].iter_rows(min_row=2, values_only=True)}
    assert set(grades["Seminar"][1:]) == {"<10"}                              # never 0 for a group that is only hidden
    info = {row[0]: row[1] for row in book["Report info"].iter_rows(values_only=True)}
    assert info["Institute"] == "Demo University" and "Small groups" in info and "Report reference" in info
    assert "91" not in json.dumps([list(r) for r in book["Subjects"].iter_rows(min_row=2, values_only=True)
                                   if r[0] == "Seminar"])


def test_the_pdf_prints_the_words_for_a_hidden_group_and_a_scope_of_nine_prints_no_number():
    records = students(12, failing=2) + [rec(f"T{i}", 1, [("Seminar", "A", 91)], 7.0) for i in range(5)]
    html = pdf.result_analysis_html(analysis(database(records)), "x", "A. Admin")
    assert "&lt;10" in html and "(low number)" in html and "Data as of" in html and "Ref R-" in html
    tiny = pdf.result_analysis_html(analysis(database(students(9, failing=3))), "x", "A. Admin")
    assert "Fewer than 10 students" in tiny and "66.7" not in tiny and "<svg" not in tiny


# ---- the overview ---------------------------------------------------------------------------------------------------------

def overview(db, **scope):
    return run(ro.build_overview(db, INSTITUTE, **scope))


def test_the_overview_hides_the_rate_tiles_for_nine_students_but_not_the_counts_of_exams_and_courses():
    tiles = overview(database(students(9, failing=3)))["tiles"]
    for name in ("pass_percent", "average_cgpa", "backlogs", "at_risk"):
        assert tiles[name]["value"] is None and tiles[name]["reason"] == "small_group", name
    assert tiles["pass_percent"]["of"] is None and tiles["pass_percent"]["passed"] is None
    assert tiles["backlogs"]["papers"] is None and tiles["pass_percent"]["state"] == "suppressed"


def test_the_overview_shows_ten_students_and_leaves_a_tiny_semester_off_the_trend_line():
    records = students(12, failing=2) + students(4, semester=2, prefix="Q")
    out = overview(database(records), semester=1)
    assert out["tiles"]["pass_percent"]["value"] == 83.3 and out["tiles"]["pass_percent"]["state"] == "low_n"
    trend = out["pass_trend"]
    assert [p["semester"] for p in trend["points"]] == [1] and trend["hidden_semesters"] == [2]


def test_a_programme_of_nine_is_not_named_as_under_target_on_the_needs_attention_list():
    records = students(30, prefix="A") + students(9, batch=OTHER_PROGRAMME_BATCH, failing=9, prefix="B")
    items = {i["key"] for i in overview(database(records))["attention"]["items"]}
    assert "low_pass_programmes" not in items                                # it would say a 9-student group is under 60 %


def test_the_previous_semester_that_mixes_batches_is_flagged():
    records = students(12, semester=2) + students(12, semester=1, batch=OTHER_PROGRAMME_BATCH, prefix="X") + students(12, semester=1, prefix="Y")
    tile = overview(database(records), semester=2)["tiles"]["pass_percent"]
    assert tile["previous_mixes_batches"] is True


# ---- weighted PO % ------------------------------------------------------------------------------------------------------

def test_a_programmes_po_percent_is_attained_weight_over_total_weight_not_the_mean_of_percentages():
    rows = [
        {"co": [{"attained": True}], "po": {"PO1": {"percent": 100.0, "level": 3.0, "attained_weight": 1.0, "total_weight": 1.0}}},
        {"co": [{"attained": False}], "po": {"PO1": {"percent": 0.0, "level": 0.0, "attained_weight": 0.0, "total_weight": 9.0}}},
    ]
    po = ra._roll_up(rows)["po"]["PO1"]
    assert po["percent"] == 10.0 and po["level"] == 0.3 and po["subjects"] == 2     # 1 of 10 weight, not (100 + 0) / 2
    assert po["mean_of_courses_percent"] == 50.0                                    # the old figure, kept for comparison only


def test_a_po_with_no_weight_is_left_out_of_the_roll_up_instead_of_dividing_by_zero():
    rows = [{"co": [], "po": {"PO1": {"percent": 0.0, "level": 0.0, "attained_weight": 0.0, "total_weight": 0.0}}}]
    assert ra._roll_up(rows)["po"] == {}


# ---- the stamp ----------------------------------------------------------------------------------------------------------

def test_the_as_of_date_is_the_latest_change_among_the_records_given():
    older, newer = datetime(2026, 1, 1, 9), datetime(2026, 3, 5, 17, 30)
    assert ro.data_as_of([{"updated_at": older}], [{"evaluated_at": newer}, {}]) == newer.isoformat()
    assert ro.data_as_of([], [{}]) is None


def test_every_report_carries_the_institutes_name_an_as_of_date_a_reference_and_the_rules_version():
    db = database(students(12, failing=2))
    for report in (analysis(db), run(rdc.build_data_check(db, INSTITUTE)), overview(db),
                   run(ra.build_attainment(db, INSTITUTE))):
        stamp = report["stamp"]
        assert stamp["institute"] == "Demo University" and stamp["run_ref"].startswith("R-") and len(stamp["run_ref"]) == 10
        assert stamp["rules_version"] == rp.RULES_VERSION and stamp["report_created"] and stamp["scope"]
    assert analysis(db)["stamp"]["data_as_of"] is None or isinstance(analysis(db)["stamp"]["data_as_of"], str)


def test_the_institute_name_is_never_replaced_by_the_admins_name():
    db = database(students(12))
    db.c["instituteDetails"].docs[0].pop("institute_name")
    db.c["users"].docs[0]["fullName"] = "A. Admin"
    assert analysis(db)["stamp"]["institute"] is None                              # unknown stays unknown, not the admin's name
    assert ro.institute_name_of({"institute_name": "  Demo University  "}) == "Demo University"
    assert ro.institute_name_of({"institute_name": 5}) is None


def test_the_attainment_scope_says_all_semesters_in_its_stamp():
    stamp = run(ra.build_attainment(database(), INSTITUTE))["stamp"]
    assert stamp["scope"].startswith("All semesters") and "worked out live" in stamp["note"].lower()
