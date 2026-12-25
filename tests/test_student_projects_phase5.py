import asyncio
from copy import deepcopy
import io
import json
import uuid

from bson import ObjectId
from fastapi import FastAPI,HTTPException
from httpx import AsyncClient,ASGITransport
from openpyxl import load_workbook
from pydantic import ValidationError
import pytest

from app.services import student_projects as s
from tests.test_report_co_register import world,I,P,D,B,OTHER,FOREIGN


def setup():
    db=world(0);admin,teacher,other_teacher,fid,other_fid=[ObjectId() for _ in range(5)]
    db.database.users.insert_many([{'_id':admin,'role':2},{'_id':teacher,'role':3,'fullName':'Project guide'},{'_id':other_teacher,'role':3}])
    db.database.instituteDetails.update_one({'_id':I},{'$set':{'user_id':admin}})
    db.database.facultyDetails.insert_many([{'_id':fid,'user_id':teacher,'institute_id':I},{'_id':other_fid,'user_id':other_teacher,'institute_id':I}])
    sid=db.database.subjectDetails.insert_one({'institute_id':I,'programme_id':P,'department_id':D,'batch_id':B,'faculty_id':fid,'subject_name':'Capstone Project','subject_code':'CS401','semester':7,
        'co':[{'co_code':'CO1','description':'Design a solution'},{'co_code':'CO2','description':'Validate a solution'}]}).inserted_id
    members=[]
    for i in range(3):
        student=db.database.studentDetails.insert_one({'institute_id':I,'programme_id':P,'batch_id':B,'name':f'Student {i+1}','roll_no':f'R{i+1:02}','enrollment_no':f'E{i+1:02}'}).inserted_id
        db.database.StudentSubjectRelationModel.insert_one({'subject_id':sid,'student_id':student});members.append(str(student))
    return db,str(sid),{'role':2,'user_id':str(admin)},{'role':3,'user_id':str(teacher)},{'role':3,'user_id':str(other_teacher)},str(fid),members


def payload(ctx,fid,members):
    return s.ProjectWrite(client_id=uuid.uuid4().hex,context_token=ctx['context_token'],revision=0,title='Smart irrigation',kind='project',team_name='Team A',guide_id=fid,member_ids=members[:2],
        milestones=[{'id':'review','label':'Review','weight':40,'criteria':[{'id':'design','label':'Design','max_marks':10,'co_code':'CO1'}]},
            {'id':'final','label':'Final','weight':60,'criteria':[{'id':'testing','label':'Testing','max_marks':20,'co_code':'CO2'}]}],
        marks=[{'student_id':members[0],'milestone_id':'review','criterion_id':'design','marks':8},
            {'student_id':members[0],'milestone_id':'final','criterion_id':'testing','marks':10},
            {'student_id':members[1],'milestone_id':'review','criterion_id':'design','marks':0}])


def run(task):return asyncio.run(task)


def test_allocate_save_reload_individual_weighted_results_and_partial_team_mean():
    db,sid,admin,teacher,_,fid,members=setup();ctx=run(s.allocation_context(db,teacher,sid));body=payload(ctx,fid,members)
    result=run(s.save(db,teacher,sid,body));row=result['project']
    assert row['revision']==1 and row['guide_id']==fid
    scores=result['result'];assert scores['students'][0]['percent']==62
    assert scores['students'][0]['cos']=={'CO1':80,'CO2':50}
    assert scores['students'][1]['percent'] is None and scores['students'][1]['cos']['CO1']==0
    assert scores['evaluated']==1 and scores['team_mean']==62 and scores['status']=='in_progress'
    body.revision=1;body.marks.append(s.Mark(student_id=members[1],milestone_id='final',criterion_id='testing',marks=0))
    result=run(s.save(db,admin,sid,body,row['id']))
    assert result['result']['students'][1]['percent']==0 and result['result']['team_mean']==31 and result['result']['status']=='evaluated'
    assert run(s.read_project(db,teacher,sid,row['id']))['project']['revision']==2
    assert not db.database.answerDetails.count_documents({}) and not db.database.academic_transcripts.count_documents({})


def test_allocation_can_precede_rubric_and_new_request_replays_are_idempotent():
    db,sid,admin,_,_,fid,members=setup();ctx=run(s.allocation_context(db,admin,sid));body=payload(ctx,fid,members)
    body.milestones=[];body.marks=[]
    first=run(s.save(db,admin,sid,body));again=run(s.save(db,admin,sid,body))
    assert first['project']['id']==again['project']['id'] and again['project']['revision']==1
    assert first['result']['status']=='allocated' and first['result']['team_mean'] is None
    body.title='Changed request'
    with pytest.raises(HTTPException) as error:run(s.save(db,admin,sid,body))
    assert error.value.status_code==409 and db.database[s.COLLECTION].count_documents({})==1


@pytest.mark.parametrize('cause',['foreign_member','wrong_batch','not_enrolled','foreign_guide','bad_weight','undefined_co','duplicate_mark','over_max','stale_context','dates','duplicate_criterion','duplicate_milestone'])
def test_invalid_allocations_and_marks_do_not_partially_save(cause):
    db,sid,admin,_,_,fid,members=setup();ctx=run(s.allocation_context(db,admin,sid));body=payload(ctx,fid,members)
    if cause=='foreign_member':body.member_ids=[str(ObjectId())]
    if cause=='wrong_batch':db.database.studentDetails.update_one({'_id':ObjectId(members[0])},{'$set':{'batch_id':FOREIGN}})
    if cause=='not_enrolled':db.database.StudentSubjectRelationModel.delete_one({'student_id':ObjectId(members[0])})
    if cause=='foreign_guide':body.guide_id=str(ObjectId())
    if cause=='bad_weight':body.milestones[0].weight=30
    if cause=='undefined_co':body.milestones[0].criteria[0].co_code='CO99'
    if cause=='duplicate_mark':body.marks.append(body.marks[0])
    if cause=='over_max':body.marks[0].marks=11
    if cause=='stale_context':db.database.subjectDetails.update_one({'_id':ObjectId(sid)},{'$set':{'co':[]}})
    if cause=='dates':
        from datetime import date
        body.start_date=date(2026,12,10);body.due_date=date(2026,1,1)
    if cause=='duplicate_criterion':body.milestones[0].criteria.append(body.milestones[0].criteria[0])
    if cause=='duplicate_milestone':body.milestones.append(body.milestones[0])
    with pytest.raises(HTTPException):run(s.save(db,admin,sid,body))
    assert db.database[s.COLLECTION].count_documents({})==0
    assert db.database.project_source_revisions.count_documents({})==0


@pytest.mark.parametrize('value',[True,'8',float('nan'),float('inf'),-1])
def test_strict_numeric_marks(value):
    with pytest.raises(ValidationError):s.Mark(student_id='s',milestone_id='m',criterion_id='c',marks=value)


def test_course_scope_deleted_profiles_stale_edits_and_membership_revalidation():
    db,sid,admin,teacher,other,fid,members=setup();ctx=run(s.allocation_context(db,teacher,sid));body=payload(ctx,fid,members)
    for who in [other,{'role':4,'user_id':admin['user_id']}]:
        with pytest.raises(HTTPException):run(s.allocation_context(db,who,sid))
    created=run(s.save(db,teacher,sid,body));pid=created['project']['id']
    with pytest.raises(HTTPException) as error:run(s.save(db,teacher,sid,body,pid))
    assert error.value.status_code==409
    db.database.subjectDetails.update_one({'_id':ObjectId(sid)},{'$set':{'deleted':True}})
    with pytest.raises(HTTPException):run(s.read_project(db,teacher,sid,pid))
    db.database.subjectDetails.update_one({'_id':ObjectId(sid)},{'$set':{'deleted':False}})
    db.database.facultyDetails.update_one({'_id':ObjectId(fid)},{'$set':{'deleted':True}})
    with pytest.raises(HTTPException):run(s.read_project(db,teacher,sid,pid))


def test_durable_snapshot_freezes_names_marks_and_exports_while_latest_changes():
    db,sid,admin,teacher,_,fid,members=setup();ctx=run(s.allocation_context(db,teacher,sid));body=payload(ctx,fid,members)
    created=run(s.save(db,teacher,sid,body));old=run(s.snapshot(db,admin,sid));again=run(s.snapshot(db,admin,sid))
    assert old['report_id']==again['report_id']
    assert '_students' not in json.dumps(s.view(old)) and 'Student 1' not in json.dumps(s.view(old))
    body.revision=1;body.marks[0].marks=10;run(s.save(db,teacher,sid,body,created['project']['id']))
    current=run(s.snapshot(db,admin,sid));assert current['report_id']!=old['report_id']
    frozen=run(s.snapshot(db,admin,sid,old['report_id']))
    assert frozen['projects'][0]['student_results'][0]['percent']==62
    assert current['projects'][0]['student_results'][0]['percent']==70
    exported=s.view(frozen,export=True);book=load_workbook(io.BytesIO(s.workbook(exported)))
    assert book['Individual performance']['E2'].value==62 and book['Report info']['B1'].value==old['report_id']
    assert 'Student 1' in s.pdf_html(exported)
    assert s.view(current,search='missing')['summary']['projects']==0


def test_report_source_race_does_not_replace_prior_snapshot(monkeypatch):
    db,sid,admin,teacher,_,fid,members=setup();ctx=run(s.allocation_context(db,teacher,sid));body=payload(ctx,fid,members)
    created=run(s.save(db,teacher,sid,body));old=run(s.snapshot(db,admin,sid))
    body.revision=1;body.title='Changed';run(s.save(db,teacher,sid,body,created['project']['id']))
    original=s.report_store.publish
    async def racing(*args,**kwargs):
        await db['project_source_revisions'].update_one({'_id':sid},{'$inc':{'revision':1}})
        return await original(*args,**kwargs)
    monkeypatch.setattr(s.report_store,'publish',racing)
    with pytest.raises(HTTPException) as error:run(s.snapshot(db,admin,sid))
    assert error.value.status_code==409
    key=s.digest([str(I),sid]);assert run(s.report_store.latest_id(db,I,key,s.KIND))==old['report_id']


def test_formula_strings_and_html_are_escaped():
    db,sid,admin,_,_,fid,members=setup();ctx=run(s.allocation_context(db,admin,sid));body=payload(ctx,fid,members)
    body.title='=SUM(1,2)';body.team_name='<script>team</script>';run(s.save(db,admin,sid,body))
    exported=s.view(run(s.snapshot(db,admin,sid)),export=True)
    book=load_workbook(io.BytesIO(s.workbook(exported)))
    assert book['Project register']['A2'].data_type=='s'
    markup=s.pdf_html(exported);assert '<script>' not in markup and '&lt;script&gt;' in markup


def test_reporting_database_wrapper_and_canonical_course_ids_share_one_generation():
    from app.db.reporting import Database
    raw,sid,admin,teacher,_,fid,members=setup();db=Database(raw)
    ctx=run(s.allocation_context(db,teacher,sid));body=payload(ctx,fid,members)
    run(s.save(db,teacher,sid,body))
    first=run(s.snapshot(db,admin,sid));again=run(s.snapshot(db,admin,sid.upper()))
    assert first['report_id']==again['report_id']
    assert first['projects'][0]['student_results'][0]['percent']==62
    # The course lock is bookkeeping; project revisions invalidate project snapshots
    # without forcing unrelated exam/attainment reports to rebuild.
    assert raw.database.report_outbox.count_documents({})==0
    assert raw.database.project_source_revisions.find_one({'_id':sid})['revision']==1


def test_save_rolls_back_allocation_and_revision_when_audit_insert_fails(monkeypatch):
    from tests.report_store_fakes import Collection
    from app.services.reports_backlog import ACCESS_LOG
    db,sid,admin,_,_,fid,members=setup();ctx=run(s.allocation_context(db,admin,sid));body=payload(ctx,fid,members)
    async def insert(self,doc,**kwargs):
        if self.name==ACCESS_LOG:raise HTTPException(503,'Audit unavailable')
        kwargs.pop('session',None)
        return self.collection.insert_one(doc,**kwargs)
    monkeypatch.setattr(Collection,'insert_one',insert,raising=False)
    with pytest.raises(HTTPException):run(s.save(db,admin,sid,body))
    assert db.database[s.COLLECTION].count_documents({})==0
    assert db.database.project_source_revisions.count_documents({})==0
    assert not db.database.subjectDetails.find_one({'_id':ObjectId(sid)}).get('project_write_revision')


def test_actual_http_pipeline_role_snapshot_detail_and_audit_fail_closed(monkeypatch):
    from app.api.routers import student_projects as router
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    db,sid,admin,teacher,other,fid,members=setup();identity=deepcopy(teacher)
    app=FastAPI();app.include_router(router.router);app.dependency_overrides[get_database]=lambda:db;app.dependency_overrides[get_current_identity]=lambda:identity
    async def scenario():
        async with AsyncClient(transport=ASGITransport(app=app),base_url='http://test') as client:
            choices=await client.get('/student-projects/courses');assert choices.status_code==200 and len(choices.json()['courses'])==1
            ctx=(await client.get('/student-projects/context',params={'subject_id':sid})).json()
            response=await client.post('/student-projects/'+sid,json=payload(ctx,fid,members).model_dump(mode='json'))
            assert response.status_code==201;pid=response.json()['project']['id']
            report=(await client.get('/reports/student-projects',params={'subject_id':sid})).json();rid=report['report_id']
            detail=await client.get('/reports/student-projects/detail/'+pid,params={'subject_id':sid,'report_id':rid})
            assert detail.status_code==200 and detail.headers['cache-control']=='no-store' and 'Student 1' in detail.text
            export=await client.get('/reports/student-projects/export',params={'subject_id':sid,'report_id':rid})
            assert export.status_code==200 and load_workbook(io.BytesIO(export.content))['Individual performance']['E2'].value==62
            identity.update(other)
            assert (await client.get('/reports/student-projects',params={'subject_id':sid,'report_id':rid})).status_code==404
            identity.update(admin)
            async def deny(*args,**kwargs):raise HTTPException(503,'Audit unavailable')
            monkeypatch.setattr(s,'record_access',deny)
            blocked=await client.get('/reports/student-projects/detail/'+pid,params={'subject_id':sid,'report_id':rid})
            assert blocked.status_code==503 and 'Student 1' not in blocked.text
    run(scenario())
