"""Offline state-machine verification. SMTP and snapshot preparation are fakes."""
import asyncio
import hashlib
import smtplib
from datetime import datetime,timedelta,timezone
from unittest.mock import AsyncMock
import pytest
from bson import ObjectId
from fastapi import HTTPException
from pydantic import ValidationError
from app.services import email_reports as service,email_report_content as content
from app.api.routers import reports_email as router
from tests.report_store_fakes import StoreDb

def run(coro):return asyncio.run(coro)

@pytest.fixture
def world(monkeypatch):
    db=StoreDb();iid=ObjectId();uid=ObjectId()
    db.database.instituteDetails.insert_one({'_id':iid,'user_id':uid})
    db.database.users.insert_one({'_id':uid,'role':2,'email':'admin@demo.example.com'})
    monkeypatch.setattr(service,'dispatch',AsyncMock())
    monkeypatch.setattr(service,'delivery_status',lambda:{'ready':True})
    return db,iid,uid

def save(world,**extra):
    db,iid,uid=world
    return run(service.save_schedule(db,iid,uid,service.ScheduleInput(name='Weekly',reports=['consolidated-co'],**extra)))

@pytest.mark.parametrize('extra',[{'reports':['made-up']},{'reports':['direct-po','direct-po']},{'name':'x\ny'},{'weekday':7},{'semester':True},{'time':'25:00'},{'programme':'bad'},{'timezone':'No/SuchZone'}])
def test_input_validation(extra):
    with pytest.raises(ValidationError):service.ScheduleInput(**({'name':'Weekly','reports':['direct-po']}|extra))

def test_ist_next_run_strict():
    config=service.ScheduleInput(name='w',reports=['direct-po']).model_dump()
    exact=datetime(2026,12,7,3,30,tzinfo=timezone.utc)
    assert service.next_run(config,exact)==exact+timedelta(days=7)
    assert service.next_run(config,exact-timedelta(seconds=1))==exact

def test_dst_gap_moves_to_valid_minute():
    config={'weekday':6,'time':'02:30','timezone':'America/New_York'}
    assert service.next_run(config,datetime(2026,3,7,tzinfo=timezone.utc))==datetime(2026,3,8,7,tzinfo=timezone.utc)

def test_foreign_scope_and_optimistic_conflict(world):
    db,iid,uid=world
    with pytest.raises(HTTPException) as exc:save(world,programme=str(ObjectId()))
    assert exc.value.status_code==404
    row=save(world)
    with pytest.raises(HTTPException) as exc:run(service.save_schedule(db,iid,uid,service.ScheduleInput(name='Changed',reports=['direct-po']),row['id'],99))
    assert exc.value.status_code==409
    with pytest.raises(HTTPException):run(service.get_schedule(db,ObjectId(),row['id']))

def test_schedule_default_paused_and_new_enable_disables_legacy(world):
    db,iid,_=world
    assert not save(world)['enabled']
    db.database[service.reports_digest.SETTINGS].insert_one({'institute_id':iid,'enabled':True})
    save(world,enabled=True)
    assert db.database[service.reports_digest.SETTINGS].find_one({'institute_id':iid})['enabled'] is False

def due(world):
    db,_,_=world;schedule=save(world,enabled=True)
    db.database[service.SCHEDULES].update_one({'_id':schedule['id']},{'$set':{'next_run_at':service.now()-timedelta(minutes=1)}})
    run(service.enqueue_due(db));return db.database[service.RUNS].find_one()

def test_due_is_idempotent_and_off_gate_creates_nothing(world,monkeypatch):
    db,_,_=world;job=due(world)
    run(service.enqueue_due(db));assert db.database[service.RUNS].count_documents({})==1
    assert job['mode']=='scheduled'
    monkeypatch.setattr(service,'delivery_status',lambda:{'ready':False})
    db.database[service.SCHEDULES].update_many({}, {'$set':{'next_run_at':service.now()-timedelta(minutes=1)}})
    run(service.enqueue_due(db));assert db.database[service.RUNS].count_documents({})==1

def test_preview_is_never_deliverable(world,monkeypatch):
    db,iid,_=world
    fake=AsyncMock(return_value={'source_revision':5,'text':'Frozen','subject':'Report','html':'<p>Frozen</p>'})
    monkeypatch.setattr(content,'prepare',fake)
    job=run(service.preview(db,iid,service.ScheduleInput(name='Preview',reports=['direct-po'])))
    run(service.prepare_email_report({'db':db},job['id']))
    sender=AsyncMock();run(service.send_email_report({'db':db,'email_sender':sender},job['id']))
    assert db.database[service.RUNS].find_one({'_id':job['id']})['state']=='preview_ready'
    sender.send.assert_not_called()

def ready(world,monkeypatch):
    db,_,_=world;job=due(world)
    monkeypatch.setattr(content,'prepare',AsyncMock(return_value={'source_revision':7,'text':'Frozen','subject':'Report','html':'<p>Frozen</p>'}))
    run(service.prepare_email_report({'db':db},job['_id']))
    monkeypatch.setattr(content,'prepare',AsyncMock(side_effect=AssertionError('Delivery must not build')))
    return db.database[service.RUNS].find_one({'_id':job['_id']})

def test_delivery_frozen_once_and_paused_skip(world,monkeypatch):
    db,_,_=world;job=ready(world,monkeypatch);sender=AsyncMock()
    run(service.send_email_report({'db':db,'email_sender':sender},job['_id']))
    run(service.send_email_report({'db':db,'email_sender':sender},job['_id']))
    sender.send.assert_awaited_once();assert sender.send.call_args.args[2]=='Frozen'
    assert db.database[service.RUNS].find_one({'_id':job['_id']})['state']=='accepted'

@pytest.mark.parametrize('change',['paused','recipient'])
def test_pending_work_invalidated(world,monkeypatch,change):
    db,_,uid=world;job=ready(world,monkeypatch)
    if change=='paused':db.database[service.SCHEDULES].update_many({}, {'$set':{'enabled':False}})
    else:db.database.users.update_one({'_id':uid},{'$set':{'email':'other@demo.example.com'}})
    sender=AsyncMock();run(service.send_email_report({'db':db,'email_sender':sender},job['_id']))
    sender.send.assert_not_called();assert db.database[service.RUNS].find_one({'_id':job['_id']})['state']=='skipped'

@pytest.mark.parametrize('error,expected',[(smtplib.SMTPDataError(451,b'temporary'),'retry'),(smtplib.SMTPDataError(550,b'permanent'),'failed'),(TimeoutError(),'unknown')])
def test_delivery_failure_policy(world,monkeypatch,error,expected):
    db,_,_=world;job=ready(world,monkeypatch);sender=AsyncMock();sender.send.side_effect=error
    run(service.send_email_report({'db':db,'email_sender':sender},job['_id']))
    assert db.database[service.RUNS].find_one({'_id':job['_id']})['state']==expected
    if expected=='retry':assert service.failure_state(error,3)=='failed'

def test_abandoned_send_is_not_resent(world):
    db,_,_=world;job=due(world)
    db.database[service.RUNS].update_one({'_id':job['_id']},{'$set':{'state':'sending','lease_until':service.now()-timedelta(seconds=1)}})
    run(service.recover({'db':db,'redis':None}))
    assert db.database[service.RUNS].find_one({'_id':job['_id']})['state']=='unknown'

def test_metrics_allowlist_zero_and_protection():
    raw={'summary':{'pass_pct':0,'appeared':25,'average_cgpa':0,'student_name':'Secret'}}
    assert [m['value'] for m in content.summary('result-analysis',raw)]==[0,25,0]
    assert 'Secret' not in str(content.summary('result-analysis',raw))
    raw['summary']['state']='suppressed'
    assert all(m['value'] is None for m in content.summary('result-analysis',raw))

def test_content_escapes_and_preserves_snapshot(monkeypatch,world):
    db,iid,_=world
    monkeypatch.setattr(content.report_outbox,'revision',AsyncMock(return_value=7))
    monkeypatch.setattr(content,'snapshot',AsyncMock(return_value={'report_id':'abc','summary':{'pass_pct':95,'appeared':100,'average_cgpa':8},'snapshot':{'calculated_at':'2026-12-08T00:00:00+00:00'}}))
    result=run(content.prepare(db,iid,{'name':'<script>oops</script>','reports':['result-analysis']},'run1'))
    assert '<script>' not in result['html'] and '&lt;script&gt;' in result['html']
    assert result['reports'][0]['report_id']=='abc' and result['source_revision']==7

def test_tenant_history_detail_isolation(world):
    db,iid,_=world;job=due(world)
    with pytest.raises(HTTPException) as exc:run(router.run(job['_id'],(db,ObjectId(),{})))
    assert exc.value.status_code==404

@pytest.mark.parametrize('kind',sorted(set(content.REPORTS)-content.SAVED))
def test_catalogue_email_snapshots_build_and_reuse_real_contract(world,kind):
    db,iid,_=world
    scope={'programme':None,'batch':None,'semester':None}
    revision=run(content.report_outbox.revision(db,iid))
    first=run(content.snapshot(db,iid,kind,scope,revision))
    second=run(content.snapshot(db,iid,kind,scope,revision))
    assert first['report_id']==second['report_id']
    assert len(content.summary(kind,first))==len(content.REPORTS[kind][1])
    assert db.database.report_heads.find_one({'report_type':'email-'+kind})

def test_unsubscribe_pauses_only_current_owners_schedules(world):
    from app.services import reports_digest_email as em
    db,iid,uid=world;row=save(world,enabled=True)
    assert run(em.unsubscribe(db,em.make_unsubscribe_token(iid,ObjectId())))
    assert db.database[service.SCHEDULES].find_one({'_id':row['id']})['enabled']
    assert run(em.unsubscribe(db,em.make_unsubscribe_token(iid,uid)))
    updated=db.database[service.SCHEDULES].find_one({'_id':row['id']})
    assert not updated['enabled'] and updated['revision']==2

def test_retry_uses_delivery_queue_function():
    pool=AsyncMock()
    run(service.dispatch({'state':'retry','_id':'retry-id'},pool))
    assert pool.enqueue_job.call_args.args==('send_email_report','retry-id')

def test_mongo_naive_utc_dates_are_exposed_with_timezone():
    value=datetime(2026,12,14,3,30)
    row=service.public_schedule({'_id':'s','next_run_at':value})
    assert row['next_run_at'].utcoffset()==timedelta(0)

def test_stale_snapshot_rebuilds_instead_of_reusing(world):
    db,iid,_=world;scope={'programme':None,'batch':None,'semester':None}
    first=run(content.snapshot(db,iid,'course-outcome-register',scope,0))
    # Change only the saved calculation time: source revision is still zero.
    from app.services import report_store
    from app.services.reports_attainment_runs import scope_key
    key=scope_key(iid,**scope)
    stale={**first,'generated_at':(service.now()-timedelta(days=2)).isoformat()}
    generation=run(report_store.reserve(db,iid,key,scope,'email-course-outcome-register'))
    old=run(report_store.publish(db,iid,key,generation,stale,source_revision=0,report_type='email-course-outcome-register'))
    current=run(content.snapshot(db,iid,'course-outcome-register',scope,0))
    assert current['report_id']!=old['report_id']

def test_http_contract_and_role_guard(world):
    from fastapi import FastAPI
    from httpx import AsyncClient,ASGITransport
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    db,iid,uid=world;identity={'user_id':str(uid),'role':2}
    app=FastAPI();app.include_router(router.router)
    app.dependency_overrides[get_database]=lambda:db
    app.dependency_overrides[get_current_identity]=lambda:identity
    async def exercise():
        async with AsyncClient(transport=ASGITransport(app=app),base_url='http://test') as client:
            response=await client.get('/reports/email/options')
            assert response.status_code==200 and response.headers['cache-control']=='no-store'
            assert len(response.json()['reports'])==14
            payload={'name':'HTTP weekly','reports':['direct-po']}
            created=await client.post('/reports/email/schedules',json=payload)
            assert created.status_code==201 and not created.json()['enabled']
            row=created.json()
            assert row['next_run_at'].endswith('+00:00')
            conflict=await client.put('/reports/email/schedules/'+row['id']+'?revision=99',json=payload)
            assert conflict.status_code==409
            invalid=await client.post('/reports/email/schedules',json={**payload,'recipient':'arbitrary@example.com'})
            assert invalid.status_code==422
            identity['role']=3
            assert (await client.get('/reports/email/schedules')).status_code==403
    run(exercise())
