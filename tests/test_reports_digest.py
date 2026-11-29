"""Weekly digest: the message, the settings and the once-a-week send step, with a fake database and a fake sender. Nothing is
really sent (the default sender refuses). Things that must hold: no student or faculty member is named; "all clear" is a real
message with a time; at most three exceptions; small groups stay hidden; a week's digest goes out once even if run twice or
raced, a failed try is retried and recorded, a disabled institute gets nothing, and the default sender sends nothing."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId
from fastapi import HTTPException

from app.api.routers import reports_packs as router
from app.core.config import settings
from app.services import reports_digest as rd
from tests.test_reports_overview import ADMIN_USER, BATCH, INSTITUTE, database, record
from tests.test_reports_result_analysis import rec

NOW = datetime.now(timezone.utc)
IDENTITY = {"role": 2, "user_id": str(ADMIN_USER)}


def run(coro):
    return asyncio.run(coro)


def cohort(n, failing=0):
    return [rec(f"S{i}", 1, [("Maths", "U" if i < failing else "A", 30 if i < failing else 80)], 4.0 if i < failing else 8.0,
                batch=BATCH) for i in range(n)]


def world(records=None, sheets=(), subjects=None):
    subject = {"_id": ObjectId(), "institute_id": INSTITUTE, "subject_name": "Maths", "co_po_matrix": {"CO1": {"PO1": 3}}}
    exam = {"_id": ObjectId(), "subject_id": (subjects or [subject])[0]["_id"], "exam_title": "End", "semester": 1}
    answers = [{"_id": ObjectId(), "exam_id": exam["_id"], "student_name": "Secret Name", **s} for s in sheets]
    db = database(records if records is not None else cohort(12, failing=2), subjectDetails=subjects or [subject],
                  newsavedDocs=[exam], answerDetails=answers)
    db.c["users"].docs[0].update({"fullName": "A. Admin", "email": "admin@example.com"})
    return db


UPLOADED = lambda d: {"created_at": NOW - timedelta(days=d, hours=1)}                                  # noqa: E731
FINAL = {"created_at": NOW - timedelta(days=9), "total_final_marks": 40.0}


class FakeSender:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    async def send(self, to, subject, text, html, unsubscribe_link=""):
        if self.fail:
            raise RuntimeError("provider is down")
        self.sent.append((to, subject, text, html))
        self.links = getattr(self, "links", []) + [unsubscribe_link]


def user(db):
    return db.c["users"].docs[0]


def enable(db):
    run(rd.set_enabled(db, INSTITUTE, str(ADMIN_USER), True))


# ---- the message -----------------------------------------------------------------------------------------------------------

def test_the_digest_has_a_few_numbers_a_few_exceptions_a_link_free_footer_and_names_nobody(monkeypatch):
    monkeypatch.setattr(settings, "REPORTS_APP_URL", "")
    db = world(sheets=[UPLOADED(9), UPLOADED(2), FINAL])
    digest = run(rd.build_digest(db, INSTITUTE, "admin@example.com"))
    labels = [n["label"] for n in digest["numbers"]]
    assert labels == ["Pass %", "Answer sheets still needing work", "Data to fix", "Students needing support"]
    assert digest["numbers"][0]["value"] == "83.3%" and digest["numbers"][1]["value"] == "2"
    assert digest["numbers"][1]["detail"] == "1 waiting 8 days or more"
    assert digest["exceptions"] == ["Maths: 2 answer sheets are waiting, the longest 9 days."] and digest["all_clear"] is False
    assert digest["subject"] == "Demo University: Reports summary, 1 to look at" and digest["to"] == "a***@example.com"
    text = digest["text"] + digest["html"]
    assert "Secret Name" not in text and "Open Reports in the app." in digest["text"] and "names no student" in digest["text"]
    assert digest["has_link"] is False and "<a " not in digest["html"]


def test_with_an_app_address_set_the_digest_carries_one_link(monkeypatch):
    monkeypatch.setattr(settings, "REPORTS_APP_URL", "https://app.example.com/")
    digest = run(rd.build_digest(world(sheets=[UPLOADED(1)]), INSTITUTE, None))
    assert "Open Reports: https://app.example.com/admin/reports" in digest["text"]
    assert 'href="https://app.example.com/admin/reports"' in digest["html"] and digest["to"] is None


def test_when_nothing_needs_attention_the_digest_says_all_clear_with_a_time():
    digest = run(rd.build_digest(world(sheets=[FINAL]), INSTITUTE, "admin@example.com"))
    assert digest["all_clear"] is True and digest["exceptions"] == []
    assert digest["subject"] == "Demo University: Reports summary, all clear"
    assert "All clear. Nothing needs attention as of " in digest["text"] and " UTC." in digest["text"]


def test_there_are_never_more_than_three_exceptions():
    subjects = [{"_id": ObjectId(), "institute_id": INSTITUTE, "subject_name": f"C{i}", "co_po_matrix": {}} for i in range(5)]
    db = world(sheets=[UPLOADED(3)], subjects=subjects)
    db.c["academic_transcripts"].docs[0]["is_stale"] = True
    digest = run(rd.build_digest(db, INSTITUTE, None))
    assert len(digest["exceptions"]) <= rd.MAX_EXCEPTIONS
    assert any("no CO-PO mapping" in e for e in digest["exceptions"])


def test_a_group_under_ten_students_is_not_shown_in_the_digest():
    digest = run(rd.build_digest(world(cohort(9, failing=3)), INSTITUTE, None))
    pass_line, support = digest["numbers"][0], digest["numbers"][3]
    assert pass_line["value"] is None and pass_line["detail"] == "fewer than 10 students: not shown"
    assert support["value"] is None and "66.7" not in digest["text"] and "%" not in digest["text"].split("Answer sheets")[0].split("Pass %")[1].split("\n")[0].replace("Pass %", "")


def test_the_pass_percent_line_says_how_it_moved_from_the_last_semester():
    records = ([rec(f"A{i}", 1, [("M", "U" if i < 6 else "A", 20)], 6.0, batch=BATCH) for i in range(12)]
               + [rec(f"B{i}", 2, [("M", "A", 80)], 8.0, batch=BATCH) for i in range(12)])
    digest = run(rd.build_digest(world(records), INSTITUTE, None))
    assert digest["numbers"][0]["detail"] == "up 50 points from 50% last semester"


def test_html_is_escaped_so_a_course_name_cannot_inject_markup():
    subject = {"_id": ObjectId(), "institute_id": INSTITUTE, "subject_name": "<img src=x onerror=alert(1)>", "co_po_matrix": {}}
    digest = run(rd.build_digest(world(sheets=[UPLOADED(4)], subjects=[subject]), INSTITUTE, None))
    assert "<img" not in digest["html"] and "&lt;img" in digest["html"]


# ---- settings, preview and roles -------------------------------------------------------------------------------------------

def test_the_digest_is_off_until_the_admin_turns_it_on_and_says_delivery_is_not_configured():
    db = world()
    assert run(rd.get_settings(db, INSTITUTE)) == {"enabled": False, "type": "weekly", "delivery": "not_configured"}
    assert run(rd.set_enabled(db, INSTITUTE, str(ADMIN_USER), True))["enabled"] is True
    assert run(rd.set_enabled(db, INSTITUTE, str(ADMIN_USER), False))["enabled"] is False
    assert len(db.c[rd.SETTINGS].docs) == 1                                    # one record, updated


def test_the_preview_returns_the_digest_and_sends_nothing_and_stores_no_run():
    db = world(sheets=[UPLOADED(5)])
    out = run(router.digest_preview(identity=IDENTITY, db=db))
    assert out["subject"] and out["settings"]["delivery"] == "not_configured"
    assert db.c.get(rd.RUNS) is None or db.c[rd.RUNS].docs == []


@pytest.mark.parametrize("role", [1, 3, 4, 5, 6, 7, None])
def test_only_an_institute_admin_may_preview_or_change_the_digest(role):
    db = world()
    identity = {"role": role, "user_id": str(ADMIN_USER)}
    for call in (lambda: run(router.digest_preview(identity=identity, db=db)),
                 lambda: run(router.digest_settings(identity=identity, db=db)),
                 lambda: run(router.set_digest_settings(router.DigestSettingsRequest(enabled=True), identity=identity, db=db))):
        with pytest.raises(HTTPException) as error:
            call()
        assert error.value.status_code == 403
    assert db.c.get(rd.SETTINGS) is None or db.c[rd.SETTINGS].docs == []


# ---- sending once a week ---------------------------------------------------------------------------------------------------

def test_a_disabled_institute_gets_nothing():
    db = world()
    sender = FakeSender()
    assert run(rd.send_digest(db, INSTITUTE, user(db), sender))["status"] == "disabled" and sender.sent == []


def test_an_account_without_an_address_gets_nothing():
    db = world()
    enable(db)
    user(db)["email"] = None
    sender = FakeSender()
    assert run(rd.send_digest(db, INSTITUTE, user(db), sender))["status"] == "no_address" and sender.sent == []


def test_the_digest_is_sent_once_per_week_even_if_run_twice():
    db = world(sheets=[UPLOADED(2)])
    enable(db)
    sender = FakeSender()
    first = run(rd.send_digest(db, INSTITUTE, user(db), sender, NOW))
    second = run(rd.send_digest(db, INSTITUTE, user(db), sender, NOW))
    assert (first["status"], second["status"]) == ("sent", "already_sent") and len(sender.sent) == 1
    to, subject, text, html = sender.sent[0]
    assert to == "admin@example.com" and "Secret Name" not in text + html
    assert db.c[rd.RUNS].docs[0]["status"] == "sent" and db.c[rd.RUNS].docs[0]["week"] == rd.iso_week(NOW)


def test_a_new_week_sends_again():
    db = world(sheets=[UPLOADED(2)])
    enable(db)
    sender = FakeSender()
    run(rd.send_digest(db, INSTITUTE, user(db), sender, NOW))
    assert run(rd.send_digest(db, INSTITUTE, user(db), sender, NOW + timedelta(days=7)))["status"] == "sent"
    assert len(sender.sent) == 2 and len(db.c[rd.RUNS].docs) == 2


def test_a_failed_try_is_recorded_visibly_and_retried_not_duplicated():
    db = world(sheets=[UPLOADED(2)])
    enable(db)
    broken = run(rd.send_digest(db, INSTITUTE, user(db), FakeSender(fail=True), NOW))
    assert broken["status"] == "failed" and "provider is down" in broken["error"]
    assert db.c[rd.RUNS].docs[0]["status"] == "failed"
    retry = run(rd.send_digest(db, INSTITUTE, user(db), FakeSender(), NOW))
    assert retry["status"] == "sent" and len(db.c[rd.RUNS].docs) == 1          # the same record, now sent


def test_with_no_provider_nothing_is_sent_and_the_run_says_not_configured():
    db = world()
    enable(db)
    out = run(rd.send_digest(db, INSTITUTE, user(db), None, NOW))                # the default sender
    assert out["status"] == "not_configured" and "No email provider" in out["error"]
    runs = run(rd.recent_runs(db, INSTITUTE))
    assert runs[0]["status"] == "not_configured" and runs[0]["week"] == rd.iso_week(NOW)


def test_the_week_label_is_the_iso_week():
    assert rd.iso_week(datetime(2026, 11, 30, tzinfo=timezone.utc)) == "2026-W49"
    assert rd.mask("asha@example.com") == "a***@example.com" and rd.mask("nope") is None
