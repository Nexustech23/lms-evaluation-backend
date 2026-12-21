"""The seeded answer-sheet refresh: CO marks follow the student's semester mark, stay within each CO's maximum, add up to
the question and sheet totals, repeat exactly for the same seed, and never touch real sheets. No database, no network."""
from bson import ObjectId

from app.services import seeded_answers as sa

SUBJECT, EXAM = ObjectId(), ObjectId()
SUBJECTS = {SUBJECT: {'_id': SUBJECT, 'subject_code': 'DS301', 'semester': 3, 'batch_id': 'B1'}}
EXAMS = {EXAM: {'_id': EXAM, 'subject_id': SUBJECT, 'exam_type': 'CT1', 'weightage': 2.0, 'is_synthetic_demo': True}}


def sheet(student='DS21001', synthetic=True):
    questions = [{'question_no': n, 'max_marks': 6.0, 'final_marks': 5.7, 'flags': {},
                  'co_marks': [{'co_code': f'CO{n}', 'max_marks': 6.0, 'obtained_marks': 5.7}]} for n in range(1, 6)]
    return {'_id': ObjectId(), 'exam_id': EXAM, 'student_id': student, 'filename': f'DEMO-{student}', 'questionwise_marking': questions,
            'total_final_marks': 28.5, 'total_ai_marks': 28.5, 'is_synthetic_demo': synthetic,
            'demo_seed': {'seed_id': 'old', 'synthetic': synthetic}}


def tables(marks):
    student = {'_id': 'S', 'enrollment_no': 'DS21001'}
    return sa.bases([{'student_id': 'S', 'semester_no': 3, 'subjects': [{'subject_code': 'DS301', 'marks': marks}]}],
                    [student])


def test_marks_stay_within_maximum_and_add_up():
    answer = sheet()
    changes, _ = sa.plan([answer], EXAMS, SUBJECTS, tables(70))
    new = changes[answer['_id']]
    total = 0
    for q in new['questionwise_marking']:
        co = q['co_marks'][0]
        assert 0 <= co['obtained_marks'] <= co['max_marks'] == 6.0
        assert q['final_marks'] == round(co['obtained_marks'], 2) and q['max_marks'] == 6.0 and q['flags'] == {}
        total += q['final_marks']
    assert new['total_final_marks'] == new['total_ai_marks'] == round(total, 2)
    assert new['demo_seed']['refreshed_by'] == sa.SEED and new['demo_seed']['synthetic'] is True


def test_a_stronger_student_scores_higher_on_average():
    answers = [sheet() for _ in range(40)]
    strong = sa.plan(answers, EXAMS, SUBJECTS, tables(88))[0]
    weak = sa.plan(answers, EXAMS, SUBJECTS, tables(45))[0]
    mean = lambda c: sum(v['total_final_marks'] for v in c.values()) / len(c)
    assert mean(strong) > mean(weak) + 5


def test_the_same_seed_gives_the_same_marks():
    answers = [sheet() for _ in range(5)]
    assert sa.plan(answers, EXAMS, SUBJECTS, tables(70)) == sa.plan(answers, EXAMS, SUBJECTS, tables(70))


def test_real_sheets_are_never_changed():
    answer = sheet(synthetic=False)
    answer.pop('is_synthetic_demo')
    changes, skipped = sa.plan([answer], EXAMS, SUBJECTS, tables(70))
    assert not changes and skipped == {'not synthetic': 1}


def test_results_stored_under_the_enrollment_number_are_matched_too():
    by_code, _, _ = sa.bases([{'student_id': 'DS23001', 'semester_no': 1,
                               'subjects': [{'subject_code': 'DS101', 'marks': 61.5}]}], [])
    assert by_code[('DS23001', 'DS101')] == 61.5


def test_a_sheet_without_a_semester_result_gets_a_typical_mark_of_its_own():
    answer = sheet(student='Student_11_Answer_Sheet')
    changes, skipped = sa.plan([answer], EXAMS, SUBJECTS, tables(70))
    assert answer['_id'] in changes and skipped == {'typical mark (no semester result)': 1}


def test_falls_back_to_the_semester_then_the_student_average():
    t = sa.bases([{'student_id': 'S', 'semester_no': 3, 'subjects': [{'subject_code': 'X', 'marks': 50},
                                                                     {'subject_code': 'Y', 'marks': 70}]}],
                 [{'_id': 'S', 'enrollment_no': 'E1'}])
    assert sa.base_for(t, 'E1', 'DS301', 3) == 60 and sa.base_for(t, 'E1', 'DS301', 5) == 60
    assert sa.base_for(t, 'E2', 'DS301', 3) is None
