"""The Reports checked against the hand-worked answers of the golden college (tests/golden_reports.py), with the REAL small-group
limits. If any of these fail, either the code or the hand-worked answer is wrong, and one of them must be explained."""
import asyncio

from app.services import reports_backlog as rbk
from app.services import reports_board as rb
from app.services import reports_overview as ro
from app.services import reports_result_analysis as rra
from app.services import reports_scorecard as sc
from tests.golden_reports import ANSWER_KEY as KEY
from tests.golden_reports import world
from tests.test_reports_overview import BATCH, INSTITUTE


def run(coro):
    return asyncio.run(coro)


def test_result_analysis_of_cse_semester_1_matches_the_hand_worked_numbers():
    out = run(rra.build_result_analysis(world(), INSTITUTE, batch=str(BATCH), semester=1))
    k = KEY["sem1"]
    summary = out["summary"]
    assert (summary["appeared"], summary["passed"], summary["pass_pct"]) == (k["appeared"], k["passed"], k["pass_pct"])
    assert summary["average_cgpa"] == k["average_cgpa"]
    rows = {r["name"]: r for r in out["subjects"]}
    for name, key in (("Maths", "maths"), ("Physics", "physics")):
        assert (rows[name]["appeared"], rows[name]["passed"], rows[name]["pass_pct"]) == k[key]
    assert rows["Seminar"]["state"] == "suppressed" and rows["Seminar"]["appeared"] is None   # a group of 7 is hidden


def test_the_whole_college_shows_the_total_but_hides_the_nine_student_programme_and_its_neighbour():
    out = run(rra.build_result_analysis(world(), INSTITUTE, semester=1))
    assert out["summary"]["appeared"] == KEY["sem1"]["appeared"] + KEY["hidden"]["mba"]          # 57 shown
    states = {p["name"]: p["state"] for p in out["programmes"]}
    assert states == {"MBA": "suppressed", "B.Tech CSE": "suppressed_neighbour"}                  # CSE cannot be got by subtraction
    assert all(p["appeared"] is None and p["pass_pct"] is None for p in out["programmes"])


def test_the_overview_for_cse_semester_2_shows_80_percent_up_from_58_3():
    tiles = run(ro.build_overview(world(), INSTITUTE, batch=str(BATCH), semester=2))["tiles"]
    k1, k2 = KEY["sem1"], KEY["sem2"]
    assert (tiles["pass_percent"]["value"], tiles["pass_percent"]["of"]) == (k2["pass_pct"], k2["appeared"])
    assert tiles["pass_percent"]["previous"] == k1["pass_pct"]
    assert tiles["backlogs"]["value"] == KEY["backlog"]["students"] and tiles["backlogs"]["of"] == KEY["backlog"]["with_results"]


def test_the_scorecard_calls_the_rise_clear_and_counts_the_mapped_courses():
    report = run(sc.build_scorecard(world(), INSTITUTE, batch=str(BATCH), semester=2))
    pass_kpi = next(k for k in report["kpis"] if k["key"] == "pass_percent")
    assert pass_kpi["value"] == KEY["sem2"]["pass_pct"] and pass_kpi["change"]["kind"] == "clear_rise"
    assert pass_kpi["change"]["delta_points"] == KEY["sem2"]["change_points"]
    ready = next(k for k in report["kpis"] if k["key"] == "data_readiness")
    r = KEY["readiness"]
    assert (ready["counted"], ready["of"], ready["value"]) == (r["mapped"], r["total"], r["pct"])
    assert ready["status"] == "target_not_set"                                                # nothing was pre-filled


def test_the_board_counts_match_the_hand_worked_stages_and_the_longest_wait():
    report = run(rb.build_board(world(), INSTITUTE, semester=1))
    k = KEY["board"]
    counts = {s["key"]: s["count"] for s in report["stages"]}
    assert counts["uploaded"] == k["uploaded"] and counts["waiting_review"] == k["waiting_review"]
    assert counts["marks_final"] == k["marks_final"] and report["open"] == k["open"]
    assert max(s["oldest_days"] for s in report["stages"] if s["open"]) == k["longest_wait_days"]


def test_the_backlog_list_has_the_hand_worked_number_of_students():
    out = run(rbk.build_backlog(world(), INSTITUTE, batch=str(BATCH), limit=100))
    assert out["summary"]["backlog_students"] == KEY["backlog"]["students"]


def test_the_scorecard_does_not_compare_a_semester_with_a_previous_one_that_mixes_batches():
    """Semester 2 is CSE only, but semester 1 is CSE plus MBA: comparing them would blame the batch mix on the department."""
    report = run(sc.build_scorecard(world(), INSTITUTE, semester=2))
    pass_kpi = next(k for k in report["kpis"] if k["key"] == "pass_percent")
    assert pass_kpi["change"]["kind"] == "mixed_cohorts" and report["changes"] == []
    assert "mixes different batches" in pass_kpi["sentence"] and "clear change" not in pass_kpi["sentence"]
