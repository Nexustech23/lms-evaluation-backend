import pytest
from app.services.faculty_feedback_evidence import summarize

def row(**changes):return {'minimum':1,'maximum':5,'normalization':'linear_range','rating_counts':{'3':10,'4':30},**changes}
def test_known_mean_and_minimum_is_real_zero():
    assert summarize([row()])['score']==68.75
    assert summarize([row(rating_counts={'1':40})])['score']==0
def test_small_and_duplicate_evidence_is_not_a_publishable_average():
    assert summarize([row(rating_counts={'4':9})])=={'score':None,'responses':None,'state':'suppressed'}
    assert summarize([row(),row()])['state']=='needs_review'
@pytest.mark.parametrize('changes',[{'minimum':True},{'maximum':1},{'rating_counts':{'6':20}},{'rating_counts':{'4':True}},{'rating_counts':{'nan':20}},{'rating_counts':{'4':-1}},{'rating_counts':{'4':10,'4.0':10}}])
def test_invalid_histograms_are_explicit(changes):assert summarize([row(**changes)])['state']=='needs_review'

def test_owned_feedback_is_joined_by_exact_course_and_faculty_not_by_name():
    import asyncio
    from bson import ObjectId
    from tests.test_report_faculty_performance import fixture,I,F1,OTHER
    from app.services import report_faculty_performance as report
    db=fixture()
    subjects=list(db.database.subjectDetails.find({'institute_id':I,'subject_code':{'$in':['S0','S1','S6']}}))
    for subject in subjects:
        db.database.facultyTeachingFeedback.insert_one({'institute_id':I,'subject_id':subject['_id'],'faculty_id':F1,'period':'2026-27',**row()})
    db.database.facultyTeachingFeedback.insert_one({'institute_id':OTHER,'subject_id':subjects[0]['_id'],'faculty_id':F1,'period':'9999',**row(rating_counts={'1':40})})
    db.database.facultyTeachingFeedback.insert_one({'institute_id':I,'subject_id':subjects[0]['_id'],'faculty_id':ObjectId(),'period':'9999',**row(rating_counts={'1':40})})
    data=asyncio.run(report.build(db,I));teacher=next(f for f in data['faculty'] if f['id']==str(F1))
    assert teacher['feedback_score']==68.75 and teacher['feedback_responses']==120
    assert teacher['feedback_courses']==3 and teacher['feedback_state']=='available'
    assert data['feedback_state']=='partial'
