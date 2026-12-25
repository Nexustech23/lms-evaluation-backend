"""Offline coverage from faculty rubrics, never student answers or AI suggestions."""
import asyncio,io,json
from copy import deepcopy
from unittest.mock import AsyncMock
from bson import ObjectId
from fastapi import HTTPException,FastAPI
from httpx import AsyncClient,ASGITransport
from openpyxl import load_workbook
import pytest
from app.services import report_assessment_coverage as report,report_outbox
from app.services.rubric_commit import commit_rubric
from app.api.routers import reports_consolidated_co as router
from app.api.deps import get_current_identity
from app.db.mongodb import get_database
from tests.test_report_co_register import world,I,P,D,B,OTHER

def run(task):return asyncio.run(task)

def question(label,allocations,maximum=10,**extra):
    return {'question_label':label,'question_id':label,'section':'Section A','maxMarks':maximum,
        'cos':[{'co_code':code,'marks':marks} for code,marks in allocations.items()],**extra}

def fixture():
    db=world(0);sid,exam_id,uid,faculty=[ObjectId() for _ in range(4)]
    subject={'_id':sid,'institute_id':I,'programme_id':P,'department_id':D,'batch_id':B,'semester':1,
        'subject_name':'Physics','subject_code':'PHY101','faculty_id':faculty,
        'co':[{'co_code':f'CO{i}','description':f'Outcome {i}'} for i in (1,2,3)]}
    db.database.subjectDetails.insert_one(subject)
    db.database.users.insert_one({'_id':uid,'role':2})
    db.database.instituteDetails.update_one({'_id':I},{'$set':{'user_id':uid}})
    exam={'_id':exam_id,'institute_id':I,'subject_id':sid,'faculty_id':faculty,'folder_name':'Mid semester',
        'exam_type':'Mid-Term','covered_cos':['CO1','CO2','CO3'],'weightage':40,
        'question_paper':{'version':'paper-v1','no_of_questions':2}}
    db.database.newsavedDocs.insert_one(exam)
    rubric={'exam_id':exam_id,'faculty_id':faculty,'paper_version':'paper-v1','totalMarks':15,
        'questionEvaluationDetails':[question('1(i)',{'CO1':4,'CO2':6}),question('8(a)',{'CO2':5},5)],'choiceGroups':[]}
    db.database.evaluationDetails.insert_one(rubric)
    return db,str(sid),exam,rubric,{'user_id':str(uid),'role':2}

def read(db,sid,**kw):return run(report.read(db,I,sid,**kw))

def test_report_works_without_answers_and_preserves_printed_labels():
    db,sid,*_=fixture()
    original=db.__class__.__getitem__
    class NoStudentReads(db.__class__):
        def __getitem__(self,name):
            assert name not in ('answerDetails','studentDetails','users','rubricSuggestions','StudentSubjectRelationModel')
            return original(self,name)
    db.__class__=NoStudentReads
    data=read(db,sid)
    assert data['summary']['covered']==2 and data['summary']['complete_assessments']==1
    assert data['summary']['coverage_percent']==66.67 and not data['summary']['provisional']
    assert [(c['questions'],c['marks']) for c in data['cos']]==[(1,4),(2,11),(0,0)]
    assert data['cos'][2]['status']=='uncovered'
    assert [q['label'] for q in data['assessments'][0]['questions']]==['1(i)','8(a)']
    assert data['course']['batch']=='2026–2030'

def test_declared_cos_and_unsaved_assessments_are_not_question_evidence():
    db,sid,exam,*_=fixture()
    db.database.newsavedDocs.insert_one({**exam,'_id':ObjectId(),'folder_name':'Unevaluated final'})
    data=read(db,sid)
    assert data['summary']['assessments']==2 and data['summary']['complete_assessments']==1
    assert data['summary']['provisional'] and data['cos'][2]['status']=='not_found'
    assert data['cos'][2]['questions']==0

def test_no_rubrics_or_no_assessments_are_unknown_coverage_not_zero_percent():
    db,sid,*_=fixture();db.database.evaluationDetails.delete_many({})
    data=read(db,sid);assert data['summary']['coverage_percent'] is None
    assert data['summary']['provisional'] and all(c['status']=='not_found' for c in data['cos'])
    db.database.newsavedDocs.delete_many({});db.database.report_source_revisions.update_one({'_id':str(I)},{'$inc':{'revision':1}})
    data=read(db,sid);assert data['summary']['coverage_percent'] is None and not data['assessments']

@pytest.mark.parametrize('value',[None,True,-1,'4',float('inf'),float('nan')])
def test_invalid_allocations_never_receive_question_coverage(value):
    db,sid,exam,rubric,*_=fixture();rubric['questionEvaluationDetails'][0]['cos'][0]['marks']=value
    a=report.assessment(exam,[rubric],{'CO1','CO2','CO3'})
    assert not a['questions'][0]['allocations'] and a['questions'][0]['issues']

@pytest.mark.parametrize('cause',['sum','unknown_co','duplicate_co','duplicate_question_id','count','choices','ownership'])
def test_inconsistent_assessments_are_explained(cause):
    _,_,exam,rubric,*_=fixture();q=rubric['questionEvaluationDetails'][0]
    if cause=='sum':q['cos'][0]['marks']=2
    if cause=='unknown_co':q['cos'][0]['co_code']='CO99'
    if cause=='duplicate_co':q['cos'][1]['co_code']='co 1'
    if cause=='duplicate_question_id':rubric['questionEvaluationDetails'][1]['question_id']=q['question_id']
    if cause=='count':exam['question_paper']['no_of_questions']=3
    if cause=='choices':rubric['choiceGroups']=[{'id':'bad','questions':[1,2],'answerN':1}]
    if cause=='ownership':rubric['faculty_id']=ObjectId()
    result=report.assessment(exam,[rubric],{'CO1','CO2','CO3'})
    assert result['status']=='needs_review' and result['issues']
    if cause not in ('count','ownership'):assert not result['questions'][0]['allocations']

def test_zero_allocation_is_recorded_without_claiming_positive_coverage():
    _,_,exam,rubric,*_=fixture();rubric['questionEvaluationDetails'][0]['cos']=[{'co_code':'CO1','marks':0},{'co_code':'CO2','marks':10}]
    item=report.assessment(exam,[rubric],{'CO1','CO2','CO3'})
    assert item['questions'][0]['allocations']['CO1']==0 and item['status']=='complete'

def test_choice_alternatives_are_offered_marks_not_counted_maximum():
    db,sid,exam,rubric,*_=fixture()
    qs=[question('1',{'CO1':10}),question('2(a)',{'CO2':10}),question('2(b)',{'CO3':10})]
    db.database.newsavedDocs.update_one({'_id':exam['_id']},{'$set':{'question_paper.no_of_questions':3}})
    db.database.evaluationDetails.update_one({'exam_id':exam['_id']},{'$set':{'questionEvaluationDetails':qs,'totalMarks':20,
        'choiceGroups':[{'id':'choice-2','questions':[2,3],'answerN':1}]}})
    data=read(db,sid);a=data['assessments'][0]
    assert a['offered_marks']==30 and a['total_marks']==20 and a['status']=='complete'
    assert data['cos'][1]['optional_questions']==1 and data['cos'][2]['optional_questions']==1
    assert a['questions'][1]['choice']['answer_n']==1

def test_stale_and_legacy_paper_provenance_are_explicit():
    _,_,exam,rubric,*_=fixture();rubric['paper_version']='old-paper'
    stale=report.assessment(exam,[rubric],{'CO1','CO2','CO3'})
    assert stale['paper_match']=='stale' and stale['questions']==[]
    rubric.pop('paper_version');legacy=report.assessment(exam,[rubric],{'CO1','CO2','CO3'})
    assert legacy['paper_match']=='unverified' and legacy['questions'][0]['allocations']['CO1']==4
    assert stale['status']=='needs_review'                      # a changed paper must still be reviewed
    assert legacy['status']=='complete' and legacy['issues']==[] # an unrecorded version is a note, not a fault
    assert legacy['notes']==['Saved before paper versions were recorded']

def test_questions_without_labels_are_numbered_and_surveys_are_not_counted():
    db,sid,exam,rubric,*_=fixture()
    for row in rubric['questionEvaluationDetails']:row.pop('question_label',None)
    assert [q['label'] for q in report.assessment(exam,[rubric],{'CO1','CO2','CO3'})['questions']][:2]==['Q1','Q2']
    db.database.newsavedDocs.insert_one({**{k:v for k,v in exam.items() if k!='_id'},'_id':ObjectId(),'folder_name':'Course End Survey','exam_type':'CES'})
    data=read(db,sid)
    assert data['summary']['excluded_surveys']==1 and all(a['name']!='Course End Survey' for a in data['assessments'])

def test_missing_and_duplicate_rubrics_do_not_select_an_arbitrary_record():
    _,_,exam,rubric,*_=fixture()
    assert report.assessment(exam,[],{'CO1'})['questions']==[]
    assert report.assessment(exam,[rubric,deepcopy(rubric)],{'CO1'})['questions']==[]

def test_foreign_deleted_records_and_foreign_snapshot_access_are_excluded():
    db,sid,exam,rubric,*_=fixture()
    for extra in [{'institute_id':OTHER},{'is_deleted':True},{'deleted':True}]:
        eid=ObjectId();db.database.newsavedDocs.insert_one({**exam,'_id':eid,'folder_name':'Private hidden exam',**extra})
        db.database.evaluationDetails.insert_one({**{k:v for k,v in rubric.items() if k!='_id'},'exam_id':eid})
    data=read(db,sid);assert len(data['assessments'])==1 and 'Private hidden' not in json.dumps(data)
    with pytest.raises(HTTPException):run(report.read(db,OTHER,sid,report_id=data['report_id']))
    with pytest.raises(HTTPException):read(db,sid,batch=str(ObjectId()))

def test_snapshots_are_reused_and_exports_stay_pinned_after_changes():
    db,sid,exam,*_=fixture();before=read(db,sid)
    assert read(db,sid)['report_id']==before['report_id']
    db.database.evaluationDetails.delete_many({});db.database.report_source_revisions.update_one({'_id':str(I)},{'$inc':{'revision':1}})
    after=read(db,sid);assert after['report_id']!=before['report_id'] and after['summary']['coverage_percent'] is None
    assert read(db,sid,report_id=before['report_id'])['summary']['covered']==2

def test_source_fence_keeps_previous_generation_on_race(monkeypatch):
    db,sid,*_=fixture();before=read(db,sid)
    db.database.report_source_revisions.update_one({'_id':str(I)},{'$inc':{'revision':1}})
    build=report.build
    async def racing(*args):
        result=await build(*args);db.database.report_source_revisions.update_one({'_id':str(I)},{'$inc':{'revision':1}});return result
    monkeypatch.setattr(report,'build',racing)
    with pytest.raises(HTTPException) as error:read(db,sid)
    assert error.value.status_code==409
    assert read(db,sid,report_id=before['report_id'])['report_id']==before['report_id']

def test_exports_escape_text_and_contain_question_evidence_and_zero():
    db,sid,*_=fixture();db.database.subjectDetails.update_one({'_id':ObjectId(sid)},{'$set':{'subject_name':'=SUM(A1)<script>'}})
    data=read(db,sid);book=load_workbook(io.BytesIO(report.workbook(data)))
    assert book['CO coverage']['B1'].data_type=='s'
    assert book['Question mappings'].max_row==4
    markup=report.pdf_html(data);assert '<script>' not in markup and '&lt;script&gt;' in markup
    assert '1(i)' in markup and '8(a)' in markup and 'Offered' in markup

def test_new_rubric_save_stamps_current_paper_without_grading():
    db,_,exam,rubric,*_=fixture()
    run(commit_rubric(db,exam,rubric['questionEvaluationDetails'],15))
    assert db.database.evaluationDetails.find_one({'exam_id':exam['_id']})['paper_version']=='paper-v1'

def test_http_coverage_can_load_without_attainment_and_is_tenant_scoped():
    db,sid,_,_,identity=fixture();app=FastAPI();app.include_router(router.router)
    app.dependency_overrides[get_database]=lambda:db;app.dependency_overrides[get_current_identity]=lambda:identity
    async def scenario():
        async with AsyncClient(transport=ASGITransport(app=app),base_url='http://test') as client:
            response=await client.get('/reports/consolidated-co/coverage-options');assert response.status_code==200,response.text
            assert response.json()['courses'][0]['id']==sid
            response=await client.get('/reports/consolidated-co/coverage',params={'course':sid})
            assert response.status_code==200 and response.headers['cache-control']=='no-store'
            data=response.json()
            exported=await client.get('/reports/consolidated-co/coverage/export',params={'course':sid,'report_id':data['report_id']})
            assert exported.status_code==200 and exported.content[:2]==b'PK'
            identity['role']=3
            assert (await client.get('/reports/consolidated-co/coverage',params={'course':sid})).status_code==403
    run(scenario())
