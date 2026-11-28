"""Committee scorecard and its targets, with the real small-group limits. A fake database answers; no network, no AI. Things that
must hold: nothing is pre-filled as a target ("Target not set" and no status word until the institute sets one); a status is
always a word with a symbol; a measure built from part of the data says so and gets no on/below-target word; a change is called
clear only when both groups are 10 or more and the 95 % range of the difference excludes zero; a hidden group stays hidden; the
sentences come from fixed templates and agree with the table; targets keep their history; no student is named."""
import asyncio
import io
import re
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId
from fastapi import HTTPException

from app.api.routers import reports_packs as router
from app.services import reports_packs as rpk
from app.services import reports_pdf as pdf
from app.services import reports_scorecard as sc
from app.services import reports_stats as stats
from tests.test_reports_overview import ADMIN_USER, BATCH, INSTITUTE, OTHER_INSTITUTE, database
from tests.test_reports_result_analysis import rec

IDENTITY = {"role": 2, "user_id": str(ADMIN_USER)}


def run(coro):
    return asyncio.run(coro)


def cohort(n, semester=1, passing=None, prefix="S"):
    """n students; `passing` of them pass (default all)."""
    passing = n if passing is None else passing
    return [rec(f"{prefix}{i}", semester, [("Maths", "A" if i < passing else "U", 80 if i < passing else 20)],
                8.0 if i < passing else 4.0, batch=BATCH) for i in range(n)]


def enrolled(n):
    return [{"_id": ObjectId(), "institute_id": INSTITUTE, "is_deleted": False, "name": f"Student {i}"} for i in range(n)]


def world(records, students=None):
    db = database(records, studentDetails=students if students is not None else enrolled(len({r["student_id"] for r in records})))
    db.c["users"].docs[0]["fullName"] = "A. Admin"
    return db


def card(db, **scope):
    return run(sc.build_scorecard(db, INSTITUTE, **scope))


def kpi(report, key):
    return next(k for k in report["kpis"] if k["key"] == key)


# ---- the maths ------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("a,b,expected", [
    ((8, 10), (6, 10), (20.0, -18.7, 52.1)),           # 10 students each: even a 20-point rise is not clear
    ((24, 30), (18, 30), (20.0, -3.2, 40.6)),
    ((120, 180), (100, 180), (11.1, 1.0, 20.9)),       # 180 each: clear, barely
])
def test_the_range_of_a_difference_is_wide_for_small_groups(a, b, expected):
    assert stats.newcombe_difference(*a, *b) == expected


def test_an_empty_group_has_no_difference_and_wilson_stays_inside_0_and_1():
    assert stats.newcombe_difference(1, 0, 1, 5) is None
    low, high = stats.wilson(10, 10)
    assert 0.7 < low < 1.0 and abs(high - 1.0) < 1e-9


# ---- targets: nothing is pre-filled ---------------------------------------------------------------------------------------

def test_with_no_target_set_every_measure_says_target_not_set_and_has_no_status_word():
    report = card(world(cohort(12, passing=10)))
    pass_kpi = kpi(report, "pass_percent")
    assert pass_kpi["value"] == 83.3 and pass_kpi["target"] is None
    assert pass_kpi["status"] == "target_not_set" and pass_kpi["status_word"] == "Target not set"
    assert "Target not set." in pass_kpi["sentence"] and "on target" not in pass_kpi["sentence"].lower()
    assert report["targets_set"] == 0
    assert all(k["status"] != "on_target" and k["status"] != "below_target" for k in report["kpis"])


def test_a_target_the_institute_sets_decides_on_target_or_below_target():
    db = world(cohort(12, passing=10))                                            # pass % 83.3
    user = {"_id": ADMIN_USER, "fullName": "A. Admin"}
    run(sc.set_target(db, INSTITUTE, user, "pass_percent", 80))
    assert kpi(card(db), "pass_percent")["status"] == "on_target"
    run(sc.set_target(db, INSTITUTE, user, "pass_percent", 90))
    below = kpi(card(db), "pass_percent")
    assert below["status"] == "below_target" and "Target 90%: below target." in below["sentence"]
    assert below["symbol"] == "(-)"


def test_for_the_backlog_share_lower_is_better():
    db = world(cohort(12, passing=10))                                            # 2 of 12 have a backlog = 16.7 %
    user = {"_id": ADMIN_USER, "fullName": "A. Admin"}
    run(sc.set_target(db, INSTITUTE, user, "backlog_share", 20))
    assert kpi(card(db), "backlog_share")["status"] == "on_target"
    run(sc.set_target(db, INSTITUTE, user, "backlog_share", 10))
    assert kpi(card(db), "backlog_share")["status"] == "below_target"


def test_targets_keep_their_history_and_the_newest_one_counts():
    db = world(cohort(12))
    user = {"_id": ADMIN_USER, "fullName": "A. Admin"}
    first = run(sc.set_target(db, INSTITUTE, user, "pass_percent", 60))
    run(sc.set_target(db, INSTITUTE, user, "pass_percent", 75))
    assert len(db[sc.TARGETS].docs) == 2                                        # nothing overwritten
    current = run(sc.get_targets(db, INSTITUTE))["pass_percent"]
    assert current["value"] == 75.0 and current["set_by"] == "A. Admin" and first["value"] == 60.0
    review = datetime.fromisoformat(current["review_by"])
    assert timedelta(days=360) < review - datetime.now() < timedelta(days=370)    # confirm again after about a year


def test_a_target_past_its_review_date_is_flagged_for_review():
    db = world(cohort(12))
    db[sc.TARGETS].docs.append({"institute_id": INSTITUTE, "kpi": "pass_percent", "value": 70.0, "set_by_name": "A",
                                  "set_at": datetime(2025, 1, 1), "review_by": datetime(2025, 12, 31)})
    assert run(sc.get_targets(db, INSTITUTE))["pass_percent"]["review_due"] is True


@pytest.mark.parametrize("kpi_key,value,review", [("made_up", 50, None), ("pass_percent", -1, None), ("pass_percent", 101, None),
                                                  ("pass_percent", True, None), ("pass_percent", "70", None),
                                                  ("pass_percent", 70, "not a date"), ("pass_percent", 70, "2020-01-01")])
def test_a_bad_target_is_refused_and_nothing_is_stored(kpi_key, value, review):
    db = world(cohort(12))
    with pytest.raises(HTTPException) as error:
        run(sc.set_target(db, INSTITUTE, {"_id": ADMIN_USER}, kpi_key, value, review))
    assert error.value.status_code == 400 and db[sc.TARGETS].docs == []


# ---- how much data stands behind a number -------------------------------------------------------------------------------

def test_part_of_the_data_is_provisional_and_gets_no_on_or_below_target_word():
    db = world(cohort(12), students=enrolled(15))                                 # results for 12 of 15 students = 80 %
    db[sc.TARGETS].docs.append({"institute_id": INSTITUTE, "kpi": "pass_percent", "value": 50.0, "set_by_name": "A",
                                  "set_at": datetime(2026, 1, 1), "review_by": datetime(2030, 1, 1)})
    m = kpi(card(db), "pass_percent")
    assert m["status"] == "provisional" and m["value"] == 100.0 and m["basis"].startswith("Provisional: based on 12 of 12")
    assert "Provisional, so no status is given." in m["sentence"]


def test_less_than_half_of_the_data_is_not_enough_and_the_value_is_a_dash():
    m = kpi(card(world(cohort(12), students=enrolled(30))), "pass_percent")       # 12 of 30 = 40 %
    assert m["status"] == "not_enough_data" and m["value"] is None and m["basis"].startswith("Not enough data")


def test_a_group_of_nine_is_hidden_on_the_scorecard_too():
    m = kpi(card(world(cohort(9, passing=5))), "pass_percent")
    assert m["status"] == "not_enough_data" and m["value"] is None and m["state"] == "suppressed"
    assert m["reason"] == "small_group" and "Fewer than 10" in m["basis"] and m["change"] is None
    assert "55.6" not in m["sentence"] and "5 of 9" not in m["sentence"]


def test_a_scope_with_no_courses_says_there_is_no_data_not_zero():
    report = card(world(cohort(12)))
    for key in ("co_attainment", "po_attainment"):
        m = kpi(report, key)
        assert m["value"] is None and m["status"] == "not_enough_data" and "No data" in m["basis"]
    assert kpi(report, "evaluation_complete")["value"] is None                    # no answer sheets: a dash, never 0 %


def test_the_data_readiness_measure_counts_courses_with_a_co_po_matrix():
    db = world(cohort(12))
    subject = lambda matrix: {"_id": ObjectId(), "institute_id": INSTITUTE, "subject_name": "X", "co_po_matrix": matrix}
    db.c["subjectDetails"].docs.extend([subject({"CO1": {"PO1": 3}}), subject({"CO1": {"PO1": 3}}), subject({}), subject({})])
    m = kpi(card(db), "data_readiness")
    assert (m["counted"], m["of"], m["value"]) == (2, 4, 50.0) and m["status"] == "target_not_set"
    gaps = {g["key"]: g["count"] for g in card(db)["gaps"]}
    assert gaps["courses"] == 2


# ---- comparing with the previous semester -------------------------------------------------------------------------------------

def test_a_big_rise_between_two_groups_of_twelve_is_a_clear_change_and_goes_in_what_changed():
    records = cohort(12, semester=1, passing=6, prefix="A") + cohort(12, semester=2, passing=12, prefix="B")
    report = card(world(records), semester=2)
    m = kpi(report, "pass_percent")
    assert m["change"]["kind"] == "clear_rise" and m["change"]["delta_points"] == 50.0
    assert "up 50 points from 50% last semester (6 of 12). This is a clear change." in m["sentence"]
    assert report["changes"] == [m["sentence"]]


def test_a_small_difference_is_no_clear_change_and_says_so_with_both_group_sizes():
    records = cohort(12, semester=1, passing=9, prefix="A") + cohort(12, semester=2, passing=10, prefix="B")
    m = kpi(card(world(records), semester=2), "pass_percent")
    assert m["change"]["kind"] == "no_clear_change" and "No clear change (within normal variation)." in m["sentence"]
    assert "(9 of 12)" in m["sentence"]


def test_a_previous_semester_of_nine_students_gives_no_comparison():
    records = cohort(9, semester=1, prefix="A") + cohort(12, semester=2, prefix="B")
    m = kpi(card(world(records, students=enrolled(12)), semester=2), "pass_percent")
    assert m["change"] == {"kind": "no_comparison", "previous_pct": None} and "last semester" not in m["sentence"]


# ---- ordering, headline and the page ---------------------------------------------------------------------------------------

def test_measures_below_target_come_first_and_the_headline_counts_every_measure_once():
    db = world(cohort(12, passing=10))
    user = {"_id": ADMIN_USER, "fullName": "A. Admin"}
    run(sc.set_target(db, INSTITUTE, user, "backlog_share", 5))                   # 16.7 % > 5 %: below target
    report = card(db)
    assert report["kpis"][0]["key"] == "backlog_share" and report["kpis"][0]["status"] == "below_target"
    assert len(report["kpis"]) == 6 and {k["key"] for k in report["kpis"]} == {k["key"] for k in sc.KPIS}
    assert report["headline"].startswith("Of 6 measures, 1 below target, 0 on target")


def test_the_scorecard_pdf_is_one_page_of_words_symbols_and_no_student_name(monkeypatch):
    db = world(cohort(12, passing=10))
    for record in db.c["academic_transcripts"].docs:
        record["student_name"] = "Secret Name"
    html = pdf.scorecard_html(card(db), "x", "A. Admin")
    assert "Committee Scorecard" in html and "(.) Target not set" in html and "Status symbols:" in html
    assert "Secret Name" not in html and "Data as of" in html and "Ref R-" in html
    assert "none is filled in for you" in html
    from app.services.pdf_render import render_html_to_pdf
    try:
        data = render_html_to_pdf(html)
    except RuntimeError as exc:
        pytest.skip(f"Chromium is not available here: {exc}")
    assert len(re.findall(rb"/Type\s*/Page[^s]", data)) == 1                       # one A4 page


# ---- routes, roles and packs -----------------------------------------------------------------------------------------------

def test_the_scorecard_routes_return_the_report_the_targets_and_a_pdf(monkeypatch):
    db = world(cohort(12))
    seen = {}
    from app.api.routers import reports_overview as ro_router

    def fake(html, footer=None):
        seen["html"], seen["footer"] = html, footer
        return b"%PDF-fake"
    monkeypatch.setattr(ro_router, "render_html_to_pdf", fake)
    out = run(router.scorecard(programme=None, batch=None, semester=None, identity=IDENTITY, db=db))
    assert len(out["kpis"]) == 6 and out["stamp"]["institute"] == "Demo University"
    response = run(router.scorecard_pdf(programme=None, batch=None, semester=None, identity=IDENTITY, db=db))
    assert response.media_type == "application/pdf" and "committee-scorecard-" in response.headers["content-disposition"]
    assert "Committee Scorecard" in seen["html"] and "Data as of" in seen["footer"]
    listing = run(router.targets(identity=IDENTITY, db=db))
    assert listing["targets"] == {} and len(listing["measures"]) == 6                # nothing pre-filled
    saved = run(router.set_target("pass_percent", router.TargetRequest(value=70), identity=IDENTITY, db=db))
    assert saved["value"] == 70.0 and run(router.targets(identity=IDENTITY, db=db))["targets"]["pass_percent"]["value"] == 70.0


@pytest.mark.parametrize("role", [1, 3, 4, 5, 6, 7, None])
def test_only_an_institute_admin_may_read_the_scorecard_or_change_targets(role):
    db = world(cohort(12))
    identity = {"role": role, "user_id": str(ADMIN_USER)}
    for call in (lambda: run(router.scorecard(programme=None, batch=None, semester=None, identity=identity, db=db)),
                 lambda: run(router.targets(identity=identity, db=db)),
                 lambda: run(router.set_target("pass_percent", router.TargetRequest(value=70), identity=identity, db=db))):
        with pytest.raises(HTTPException) as error:
            call()
        assert error.value.status_code == 403
    assert db[sc.TARGETS].docs == []


def test_another_institutes_targets_are_never_used():
    db = world(cohort(12))
    db[sc.TARGETS].docs.append({"institute_id": OTHER_INSTITUTE, "kpi": "pass_percent", "value": 10.0, "set_by_name": "B",
                                  "set_at": datetime(2026, 1, 1), "review_by": datetime(2030, 1, 1)})
    assert kpi(card(db), "pass_percent")["target"] is None


def test_the_scorecard_can_be_issued_as_a_frozen_evidence_pack(monkeypatch):
    monkeypatch.setattr(rpk, "render_html_to_pdf", lambda html, footer=None: b"%PDF-fake")
    db = world(cohort(12, passing=10))
    user = {"_id": ADMIN_USER, "fullName": "A. Admin"}
    run(sc.set_target(db, INSTITUTE, user, "pass_percent", 80))
    pack = run(router.issue_pack(router.IssueRequest(report="scorecard"), identity=IDENTITY, db=db))
    assert pack["report"] == "scorecard" and pack["version"] == 1 and pack["counts"]["on_target"] == 1
    assert pack["files"]["xlsx_sha256"] is None
    stored = db.c[rpk.RUNS].docs[0]["result_json"]
    run(sc.set_target(db, INSTITUTE, user, "pass_percent", 99))                    # the target changes later ...
    assert '"status":"on_target"' in stored                                         # ... the issued pack does not
    assert "Secret" not in stored
