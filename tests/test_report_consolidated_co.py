import asyncio
from copy import deepcopy
import io
import json
from bson import ObjectId
from fastapi import HTTPException
from openpyxl import Workbook, load_workbook
import pytest
from app.services import report_consolidated_co as r, co_excel
from app.services.obe_student_attainment import IdentityIndex
from tests.test_report_co_register import world, I, P, D, B, OTHER, FOREIGN

BANDS=[{'min_percentage':0,'max_percentage':39.99,'level':0,'comparision_percentage':50},
       {'min_percentage':40,'max_percentage':59.99,'level':1,'comparision_percentage':50},
       {'min_percentage':60,'max_percentage':69.99,'level':2,'comparision_percentage':50},
       {'min_percentage':70,'max_percentage':100,'level':3,'comparision_percentage':50}]

def fixture():
    subject={'subject_name':'Physics','co':[{'co_code':'CO1','description':'Apply mechanics'},{'co_code':'CO2','description':'Apply optics'}]}
    programme={'targets':deepcopy(BANDS),'coAttainmentTarget':2}
    def exam(kind,weight,scores):
        return {'_id':ObjectId(),'exam_type':kind,'folder_name':kind,'weightage':weight,'answers':[
            {'_id':ObjectId(),'student_id':f'S{i}','filename':f'S{i}.pdf','student_name':f'Student {i}',
            'questionwise_marking':[{'question_no':1,'co_marks':[{'co_code':c,'obtained_marks':score,'max_marks':10} for c in ('CO1','CO2')]}]} for i,score in enumerate(scores)]}
    return subject,programme,[exam('CT1',40,[8,9,2,8]),exam('ESA',60,[8,2,2,8])]

def test_category_math_matches_existing_excel_and_components_are_not_student_percentages():
    subject,programme,exams=fixture();result=r.assess(subject,programme,exams)
    book=Workbook();parts=[]
    for exam in exams:
        normal=[co_excel._normalise_answer(a) for a in exam['answers']]
        per,_=co_excel.build_category_sheet(book,co_excel.exam_category(exam),[{'weightage':exam['weightage'],'students':normal}],BANDS,2,'Physics')
        parts.append(per)
    expected=sum(p['CO1']['level']*p['CO1']['weight']/100 for p in parts)
    co=result['cos'][0]
    assert co['score']==round(expected,3)==1.8
    assert co['components']['internal']=={'weight':40,'level':3,'contribution':1.2}
    assert co['components']['external']=={'weight':60,'level':1,'contribution':.6}
    assert co['attained'] is False
    assert result['_students'][0]['cos']['CO1']['percent']==80

@pytest.mark.parametrize('kind,expected',[('CT1','internal'),('CA 2','internal'),('Mid-Term','internal'),('ESA','external'),('END SEMESTER','external'),('CES','indirect'),('FINAL','unknown'),('CTHULHU','unknown')])
def test_conservative_classification(kind,expected):assert r.component({'exam_type':kind})==expected

@pytest.mark.parametrize('alter', ['missing_target','bad_weight','too_much','unknown','bands','pending','blank','bad_marks','duplicate','unknown_co'])
def test_invalid_inputs_never_receive_official_zero_or_score(alter):
    s,p,e=fixture()
    if alter=='missing_target':p.pop('coAttainmentTarget')
    if alter=='bad_weight':e[0]['weightage']='abc'
    if alter=='too_much':e[0]['weightage']=90
    if alter=='unknown':e[0]['exam_type']='FINAL'
    if alter=='bands':p['targets'][1]['min_percentage']=20
    if alter=='pending':
        from app.services import evaluation_review
        # Normal review guard exercised separately via monkeypatch below.
        e[0]['answers'][0]['questionwise_marking']=[]
    if alter=='blank':e[0]['answers']=[]
    if alter=='bad_marks':e[0]['answers'][0]['questionwise_marking'][0]['co_marks'][0]['max_marks']=0
    if alter=='duplicate':e[0]['answers'].append(deepcopy(e[0]['answers'][0]))
    if alter=='unknown_co':e[0]['answers'][0]['questionwise_marking'][0]['co_marks'][0]['co_code']='CO99'
    data=r.assess(s,p,e);assert data['status']=='needs_configuration' and data['issues']
    assert all(c['score'] is None and c['attained'] is None for c in data['cos'])

def test_review_guard_and_attendance_exclusion(monkeypatch):
    s,p,e=fixture();e[0]['answers'][0]['attendance_status']='absent';e[1]['answers'][0]['attendance_status']='malpractice'
    data=r.assess(s,p,e);assert data['exams'][0]['excluded']==1 and len(data['_students'])==3
    from app.services import evaluation_review
    monkeypatch.setattr(evaluation_review,'pending_review',lambda _:True)
    assert r.assess(s,p,e)['status']=='needs_configuration'

def test_zero_is_real_missing_co_is_not_zero_and_survey_is_not_blended():
    s,p,e=fixture()
    for exam in e:
        for a in exam['answers']:
            for c in a['questionwise_marking'][0]['co_marks']:c['obtained_marks']=0
    assert r.assess(s,p,e)['cos'][0]['score']==0
    s['co'].append({'co_code':'CO3'})
    data=r.assess(s,p,e);assert data['cos'][2]['score'] is None and data['status']=='incomplete'
    survey=deepcopy(e[0]);survey.update(_id=ObjectId(),exam_type='CES',weightage=20,is_course_exit_summary=True)
    assert r.assess(s,p,e+[survey])['cos']==data['cos']

@pytest.mark.parametrize('kind', ['CT1','ESA'])
def test_one_component_100_percent_is_valid_and_other_is_unavailable(kind):
    s,p,e=fixture();e=e[:1];e[0].update(exam_type=kind,weightage=100)
    data=r.assess(s,p,e);assert data['status']=='ready'
    missing='external' if kind=='CT1' else 'internal'
    assert data['cos'][0]['components'][missing]['level'] is None

def test_missing_category_student_and_renamed_sheet_alignment():
    s,p,e=fixture();second=deepcopy(e[0]);second['_id']=ObjectId();second['exam_type']='CT2';e[0]['weightage']=20;second['weightage']=20
    for a in second['answers']:a['filename']='renamed-'+a['filename']
    assert r.assess(s,p,[*e,second])['status']=='ready'
    second['answers'].pop();data=r.assess(s,p,[*e,second]);assert data['status']=='needs_configuration'
    assert all(c['score'] is None for c in data['cos'])

def saved():
    s,p,e=fixture();row={'id':'course','name':'Physics <script>','code':'P1','programme':'B.Tech','department':'CSE','department_id':str(D),'programme_id':str(P),'batch':'2026','batch_id':str(B),'semester':1,**r.assess(s,p,e)}
    return {'report_id':'a'*32,'snapshot':{'source_revision':1},'institute':'Demo','generated_at':'2026-12-04T00:00:00+00:00','scope':{},'scope_labels':{},'filters':{'departments':[{'id':str(D)}]},'courses':[row],'method':r.METHOD}

def test_overview_never_discloses_student_evidence_and_exports_cover_all_matches():
    data=saved();v=r.view(data,page_size=1)
    assert '_students' not in json.dumps(v) and 'Student 0' not in json.dumps(v)
    export=r.view(data,export=True);assert export['report_id']==data['report_id']
    book=load_workbook(io.BytesIO(r.workbook(export)));assert book['Consolidated CO'].max_row==3
    assert book['Consolidated CO']['M2'].value==v['courses']['items'][0]['cos'][0]['score']
    markup=r.pdf_html(export);assert '&lt;script&gt;' in markup and '<script>' not in markup
    assert 'Student 0' not in markup
    assert r.student_view(data['courses'][0],search='S0')['students']['total']==1
    assert r.view(data,search='no match')['courses']['total']==0
    with pytest.raises(HTTPException):r.view(data,course='foreign')
    with pytest.raises(HTTPException):r.view(data,department='foreign')

def test_build_scopes_sources_to_owned_courses_and_does_not_write():
    db=world(2);before=list(db.database.subjectDetails.find())
    data=asyncio.run(r.build(db,I));assert len(data['courses'])==2
    assert all(c['id']!=str(FOREIGN) for c in data['courses'])
    assert before==list(db.database.subjectDetails.find())


@pytest.mark.parametrize('mutation', ['numeric','duplicate_pair','different_denominator','missing_question'])
def test_marks_schema_is_validated_before_excel_can_fill_missing_values(mutation):
    s,p,e=fixture();a=e[0]['answers'][0];q=a['questionwise_marking'][0]
    if mutation=='numeric':q['co_marks'][0]['obtained_marks']='not marks'
    if mutation=='duplicate_pair':q['co_marks'].append(deepcopy(q['co_marks'][0]))
    if mutation=='different_denominator':q['co_marks'][0]['max_marks']=20
    if mutation=='missing_question':q['co_marks'].pop()
    data=r.assess(s,p,e);assert data['status']=='needs_configuration'
    assert all(c['score'] is None for c in data['cos'])


def test_consolidated_kind_uses_own_durable_snapshot_and_immutable_student_evidence(monkeypatch):
    from tests.report_store_fakes import StoreDb
    from app.services import report_store, report_jobs
    db=StoreDb();key=r.scope_key(I,None,None,None)
    async def builder(*args,**kwargs):return saved()
    monkeypatch.setattr(r,'build',builder)
    async def scenario():
        await report_jobs.ensure_indexes(db)
        job=await report_jobs.request_build(db,I,report_type=r.KIND)
        assert job['report_type']==r.KIND
        # The same kind/scope coalesces, another kind cannot share its active key.
        again=await report_jobs.request_build(db,I,report_type=r.KIND)
        assert again['_id']==job['_id']
        async def commit(advance,report):await advance()
        await r.calculate(db,job,1,commit)
        rid=await report_store.latest_id(db,I,key,r.KIND)
        original=await report_store.load(db,I,rid,key,r.KIND)
        assert original['courses'][0]['_students'][0]['name']=='Student 0'
        assert '_students' not in json.dumps(r.view(original))
        assert await report_store.latest_id(db,I,key,'attainment') is None
        with pytest.raises(HTTPException) as error:await report_store.load(db,OTHER,rid,key,r.KIND)
        assert error.value.status_code==404
        with pytest.raises(HTTPException) as error:await report_store.load(db,I,rid,'wrong-scope',r.KIND)
        assert error.value.status_code==409
    asyncio.run(scenario())


def test_http_snapshot_privacy_audit_and_export_parity(monkeypatch):
    import httpx
    from fastapi import FastAPI
    from app.api.routers import reports_consolidated_co as router
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    from app.services import report_store
    db=world(0);uid=ObjectId();db.database.users.insert_one({'_id':uid});db.database.instituteDetails.update_one({'_id':I},{'$set':{'user_id':uid}})
    identity={'role':2,'user_id':str(uid)};app=FastAPI();app.include_router(router.router)
    app.dependency_overrides[get_database]=lambda:db;app.dependency_overrides[get_current_identity]=lambda:identity
    async def scenario():
        key=r.scope_key(I,None,None,None);generation=await report_store.reserve(db,I,key,report_type=r.KIND)
        stored=await report_store.publish(db,I,key,generation,saved(),report_type=r.KIND,source_revision=0)
        params={'report_id':stored['report_id']}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            response=await client.get('/reports/consolidated-co',params=params)
            assert response.status_code==200 and response.headers['cache-control']=='no-store'
            assert 'Student 0' not in response.text and '_students' not in response.text
            response=await client.get('/reports/consolidated-co/students',params={**params,'course':'course'})
            assert response.status_code==200 and response.json()['students']['items'][0]['name']=='Student 0'
            from app.services.reports_backlog import ACCESS_LOG
            assert db.database[ACCESS_LOG].count_documents({})==1
            export=await client.get('/reports/consolidated-co/export',params=params)
            assert export.status_code==200 and load_workbook(io.BytesIO(export.content)).active['M2'].value==1.8
            assert (await client.get('/reports/consolidated-co/students',params={**params,'course':'foreign'})).status_code==404
            assert (await client.get('/reports/consolidated-co',params={**params,'batch':str(FOREIGN)})).status_code==409
            async def deny(*args,**kwargs):raise HTTPException(503,'Audit unavailable')
            monkeypatch.setattr(router,'record_access',deny)
            blocked=await client.get('/reports/consolidated-co/students',params={**params,'course':'course'})
            assert blocked.status_code==503 and 'Student 0' not in blocked.text
            identity['role']=3
            assert (await client.get('/reports/consolidated-co',params=params)).status_code==403
            assert (await client.get('/reports/consolidated-co/export',params=params)).status_code==403
    asyncio.run(scenario())


def test_worker_dispatches_new_kind_and_publishes_with_revision_fence(monkeypatch):
    from app.services import report_jobs,report_store
    db=world(0)
    async def build(*args,**kwargs):
        await kwargs['progress'](1,1)
        return saved()
    monkeypatch.setattr(r,'build',build)
    async def scenario():
        await report_jobs.ensure_indexes(db)
        job=await report_jobs.request_build(db,I,report_type=r.KIND)
        await report_jobs.run_attainment_build({'db':db},job['_id'])
        final=await report_jobs.get_build(db,I,job['_id'])
        assert final['state']=='complete' and final['progress']=={'processed':1,'total':1}
        frozen=await report_store.load(db,I,final['report_id'],job['scope_key'],r.KIND)
        assert frozen['snapshot']['source_revision']==0
        await report_jobs.run_attainment_build({'db':db},job['_id'])
        assert (await report_jobs.get_build(db,I,job['_id']))['attempts']==1
    asyncio.run(scenario())


def test_bulk_source_projection_preserves_optional_review_and_legacy_exam_links():
    from app.services.evaluation_review import OPTIONAL_REVIEW_POLICY
    db=world(1);s,p,e=fixture();subject=db.database.subjectDetails.find_one({'institute_id':I,'is_deleted':{'$ne':True}})
    db.database.subjectDetails.update_one({'_id':subject['_id']},{'$set':{'co':s['co']}})
    db.database.programmeDetails.update_one({'_id':P},{'$set':p})
    for exam in e:
        answers=exam.pop('answers');exam['subject_id']=subject['_id'];db.database.newsavedDocs.insert_one(exam)
        for answer in answers:
            answer.update(evaluation_id=str(exam['_id']),review_policy=OPTIONAL_REVIEW_POLICY,total_final_marks=0)
            answer['questionwise_marking'][0]['flags']={'needs_review':True}
            db.database.answerDetails.insert_one(answer)
    data=asyncio.run(r.build(db,I));assert data['courses'][0]['status']=='ready'
    assert data['courses'][0]['cos'][0]['score']==1.8


def test_student_co_percent_uses_only_exams_applicable_to_that_outcome():
    s,p,e=fixture();second=deepcopy(e[0]);second.update(_id=ObjectId(),exam_type='CT2',weightage=20);e[0]['weightage']=20
    for answer in e[0]['answers']:answer['questionwise_marking'][0]['co_marks']=answer['questionwise_marking'][0]['co_marks'][:1]
    for answer in second['answers']:answer['questionwise_marking'][0]['co_marks']=answer['questionwise_marking'][0]['co_marks'][1:]
    data=r.assess(s,p,[*e,second]);assert data['status']=='ready'
    assert data['_students'][0]['cos']['CO1']['percent']==80
    assert data['_students'][0]['cos']['CO2']['percent']==80
