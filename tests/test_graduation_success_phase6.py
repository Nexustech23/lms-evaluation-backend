import asyncio
from copy import deepcopy
from datetime import date
import io
import json
import uuid
from bson import ObjectId
from fastapi import FastAPI,HTTPException
from httpx import AsyncClient,ASGITransport
from openpyxl import load_workbook
import pytest
from app.services import graduation_success as s
from tests.test_student_projects_phase5 import setup
from tests.test_report_co_register import I,P,B,FOREIGN,OTHER

AS_OF=date(2026,12,11)
def run(task):return asyncio.run(task)
def member(number,**kwargs):
    return {'id':uuid.uuid4().hex,'student_id':None,'name':f'Graduate {number}','enrollment_no':f'G{number:03}','roll_no':f'R{number:03}',
        'admission_route':'first_year','admitted_on':'2022-07-01','outcome':'graduated','completed_on':'2026-06-30','verified_on':None,
        'multiple_exit':False,'exit_on':None,'reference':'Register 2026',**kwargs}
def ledger():
    return {'revision':1,'expected_admissions':5,'deadline':'2026-06-30','evidence_note':'Official register',
        'members':[member(1),member(2,admission_route='lateral_entry'),member(3,completed_on='2026-07-01'),
            member(4,outcome='not_graduated',completed_on=None,verified_on='2026-07-01'),
            member(5,outcome='unknown',completed_on=None,multiple_exit=True,exit_on='2025-06-30')]}
def body(ctx):return s.CohortWrite(context_token=ctx['context_token'],revision=0,**{k:v for k,v in ledger().items() if k!='revision'})

def test_exact_deadline_adjusted_intake_lateral_entry_and_no_withdrawal_exclusion():
    result=s.calculate(ledger(),AS_OF)
    assert result['status']=='ready' and result['rate']==50 and result['denominator']==4
    assert result['counts']=={'on_time':2,'late':1,'not_graduated':1,'unknown':0,'excluded':1}
    assert result['routes']['lateral_entry']==1
    assert result['_members'][3]['classification']=='not_graduated'

@pytest.mark.parametrize('cause',['missing_intake','mismatch','missing_deadline','unknown_entry','no_completion_date','missing_reference','early_noncompletion','undocumented_exit','unknown_outcome'])
def test_missing_evidence_never_becomes_zero_failure_or_a_published_rate(cause):
    data=ledger()
    if cause=='missing_intake':data['expected_admissions']=None
    if cause=='mismatch':data['expected_admissions']=6
    if cause=='missing_deadline':data['deadline']=None
    if cause=='unknown_entry':data['members'][0]['admission_route']='unknown'
    if cause=='no_completion_date':data['members'][0]['completed_on']=None
    if cause=='missing_reference':
        data['evidence_note']=''
        for m in data['members']:m['reference']=''
    if cause=='early_noncompletion':data['members'][3]['verified_on']='2026-06-01'
    if cause=='undocumented_exit':data['members'][4]['exit_on']=None
    if cause=='unknown_outcome':data['members'][0].update(outcome='unknown',completed_on=None)
    result=s.calculate(data,AS_OF);assert result['status']=='needs_data' and result['rate'] is None and result['issues']

def test_ongoing_empty_real_zero_and_no_completion_flag_inference():
    data=ledger();data['deadline']='2027-06-30'
    assert s.calculate(data,AS_OF)['status']=='ongoing' and s.calculate(data,AS_OF)['rate'] is None
    data={'expected_admissions':0,'deadline':'2026-06-30','members':[]}
    assert s.calculate(data,AS_OF)['status']=='empty' and s.calculate(data,AS_OF)['rate'] is None
    data=ledger()
    for m in data['members']:
        m.update(multiple_exit=False,exit_on=None,outcome='not_graduated',completed_on=None,verified_on='2026-07-01',is_completed=True)
    assert s.calculate(data,AS_OF)['rate']==0
    data['members'][0].update(outcome='unknown',verified_on=None)
    assert s.calculate(data,AS_OF)['rate'] is None

def test_deadline_is_inclusive_and_same_day_noncompletion_is_not_final():
    data=ledger();data['deadline']=AS_OF.isoformat()
    assert s.calculate(data,AS_OF)['status']=='ongoing'
    assert s.calculate(data,AS_OF)['rate'] is None
    data=ledger();data['members'][3]['verified_on']=data['deadline']
    assert s.calculate(data,AS_OF)['rate'] is None
    assert s.calculate(data,AS_OF)['counts']['unknown']==1

@pytest.mark.parametrize('cause',['duplicate_enrollment','duplicate_id','future','bad_dates','ungraduated_date','exit_without_flag'])
def test_invalid_edits_are_rejected(cause):
    db,_,admin,*_=setup();ctx=run(s.editor(db,admin,str(B)));payload=body(ctx)
    if cause=='duplicate_enrollment':payload.members[1].enrollment_no=payload.members[0].enrollment_no.lower()
    if cause=='duplicate_id':payload.members[1].id=payload.members[0].id
    if cause=='future':payload.members[0].completed_on=date(2099,1,1)
    if cause=='bad_dates':payload.members[0].completed_on=date(2020,1,1)
    if cause=='ungraduated_date':payload.members[0].outcome='unknown'
    if cause=='exit_without_flag':payload.members[0].exit_on=date(2025,1,1)
    with pytest.raises(HTTPException):run(s.save(db,admin,str(B),payload))
    assert not db.database[s.COLLECTION].count_documents({})

def test_save_reload_stale_edit_scope_and_historical_records_are_independent_of_live_roster():
    db,_,admin,teacher,*_=setup();ctx=run(s.editor(db,admin,str(B)));payload=body(ctx)
    result=run(s.save(db,admin,str(B),payload));assert result['revision']==1
    assert run(s.editor(db,admin,str(B)))['cohort']['members'][0]['name']=='Graduate 1'
    with pytest.raises(HTTPException) as error:run(s.save(db,admin,str(B),payload))
    assert error.value.status_code==409
    with pytest.raises(HTTPException):run(s.editor(db,teacher,str(B)))
    assert len(run(s.editor(db,admin,str(B)))['cohort']['members'])==5
    with pytest.raises(HTTPException):run(s.read(db,admin,programme=str(FOREIGN)))

def test_named_data_is_audited_and_frozen_exports_keep_original_cohort_rate(monkeypatch):
    from app.api.routers import graduation_success as router
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    monkeypatch.setattr(s,'today',lambda:AS_OF)
    db,_,admin,teacher,*_=setup();identity=deepcopy(admin);ctx=run(s.editor(db,admin,str(B)));payload=body(ctx);run(s.save(db,admin,str(B),payload))
    old=run(s.read(db,admin));again=run(s.read(db,admin));assert old['report_id']==again['report_id']
    assert 'Graduate 1' not in json.dumps(s.view(old)) and '_members' not in json.dumps(s.view(old))
    payload.revision=1;payload.members[2].completed_on=date(2026,6,30);run(s.save(db,admin,str(B),payload))
    current=run(s.read(db,admin));assert current['batches'][0]['rate']==75
    frozen=run(s.read(db,admin,report_id=old['report_id']));assert frozen['batches'][0]['rate']==50
    book=load_workbook(io.BytesIO(s.workbook(frozen)));assert book['Cohort success']['M2'].value==50
    app=FastAPI();app.include_router(router.router);app.dependency_overrides[get_database]=lambda:db;app.dependency_overrides[get_current_identity]=lambda:identity
    async def scenario():
        async with AsyncClient(transport=ASGITransport(app=app),base_url='http://test') as client:
            response=await client.get('/reports/graduation-success/students',params={'batch_id':str(B),'report_id':old['report_id']})
            assert response.status_code==200 and response.headers['cache-control']=='no-store' and 'Graduate 1' in response.text
            export=await client.get('/reports/graduation-success/export',params={'report_id':old['report_id']});assert export.status_code==200
            identity.update(teacher)
            assert (await client.get('/reports/graduation-success')).status_code==403
            identity.update(admin)
            async def deny(*args,**kwargs):raise HTTPException(503,'Audit unavailable')
            monkeypatch.setattr(router,'record_access',deny)
            denied=await client.get('/reports/graduation-success/students',params={'batch_id':str(B),'report_id':old['report_id']})
            assert denied.status_code==503 and 'Graduate 1' not in denied.text
    run(scenario())

def test_source_publication_race_preserves_last_snapshot(monkeypatch):
    monkeypatch.setattr(s,'today',lambda:AS_OF)
    db,_,admin,*_=setup();ctx=run(s.editor(db,admin,str(B)));payload=body(ctx);run(s.save(db,admin,str(B),payload));old=run(s.read(db,admin))
    payload.revision=1;payload.evidence_note='New reference';run(s.save(db,admin,str(B),payload))
    original=s.report_store.publish
    async def racing(*args,**kwargs):
        await db['graduation_source_revisions'].update_one({'_id':str(I)},{'$inc':{'revision':1}})
        return await original(*args,**kwargs)
    monkeypatch.setattr(s.report_store,'publish',racing)
    with pytest.raises(HTTPException):run(s.read(db,admin))
    assert run(s.report_store.latest_id(db,I,s.digest([str(I),{'programme':None,'department':None,'batch':None},s.RULES]),s.KIND))==old['report_id']

def test_html_and_formula_strings_stay_literal_and_weighted_scope_is_explicit(monkeypatch):
    monkeypatch.setattr(s,'today',lambda:AS_OF)
    db,_,admin,*_=setup();ctx=run(s.editor(db,admin,str(B)));payload=body(ctx);payload.members[0].name='=SUM(1,2)';payload.members[0].reference='<script>x</script>'
    run(s.save(db,admin,str(B),payload));report=run(s.read(db,admin));book=load_workbook(io.BytesIO(s.workbook(report)))
    assert book['Student evidence']['B2'].data_type=='s'
    markup=s.pdf_html(report);assert '<script>' not in markup
    assert s.view(report)['summary']['weighted_rate']==50

def test_wrapper_and_new_day_invalidate_just_the_required_snapshot(monkeypatch):
    from app.db.reporting import Database
    raw,_,admin,*_=setup();db=Database(raw);monkeypatch.setattr(s,'today',lambda:AS_OF)
    ctx=run(s.editor(db,admin,str(B)));run(s.save(db,admin,str(B),body(ctx)))
    old=run(s.read(db,admin));assert raw.database.report_outbox.count_documents({})==0
    monkeypatch.setattr(s,'today',lambda:date(2026,12,12));fresh=run(s.read(db,admin))
    assert fresh['report_id']!=old['report_id'] and fresh['as_of']=='2026-12-12'

def test_roster_convenience_uses_only_explicit_or_unambiguous_batch_membership():
    db,sid,admin,_,_,_,members=setup()
    db.database.studentDetails.update_one({'_id':ObjectId(members[0])},{'$unset':{'batch_id':''}})
    assert members[0] in {r['student_id'] for r in run(s.editor(db,admin,str(B)))['candidates']}
    other_subject=db.database.subjectDetails.insert_one({'institute_id':I,'programme_id':P,'batch_id':ObjectId()}).inserted_id
    db.database.StudentSubjectRelationModel.insert_one({'subject_id':other_subject,'student_id':ObjectId(members[0])})
    assert members[0] not in {r['student_id'] for r in run(s.editor(db,admin,str(B)))['candidates']}

def test_cohort_save_rolls_back_when_access_audit_cannot_be_written(monkeypatch):
    from tests.report_store_fakes import Collection
    db,_,admin,*_=setup();ctx=run(s.editor(db,admin,str(B)));payload=body(ctx)
    async def insert(self,doc,**kwargs):
        if self.name==s.ACCESS_LOG:raise HTTPException(503,'Audit unavailable')
        kwargs.pop('session',None);return self.collection.insert_one(doc,**kwargs)
    monkeypatch.setattr(Collection,'insert_one',insert,raising=False)
    with pytest.raises(HTTPException):run(s.save(db,admin,str(B),payload))
    assert db.database[s.COLLECTION].count_documents({})==0
    assert db.database.graduation_source_revisions.count_documents({})==0
    assert not db.database.batchDetails.find_one({'_id':B}).get('graduation_write_revision')


def test_bulk_loaded_batch_gets_a_rate_from_semester_results_until_records_are_saved():
    import asyncio
    from tests.test_semester_comparison import setup as results_world
    from tests.test_report_co_register import B,P
    db,identity,ids,_=results_world()
    db.database.batchDetails.update_one({'_id':B},{'$set':{'end_year':2025}})
    db.database.programmeDetails.update_one({'_id':P},{'$set':{'total_semesters':2}})
    report=s.view(asyncio.run(s.read(db,identity,batch=str(B))))
    row=report['batches'][0]
    assert row['status']=='ready' and row['automatic'] and row['deadline']=='2025-06-30'
    assert row['denominator']==len(ids) and row['counts']['on_time']+row['counts']['not_graduated']==len(ids)
    assert row['rate']==round(row['counts']['on_time']/len(ids)*100,2) and report['summary']['weighted_rate']==row['rate']
    assert db.database[s.COLLECTION].count_documents({})==0  # nothing is saved
    editor=asyncio.run(s.editor(db,identity,str(B)))
    assert editor['suggested_deadline']=='2025-06-30' and {c['results'] for c in editor['candidates']}<={'all_passed','has_failures','incomplete'}
    passed=sum(c['results']=='all_passed' for c in editor['candidates']);assert passed==row['counts']['on_time']
    db.database.academic_transcripts.update_many({}, {'$unset':{'demo_seed':''}})
    db.database.report_source_revisions.update_many({}, {'$inc':{'revision':1}})
    row=s.view(asyncio.run(s.read(db,identity,batch=str(B))))['batches'][0]
    assert row['status']=='needs_data' and not row['automatic'] and row['rate'] is None


def test_calculated_batch_still_studying_shows_no_missing_record_warning():
    ledger={'automatic':True,'deadline':'2027-06-30','expected_admissions':1,'evidence_note':'Semester results','members':[
        {'id':'a'*32,'name':'A','enrollment_no':'1','admission_route':'first_year','outcome':'not_graduated','verified_on':'2027-07-01','multiple_exit':False,'reference':'Semester results'}]}
    from datetime import date
    row=s.calculate(ledger,date(2026,12,17));assert row['status']=='ongoing' and row['issues']==[] and row['rate'] is None
