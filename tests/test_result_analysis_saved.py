"""Result Analysis keeps a saved copy and reuses it until the results behind it change. A fake database and a fake
store answer; no real database, no network, no AI."""
import asyncio

import pytest
from fastapi import HTTPException

from app.services import reports_overview as ro
from app.services import reports_result_analysis as rra
from tests.test_reports_overview import BATCH, INSTITUTE, database, record
from tests.reports_fixtures import small_thresholds  # noqa: F401  (autouse: tiny test worlds stay visible)


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def store(monkeypatch):
    """An in-memory stand-in for report_store and the institute's source revision."""
    state = {"revision": 3, "copies": {}, "heads": {}, "builds": 0, "fail_save": False}

    async def revision(db, institute):
        return state["revision"]

    async def latest_id(db, institute, key, kind):
        return state["heads"].get((str(institute), key, kind))

    async def load(db, institute, report_id, key, kind):
        copy = state["copies"].get(report_id)
        if not copy or copy["_key"] != (str(institute), key, kind):
            raise HTTPException(404, "Report snapshot not found")
        return {k: v for k, v in copy.items() if k != "_key"}

    async def reserve(db, institute, key, scope, kind):
        if state["fail_save"]:
            raise RuntimeError("the database went away")
        return 1

    async def publish(db, institute, key, generation, report, commit=None, source_revision=None, report_type=None):
        report_id = f"{len(state['copies']) + 1:032x}"
        saved = {**report, "report_id": report_id, "snapshot": {"source_revision": source_revision}}
        state["copies"][report_id] = {**saved, "_key": (str(institute), key, report_type)}
        state["heads"][(str(institute), key, report_type)] = report_id
        return saved

    real_build = rra.build_result_analysis

    async def build(*args, **kwargs):
        state["builds"] += 1
        return await real_build(*args, **kwargs)

    monkeypatch.setattr(rra.report_outbox, "revision", revision)
    monkeypatch.setattr(rra.report_store, "latest_id", latest_id)
    monkeypatch.setattr(rra.report_store, "load", load)
    monkeypatch.setattr(rra.report_store, "reserve", reserve)
    monkeypatch.setattr(rra.report_store, "publish", publish)
    monkeypatch.setattr(rra, "build_result_analysis", build)
    return state


def sample():
    return database([record("S1", 1, ("A", "B")), record("S2", 1, ("U", "A"))])


def test_the_second_open_reuses_the_saved_copy_while_results_are_unchanged(store):
    db = sample()
    first = run(rra.read(db, INSTITUTE))
    second = run(rra.read(db, INSTITUTE))
    assert store["builds"] == 1 and first["report_id"] == second["report_id"]
    assert second["summary"]["appeared"] == 2 and second["calculation"] == rra.RULES


def test_a_change_in_the_results_makes_it_work_the_report_out_again(store):
    db = sample()
    first = run(rra.read(db, INSTITUTE))
    store["revision"] += 1
    second = run(rra.read(db, INSTITUTE))
    assert store["builds"] == 2 and first["report_id"] != second["report_id"]


def test_a_copy_from_older_rules_is_worked_out_again(store):
    db = sample()
    first = run(rra.read(db, INSTITUTE))
    store["copies"][first["report_id"]]["calculation"] = "result-analysis-v1"
    run(rra.read(db, INSTITUTE))
    assert store["builds"] == 2


def test_each_scope_has_its_own_copy(store):
    db = sample()
    run(rra.read(db, INSTITUTE))
    run(rra.read(db, INSTITUTE, batch=str(BATCH)))
    run(rra.read(db, INSTITUTE, semester=1))
    assert store["builds"] == 3


def test_a_download_with_the_pages_report_id_gets_that_exact_copy_even_after_results_change(store):
    db = sample()
    page = run(rra.read(db, INSTITUTE))
    store["revision"] += 1
    download = run(rra.read(db, INSTITUTE, report_id=page["report_id"]))
    assert download["report_id"] == page["report_id"] and store["builds"] == 1


def test_an_unknown_or_malformed_report_id_falls_back_to_the_current_report(store):
    db = sample()
    out = run(rra.read(db, INSTITUTE, report_id="f" * 32))
    assert out["summary"]["appeared"] == 2
    out = run(rra.read(db, INSTITUTE, report_id="not-an-id"))
    assert out["summary"]["appeared"] == 2


def test_another_scopes_report_id_is_never_returned(store):
    db = sample()
    whole = run(rra.read(db, INSTITUTE))
    one_batch = run(rra.read(db, INSTITUTE, batch=str(BATCH), report_id=whole["report_id"]))
    assert one_batch["report_id"] != whole["report_id"] and one_batch["scope"]["batch"] == str(BATCH)


def test_if_saving_fails_the_page_still_gets_its_numbers(store):
    store["fail_save"] = True
    out = run(rra.read(sample(), INSTITUTE))
    assert out["summary"]["appeared"] == 2 and "report_id" not in out


def test_a_school_is_refused_even_when_a_copy_exists(store):
    db = sample()
    run(rra.read(db, INSTITUTE))
    db.c["instituteDetails"].docs[0]["institute_type"] = "school"
    with pytest.raises(HTTPException) as error:
        run(rra.read(db, INSTITUTE))
    assert error.value.status_code == 403


def test_bad_ids_are_refused_before_anything_is_read(store):
    with pytest.raises(HTTPException) as error:
        run(rra.read(sample(), INSTITUTE, batch="nope"))
    assert error.value.status_code == 400 and store["builds"] == 0


# ---- the faster first calculation ----------------------------------------------------------------------------------------

class Spy:
    """Wraps the fake database and remembers every find, so the test can see what was asked for."""
    def __init__(self, db):
        self.db, self.finds = db, []

    def __getitem__(self, name):
        collection, finds = self.db[name], self.finds

        class Watched:
            def find(self, query=None, projection=None, session=None):
                finds.append((name, query, projection))
                return collection.find(query, projection)

            def __getattr__(self, attr):
                return getattr(collection, attr)
        return Watched()


def test_result_analysis_reads_no_courses_exams_or_answer_sheets_and_only_the_fields_it_needs():
    spy = Spy(sample())
    run(rra.build_result_analysis(spy, INSTITUTE, batch=str(BATCH)))
    names = [name for name, _, _ in spy.finds]
    assert "subjectDetails" not in names and "newsavedDocs" not in names and "answerDetails" not in names
    _, query, projection = next(f for f in spy.finds if f[0] == "academic_transcripts")
    assert query["batch_id"] == {"$in": [BATCH]}
    assert "subjects.grade" in projection and "subjects" not in projection and "demo_seed" not in projection


def test_other_reports_still_get_the_full_scope():
    ctx = run(ro.load_scope(sample(), INSTITUTE))
    assert len(ctx["records"]) == 2 and ctx["subjects"] == [] and ctx["semester"] == 1


def test_the_report_is_the_same_as_with_the_old_full_read(monkeypatch):
    db = database([record("S1", 1, ("A", "B")), record("S2", 1, ("U", "A")), record("S1", 2, ("A",)),
                   record("S3", 2, ("U", "U"), cgpa=4.1)])
    light = run(rra.build_result_analysis(db, INSTITUTE))
    real = ro.load_scope

    async def full(db, institute, programme=None, batch=None, semester=None, **ignored):
        return await real(db, institute, programme, batch, semester)
    monkeypatch.setattr(rra, "load_scope", full)
    heavy = run(rra.build_result_analysis(db, INSTITUTE))
    for key in ("scope", "summary", "subjects", "grades", "programmes", "heatmap", "marks_distribution",
                "cgpa_distribution", "findings", "as_of"):
        assert light[key] == heavy[key]
