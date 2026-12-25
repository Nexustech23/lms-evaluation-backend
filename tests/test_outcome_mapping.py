"""Offline editor save/reload, scope/CAS validation and downstream PSO math."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock
import pytest
from bson import ObjectId
from fastapi import HTTPException,FastAPI
from httpx import AsyncClient,ASGITransport
from app.services import outcome_mapping as service,report_pso_attainment as pso
from app.api.routers import institute_hierarchy as router
from app.api.deps import get_current_identity
from app.db.mongodb import get_database
from tests.test_report_co_register import world,I,P,OTHER
from tests.test_report_direct_po import fixture as source_fixture

def run(task):return asyncio.run(task)

@pytest.fixture
def setup():
    db=world(0);uid,admin,fid,other_uid,other_fid=[ObjectId() for _ in range(5)]
    db.database.users.insert_many([{'_id':uid,'role':3,'fullName':'Assigned teacher'},
        {'_id':other_uid,'role':3},{'_id':admin,'role':2}])
    db.database.instituteDetails.update_one({'_id':I},{'$set':{'user_id':admin}})
    db.database.facultyDetails.insert_many([{'_id':fid,'user_id':uid,'institute_id':I},{'_id':other_fid,'user_id':other_uid,'institute_id':I}])
    db.database.programmeDetails.update_one({'_id':P},{'$set':{'po':[{'po_code':'PO1','description':'General knowledge'}],
        'pso':[{'pso_code':'PSO1','description':'Specialist knowledge'},{'pso_code':'PSO2','description':'Specialist tools'}]}})
    source,_=source_fixture();course=source['courses'][0]
    sid=db.database.subjectDetails.insert_one({'institute_id':I,'programme_id':P,'faculty_id':fid,'subject_name':'Physics',
        'co':[{'co_code':'CO1','description':'First concept','threshold':60},{'co_code':'CO2','description':'Second concept'}],
        'co_po_matrix':{'CO1':{'PO1':2},'CO2':{'PO1':0}}}).inserted_id
    course['id']=str(sid);source['courses']=[course]
    return db,str(sid),{'user_id':str(uid),'role':3},{'user_id':str(admin),'role':2},{'user_id':str(other_uid),'role':3},source

def payload(row,matrix=None):
    return service.MappingUpdate(token=row['token'],co_list=row['subject']['co'],co_po_matrix=matrix if matrix is not None else row['subject']['co_po_matrix'])

def test_assigned_faculty_create_save_reload_and_calculate(setup):
    db,sid,teacher,_,_,source=setup
    before=run(service.read(db,teacher,sid));assert len(before['pso'])==2
    matrix=deepcopy(before['subject']['co_po_matrix'])
    matrix['CO1'].update(PSO1=3,PSO2=0);matrix['CO2'].update(PSO1=1,PSO2=0)
    saved=run(service.save(db,teacher,sid,payload(before,matrix)))
    loaded=run(service.read(db,teacher,sid))
    assert loaded['token']==saved['token']!=before['token']
    assert loaded['subject']['co_po_matrix']==matrix
    assert loaded['subject']['co'][0]['threshold']==60
    mapping=run(pso.mappings(db,I));report=pso.compose(source,mapping,{'value':60})
    assert report['courses'][0]['po']['PSO1']['percent']==75
    assert report['courses'][0]['po']['PSO2']['status']=='not_mapped'
    assert loaded['subject']['co_po_matrix']['CO1']['PO1']==2

def test_blank_and_zero_are_distinct_and_do_not_invent_results(setup):
    db,sid,teacher,_,_,source=setup;row=run(service.read(db,teacher,sid))
    matrix=deepcopy(row['subject']['co_po_matrix']);matrix['CO1']['PSO1']=0
    loaded=run(service.save(db,teacher,sid,payload(row,matrix)))
    assert loaded['subject']['co_po_matrix']['CO1']['PSO1']==0
    assert 'PSO1' not in loaded['subject']['co_po_matrix']['CO2']
    mapping=run(pso.mappings(db,I));report=pso.compose(source,mapping)
    assert report['courses'][0]['status']=='needs_configuration'
    assert report['courses'][0]['po']['PSO1']['percent'] is None

@pytest.mark.parametrize('value',[None,True,-1,4,1.5,'3',float('inf')])
def test_invalid_weights_reject_without_mutation(setup,value):
    db,sid,teacher,*_=setup;before=run(service.read(db,teacher,sid))
    matrix=deepcopy(before['subject']['co_po_matrix']);matrix['CO1']['PSO1']=value
    with pytest.raises(HTTPException) as exc:run(service.save(db,teacher,sid,payload(before,matrix)))
    assert exc.value.status_code==422
    assert run(service.read(db,teacher,sid))['token']==before['token']

@pytest.mark.parametrize('cause',['unknown_pso','unknown_co','duplicate_co','duplicate_pso','stale','programme_changed'])
def test_invalid_or_stale_edits_fail_atomically(setup,cause):
    db,sid,teacher,*_=setup;row=run(service.read(db,teacher,sid));body=payload(row).model_dump()
    if cause=='unknown_pso':body['co_po_matrix']['CO1']['PSO9']=2
    if cause=='unknown_co':body['co_po_matrix']['CO9']={'PSO1':2}
    if cause=='duplicate_co':body['co_list'].append({'co_code':'co 1','description':'Duplicate'})
    if cause=='duplicate_pso':body['co_po_matrix']['CO1'].update({'PSO1':2,'PSO 1':1})
    if cause=='stale':body['token']='f'*64
    if cause=='programme_changed':db.database.programmeDetails.update_one({'_id':P},{'$set':{'pso':[]}})
    with pytest.raises(HTTPException):run(service.save(db,teacher,sid,service.MappingUpdate(**body)))
    assert db.database.subjectDetails.find_one({'_id':ObjectId(sid)})['co_po_matrix']==row['subject']['co_po_matrix']

def test_scope_guards_and_admin_access(setup):
    db,sid,teacher,admin,unassigned,_=setup
    assert run(service.read(db,admin,sid))['pso']
    for identity in [unassigned,{'user_id':str(ObjectId()),'role':4},{'user_id':str(ObjectId()),'role':2}]:
        with pytest.raises(HTTPException):run(service.read(db,identity,sid))
    db.database.subjectDetails.update_one({'_id':ObjectId(sid)},{'$set':{'institute_id':OTHER}})
    with pytest.raises(HTTPException):run(service.read(db,teacher,sid))

def test_no_pso_definitions_does_not_copy_po_definitions(setup):
    db,sid,teacher,*_=setup;db.database.programmeDetails.update_one({'_id':P},{'$set':{'pso':[]}})
    row=run(service.read(db,teacher,sid));assert row['pso']==[] and row['po']
    matrix=deepcopy(row['subject']['co_po_matrix']);matrix['CO1']['PSO1']=3
    with pytest.raises(HTTPException):run(service.save(db,teacher,sid,payload(row,matrix)))

def test_existing_programme_editor_psos_in_generic_po_list_are_editable(setup):
    db,sid,teacher,*_=setup
    db.database.programmeDetails.update_one({'_id':P},{'$set':{'pso':[],
        'po':[{'po_code':'PO1','description':'General'}, {'po_code':'PSO1','description':'Specialist'}]}})
    row=run(service.read(db,teacher,sid))
    assert [r['po_code'] for r in row['po']]==['PO1']
    assert [r['pso_code'] for r in row['pso']]==['PSO1']
    matrix=deepcopy(row['subject']['co_po_matrix']);matrix['CO1']['PSO1']=3;matrix['CO2']['PSO1']=0
    saved=run(service.save(db,teacher,sid,payload(row,matrix)))
    assert saved['subject']['co_po_matrix']['CO1']['PSO1']==3

def test_repeated_save_does_not_invalidate_reports_and_co_edits_keep_history(setup):
    from app.db.reporting import Database
    raw,sid,teacher,*_=setup;db=Database(raw)
    row=run(service.read(db,teacher,sid));unchanged=run(service.save(db,teacher,sid,payload(row)))
    assert unchanged['token']==row['token'] and raw.database.report_outbox.count_documents({})==0
    body=payload(row).model_dump();body['co_list'][0]['description']='Revised concept'
    run(service.save(db,teacher,sid,service.MappingUpdate(**body)))
    saved=raw.database.subjectDetails.find_one({'_id':ObjectId(sid)})
    assert saved['co_register_revision']==1 and saved['co_register_history'][0]['version']==1
    assert saved['co_register_history'][0]['before']['co'][0]['description']=='First concept'

def test_http_faculty_save_reload_forbidden_metadata_and_outbox(setup,monkeypatch):
    from app.db.reporting import Database
    db,sid,teacher,*_=setup;wrapped=Database(db)
    app=FastAPI();app.include_router(router.router)
    app.dependency_overrides[get_database]=lambda:wrapped
    app.dependency_overrides[get_current_identity]=lambda:teacher
    monkeypatch.setattr(router,'bust_institute_hierarchy',AsyncMock())
    async def scenario():
        async with AsyncClient(transport=ASGITransport(app=app),base_url='http://test') as client:
            url=f'/subject/{sid}/outcome-mapping'
            response=await client.get(url);assert response.status_code==200 and response.headers['cache-control']=='no-store'
            body=payload(response.json()).model_dump();body['co_po_matrix']['CO1']['PSO1']=2
            response=await client.put(url,json=body);assert response.status_code==200,response.text
            reloaded=(await client.get(url)).json()
            assert reloaded['subject']['co_po_matrix']['CO1']['PSO1']==2
            assert db.database.report_outbox.count_documents({'institute_id':str(I)})>=1
            assert (await client.put(url,json={**body,'credits':99})).status_code==422
            assert (await client.put(url,json=body)).status_code==409
    run(scenario())
