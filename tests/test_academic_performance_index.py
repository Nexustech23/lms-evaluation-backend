import asyncio,io
from copy import deepcopy
import pytest
from bson import ObjectId
from fastapi import FastAPI,HTTPException
from httpx import AsyncClient,ASGITransport
from openpyxl import load_workbook
from app.services import academic_performance_index as s
from tests.test_semester_comparison import setup as original
from tests.test_report_co_register import I,P,D,B,OTHER,FOREIGN

def run(c):return asyncio.run(c)
def setup():
    db,identity,ids,courses=original()
    db.database.batchDetails.update_one({'_id':B},{'$set':{'end_year':2025,'batch_name':'DS 2021–2025 (QA)'}})
    db.database.programmeDetails.update_one({'_id':P},{'$set':{'total_semesters':2}})
    return db,identity,ids
def snapshot(db,**kwargs):return run(s.read(db,I,str(P),str(D),end_year=2025,mode='demo',**kwargs))

def test_reference_formula_and_rounding():
    rows=[dict(year=2023+i,**s.calculate([x]*y,z,10)) for i,(x,y,z) in enumerate([(7.21,38,39),(7.53,62,69),(6.98,160,171)])]
    assert [r['api'] for r in rows]==[7.03,6.77,6.53]
    assert s.average(rows)==6.78
    assert s.calculate([0]*10,10,10)['api']==0

@pytest.mark.parametrize('values,z,state', [([],0,'zero_denominator'),([],12,'no_successful'),([9]*3,12,'suppressed'),([],5,'suppressed'),([float('nan')]*10,12,'invalid_metric'),([11]*10,12,'invalid_metric')])
def test_invalid_and_small_denominators(values,z,state):
    row=s.calculate(values,z,10);assert row['state']==state and row['api'] is None

def test_ratio_and_comparable_three_years():
    with pytest.raises(HTTPException):s.calculate([8]*12,11,10)
    rows=[dict(year=y,state='ready',api=8,basis='cgpa',scale=10,mode='demo') for y in (2023,2024,2025)]
    assert s.average(rows)==8
    for patch in ({'year':2028},{'basis':'percentage'},{'scale':100},{'mode':'institution'},{'state':'needs_evidence'},{'department_id':'another-department'}):
        changed=deepcopy(rows);changed[0].update(patch);assert s.average(changed) is None

def test_complete_cohort_missing_years_and_private_names():
    db,_,ids=setup();data=snapshot(db);row=data['rows'][-1]
    assert row['y']==11 and row['z']==12 and row['x']==9.9 and row['api']==9.08
    assert data['average_api'] is None and data['rows'][0]['state']=='missing_year'
    assert '_students' not in s.public(data) and 'Student 1' not in str(s.public(data))
    assert len(data['_students'])==12 and len(data['_students'][0]['history'])==2
    assert snapshot(db)['report_id']==data['report_id']
    assert s.students(data,2025,'R002','successful')['total']==1

@pytest.mark.parametrize('problem',['duplicate','stale','missing','missing_metric','percentage'])
def test_bad_source_blocks_publication_not_a_false_failure(problem):
    db,*_=setup();query={'student_id':'EN002','semester_no':2};record=db.database.academic_transcripts.find_one(query)
    if problem=='duplicate':record.pop('_id');db.database.academic_transcripts.insert_one(record)
    elif problem=='stale':db.database.academic_transcripts.update_one(query,{'$set':{'cgpa_stale':True}})
    elif problem=='missing':db.database.academic_transcripts.delete_one(query)
    elif problem=='missing_metric':db.database.academic_transcripts.update_one(query,{'$unset':{'cgpa':''}})
    row=snapshot(db,basis='percentage' if problem=='percentage' else 'cgpa')['rows'][-1]
    assert row['api'] is None and row['y'] is None and row['state']=='needs_evidence'

def test_institution_requires_evidence_and_rejects_synthetic_results():
    db,identity,ids=setup()
    def read():return run(s.read(db,I,str(P),str(D),end_year=2025,mode='institution',refresh=True))
    assert any('evidence' in x for x in read()['rows'][-1]['issues'])
    db.database[s.EVIDENCE].insert_one({'_id':B,'institute_id':I,'basis':'cgpa','verified_on':'2025-12-01','reference':'Final result register','members':[dict(student_id=str(sid),appeared=True,outcome='successful',clearance_confirmed=True) for sid in ids]})
    assert read()['rows'][-1]['api'] is None
    db.database.academic_transcripts.update_many({}, {'$unset':{'demo_seed':''}})
    result=read();assert result['rows'][-1]['y']==12 and result['rows'][-1]['api']==9.9
    db.database[s.EVIDENCE].update_one({'_id':B},{'$set':{'members.0.clearance_confirmed':False}})
    assert read()['rows'][-1]['state']=='needs_evidence'

def test_ownership_pins_and_source_revision():
    db,*_=setup();data=snapshot(db)
    with pytest.raises(HTTPException):run(s.read(db,OTHER,str(P),end_year=2025,mode='demo'))
    with pytest.raises(HTTPException):run(s.read(db,I,str(P),str(D),end_year=2025,mode='institution',report_id=data['report_id']))
    db.database.report_source_revisions.update_one({'_id':str(I)},{'$inc':{'revision':1}})
    pinned=run(s.read(db,I,str(P),str(D),end_year=2025,mode='demo',report_id=data['report_id']))
    assert pinned['stale'] and snapshot(db)['report_id']!=data['report_id']

def test_export_same_snapshot_filtered_names_and_formula_injection():
    db,*_=setup();data=snapshot(db);data['_students'][1]['name']='=HYPERLINK("bad")'
    book=load_workbook(io.BytesIO(s.workbook(data,True,2025,'R002','successful')))
    assert book['Student evidence'].max_row==2 and book['Student evidence']['A2'].data_type=='s'
    assert book.active['G4'].value==9.08
    assert data['report_id'] in s.pdf_html(data) and 'Student 1' not in s.pdf_html(data)

def test_evidence_save_cas_and_roster_checks():
    db,identity,ids=setup();actor=identity['user_id'];editor=run(s.editor(db,I,actor,str(B)))
    body=dict(context_token=editor['context_token'],revision=0,basis='cgpa',verified_on='2025-12-01',reference='Result register 2025',members=[dict(student_id=str(sid),appeared=True,outcome='unsuccessful') for sid in ids])
    # A revision row is created by report publication in normal use.
    snapshot(db);editor=run(s.editor(db,I,actor,str(B)));body['context_token']=editor['context_token']
    assert run(s.save_evidence(db,I,actor,str(B),s.EvidenceWrite(**body)))['revision']==1
    with pytest.raises(HTTPException):run(s.save_evidence(db,I,actor,str(B),s.EvidenceWrite(**body)))
    assert db.database.reportAccessLog.count_documents({'action':'update'})==1
    assert db.database.batchDetails.find_one({'_id':B})['api_evidence_revision']==1
    from fastapi.encoders import jsonable_encoder
    assert jsonable_encoder(run(s.editor(db,I,actor,str(B))))['evidence']['revision']==1

def test_router_auth_named_audit_and_exports():
    from app.api.routers import academic_performance_index as r
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    db,identity,ids=setup();app=FastAPI();app.include_router(r.router)
    app.dependency_overrides[get_database]=lambda:db;app.dependency_overrides[get_current_identity]=lambda:identity
    async def check():
        async with AsyncClient(transport=ASGITransport(app=app),base_url='http://test') as client:
            params=dict(programme=str(P),department=str(D),end_year=2025,mode='demo')
            response=await client.get('/reports/academic-performance-index',params=params);assert response.status_code==200,response.text
            data=response.json();assert '_students' not in data
            params['report_id']=data['report_id']
            response=await client.get('/reports/academic-performance-index/students',params=params);assert response.status_code==200,response.text
            assert response.headers['cache-control']=='no-store' and len(response.json()['items'])==8
            response=await client.get('/reports/academic-performance-index/export',params={**params,'named':True,'search':'R002'});assert response.status_code==200,response.text
            assert db.database.reportAccessLog.count_documents({'action':'export'})==1
            identity['role']=4
            assert (await client.get('/reports/academic-performance-index',params=params)).status_code==403
    run(check())

def test_failed_generation_preserves_last_published_snapshot(monkeypatch):
    db,*_=setup();saved=snapshot(db)
    async def changed(*a,**kw):raise s.report_outbox.SourceChanged()
    monkeypatch.setattr(s.report_outbox,'fence',changed)
    with pytest.raises(HTTPException) as error:snapshot(db,refresh=True)
    assert error.value.status_code==409 and snapshot(db)['report_id']==saved['report_id']

def test_source_change_invalidates_evidence_editor_and_does_not_write():
    db,identity,ids=setup();snapshot(db);editor=run(s.editor(db,I,identity['user_id'],str(B)))
    body=s.EvidenceWrite(context_token=editor['context_token'],revision=0,basis='cgpa',verified_on='2025-12-01',reference='Result register',members=[dict(student_id=str(sid),appeared=True,outcome='unsuccessful') for sid in ids])
    db.database.report_source_revisions.update_one({'_id':str(I)},{'$inc':{'revision':1}})
    with pytest.raises(HTTPException) as error:run(s.save_evidence(db,I,identity['user_id'],str(B),body))
    assert error.value.status_code==409 and db.database.academicPerformanceEvidence.count_documents({})==0

def test_names_fail_closed_when_audit_cannot_be_written(monkeypatch):
    from app.api.routers import academic_performance_index as router
    db,identity,ids=setup();saved=snapshot(db)
    async def blocked(*a,**kw):raise HTTPException(503,'Audit unavailable')
    monkeypatch.setattr(router,'record_access',blocked)
    from fastapi import Response
    with pytest.raises(HTTPException) as error:run(router.students(Response(),saved['report_id'],selected=saved['scope'],identity=identity,db=db,year=None,search='',status='all',page=1))
    assert error.value.status_code==503

@pytest.mark.parametrize('change',[{'reference':''},{'verified_on':'2099-01-01'},{'basis':'percentage'},{'members':[]}])
def test_malformed_institutional_evidence_cannot_publish(change):
    db,identity,ids=setup();db.database.academic_transcripts.update_many({}, {'$unset':{'demo_seed':''}})
    evidence={'_id':B,'institute_id':I,'basis':'cgpa','verified_on':'2025-12-01','reference':'Register','members':[dict(student_id=str(sid),appeared=True,outcome='successful',clearance_confirmed=True) for sid in ids]}
    evidence.update(change);db.database.academicPerformanceEvidence.insert_one(evidence)
    data=run(s.read(db,I,str(P),str(D),end_year=2025,mode='institution'))
    assert data['rows'][-1]['api'] is None and data['average_api'] is None

def test_percentage_requires_explicit_metric_and_finite_values():
    db,*_=setup();db.database.academic_transcripts.update_many({'semester_no':2},{'$set':{'final_percentage':86.5}})
    row=snapshot(db,basis='percentage')['rows'][-1]
    assert row['x']==86.5 and row['scale']==100 and row['api']==79.29

def test_evidence_roster_must_be_exact_and_future_year_is_projection():
    with pytest.raises(ValueError):s.Member(student_id='unconfirmed')
    with pytest.raises(ValueError):s.Member(student_id='unconfirmed',appeared=None)
    db,identity,ids=setup();editor=run(s.editor(db,I,identity['user_id'],str(B)))
    body=s.EvidenceWrite(context_token=editor['context_token'],revision=0,basis='cgpa',verified_on='2025-12-01',reference='Result register',members=[])
    with pytest.raises(HTTPException) as error:run(s.save_evidence(db,I,identity['user_id'],str(B),body))
    assert error.value.status_code==422
    db.database.batchDetails.update_one({'_id':B},{'$set':{'end_year':2099}})
    assert run(s.read(db,I,str(P),end_year=2099,mode='demo'))['rows'][-1]['projected']
    assert run(s.read(db,I,str(P),end_year=2099,mode='institution'))['rows'][-1]['api'] is None
    assert run(s.resolve(db,I,str(P).upper(),str(D).upper(),end_year=2099,mode='demo'))['scope']['department']==str(D)


def test_percentage_basis_says_plainly_when_percentages_are_not_recorded():
    db,_,_=setup();row=snapshot(db,basis='percentage')['rows'][-1]
    assert row['api'] is None and row['issues'][0].startswith('Final percentage is not recorded')
    assert not any('need their results' in i for i in row['issues'])


def test_editor_hints_each_students_results_without_saving_anything():
    db,identity,ids=setup();before=db.database[s.EVIDENCE].count_documents({})
    editor=run(s.editor(db,I,identity['user_id'],str(B)))
    hints={r['_id']:r['results'] for r in editor['roster']}
    assert set(hints.values())<={'all_passed','has_failures','incomplete'} and 'all_passed' in hints.values()
    data=snapshot(db);people={p['id']:p for p in data['_students']}
    for sid,hint in hints.items():
        failed=any(h['status']=='failed' for h in people[sid]['history'])
        assert (hint=='has_failures')==failed or hint=='incomplete'
    assert db.database[s.EVIDENCE].count_documents({})==before


def test_automatic_mode_calculates_bulk_loaded_batches_and_needs_records_for_real_ones():
    db,_,ids=setup()
    def read():return run(s.read(db,I,str(P),str(D),end_year=2025,refresh=True))
    row=read()['rows'][-1]
    assert row['state']=='ready' and row['api']==9.08 and row['mode']=='demo'
    assert 'synthetic' not in s.pdf_html(read()).lower() and 'demo' not in s.METHOD.lower()
    db.database.academic_transcripts.update_many({}, {'$unset':{'demo_seed':''}})
    row=read()['rows'][-1]
    assert row['mode']=='institution' and row['api'] is None and any('evidence' in i for i in row['issues'])
