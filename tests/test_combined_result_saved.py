"""Combined semester result: the saved, up-to-date transcripts are shown (with each student's own CGPA); otherwise the
results are calculated from the answer sheets, without deleted records and without reading question marks. No network."""
import asyncio

import pytest
from bson import ObjectId

from app.api.routers import subject_results as sr
from tests.test_bulk_update_apply import Db

I, B, STUDENT, SUBJECT, EXAM = ObjectId(), ObjectId(), ObjectId(), ObjectId(), ObjectId()


def run(coro):
    return asyncio.run(coro)


def transcript(sid=STUDENT, **extra):
    return {'_id': ObjectId(), 'institute_id': I, 'batch_id': B, 'semester_no': 3, 'student_id': sid, 'overall_total': 150.0,
            'total_credits': 8, 'total_credit_points': 60, 'sgpa': 7.5, 'tgpa': 7.5, 'cgpa': 7.9,
            'subjects': [{'subject': 'Maths', 'marks': 82.14, 'grade': 'A'}, {'subject': 'Physics', 'marks': 67.86, 'grade': 'B'}],
            **extra}


def sheet(sid='DS21001', marks=80, **extra):
    return {'_id': ObjectId(), 'exam_id': EXAM, 'filename': f'{sid}.pdf', 'student_id': sid, 'total_final_marks': marks,
            'total_max_marks': 100, 'evaluation_status': 'evaluated', 'questionwise_marking': [{'question_no': 1, 'flags': {},
            'cos': [{'co_code': 'CO1', 'final_co_marks': marks, 'max_marks': 100}]}], **extra}


def world(transcripts=(), sheets=(), exams=None):
    return Db(relativeGradings=[{'_id': ObjectId(), 'university_id': I}],
              studentDetails=[{'_id': STUDENT, 'institute_id': I, 'batch_id': B, 'enrollment_no': 'DS21001'}],
              academic_transcripts=list(transcripts), importedMarks=[],
              subjectDetails=[{'_id': SUBJECT, 'institute_id': I, 'batch_id': B, 'semester': 3, 'subject_name': 'Maths',
                               'credits': 4, 'is_deleted': False}],
              newsavedDocs=exams or [{'_id': EXAM, 'subject_id': SUBJECT, 'weightage': 100, 'exam_type': 'ESE'}],
              answerDetails=list(sheets))


@pytest.fixture(autouse=True)
def grading(monkeypatch):
    async def college(db, institute):
        return None

    def relative(rows, config, max_marks=100):
        for row in rows:
            row['grade'] = 'A+'
        return rows
    monkeypatch.setattr(sr, 'config_if_school', college)
    monkeypatch.setattr(sr, 'build_grading_config', lambda doc: {})
    monkeypatch.setattr(sr, 'assign_relative_grades', relative)


def combined(db):
    return run(sr._get_combined_results(db, I, str(B), '3'))


def test_saved_transcripts_are_shown_with_their_own_grades_and_the_real_cgpa():
    body, code = combined(world([transcript()], [sheet(marks=10)]))
    row = body['data'][0]
    assert code == 200 and body['source'] == 'transcript' and row['result_source'] == 'transcript'
    assert row['student_id'] == 'DS21001' and row['rank'] == 1
    assert row['tgpa'] == 7.5 and row['cgpa'] == 7.9                         # cumulative, not a copy of the semester GPA
    assert row['subject_scores']['Maths'] == {'marks': 82.14, 'grade': 'A'}  # the semester result's own grade
    assert 'grade' not in row


def test_transcripts_stored_under_the_enrollment_number_are_matched():
    body, _ = combined(world([transcript('DS21001')]))
    assert body['data'][0]['student_id'] == 'DS21001'


@pytest.mark.parametrize('flag', ['is_stale', 'results_stale', 'cgpa_stale'])
def test_out_of_date_transcripts_are_not_shown(flag):
    body, code = combined(world([transcript(**{flag: True})], [sheet(marks=80)]))
    assert code == 200 and 'source' not in body and body['data'][0]['overall_total'] == 80


def test_a_student_without_a_saved_result_is_never_left_out_silently():
    db = world([transcript(ObjectId())], [sheet(marks=80)])                  # transcript belongs to nobody in the batch
    body, _ = combined(db)
    assert body['data'][0]['student_id'] == 'DS21001' and 'source' not in body


def test_deleted_exams_and_sheets_do_not_count():
    old = ObjectId()
    exams = [{'_id': EXAM, 'subject_id': SUBJECT, 'weightage': 100, 'exam_type': 'ESE'},
             {'_id': old, 'subject_id': SUBJECT, 'weightage': 100, 'exam_type': 'ESE', 'is_deleted': True}]
    db = world(sheets=[sheet(marks=80), sheet('Student_7', 95, is_deleted=True), {**sheet(marks=10), 'exam_id': old}], exams=exams)
    result, code = run(sr._get_subject_results(db, str(SUBJECT), I))
    assert code == 200 and result['total_exams'] == 1
    assert [s['student_id'] for s in result['students']] == ['DS21001'] and result['students'][0]['composite_percentage'] == 80


def test_totals_only_mode_gives_the_same_marks_without_co_detail():
    db = world(sheets=[sheet(marks=72)])
    full, _ = run(sr._get_subject_results(db, str(SUBJECT), I))
    light, _ = run(sr._get_subject_results(db, str(SUBJECT), I, with_co=False))
    assert full['students'][0]['co_summary'] and not light['students'][0]['co_summary']
    for key in ('composite_percentage', 'is_partial', 'results'):
        assert full['students'][0].get(key) == light['students'][0].get(key)


def test_pending_marks_name_the_course_that_is_waiting():
    body, code = combined(world(sheets=[sheet(marks=None)]))
    assert code == 409 and 'Maths' in body['error']
