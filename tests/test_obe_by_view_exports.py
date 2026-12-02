"""OBE By View, step 4: CSV and PDF exports. A fake database answers and the PDF renderer is swapped out, so no browser or network
is needed (one test renders a real PDF and is skipped where Chromium is not installed). Things that must hold: the CSV and the
PDF come from the same data as the JSON, a name can never run as a spreadsheet formula or inject markup, a missing number is
blank / a dash and never an invented zero, a PDF of named students says so, every export is access-logged (and withheld if the
log cannot be written), and only an institute admin of a college may ask."""
import csv
import io

import pytest
from fastapi import HTTPException

from app.api.routers import reports_by_view as router
from app.api.routers import reports_overview
from app.services import obe_exports as ex
from tests.test_obe_by_view_routes import ADMIN, ADMIN_USER, PROGRAMME, call, run, world
from tests.test_reports_overview import INSTITUTE

FAKE_PDF = b"%PDF-1.4 fake"


@pytest.fixture
def renderer(monkeypatch):
    """Stands in for Chromium and remembers the HTML and footer it was given."""
    seen = {}

    def render(html, footer=None):
        seen.update(html=html, footer=footer)
        return FAKE_PDF
    monkeypatch.setattr(reports_overview, "render_html_to_pdf", render)
    return seen


def export(db, view, fmt="csv", **params):
    return call(router.export_view, view=view, format=fmt, course=params.get("course"), section=params.get("section"),
                programme=params.get("programme"), batch=params.get("batch"), semester=params.get("semester"), db=db)


def rows_of(response):
    assert response.body.startswith(b"\xef\xbb\xbf")                       # BOM so Excel reads UTF-8
    return list(csv.reader(io.StringIO(response.body.decode("utf-8-sig"))))


def scope_of(db):
    subjects = db.c["subjectDetails"].docs
    return {"course": str(subjects[0]["_id"]), "programme": str(PROGRAMME)}


# ---- CSV: one table per view ------------------------------------------------------------------------------------------------

def test_the_student_csv_has_co_pct_po_pct_and_the_0_to_3_level_for_each_student():
    db, _, _ = world()
    response = export(db, "student", course=scope_of(db)["course"])
    assert response.media_type.startswith("text/csv") and 'filename="by-view-student-' in response.headers["content-disposition"]
    header, first, second = rows_of(response)
    assert header == ["Roll no", "Enrollment no", "Name", "Section", "Grade", "Result", "CO1 %", "CO2 %",
                      "PO1 %", "PO1 (0-3)", "PO2 %", "PO2 (0-3)"]
    assert first == ["1", "EN1", "Student EN1", "A", "A", "Passed", "80.0", "60.0", "75.0", "2.25", "80.0", "2.4"]
    assert second[2] == "Student EN2" and second[5] == "Failed" and second[3] == "Unassigned"


def test_the_section_course_program_batch_and_average_csvs_have_the_expected_shape():
    db, _, _ = world(courses=2)
    s = scope_of(db)
    section = rows_of(export(db, "section", course=s["course"]))
    assert section[0][:6] == ["Section", "Students", "Passed", "Failed", "Unknown", "Pass %"]
    assert {r[0] for r in section[1:]} == {"A", "Unassigned"}
    course = rows_of(export(db, "course", course=s["course"]))
    assert course[0][:4] == ["Type", "Code", "All students %", "Students"]
    assert [r[:2] for r in course[1:]] == [["CO", "CO1"], ["CO", "CO2"], ["PO", "PO1"], ["PO", "PO2"]]
    program = rows_of(export(db, "program", programme=s["programme"]))
    assert program[0][:7] == ["Roll no", "Enrollment no", "Name", "Courses", "Failed courses", "Completed", "Completion basis"]
    assert program[1][2] == "Student EN1" and program[1][5] == "Yes" and program[2][5] == "No"
    batch = rows_of(export(db, "batch", programme=s["programme"]))
    assert batch[0][:6] == ["Batch", "Start year", "End year", "Students", "Completed", "Completion %"] and batch[1][0] == "CSE 2023"
    average = rows_of(export(db, "average", programme=s["programme"]))
    assert average[0][:8] == ["Course", "Code", "Credits", "Students", "Passed", "Failed", "Unknown", "Pass %"]
    assert [r[0] for r in average[1:]] == ["Maths", "Physics", "PROGRAM (completed students)"]


def test_a_missing_value_is_blank_in_the_csv_never_zero():
    db, subjects, _ = world(with_answers=False)
    rows = rows_of(export(db, "course", course=str(subjects[0]["_id"])))
    assert len(rows) == 1                                                  # header only: no data, no invented rows


def test_a_name_that_looks_like_a_formula_cannot_run_in_a_spreadsheet():
    db, _, people = world()
    db.c["studentDetails"].docs[0]["name"] = '=HYPERLINK("http://evil","x")'
    db.c["studentDetails"].docs[1]["name"] = "+1+1"
    rows = rows_of(export(db, "student", course=scope_of(db)["course"]))
    assert rows[1][2].startswith("'=HYPERLINK") and rows[2][2] == "'+1+1"
    assert ex._safe(5) == 5 and ex._safe(None) == "" and ex._safe("Asha") == "Asha"           # numbers and plain text untouched


# ---- PDF ---------------------------------------------------------------------------------------------------------------------

def test_the_pdf_is_rendered_with_page_numbers_and_returned_as_a_download(renderer):
    db, _, _ = world()
    response = export(db, "course", "pdf", course=scope_of(db)["course"])
    assert response.body == FAKE_PDF and response.media_type == "application/pdf"
    assert 'filename="by-view-course-' in response.headers["content-disposition"]
    assert renderer["footer"] and "pageNumber" in renderer["footer"]


def test_the_pdf_has_institute_title_scope_stamp_summary_chart_tables_and_the_rules(renderer):
    db, _, _ = world()
    db.c["instituteDetails"].docs[0]["institute_name"] = "Demo University"
    export(db, "course", "pdf", course=scope_of(db)["course"])
    html = renderer["html"]
    for text in ("Demo University", "Course-wise CO and PO Attainment", "Scope: Maths (MA)", "Generated", "UTC by",
                 "Pass %", "50", "<svg", "PO % across all students", "All students %", "Passed only %",
                 "How this report is worked out", "Cohort level", "No student is named"):
        assert text in html, text


def test_a_pdf_that_names_students_says_so_and_one_that_does_not_says_that(renderer):
    db, _, _ = world()
    s = scope_of(db)
    export(db, "student", "pdf", course=s["course"])
    assert "names students" in renderer["html"] and "Student EN1" in renderer["html"] and "No student is named" not in renderer["html"]
    export(db, "program", "pdf", programme=s["programme"])
    assert "names students" in renderer["html"]
    export(db, "section", "pdf", course=s["course"])
    assert "No student is named" in renderer["html"]


def test_the_pdf_shows_po_pct_only_while_the_csv_adds_the_0_to_3_level(renderer):
    db, _, _ = world()
    export(db, "student", "pdf", course=scope_of(db)["course"])
    assert "PO1 %" in renderer["html"] and "(0-3)" not in renderer["html"]


def test_data_in_the_pdf_is_html_escaped(renderer):
    db, _, _ = world()
    db.c["studentDetails"].docs[0]["name"] = "<script>alert(1)</script>"
    export(db, "student", "pdf", course=scope_of(db)["course"])
    assert "<script>alert(1)</script>" not in renderer["html"] and "&lt;script&gt;" in renderer["html"]


def test_a_missing_number_is_a_dash_in_the_pdf(renderer):
    db, _, _ = world()
    db.c["answerDetails"].docs = [d for d in db.c["answerDetails"].docs if d["student_id"] == "EN1"]
    db.c["academic_transcripts"].docs.clear()
    export(db, "student", "pdf", course=scope_of(db)["course"])
    html = renderer["html"]
    assert '>-</td>' in html and ">Unknown</td>" in html                   # no grade: a dash and "Unknown", not "0" or "Failed"


def test_notes_warn_about_unmatched_answer_sheets_and_courses_that_could_not_be_worked_out(renderer):
    db, _, _ = world(courses=2)
    db.c["answerDetails"].docs.append({**db.c["answerDetails"].docs[0], "_id": __import__("bson").ObjectId(), "student_id": "GHOST"})
    db.c["answerDetails"].docs = [d for d in db.c["answerDetails"].docs if d["exam_id"] != db.c["newsavedDocs"].docs[1]["_id"]]
    export(db, "average", "pdf", programme=scope_of(db)["programme"])
    html = renderer["html"]
    assert "Please note" in html and "could not be matched" in html and "Physics: no answer sheets yet" in html


def test_a_pdf_with_too_many_rows_is_refused_with_a_hint_but_the_csv_is_not(renderer, monkeypatch):
    db, _, _ = world()
    monkeypatch.setattr(ex, "PDF_ROW_LIMIT", 1)
    with pytest.raises(HTTPException) as error:
        export(db, "student", "pdf", course=scope_of(db)["course"])
    assert error.value.status_code == 400 and "CSV" in error.value.detail
    assert len(rows_of(export(db, "student", "csv", course=scope_of(db)["course"]))) == 3


def test_if_the_renderer_fails_the_caller_gets_a_clear_503(monkeypatch):
    db, _, _ = world()

    def broken(html, footer=None):
        raise RuntimeError("no chromium")
    monkeypatch.setattr(reports_overview, "render_html_to_pdf", broken)
    with pytest.raises(HTTPException) as error:
        export(db, "course", "pdf", course=scope_of(db)["course"])
    assert error.value.status_code == 503


def test_a_real_pdf_renders_where_chromium_is_installed():
    db, _, _ = world()
    try:
        response = export(db, "student", "pdf", course=scope_of(db)["course"])
    except HTTPException as exc:
        if exc.status_code == 503:
            pytest.skip("Chromium is not installed here")
        raise
    assert response.body.startswith(b"%PDF")


# ---- access, log, limits -----------------------------------------------------------------------------------------------------

def test_every_export_is_written_to_the_access_log_as_an_export():
    db, _, _ = world()
    s = scope_of(db)
    export(db, "student", "csv", course=s["course"])
    export(db, "program", "csv", programme=s["programme"])
    log = db.c["reportAccessLog"].docs
    assert [(e["action"], e["report"], e["rows"]) for e in log] == [("export", "by-view-student-csv", 2), ("export", "by-view-program-csv", 2)]
    assert all(e["institute_id"] == INSTITUTE and e["user_id"] == ADMIN_USER for e in log)


def test_if_the_log_cannot_be_written_nothing_is_exported():
    db, _, _ = world()

    async def broken(doc):
        raise RuntimeError("down")
    db.c["reportAccessLog"] = type("Down", (), {"insert_one": staticmethod(broken)})()
    with pytest.raises(HTTPException) as error:
        export(db, "student", "csv", course=scope_of(db)["course"])
    assert error.value.status_code == 503


@pytest.mark.parametrize("role", [1, 3, 4, 5, 6, 7, None])
def test_only_an_institute_admin_may_export(role):
    db, _, _ = world()
    with pytest.raises(HTTPException) as error:
        call(router.export_view, view="course", format="csv", course=scope_of(db)["course"], section=None, programme=None,
             batch=None, semester=None, identity={"role": role, "user_id": str(ADMIN_USER)}, db=db)
    assert error.value.status_code == 403


def test_an_unknown_view_is_not_found_and_a_school_is_refused():
    db, _, _ = world()
    with pytest.raises(HTTPException) as error:
        export(db, "nonsense")
    assert error.value.status_code == 404
    db.c["instituteDetails"].docs[0]["institute_type"] = "school"
    with pytest.raises(HTTPException) as error:
        export(db, "course", course=scope_of(db)["course"])
    assert error.value.status_code == 403


def test_an_export_asks_for_the_same_scope_as_its_view_and_missing_scope_is_refused():
    db, _, _ = world()
    with pytest.raises(HTTPException) as error:
        export(db, "student")                                              # no course
    assert error.value.status_code == 400
    with pytest.raises(HTTPException) as error:
        export(db, "program")                                              # no programme
    assert error.value.status_code == 400


def test_the_csv_and_the_json_view_agree():
    db, _, _ = world()
    cid = scope_of(db)["course"]
    json_students = call(router.student_wise, course=cid, section=None, db=db)["students"]
    csv_rows = rows_of(export(db, "student", course=cid))[1:]
    assert [r[2] for r in csv_rows] == [s["name"] for s in json_students]
    assert [float(r[8]) for r in csv_rows] == [s["po"]["PO1"]["percent"] for s in json_students]


def test_exporting_writes_no_data():
    db, _, _ = world()
    s = scope_of(db)
    export(db, "student", "csv", course=s["course"])
    export(db, "average", "csv", programme=s["programme"])
    assert all(col.updates == 0 for name, col in db.c.items() if name != "reportAccessLog")
