"""Delivery for the weekly digest: the signed unsubscribe link, the SMTP sender (with smtplib swapped for a fake: nothing is ever sent),
and the weekly "run every due digest" step. Things that must hold: a forged or damaged unsubscribe token does nothing; opening the
link changes nothing, only the button does; with no SMTP settings nothing can be sent; the password never appears in a message; a
dry run sends and records nothing; running the weekly step twice sends once."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId

from app.api.routers import reports_packs as router
from app.core.config import settings
from app.services import reports_digest as rd
from app.services import reports_digest_email as em
from tests.test_reports_digest import FakeSender, UPLOADED, enable, user, world
from tests.test_reports_overview import ADMIN_USER, INSTITUTE

NOW = datetime.now(timezone.utc)


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def no_smtp_by_default(monkeypatch):
    for name, value in (("SMTP_HOST", ""), ("SMTP_FROM", ""), ("SMTP_USER", ""), ("SMTP_PASSWORD", ""), ("REPORTS_APP_URL", "")):
        monkeypatch.setattr(settings, name, value)


# ---- the signed unsubscribe link -----------------------------------------------------------------------------------------

def test_a_token_names_exactly_one_institute_and_one_user():
    token = em.make_unsubscribe_token(INSTITUTE, ADMIN_USER)
    assert em.read_unsubscribe_token(token) == {"institute_id": INSTITUTE, "user_id": ADMIN_USER}


@pytest.mark.parametrize("bad", ["", "nope", "a.b", "....", None])
def test_junk_is_not_a_token(bad):
    assert em.read_unsubscribe_token(bad) is None


def test_a_damaged_or_forged_token_is_refused_and_changes_nothing():
    good = em.make_unsubscribe_token(INSTITUTE, ADMIN_USER)
    assert em.read_unsubscribe_token(good[:-1] + ("0" if good[-1] != "0" else "1")) is None            # last character changed
    other = em.make_unsubscribe_token(ObjectId(), ObjectId())
    forged = other.split(".")[0] + "." + good.split(".")[1]                                          # someone else's body, our signature
    assert em.read_unsubscribe_token(forged) is None
    db = world()
    enable(db)
    assert run(em.unsubscribe(db, forged)) is False and run(rd.get_settings(db, INSTITUTE))["enabled"] is True


def test_a_token_signed_with_another_secret_is_refused(monkeypatch):
    token = em.make_unsubscribe_token(INSTITUTE, ADMIN_USER)
    monkeypatch.setattr(settings, "JWT_SECRET_KEY", "a-completely-different-secret-value-0123456789")
    assert em.read_unsubscribe_token(token) is None


def test_unsubscribing_switches_the_digest_off_and_can_be_repeated():
    db = world()
    enable(db)
    token = em.make_unsubscribe_token(INSTITUTE, ADMIN_USER)
    assert run(em.unsubscribe(db, token)) is True and run(rd.get_settings(db, INSTITUTE))["enabled"] is False
    assert run(em.unsubscribe(db, token)) is True and run(rd.get_settings(db, INSTITUTE))["enabled"] is False
    assert any(d["action"] == "digest_unsubscribed" for d in db["reportAudit"].docs)


def test_the_link_exists_only_when_the_app_address_is_set(monkeypatch):
    assert em.unsubscribe_url(INSTITUTE, ADMIN_USER) == ""
    monkeypatch.setattr(settings, "REPORTS_APP_URL", "https://app.example.com/")
    url = em.unsubscribe_url(INSTITUTE, ADMIN_USER)
    assert url.startswith("https://app.example.com/api/reports/digest/unsubscribe/")


def test_opening_the_link_changes_nothing_and_only_the_button_switches_the_digest_off():
    db = world()
    enable(db)
    token = em.make_unsubscribe_token(INSTITUTE, ADMIN_USER)
    page = run(router.unsubscribe_page(token))
    assert page.status_code == 200 and b"<form method='post'" in page.body and b"Stop these emails" in page.body
    assert run(rd.get_settings(db, INSTITUTE))["enabled"] is True                       # a mail scanner opening it did nothing
    done = run(router.unsubscribe_now(token, db=db))
    assert done.status_code == 200 and b"Done" in done.body and run(rd.get_settings(db, INSTITUTE))["enabled"] is False


def test_a_bad_link_gets_a_plain_400_page():
    db = world()
    enable(db)
    assert run(router.unsubscribe_page("junk")).status_code == 400
    assert run(router.unsubscribe_now("junk", db=db)).status_code == 400 and run(rd.get_settings(db, INSTITUTE))["enabled"] is True


# ---- the SMTP sender -----------------------------------------------------------------------------------------------------------

class FakeSMTP:
    instances = []

    def __init__(self, host, port, timeout=None):
        self.host, self.port, self.calls, self.message = host, port, [], None
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append(("login", user))
        self.password = password

    def send_message(self, message):
        self.message = message


def configure(monkeypatch, **extra):
    values = {"SMTP_HOST": "smtp.example.com", "SMTP_PORT": 587, "SMTP_FROM": "reports@college.example",
              "SMTP_USER": "apikey", "SMTP_PASSWORD": "s3cret-value", "SMTP_STARTTLS": True, **extra}
    for name, value in values.items():
        monkeypatch.setattr(settings, name, value)
    FakeSMTP.instances.clear()
    monkeypatch.setattr(em.smtplib, "SMTP", FakeSMTP)


def test_with_no_smtp_settings_the_sender_refuses_and_nothing_is_attempted(monkeypatch):
    monkeypatch.setattr(em.smtplib, "SMTP", FakeSMTP)
    FakeSMTP.instances.clear()
    assert em.smtp_configured() is False
    with pytest.raises(rd.NotConfigured):
        run(em.SmtpSender().send("a@b.c", "s", "t", "<p>h</p>"))
    assert FakeSMTP.instances == []


def test_a_configured_sender_sends_text_and_html_with_a_one_click_unsubscribe_header(monkeypatch):
    configure(monkeypatch)
    run(em.SmtpSender().send("admin@example.com", "Demo: Reports summary", "plain body", "<p>html body</p>", "https://x/u/1"))
    server = FakeSMTP.instances[0]
    assert (server.host, server.port) == ("smtp.example.com", 587) and server.calls == ["starttls", ("login", "apikey")]
    msg = server.message
    assert msg["To"] == "admin@example.com" and msg["From"] == "reports@college.example" and msg["Subject"] == "Demo: Reports summary"
    assert msg["List-Unsubscribe"] == "<https://x/u/1>" and msg["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    kinds = {part.get_content_type() for part in msg.walk()}
    assert {"text/plain", "text/html"} <= kinds
    assert "s3cret-value" not in msg.as_string()                                         # the password never goes into a message


def test_without_a_link_there_is_no_unsubscribe_header_and_without_a_login_no_login_is_tried(monkeypatch):
    configure(monkeypatch, SMTP_USER="", SMTP_STARTTLS=False)
    run(em.SmtpSender().send("a@b.c", "s", "t", "<p>h</p>"))
    server = FakeSMTP.instances[0]
    assert server.calls == [] and server.message["List-Unsubscribe"] is None


def test_the_settings_say_whether_delivery_is_configured(monkeypatch):
    db = world()
    assert run(rd.get_settings(db, INSTITUTE))["delivery"] == "not_configured"
    configure(monkeypatch)
    assert run(rd.get_settings(db, INSTITUTE))["delivery"] == "configured"


def test_a_send_hands_the_sender_a_link_and_puts_it_in_the_message(monkeypatch):
    monkeypatch.setattr(settings, "REPORTS_APP_URL", "https://app.example.com")
    db = world(sheets=[UPLOADED(3)])
    enable(db)
    sender = FakeSender()
    assert run(rd.send_digest(db, INSTITUTE, user(db), sender, NOW))["status"] == "sent"
    assert sender.links[0].startswith("https://app.example.com/api/reports/digest/unsubscribe/")
    assert "Stop these emails: https://app.example.com/api/reports/digest/unsubscribe/" in sender.sent[0][2]


# ---- the weekly run --------------------------------------------------------------------------------------------------------------

def test_a_dry_run_builds_but_sends_and_records_nothing():
    db = world(sheets=[UPLOADED(3)])
    enable(db)
    out = run(em.send_due_digests(db, FakeSender(), NOW))
    assert out["dry_run"] is True and out["institutes"] == 1 and out["results"] == {"would_send": 1}
    assert db.c.get(rd.RUNS) is None or db.c[rd.RUNS].docs == []


def test_the_weekly_run_sends_to_every_enabled_institute_once_and_skips_the_rest():
    db = world(sheets=[UPLOADED(3)])
    enable(db)
    sender = FakeSender()
    first = run(em.send_due_digests(db, sender, NOW, dry_run=False))
    second = run(em.send_due_digests(db, sender, NOW, dry_run=False))
    assert first["results"] == {"sent": 1} and second["results"] == {"already_sent": 1} and len(sender.sent) == 1
    run(rd.set_enabled(db, INSTITUTE, str(ADMIN_USER), False))
    assert run(em.send_due_digests(db, sender, NOW + timedelta(days=7), dry_run=False))["institutes"] == 0


def test_an_enabled_institute_with_no_admin_or_address_is_reported_not_crashed():
    db = world()
    enable(db)
    user(db)["email"] = None
    assert run(em.send_due_digests(db, FakeSender(), NOW))["results"] == {"no_address": 1}
    db.c["instituteDetails"].docs[0]["user_id"] = ObjectId()
    assert run(em.send_due_digests(db, FakeSender(), NOW))["results"] == {"no_admin": 1}


def test_the_weekly_run_with_the_default_sender_and_no_smtp_records_not_configured():
    db = world(sheets=[UPLOADED(3)])
    enable(db)
    assert run(em.send_due_digests(db, None, NOW, dry_run=False))["results"] == {"not_configured": 1}
