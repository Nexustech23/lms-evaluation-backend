"""Durable worker ownership, coalescing, recovery and observer isolation. No network or AI."""
import asyncio
import copy
import json
from datetime import timedelta

import pytest
from fastapi import HTTPException

from app.services import report_jobs as jobs, report_store, reports_attainment_runs as runs
from tests.report_store_fakes import attach_store
from tests.test_reports_attainment import standard, run
from tests.test_reports_overview import INSTITUTE, OTHER_INSTITUTE

ORIGINAL_DISPATCH = jobs.dispatch


@pytest.fixture(autouse=True)
def infrastructure(monkeypatch):
    attach_store(monkeypatch)
    async def dispatch(*args, **kwargs): pass
    monkeypatch.setattr(jobs, 'dispatch', dispatch)
    async def transaction(db, operation):
        database = db['report_builds'].collection.database
        before = {name: list(database[name].find()) for name in database.list_collection_names()}
        try:
            return await operation(None)
        except BaseException:
            for name in database.list_collection_names():
                database[name].delete_many({})
                if before.get(name): database[name].insert_many(copy.deepcopy(before[name]))
            raise
    monkeypatch.setattr(jobs, 'transaction', transaction)


async def setup():
    db, _ = standard()
    await jobs.ensure_indexes(db)
    return db


def test_duplicate_requests_share_one_active_job_and_status_is_tenant_bound():
    async def scenario():
        db = await setup()
        first, second = await asyncio.gather(jobs.request_build(db, INSTITUTE), jobs.request_build(db, INSTITUTE))
        assert first['_id'] == second['_id']
        with pytest.raises(HTTPException) as error: await jobs.get_build(db, OTHER_INSTITUTE, first['_id'])
        assert error.value.status_code == 404
        assert jobs.public_status(first)['state'] == 'queued'
    run(scenario())


def test_worker_publishes_then_retries_of_transport_are_noops_and_refresh_can_make_new_job():
    async def scenario():
        db = await setup(); job = await jobs.request_build(db, INSTITUTE)
        await jobs.run_attainment_build({'db': db}, job['_id'])
        completed = await jobs.get_build(db, INSTITUTE, job['_id'])
        assert completed['state'] == 'complete'
        assert await jobs.active_build(db, INSTITUTE, job['scope_key']) is None
        assert await report_store.latest_id(db, INSTITUTE, job['scope_key']) == completed['report_id']
        await jobs.run_attainment_build({'db': db}, job['_id'])
        assert (await jobs.get_build(db, INSTITUTE, job['_id']))['attempts'] == 1
        assert (await jobs.request_build(db, INSTITUTE))['_id'] != job['_id']
    run(scenario())


def test_observer_disconnect_does_not_cancel_queued_work_and_never_calculates_in_web(monkeypatch):
    async def scenario():
        db = await setup()
        async def forbidden(*args, **kwargs): raise AssertionError('web must not calculate')
        monkeypatch.setattr(runs, 'calculate_report', forbidden)
        observer = runs.stream_report(db, INSTITUTE)
        message = await anext(observer)
        assert message.startswith('event: progress')
        await observer.aclose()
        job = await jobs.active_build(db, INSTITUTE, runs.scope_key(INSTITUTE, None, None, None))
        assert job['state'] == 'queued'
    run(scenario())


def test_saved_report_is_sent_before_queued_progress_on_refresh():
    async def scenario():
        db = await setup()
        first = await jobs.request_build(db, INSTITUTE)
        await jobs.run_attainment_build({'db': db}, first['_id'])
        observer = runs.stream_report(db, INSTITUTE, refresh=True)
        message = await anext(observer)
        assert message.startswith('event: snapshot')
        assert await jobs.active_build(db, INSTITUTE, first['scope_key'])
        assert json.loads(message.splitlines()[1][6:])['report_id'] == (await jobs.get_build(db, INSTITUTE, first['_id']))['report_id']
        assert (await anext(observer)).startswith('event: progress')
        await observer.aclose()
    run(scenario())


def test_expired_lease_is_recovered_and_old_owner_cannot_renew_or_modify_new_job():
    async def scenario():
        db = await setup(); job = await jobs.request_build(db, INSTITUTE)
        old = await jobs.claim(db, job['_id'])
        assert await jobs.claim(db, job['_id']) is None
        await jobs.collection(db).update_one({'_id': job['_id']}, {'$set': {'lease_until': jobs.now() - timedelta(seconds=1)}})
        replacement = await jobs.claim(db, job['_id'])
        assert replacement['lease_token'] != old['lease_token'] and replacement['attempts'] == 2
        assert (await jobs.collection(db).update_one(jobs.ownership(old), {'$set': {'state': 'failed'}})).matched_count == 0
    run(scenario())


def test_replacement_owner_prevents_old_worker_publication(monkeypatch):
    from app.services import reports_attainment as calculation
    original = calculation.prepare_attainment
    async def scenario():
        db = await setup(); job = await jobs.request_build(db, INSTITUTE)
        async def prepare(*args, **kwargs):
            await jobs.collection(db).update_one({'_id': job['_id']},
                {'$set': {'lease_until': jobs.now() - timedelta(seconds=1)}})
            assert await jobs.claim(db, job['_id'])
            return await original(*args, **kwargs)
        monkeypatch.setattr(calculation, 'prepare_attainment', prepare)
        await jobs.run_attainment_build({'db': db}, job['_id'])
        saved = await jobs.get_build(db, INSTITUTE, job['_id'])
        assert saved['state'] == 'running' and saved['attempts'] == 2
        assert await report_store.latest_id(db, INSTITUTE, job['scope_key']) is None
        candidates = list(db['report_manifests'].collection.find())
        assert candidates and all(candidate['state'] == 'prepared' for candidate in candidates)
        with pytest.raises(HTTPException):
            await report_store.load(db, INSTITUTE, candidates[0]['_id'], job['scope_key'])
    run(scenario())


def test_recovery_dispatches_queued_and_expired_jobs_only(monkeypatch):
    dispatched = []
    async def dispatch(job, pool): dispatched.append(job['_id'])
    monkeypatch.setattr(jobs, 'dispatch', dispatch)
    async def scenario():
        db = await setup()
        queued = await jobs.request_build(db, INSTITUTE)
        expired = await jobs.request_build(db, INSTITUTE, semester=1)
        alive = await jobs.request_build(db, INSTITUTE, semester=2)
        await jobs.claim(db, expired['_id']); await jobs.claim(db, alive['_id'])
        await jobs.collection(db).update_one({'_id': expired['_id']},
            {'$set': {'lease_until': jobs.now() - timedelta(seconds=1)}})
        await jobs.recover_reports({'db': db, 'redis': object()})
        assert set(dispatched) == {queued['_id'], expired['_id']}
    run(scenario())


def test_exhausted_recovery_attempts_release_active_scope_and_preserve_old_report():
    async def scenario():
        db = await setup(); job = await jobs.request_build(db, INSTITUTE)
        await jobs.collection(db).update_one({'_id': job['_id']}, {'$set': {'attempts': jobs.MAX_ATTEMPTS}})
        assert await jobs.claim(db, job['_id']) is None
        assert (await jobs.get_build(db, INSTITUTE, job['_id']))['state'] == 'failed'
        assert (await jobs.get_build(db, INSTITUTE, job['_id']))['attempts'] == jobs.MAX_ATTEMPTS
        assert await jobs.active_build(db, INSTITUTE, job['scope_key']) is None
    run(scenario())


def test_failed_calculation_retries_then_terminal_failure_releases_scope(monkeypatch):
    async def broken(*args, **kwargs):
        yield runs.event('error', {'message': 'synthetic failure'})
    monkeypatch.setattr(runs, 'calculate_report', broken)
    async def scenario():
        db = await setup(); job = await jobs.request_build(db, INSTITUTE)
        for attempt in range(1, jobs.MAX_ATTEMPTS + 1):
            await jobs.collection(db).update_one({'_id': job['_id']}, {'$set': {'next_attempt_at': jobs.now() - timedelta(seconds=1)}})
            await jobs.run_attainment_build({'db': db}, job['_id'])
            saved = await jobs.get_build(db, INSTITUTE, job['_id'])
            assert saved['attempts'] == attempt
            assert saved['state'] == ('failed' if attempt == jobs.MAX_ATTEMPTS else 'queued')
        assert await report_store.latest_id(db, INSTITUTE, job['scope_key']) is None
    run(scenario())


def test_publication_transaction_rolls_back_job_completion_when_head_write_fails(monkeypatch):
    from tests.report_store_fakes import Collection
    original = Collection.__getattr__
    def attribute(collection, name):
        if name == 'update_one' and collection.collection.name == 'report_heads':
            async def fail(*args, **kwargs): raise RuntimeError('synthetic head failure')
            return fail
        return original(collection, name)
    monkeypatch.setattr(Collection, '__getattr__', attribute)
    async def scenario():
        db = await setup(); job = await jobs.request_build(db, INSTITUTE)
        await jobs.run_attainment_build({'db': db}, job['_id'])
        saved = await jobs.get_build(db, INSTITUTE, job['_id'])
        assert saved['state'] == 'queued' and saved.get('report_id') is None
        assert await report_store.latest_id(db, INSTITUTE, job['scope_key']) is None
    run(scenario())


def test_report_worker_has_its_own_queue_and_only_deterministic_report_job():
    from app.report_worker import WorkerSettings
    assert WorkerSettings.queue_name == 'arq:reports'
    assert WorkerSettings.functions == [jobs.run_attainment_build]
    assert [task.coroutine for task in WorkerSettings.cron_jobs] == [jobs.recover_reports, report_store.cleanup_job]


def test_transport_failure_keeps_job_durable_for_later_recovery(monkeypatch):
    monkeypatch.setattr(jobs.settings,'REPORT_QUEUE_TRANSPORT','redis')
    class Offline:
        async def enqueue_job(self, *args, **kwargs): raise ConnectionError('transport offline')
    async def scenario():
        db = await setup(); job = await jobs.request_build(db, INSTITUTE)
        await ORIGINAL_DISPATCH(job, Offline())
        assert (await jobs.get_build(db, INSTITUTE, job['_id']))['state'] == 'queued'
    run(scenario())


def test_read_side_repair_coalesces_and_rate_limits_same_revision_terminal_retries():
    async def scenario():
        db = await setup()
        first = await jobs.ensure_refresh(db, INSTITUTE, report_type='consolidated-co', revision=7)
        second = await jobs.ensure_refresh(db, INSTITUTE, report_type='consolidated-co', revision=7)
        assert first['_id'] == second['_id']
        await jobs.collection(db).update_one({'_id':first['_id']},{'$set':{
            'state':'failed','input_revision':7,'finished_at':jobs.now()},'$unset':{'active_key':''}})
        blocked = await jobs.ensure_refresh(db, INSTITUTE, report_type='consolidated-co', revision=7)
        assert blocked['_id'] == first['_id'] and blocked['state'] == 'failed'
        await jobs.collection(db).update_one({'_id':first['_id']},{'$set':{
            'finished_at':jobs.now()-timedelta(seconds=jobs.AUTOMATIC_RETRY_SECONDS+1)}})
        retried = await jobs.ensure_refresh(db, INSTITUTE, report_type='consolidated-co', revision=7)
        assert retried['_id'] != first['_id']
        await jobs.collection(db).update_one({'_id':retried['_id']},{'$set':{
            'state':'failed','input_revision':7,'finished_at':jobs.now()},'$unset':{'active_key':''}})
        changed = await jobs.ensure_refresh(db, INSTITUTE, report_type='consolidated-co', revision=8)
        assert changed['_id'] != retried['_id'] and changed['requested_revision'] == 8
    run(scenario())


def test_mongo_transport_does_not_contact_redis(monkeypatch):
    monkeypatch.setattr(jobs.settings,'REPORT_QUEUE_TRANSPORT','mongo')
    class Forbidden:
        async def enqueue_job(self,*args,**kwargs):
            raise AssertionError('Mongo worker must not contact Redis')
    async def scenario():
        db = await setup();job = await jobs.request_build(db, INSTITUTE)
        await ORIGINAL_DISPATCH(job,Forbidden())
        assert (await jobs.get_build(db,INSTITUTE,job['_id']))['state']=='queued'
    run(scenario())


def test_mongo_worker_bounds_concurrency_and_scopes_due_jobs(monkeypatch):
    from app.report_mongo_worker import step
    async def scenario():
        db = await setup();release = asyncio.Event();calls=[];running={}
        for owner in (INSTITUTE,OTHER_INSTITUTE):
            for semester in (1,2,3):
                await jobs.request_build(db,owner,semester=semester,automatic=True)
        await jobs.collection(db).update_many({}, {'$set':{'next_attempt_at':jobs.now()-timedelta(seconds=1)}})
        async def execute(ctx,identity):
            row=await jobs.collection(db).find_one({'_id':identity})
            calls.append(row);await release.wait()
        monkeypatch.setattr(jobs,'run_attainment_build',execute)
        try:
            ctx={'db':db,'institute_id':str(INSTITUTE)}
            await step(ctx,running,2);await asyncio.sleep(0)
            await step(ctx,running,2)
            assert len(running)==len(calls)==2
            assert all(r['institute_id']==str(INSTITUTE) for r in calls)
        finally:
            release.set();await asyncio.gather(*running.values())
    run(scenario())


def test_background_repair_recovers_consumed_event_failure_without_page_read():
    async def scenario():
        db=await setup();scope={'programme':None,'batch':None,'semester':None}
        key=runs.scope_key(INSTITUTE,**scope)
        generation=await report_store.reserve(db,INSTITUTE,key,scope,'consolidated-co')
        await report_store.publish(db,INSTITUTE,key,generation,{'scope':scope},
                                   source_revision=0,report_type='consolidated-co')
        await db['report_source_revisions'].update_one({'_id':str(INSTITUTE)},
            {'$set':{'revision':1}},upsert=True)
        previous=await jobs.request_build(db,INSTITUTE,automatic=True,report_type='consolidated-co')
        await jobs.collection(db).update_one({'_id':previous['_id']},{'$set':{
            'state':'failed','input_revision':1,'finished_at':jobs.now()-timedelta(minutes=6)},
            '$unset':{'active_key':''}})
        ctx={'db':db,'institute_id':str(INSTITUTE)}
        await jobs.repair_stale_sources(ctx)
        active=await jobs.active_build(db,INSTITUTE,key,'consolidated-co')
        assert active and active['_id']!=previous['_id'] and active['requested_revision']==1
        await jobs.repair_stale_sources(ctx)
        assert (await jobs.active_build(db,INSTITUTE,key,'consolidated-co'))['_id']==active['_id']
    run(scenario())
