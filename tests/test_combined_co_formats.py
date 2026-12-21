"""CO target vs achievement (/combinedCO) reads CO marks in every stored shape and leaves out deleted records."""
import asyncio

from bson import ObjectId

from app.api.routers import exams as router
from tests.test_bulk_update_apply import Db

SUBJECT, EXAM, OLD_EXAM = ObjectId(), ObjectId(), ObjectId()


def run(coro):
    return asyncio.run(coro)


def sheet(questions, **extra):
    return {'_id': ObjectId(), 'exam_id': EXAM, 'student_name': 'Student 01', 'filename': 'DS23001.pdf',
            'questionwise_marking': questions, **extra}


def database(answers, exams=None):
    return Db(newsavedDocs=exams or [{'_id': EXAM, 'subject_id': SUBJECT, 'folder_name': 'CT-1', 'weightage': 2}],
              answerDetails=answers)


def call(db, monkeypatch):
    async def access(identity, db_, subject_id):
        return {'_id': SUBJECT}
    monkeypatch.setattr(router, 'require_subject_report_access', access)
    return run(router.get_combinedco_using_subjectid(str(SUBJECT), identity={}, db=db))


def cos(result):
    return [c for e in result['exams'] for s in e['students'] for q in s['questions'] for c in q['cos']]


def test_ai_marking_shape_still_works(monkeypatch):
    out = call(database([sheet([{'question_no': 1, 'cos': [{'co_code': 'CO1', 'final_co_marks': 4.5, 'ai_marks': 3,
                                                              'max_marks': 6}]}])]), monkeypatch)
    assert cos(out) == [{'co_code': 'CO1', 'obtained_marks': 4.5, 'max_marks': 6.0}]


def test_ai_marks_are_used_when_no_final_mark(monkeypatch):
    out = call(database([sheet([{'question_no': 1, 'cos': [{'co_code': 'CO1', 'final_co_marks': None, 'ai_marks': 3,
                                                              'max_marks': 6}]}])]), monkeypatch)
    assert cos(out)[0]['obtained_marks'] == 3.0


def test_marks_entered_by_hand_or_imported_are_read(monkeypatch):
    out = call(database([sheet([{'question_no': 1, 'co_marks': [{'co_code': 'CO2', 'obtained_marks': 5.25,
                                                                   'max_marks': 6}]},
                                {'question_no': 2, 'co_marks': [{'co_code': 'CO3', 'obtainedMarks': '2', 'maxMarks': 4}]}])]),
               monkeypatch)
    assert cos(out) == [{'co_code': 'CO2', 'obtained_marks': 5.25, 'max_marks': 6.0},
                        {'co_code': 'CO3', 'obtained_marks': 2.0, 'max_marks': 4.0}]


def test_deleted_sheets_and_exams_are_left_out(monkeypatch):
    live = sheet([{'question_no': 1, 'co_marks': [{'co_code': 'CO1', 'obtained_marks': 1, 'max_marks': 2}]}])
    gone = sheet([{'question_no': 1, 'co_marks': [{'co_code': 'CO1', 'obtained_marks': 2, 'max_marks': 2}]}], is_deleted=True)
    old = {**sheet([{'question_no': 1, 'co_marks': [{'co_code': 'CO1', 'obtained_marks': 2, 'max_marks': 2}]}]), 'exam_id': OLD_EXAM}
    exams = [{'_id': EXAM, 'subject_id': SUBJECT, 'folder_name': 'CT-1', 'weightage': 2},
             {'_id': OLD_EXAM, 'subject_id': SUBJECT, 'folder_name': 'Old', 'weightage': 2, 'deleted': True}]
    out = call(database([live, gone, old], exams), monkeypatch)
    assert [e['folder_name'] for e in out['exams']] == ['CT-1'] and len(out['exams'][0]['students']) == 1


def test_the_response_shape_the_page_reads_is_unchanged(monkeypatch):
    out = call(database([sheet([{'question_no': 1, 'co_marks': [{'co_code': 'CO1', 'obtained_marks': 1, 'max_marks': 2}]}])]),
               monkeypatch)
    exam = out['exams'][0]
    assert set(exam) == {'exam_id', 'folder_name', 'weightage', 'students', 'is_course_exit_summary'}
    assert set(exam['students'][0]) == {'answer_id', 'student_name', 'filename', 'questions'}
    assert set(exam['students'][0]['questions'][0]) == {'question_no', 'cos'}
