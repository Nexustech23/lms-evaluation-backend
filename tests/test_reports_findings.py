"""The one-sentence findings above the charts: fixed templates filled with the numbers (no AI), real small-group limits.
A sentence is never produced for a group under 10 students, never states a cause, and says so plainly when a target is not set."""
import asyncio

from app.services import reports_attainment as ra
from app.services import reports_overview as ro
from app.services import reports_result_analysis as rra
from tests.test_reports_overview import BATCH, INSTITUTE, database
from tests.test_reports_result_analysis import rec


def run(coro):
    return asyncio.run(coro)


def cohort(n, semester=1, failing=0, prefix="S", grade="A"):
    return [rec(f"{prefix}{i}", semester, [("Maths", "U" if i < failing else grade, 30 if i < failing else 80)],
                4.0 if i < failing else 8.0, batch=BATCH) for i in range(n)]


def test_the_hub_says_how_pass_percent_moved_between_the_last_two_semesters():
    db = database(cohort(12, semester=1, failing=6, prefix="A") + cohort(12, semester=2, failing=0, prefix="B"))
    findings = run(ro.build_overview(db, INSTITUTE))["findings"]
    assert findings["pass_trend"] == "Pass % was 100% in semester 2, up from 50% in semester 1."


def test_one_semester_and_an_unchanged_one_each_get_their_own_wording():
    one = run(ro.build_overview(database(cohort(12, failing=3)), INSTITUTE))["findings"]["pass_trend"]
    assert one == "Pass % is 75% in semester 1."
    same = run(ro.build_overview(database(cohort(12, 1, prefix="A") + cohort(12, 2, prefix="B")), INSTITUTE))["findings"]["pass_trend"]
    assert same == "Pass % was 100% in semester 2, the same as semester 1."


def test_the_grade_sentence_names_the_most_common_grade_and_the_share_of_failing_grades():
    sentence = run(ro.build_overview(database(cohort(12, failing=3)), INSTITUTE))["findings"]["grades"]
    assert sentence == "The most common grade is A (75% of 12 grades); 25% are failing grades (F/U)."


def test_no_sentence_is_made_for_fewer_than_ten_students():
    findings = run(ro.build_overview(database(cohort(9, failing=3)), INSTITUTE))["findings"]
    assert findings["grades"] is None and findings["pass_trend"] is None
    out = run(rra.build_result_analysis(database(cohort(9, failing=3)), INSTITUTE))["findings"]
    assert out == {"subject_pass": None, "cgpa": None, "fail_count": None, "marks": None}


def test_result_analysis_names_the_lowest_subject_and_the_biggest_cgpa_band():
    records = ([rec(f"A{i}", 1, [("Maths", "A", 80), ("Physics", "U" if i < 8 else "A", 20 if i < 8 else 75)], 7.5, batch=BATCH)
                for i in range(12)])
    out = run(rra.build_result_analysis(database(records), INSTITUTE))["findings"]
    assert out["subject_pass"] == "Physics has the lowest pass % (33.3%, 12 students); 1 of 2 subjects are below the 60% mark."
    assert out["cgpa"] == "Most students (100%) have a CGPA between 7 and 8."


def test_the_po_sentence_depends_on_whether_a_target_is_set_and_how_far_each_po_is():
    overall = {"po": {"PO1": {"percent": 40.0}, "PO2": {"percent": 80.0}, "PO3": {"percent": 10.0}}}
    codes = ["PO1", "PO2", "PO3"]
    assert ra._po_finding(overall, codes, None) == "No target is set for programme outcome attainment, so no gap is shown."
    assert ra._po_finding(overall, codes, 60.0) == (
        "2 of 3 programme outcomes are below the 60% target; the furthest is PO3 at 10% (50.0 points below).")
    assert ra._po_finding(overall, codes, 5.0) == "All 3 programme outcomes are at or above the 5% target."
    assert ra._po_finding({"po": {}}, [], 60.0) is None                             # nothing worked out: no sentence


def test_the_attainment_payload_carries_the_institutes_po_target_and_none_when_unset():
    db = database()
    assert run(ra.build_attainment(db, INSTITUTE))["po_target"] is None
    from app.services import reports_scorecard as sc
    run(sc.set_target(db, INSTITUTE, {"_id": ra.ObjectId(), "fullName": "A"}, "po_attainment", 55))
    assert run(ra.build_attainment(db, INSTITUTE))["po_target"] == 55.0


def test_the_hub_headline_names_pass_percent_follow_up_and_items_to_fix_in_one_sentence():
    from tests.golden_reports import world
    from tests.test_reports_overview import BATCH
    out = run(ro.build_overview(world(), INSTITUTE, batch=str(BATCH), semester=2))["headline"]
    assert out["text"].startswith("Semester 2: pass 80% (36 of 45 students), 5 students need follow-up, ")
    assert out["text"].endswith("to fix.") and out["needs_action"] is True and out["all_clear"] is False


def test_the_headline_is_quiet_about_a_hidden_group_and_says_when_there_is_nothing_to_summarise():
    tiny = run(ro.build_overview(database(cohort(9, failing=3)), INSTITUTE))["headline"]
    assert "%" not in tiny["text"] and "need follow-up" not in tiny["text"]
    assert run(ro.build_overview(database(), INSTITUTE))["headline"]["text"] == "No results to summarise yet."


def test_trend_points_carry_the_semesters_average_cgpa_for_the_tile_sparkline():
    pts = run(ro.build_overview(database(cohort(12, 1, prefix="A") + cohort(12, 2, prefix="B")), INSTITUTE))["pass_trend"]["points"]
    assert [p["average_cgpa"] for p in pts] == [8.0, 8.0]


def _tile_backlog(records, **kw):
    return run(ro.build_overview(database(records), INSTITUTE, **kw))["tiles"]["backlogs"]


def test_backlog_change_is_students_with_a_backlog_now_against_up_to_the_semester_before_golden_hand_worked():
    from tests.golden_reports import ANSWER_KEY, world
    out = run(ro.build_overview(world(), INSTITUTE, batch=str(BATCH), semester=2))["tiles"]["backlogs"]
    assert out["value"] == ANSWER_KEY["backlog"]["students"] == 25          # hand-worked: 20 in semester 1, 5 more in semester 2
    assert out["previous"] == ANSWER_KEY["sem1"]["failed_students"] == 20
    both = run(ro.build_overview(world(), INSTITUTE, semester=2))["tiles"]["backlogs"]
    assert (both["value"], both["previous"]) == (28, 23)                    # three MBA students failed Finance in semester 1


def test_backlog_change_counts_the_same_students_each_time():
    same = _tile_backlog(cohort(12, 1, failing=3, prefix="A") + cohort(12, 2, failing=0, prefix="A"))
    assert (same["value"], same["previous"]) == (3, 3)                      # nobody new failed: no change
    worse = _tile_backlog(cohort(12, 1, failing=3, prefix="A")
                          + [rec(f"A{i}", 2, [("Maths", "U" if i < 5 else "A", 30 if i < 5 else 80)], 4.0, batch=BATCH) for i in range(12)])
    assert (worse["value"], worse["previous"]) == (5, 3)


def test_backlog_change_is_left_out_when_it_would_mislead():
    base = cohort(12, 1, failing=3, prefix="A")
    assert _tile_backlog(base)["previous"] is None                           # only semester 1: nothing before it
    assert _tile_backlog(base + cohort(12, 2, prefix="A") + cohort(12, 3, prefix="A"), semester=2)["previous"] is None   # a later semester exists
    assert _tile_backlog(base + cohort(12, 2, prefix="A") + cohort(12, 2, prefix="B"))["previous"] is None    # new students appeared
    assert _tile_backlog(cohort(9, 1, failing=3, prefix="A") + cohort(9, 2, prefix="A"))["previous"] is None   # group under 10: hidden
