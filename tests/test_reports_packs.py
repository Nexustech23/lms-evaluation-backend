"""Evidence packs: a report frozen at one moment. A fake database answers and the PDF renderer is swapped out; no real database,
no network, no AI. Things that must hold: issuing freezes the numbers (later mark changes cannot alter the pack), a correction
is a new version that points back at the old one and the old one stays downloadable and unchanged, the public check returns
metadata only, only an Institute Admin of the same institute can issue or download, and nothing names a student."""
import asyncio
import io
import json

import pytest
from fastapi import HTTPException
from openpyxl import load_workbook

from app.api.routers import reports_packs as router
from app.services import reports_packs as rpk
from app.services import reports_result_analysis as rra
from tests.test_reports_overview import ADMIN_USER, BATCH, INSTITUTE, OTHER_INSTITUTE, database
from tests.test_reports_result_analysis import rec


def run(coro):
    return asyncio.run(coro)


def students(n=12, failing=2):
    return [rec(f"S{i}", 1, [("Maths", "U" if i < failing else "A", 30 if i < failing else 80)],
                4.0 if i < failing else 8.0, batch=BATCH) for i in range(n)]


@pytest.fixture
def renderer(monkeypatch):
    seen = {}

    def fake(html, footer=None):
        seen["html"], seen["footer"] = html, footer
        return b"%PDF-fake|" + str(len(html)).encode()
    monkeypatch.setattr(rpk, "render_html_to_pdf", fake)
    return seen


def world(records=None):
    db = database(records if records is not None else students())
    db.c["users"].docs[0]["fullName"] = "A. Admin"
    return db


IDENTITY = {"role": 2, "user_id": str(ADMIN_USER)}


def issue(db, key="result-analysis", change="initial", reason="", **scope):
    body = router.IssueRequest(report=key, change_type=change, reason=reason, **scope)
    return run(router.issue_pack(body, identity=IDENTITY, db=db))


# ---- issuing freezes the numbers ----------------------------------------------------------------------------------------

def test_an_issued_pack_has_a_version_a_reference_a_code_and_the_fingerprints(renderer):
    db = world()
    pack = issue(db)
    assert pack["version"] == 1 and pack["status"] == "current" and pack["supersedes_ref"] is None
    assert pack["ref"].startswith("EP-") and len(pack["pack_code"]) == 16 and pack["institute"] == "Demo University"
    stored = db.c[rpk.RUNS].docs[0]
    assert pack["files"]["result_sha256"] == rpk.sha256(stored["result_json"].encode("utf-8"))
    assert pack["files"]["pdf_sha256"] == rpk.sha256(bytes(stored["pdf"])) and pack["files"]["xlsx_sha256"]
    assert "result_json" not in pack and "pdf" not in pack                       # metadata only


def test_the_pdf_has_a_cover_with_the_version_fingerprint_verification_code_and_a_blank_signature_block(renderer):
    pack = issue(world())
    html = renderer["html"]
    assert "Evidence pack: Result Analysis" in html and "Version 1" in html and pack["ref"] in html
    assert pack["pack_code"] in html and pack["files"]["result_sha256"] in html
    assert "Prepared by" in html and "Verified by" in html and "Approved by" in html and "Name, date and seal" in html
    assert "<img" not in html                                                    # a signature image is never inserted
    assert "Issued evidence pack, version 1" in html and "Working copy" not in html
    assert "Ref " + pack["ref"] in renderer["footer"] and "Data as of" in renderer["footer"]


def test_later_mark_changes_cannot_alter_an_issued_pack(renderer):
    db = world()
    pack = issue(db)
    before = (bytes(db.c[rpk.RUNS].docs[0]["pdf"]), db.c[rpk.RUNS].docs[0]["result_json"])
    for record in db.c["academic_transcripts"].docs:                             # every student now fails
        record["subjects"] = [{"subject": "Maths", "grade": "U", "marks": 10}]
    live = run(rra.build_result_analysis(db, INSTITUTE))["summary"]["pass_pct"]
    assert live == 0.0                                                           # the live report has moved
    stored = db.c[rpk.RUNS].docs[0]
    assert (bytes(stored["pdf"]), stored["result_json"]) == before
    assert json.loads(stored["result_json"])["summary"]["pass_pct"] == 83.3      # the frozen number, not today's 0 %
    assert pack["version"] == 1


def test_the_stored_result_carries_the_issued_stamp_and_no_student_name(renderer):
    db = world([rec("EN1", 1, [("Maths", "A", 80)], 8.0) for _ in range(1)] + students(11))
    for record in db.c["academic_transcripts"].docs:
        record["student_name"] = "Secret Name"
    pack = issue(db)
    stored = db.c[rpk.RUNS].docs[0]
    assert "Secret Name" not in stored["result_json"] and "Secret Name" not in renderer["html"]
    assert json.loads(stored["result_json"])["stamp"]["status"].startswith("Issued evidence pack, version 1")
    assert pack["counts"]["students_appeared"] == 12


def test_the_excel_in_a_pack_says_it_is_an_issued_pack(renderer):
    db = world()
    issue(db)
    book = load_workbook(io.BytesIO(bytes(db.c[rpk.RUNS].docs[0]["xlsx"])))
    info = {row[0]: row[1] for row in book["Report info"].iter_rows(values_only=True)}
    assert info["Status"].startswith("Issued evidence pack, version 1") and info["Institute"] == "Demo University"


def test_the_same_result_always_gives_the_same_fingerprint_whatever_the_key_order():
    assert rpk.canonical({"b": 1, "a": [2, {"d": 4, "c": 3}]}) == rpk.canonical({"a": [2, {"c": 3, "d": 4}], "b": 1})
    assert rpk.sha256(b"x") != rpk.sha256(b"y")


# ---- versions and corrections --------------------------------------------------------------------------------------------

def test_a_correction_is_a_new_version_that_replaces_the_old_one_without_changing_it(renderer):
    db = world()
    first = issue(db)
    old_pdf = bytes(db.c[rpk.RUNS].docs[0]["pdf"])
    second = issue(db, change="correction_of_error", reason="Two answer sheets were re-evaluated")
    assert second["version"] == 2 and second["supersedes_ref"] == first["ref"] and second["status"] == "current"
    old = db.c[rpk.RUNS].docs[0]
    assert old["superseded_by_ref"] == second["ref"] and bytes(old["pdf"]) == old_pdf         # only a pointer was added
    assert run(router.get_pack(first["id"], identity=IDENTITY, db=db))["status"] == "superseded"
    assert "Replaces version 1" in renderer["html"] and "correction of error" in renderer["html"]
    assert "Two answer sheets were re-evaluated" in renderer["html"]
    assert [d["action"] for d in db.c[rpk.AUDIT].docs if d["action"] in ("issued", "superseded")] == [
        "issued", "superseded", "issued"]


def test_the_old_version_can_still_be_downloaded_after_a_correction(renderer):
    db = world()
    first = issue(db)
    issue(db, change="scheduled_revision", reason="Late marks were added")
    response = run(router.download_pack_pdf(first["id"], identity=IDENTITY, db=db))
    assert response.media_type == "application/pdf" and response.body.startswith(b"%PDF-fake")
    assert f"-v1-{first['ref']}.pdf" in response.headers["content-disposition"]


@pytest.mark.parametrize("change,reason,status", [
    ("initial", "", 409),                                  # a pack already exists for this scope
    ("correction_of_error", "", 400),                      # a reason is needed
    ("correction_of_error", "ok", 400),                    # and a real one
    ("made_up", "A proper reason here", 400),
])
def test_issuing_again_needs_the_right_type_of_change_and_a_reason(renderer, change, reason, status):
    db = world()
    issue(db)
    with pytest.raises(HTTPException) as error:
        issue(db, change=change, reason=reason)
    assert error.value.status_code == status and len(db.c[rpk.RUNS].docs) == 1


def test_a_revision_needs_an_earlier_pack_to_revise(renderer):
    with pytest.raises(HTTPException) as error:
        issue(world(), change="correction_of_error", reason="A proper reason here")
    assert error.value.status_code == 400


def test_a_report_that_names_students_cannot_be_issued_and_nothing_is_stored(renderer):
    db = world()
    for key in ("backlog-at-risk", "nonsense"):
        with pytest.raises(HTTPException) as error:
            issue(db, key=key)
        assert error.value.status_code == 400
    assert db.c.get(rpk.RUNS) is None or db.c[rpk.RUNS].docs == []


def test_each_scope_has_its_own_chain_of_versions(renderer):
    db = world()
    assert issue(db)["version"] == 1
    assert issue(db, batch=str(BATCH))["version"] == 1                           # a different scope starts again at 1


def test_data_check_can_be_issued_but_has_no_excel(renderer):
    db = world()
    pack = issue(db, key="data-check")
    assert pack["report"] == "data-check" and pack["files"]["xlsx_sha256"] is None
    with pytest.raises(HTTPException) as error:
        run(router.download_pack_xlsx(pack["id"], identity=IDENTITY, db=db))
    assert error.value.status_code == 404


def test_attainment_can_be_issued_and_says_when_it_was_worked_out(renderer):
    pack = issue(world(), key="attainment")
    assert pack["report"] == "attainment" and "Evidence pack: CO / PO Attainment" in renderer["html"]


def test_if_the_pdf_cannot_be_made_no_pack_is_stored(monkeypatch):
    def broken(html, footer=None):
        raise RuntimeError("Chromium is not installed")
    monkeypatch.setattr(rpk, "render_html_to_pdf", broken)
    db = world()
    with pytest.raises(HTTPException) as error:
        issue(db)
    assert error.value.status_code == 503 and (db.c.get(rpk.RUNS) is None or db.c[rpk.RUNS].docs == [])


# ---- the public check -----------------------------------------------------------------------------------------------------

def test_the_public_check_returns_metadata_and_fingerprints_only(renderer):
    db = world()
    pack = issue(db)
    out = run(router.verify_pack(pack["pack_code"], db=db))
    assert out["status"] == "current" and out["version"] == 1 and out["institute"] == "Demo University"
    assert out["files"]["pdf_sha256"] == pack["files"]["pdf_sha256"] and out["newer_code"] is None
    assert not {"id", "result_json", "pdf", "xlsx"} & set(out)
    text = json.dumps(out, default=str)
    assert "Maths" not in text and "S1" not in text and "pass_pct" not in text    # no marks, no subjects, no students
    assert [d["action"] for d in db.c[rpk.AUDIT].docs][-1] == "verified"


def test_the_public_check_points_from_an_old_version_to_the_newer_one(renderer):
    db = world()
    first = issue(db)
    second = issue(db, change="correction_of_error", reason="A proper reason here")
    out = run(router.verify_pack(first["pack_code"], db=db))
    assert out["status"] == "superseded" and out["superseded_by_ref"] == second["ref"] and out["newer_code"] == second["pack_code"]


@pytest.mark.parametrize("code", ["", "nope", "0" * 16])
def test_an_unknown_code_is_a_plain_not_found(renderer, code):
    with pytest.raises(HTTPException) as error:
        run(router.verify_pack(code, db=world()))
    assert error.value.status_code == 404


# ---- who may do what ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("role", [1, 3, 4, 5, 6, 7, None])
def test_only_an_institute_admin_may_issue_list_or_download(renderer, role):
    db = world()
    pack = issue(db)
    identity = {"role": role, "user_id": str(ADMIN_USER)}
    for call in (lambda: run(router.issue_pack(router.IssueRequest(report="result-analysis"), identity=identity, db=db)),
                 lambda: run(router.list_packs(identity=identity, db=db)),
                 lambda: run(router.get_pack(pack["id"], identity=identity, db=db)),
                 lambda: run(router.download_pack_pdf(pack["id"], identity=identity, db=db)),
                 lambda: run(router.access_log(limit=10, identity=identity, db=db))):
        with pytest.raises(HTTPException) as error:
            call()
        assert error.value.status_code == 403


def test_another_institutes_pack_looks_like_it_does_not_exist(renderer):
    db = world()
    pack = issue(db)
    db.c[rpk.RUNS].docs[0]["institute_id"] = OTHER_INSTITUTE
    for call in (lambda: run(router.get_pack(pack["id"], identity=IDENTITY, db=db)),
                 lambda: run(router.download_pack_pdf(pack["id"], identity=IDENTITY, db=db))):
        with pytest.raises(HTTPException) as error:
            call()
        assert error.value.status_code == 404
    assert run(router.list_packs(identity=IDENTITY, db=db))["items"] == []


def test_a_school_institute_cannot_issue_a_pack(renderer):
    db = database(students(), institute_type="school")
    db.c["users"].docs[0]["fullName"] = "A. Admin"
    with pytest.raises(HTTPException) as error:
        issue(db)
    assert error.value.status_code == 403


def test_the_list_shows_newest_first_and_downloads_are_audited(renderer):
    db = world()
    first = issue(db)
    second = issue(db, change="scheduled_revision", reason="Late marks were added")
    items = run(router.list_packs(identity=IDENTITY, db=db))["items"]
    assert [i["version"] for i in items] == [2, 1] and items[0]["ref"] == second["ref"]
    run(router.download_pack_pdf(first["id"], identity=IDENTITY, db=db))
    run(router.download_pack_xlsx(first["id"], identity=IDENTITY, db=db))
    assert {"downloaded_pdf", "downloaded_xlsx"} <= {d["action"] for d in db.c[rpk.AUDIT].docs}


def test_the_access_log_of_named_student_views_can_now_be_read_newest_first():
    from datetime import datetime, timezone
    db = world()
    db.c["reportAccessLog"] = type(db.c["users"])([
        {"institute_id": INSTITUTE, "user_id": ADMIN_USER, "action": "view", "report": "backlog-at-risk",
         "scope": {}, "segment": "all", "rows": 5, "at": datetime(2026, 11, 1, tzinfo=timezone.utc)},
        {"institute_id": INSTITUTE, "user_id": ADMIN_USER, "action": "export", "report": "backlog-at-risk",
         "scope": {}, "segment": "all", "rows": 9, "at": datetime(2026, 11, 2, tzinfo=timezone.utc)},
        {"institute_id": OTHER_INSTITUTE, "user_id": ADMIN_USER, "action": "view", "report": "x", "rows": 1,
         "at": datetime(2026, 11, 3, tzinfo=timezone.utc)}])
    items = run(router.access_log(limit=10, identity=IDENTITY, db=db))["items"]
    assert [i["action"] for i in items] == ["export", "view"] and items[0]["rows"] == 9    # only this institute's, newest first


def test_a_real_pdf_with_the_cover_is_rendered_when_chromium_is_available():
    from app.services.pdf_render import render_html_to_pdf
    db = world()
    html = ("<!doctype html><html><head></head><body>" + rpk.cover_html({
        "institute": "Demo University", "title": "Result Analysis", "version": 1, "ref": "EP-TEST", "pack_code": "abc",
        "issued_at": "2026-11-28T09:00:00+00:00", "issued_by": "A. Admin", "scope": "Semester 1", "as_of": None,
        "rules_version": "x", "counts": {"students_appeared": 12}, "json_sha256": "0" * 64, "change_type": "initial",
        "reason": "First issue", "supersedes_ref": None, "supersedes_version": None}) + "</body></html>")
    try:
        data = render_html_to_pdf(html)
    except RuntimeError as exc:
        pytest.skip(f"Chromium is not available here: {exc}")
    assert data.startswith(b"%PDF") and len(data) > 1500 and db is not None
