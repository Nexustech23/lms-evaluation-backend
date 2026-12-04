"""CO maintenance validation, isolation, concurrency, history and reminder tests. Offline only."""
import asyncio
from datetime import timedelta
from bson import ObjectId
import pytest
from fastapi import HTTPException
from app.services import co_register_maintenance as m
from app.services import report_co_register as register
from tests.test_report_co_register import world, I, OTHER, P, D, B

def run(coro): return asyncio.run(coro)

def setup():
    db=world(3); subject=db.database.subjectDetails.find_one({'subject_code':'S0'}); sid=str(subject['_id'])
    user, faculty, actor=ObjectId(),ObjectId(),ObjectId()
    db.database.users.insert_many([{'_id':user,'institute_id':I,'role':3,'fullName':'Demo Faculty'},
        {'_id':actor,'institute_id':I,'role':2,'fullName':'Demo Admin'}])
    db.database.facultyDetails.insert_one({'_id':faculty,'institute_id':I,'user_id':user,'is_active':True})
    db.database.subjectDetails.update_one({'_id':subject['_id']},{'$set':{'faculty_id':faculty}})
    return db,sid,str(faculty),{'user_id':str(actor),'role':2}

def payload(data, **changes):
    return m.MaintenanceUpdate(token=data['token'],owner_id=data['settings'].get('owner_id'),**changes)

def test_read_is_honest_and_has_no_write_side_effects():
    db,sid,owner,_=setup();data=run(m.detail(db,I,sid))
    assert data['owner']['name']=='Demo Faculty' and data['settings']['owner_id']==owner
    assert data['history']==[] and data['history_total']==0 and data['review_state']=='unscheduled'
    assert 'co_register_revision' not in db.database.subjectDetails.find_one({'_id':ObjectId(sid)})
    assert register.outcome_rows([])[1]=='missing'

def test_save_preserves_grading_fields_and_records_atomic_before_after():
    db,sid,owner,actor=setup();data=run(m.detail(db,I,sid));original=db.database.subjectDetails.find_one({'_id':ObjectId(sid)})
    result=run(m.save(db,I,sid,payload(data,reviewed_on=m.today(),review_due=m.today()+timedelta(days=10),
        metadata=[{'code':'CO1','bloom':'Apply','topic':'Algorithms','unit':'1'}],note='Initial metadata'),actor))
    assert result['review_state']=='due_soon' and result['history_total']==1
    entry=result['history'][0];assert entry['by']=='Demo Admin' and entry['before']['settings']=={}
    assert entry['after']['settings']['metadata'][0]['bloom']=='Apply'
    saved=db.database.subjectDetails.find_one({'_id':ObjectId(sid)})
    assert saved['co']==original['co'] and saved['faculty_id']==original['faculty_id']
    assert result['token']!=data['token']
    with pytest.raises(HTTPException) as error:run(m.save(db,I,sid,payload(data),actor))
    assert error.value.status_code==409

def test_co_editor_changes_also_capture_statement_history():
    db,sid,owner,actor=setup();before=run(m.detail(db,I,sid))
    run(m.versioned_update(db,I,sid,{'co':[{'co_code':'CO1','description':'Changed definition'}]},actor))
    result=run(m.detail(db,I,sid))
    assert result['history'][0]['before']['co'][0]['description']=='Explain algorithms'
    assert result['history'][0]['after']['co'][0]['description']=='Changed definition'
    with pytest.raises(HTTPException) as error:run(m.save(db,I,sid,payload(before),actor))
    assert error.value.status_code==409

@pytest.mark.parametrize('changes',[
    {'reviewed_on':m.today()+timedelta(days=1)},
    {'reviewed_on':m.today(),'review_due':m.today()-timedelta(days=1)},
    {'metadata':[{'code':'CO99','bloom':'Apply'}]},
    {'metadata':[{'code':'CO1','bloom':'invented'}]},
    {'metadata':[{'code':'CO1'},{'code':'co1'}]},
])
def test_invalid_dates_and_metadata_do_not_write(changes):
    db,sid,_,actor=setup();data=run(m.detail(db,I,sid))
    with pytest.raises(HTTPException):run(m.save(db,I,sid,payload(data,**changes),actor))
    assert run(m.detail(db,I,sid))['history_total']==0

def test_cross_institute_course_and_owner_are_rejected_without_name_leaks():
    db,sid,_,actor=setup();foreign=db.database.subjectDetails.find_one({'institute_id':OTHER})
    with pytest.raises(HTTPException) as error:run(m.detail(db,I,str(foreign['_id'])))
    assert error.value.status_code==404
    uid,fid=ObjectId(),ObjectId();db.database.users.insert_one({'_id':uid,'institute_id':OTHER,'role':3,'fullName':'Secret Name'})
    db.database.facultyDetails.insert_one({'_id':fid,'institute_id':I,'user_id':uid})
    data=run(m.detail(db,I,sid));assert 'Secret Name' not in str(data)
    request=m.MaintenanceUpdate(token=data['token'],owner_id=str(fid))
    with pytest.raises(HTTPException):run(m.save(db,I,sid,request,actor))

def test_history_retention_noops_and_review_filter():
    db,sid,_,actor=setup()
    for index in range(22):
        data=run(m.detail(db,I,sid))
        run(m.save(db,I,sid,payload(data,review_due=m.today()-timedelta(days=index+1)),actor))
    data=run(m.detail(db,I,sid));assert len(data['history'])==20 and data['history_total']==22
    run(m.save(db,I,sid,payload(data,review_due=m.today()-timedelta(days=22)),actor))
    assert run(m.detail(db,I,sid))['history_total']==22
    report=run(register.build(db,I,review='overdue',grouped=True))
    assert report['courses']['total']==1 and report['reviews']['overdue']==1
    assert report['reviews']['unscheduled']==2
    assert len(run(register.build(db,I,review='overdue',export=True))['courses']['items'])==1

@pytest.mark.parametrize('days,state',[(-1,'overdue'),(0,'due_soon'),(30,'due_soon'),(31,'up_to_date')])
def test_review_boundaries(days,state):
    assert m.review_state({'review_due':(m.today()+timedelta(days=days)).isoformat()})==state

def test_http_metadata_save_role_validation_and_foreign_course(monkeypatch):
    import httpx
    from app.main import app
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    async def noop(*args,**kwargs): pass
    monkeypatch.setattr('app.api.routers.institute_hierarchy.bust_institute_hierarchy',noop)
    db,sid,owner,identity=setup();db.database.instituteDetails.update_one({'_id':I},{'$set':{'user_id':ObjectId(identity['user_id'])}})
    previous=app.dependency_overrides.copy();app.dependency_overrides[get_database]=lambda:db;app.dependency_overrides[get_current_identity]=lambda:identity
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            path=f'/reports/course-outcome-register/courses/{sid}'
            data=(await client.get(path)).json()
            response=await client.put(path,json={'token':data['token'],'owner_id':owner,'metadata':[{'code':'CO1','topic':'=not a formula'}]})
            assert response.status_code==200 and response.json()['history_total']==1
            assert response.headers['cache-control']=='no-store'
            assert (await client.put(path,json={'token':data['token']})).status_code==409
            assert (await client.put(path,json={'token':response.json()['token'],'approved':True})).status_code==422
            edited=await client.put(f'/subjects/{sid}',json={'co_list':[{'co_code':'CO1','description':'Updated through existing subject editor'}]})
            assert edited.status_code==200
            recorded=(await client.get(path)).json()
            assert recorded['history_total']==2
            assert recorded['history'][0]['after']['co'][0]['description']=='Updated through existing subject editor'
            identity['role']=3
            assert (await client.get(path)).status_code==403
            assert (await client.put(path,json={'token':data['token']})).status_code==403
    try:run(scenario())
    finally:app.dependency_overrides.clear();app.dependency_overrides.update(previous)
