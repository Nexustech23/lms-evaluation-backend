"""OBE By View, step 1: the optional schema fields, the Direct / Indirect weights and the settings routes. A fake database
answers; no real database, no network. Things that must hold: every new field is optional so old documents stay valid, bad
values are refused, the weights default to 100 / 0, a programme override beats the institute, a course with no Indirect
result is 100% Direct, and an admin can only touch their own institute's programmes."""
import asyncio

import pytest
from bson import ObjectId
from fastapi import HTTPException

from app.api.routers import reports_by_view as router
from app.models import obe_fields
from app.models.batch import create_batch_document, serialize_batch, update_batch_document
from app.models.student import serialize_student, update_student_document
from app.models.student_subject_relation import create_student_subject_relation_document, serialize_student_subject_relation
from app.models.subject import create_subject_document, serialize_subject, update_subject_document
from app.services import obe_settings as settings
from tests.test_reports_overview import ADMIN_USER, INSTITUTE, OTHER_INSTITUTE, PROGRAMME, database

ADMIN = {"role": 2, "user_id": str(ADMIN_USER)}
FOREIGN_PROGRAMME = ObjectId()


def run(coro):
    return asyncio.run(coro)


# ---- field validators ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("value", [None, ""])
def test_a_blank_year_is_simply_not_set(value):
    assert obe_fields.optional_year(value, "start_year") is None


@pytest.mark.parametrize("value", ["abc", True, 1899, 2201])
def test_a_bad_year_is_refused(value):
    with pytest.raises(ValueError):
        obe_fields.optional_year(value, "start_year")


def test_a_year_may_arrive_as_text_and_the_end_cannot_precede_the_start():
    assert obe_fields.year_range("2022", 2026) == (2022, 2026)
    with pytest.raises(ValueError):
        obe_fields.year_range(2026, 2022)


def test_labels_are_trimmed_blank_is_none_and_length_is_capped():
    assert obe_fields.optional_label("  A ", "section") == "A"
    assert obe_fields.optional_label("   ", "section") is None
    assert obe_fields.optional_label(None, "section") is None
    for bad in (5, "x" * 41):
        with pytest.raises(ValueError):
            obe_fields.optional_label(bad, "section")


def test_a_flag_must_be_a_real_boolean_or_unset():
    assert obe_fields.optional_flag(None, "is_completed") is None
    assert obe_fields.optional_flag(False, "is_completed") is False
    with pytest.raises(ValueError):
        obe_fields.optional_flag("yes", "is_completed")


# ---- the models: new fields are optional, old documents still read ---------------------------------------------------------

def _batch_payload(**extra):
    return {"institute_id": str(INSTITUTE), "school_id": str(ObjectId()), "programme_id": str(PROGRAMME),
            "batch_name": "CSE 2022-26", "total_semesters": 8, "semesters": [{"semester_number": 1}], **extra}


def test_a_batch_stores_its_years_and_a_batch_without_them_is_still_valid():
    doc = create_batch_document(_batch_payload(start_year=2022, end_year="2026"))
    assert (doc["start_year"], doc["end_year"]) == (2022, 2026)
    plain = create_batch_document(_batch_payload())
    assert (plain["start_year"], plain["end_year"]) == (None, None)
    assert serialize_batch({"_id": ObjectId(), "batch_name": "old batch"})["start_year"] is None


def test_a_batch_with_backwards_years_is_refused_on_create_and_update():
    with pytest.raises(ValueError):
        create_batch_document(_batch_payload(start_year=2026, end_year=2022))
    with pytest.raises(ValueError):
        update_batch_document({"start_year": 2026, "end_year": 2022})


def test_updating_one_year_leaves_the_other_alone():
    update = update_batch_document({"end_year": 2026})["$set"]
    assert update["end_year"] == 2026 and "start_year" not in update


def _subject_payload(**extra):
    return {"institute_id": str(INSTITUTE), "school_id": str(ObjectId()), "programme_id": str(PROGRAMME),
            "subject_name": "Maths", **extra}


def test_a_subject_stores_its_course_type_and_an_old_subject_reads_as_none():
    assert create_subject_document(_subject_payload(course_type=" Core "), str(ADMIN_USER))["course_type"] == "Core"
    assert create_subject_document(_subject_payload(), str(ADMIN_USER))["course_type"] is None
    assert serialize_subject({"_id": ObjectId()})["course_type"] is None
    assert update_subject_document({"course_type": "Elective"}, str(ADMIN_USER))["$set"]["course_type"] == "Elective"
    with pytest.raises(ValueError):
        create_subject_document(_subject_payload(course_type="x" * 41), str(ADMIN_USER))


def _relation(**extra):
    ids = {k: str(ObjectId()) for k in ("student_id", "user_id", "institute_id", "school_id", "programme_id", "subject_id")}
    return create_student_subject_relation_document({**ids, "semester": 3, **extra})


def test_an_enrolment_may_carry_a_section_and_an_old_one_reads_as_none():
    assert _relation(section=" B ")["section"] == "B"
    assert _relation()["section"] is None
    assert serialize_student_subject_relation({"_id": ObjectId()})["section"] is None


def test_completion_is_unset_until_someone_sets_it():
    assert serialize_student({"_id": ObjectId()})["is_completed"] is None
    assert update_student_document({"is_completed": True})["$set"]["is_completed"] is True
    assert "is_completed" not in update_student_document({"name": "A"})["$set"]
    with pytest.raises(ValueError):
        update_student_document({"is_completed": "yes"})


# ---- the weights ---------------------------------------------------------------------------------------------------------

def test_with_nothing_stored_the_weights_are_all_direct():
    assert settings.resolve_weights({}) == {"direct_weight": 100.0, "indirect_weight": 0.0, "source": "default"}


def test_a_programme_override_beats_the_institute_which_beats_the_default():
    institute = {"attainment_settings": {"direct_weight": 80, "indirect_weight": 20}}
    programme = {"attainment_settings": {"direct_weight": 70, "indirect_weight": 30}}
    assert settings.resolve_weights(institute, programme)["indirect_weight"] == 30
    assert settings.resolve_weights(institute, {})["source"] == "institute"
    assert settings.resolve_weights({}, programme)["source"] == "programme"


def test_stored_weights_that_are_no_longer_valid_are_ignored_not_trusted():
    broken = {"attainment_settings": {"direct_weight": 90, "indirect_weight": 90}}
    assert settings.resolve_weights(broken)["source"] == "default"


@pytest.mark.parametrize("direct,indirect", [(90, 20), (-10, 110), (100, "0"), (True, 0), (None, 100)])
def test_weights_must_be_numbers_in_range_and_add_up_to_100(direct, indirect):
    with pytest.raises(ValueError):
        settings.validate_weights(direct, indirect)


def test_combine_blends_when_there_is_an_indirect_result_and_is_all_direct_when_there_is_not():
    weights = {"direct_weight": 80.0, "indirect_weight": 20.0}
    assert settings.combine(2.0, 3.0, weights) == 2.2
    assert settings.combine(2.0, None, weights) == 2.0          # not 2.0 x 0.8
    assert settings.combine(None, 3.0, weights) is None


# ---- the routes ----------------------------------------------------------------------------------------------------------

def get(db, programme=None, identity=ADMIN):
    return run(router.get_settings(programme=programme, identity=identity, db=db))


def put(db, direct, indirect, programme=None, identity=ADMIN):
    body = router.AttainmentSettings(direct_weight=direct, indirect_weight=indirect, programme=programme)
    return run(router.put_settings(body=body, identity=identity, db=db))


def test_saving_institute_weights_is_returned_and_applies_to_every_programme():
    db = database()
    out = put(db, 80, 20)
    assert out["institute"]["indirect_weight"] == 20 and out["programme"] is None
    assert get(db, str(PROGRAMME))["programme"]["source"] == "institute"


def test_a_programme_override_can_be_saved_and_reset():
    db = database()
    put(db, 80, 20)
    assert put(db, 60, 40, str(PROGRAMME))["programme"]["indirect_weight"] == 40
    assert get(db)["institute"]["indirect_weight"] == 20                       # the institute default is untouched
    out = run(router.reset_programme_settings(programme=str(PROGRAMME), identity=ADMIN, db=db))
    assert out["programme"]["source"] == "institute"


def test_invalid_weights_are_refused_and_nothing_is_saved():
    db = database()
    with pytest.raises(HTTPException) as error:
        put(db, 90, 20)
    assert error.value.status_code == 400
    assert "attainment_settings" not in db.c["instituteDetails"].docs[0]


def test_another_institutes_programme_is_not_found_and_a_bad_id_is_refused():
    db = database(programmeDetails=[{"_id": FOREIGN_PROGRAMME, "institute_id": OTHER_INSTITUTE, "programme_name": "X"}])
    with pytest.raises(HTTPException) as error:
        put(db, 80, 20, str(FOREIGN_PROGRAMME))
    assert error.value.status_code == 404
    assert "attainment_settings" not in db.c["programmeDetails"].docs[0]
    with pytest.raises(HTTPException) as error:
        get(db, "not-an-id")
    assert error.value.status_code == 400


@pytest.mark.parametrize("role", [1, 3, 4, 5, 6, 7, None])
def test_only_an_institute_admin_may_use_the_settings_routes(role):
    with pytest.raises(HTTPException) as error:
        get(database(), identity={"role": role, "user_id": str(ADMIN_USER)})
    assert error.value.status_code == 403
