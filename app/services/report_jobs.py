"""Durable, coalesced report jobs. Only the dedicated report worker calculates."""
import asyncio
import json
import time
import uuid
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from pymongo.write_concern import WriteConcern

from app.core.config import settings
from app.core.diagnostics import event
from app.services import report_store
from app.services.result_revision import transaction

QUEUE = 'arq:reports'
MAX_ATTEMPTS = 3
LEASE_SECONDS = 90
HEARTBEAT_SECONDS = 15


class LeaseLost(Exception):
    pass


def now(): return datetime.now(timezone.utc)


def collection(db):
    return db['report_builds'].with_options(write_concern=WriteConcern(w='majority'))


async def ensure_indexes(db):
    await collection(db).create_index('active_key', unique=True, sparse=True)
    await collection(db).create_index([('state', 1), ('next_attempt_at', 1)])
    await collection(db).create_index([('state', 1), ('lease_until', 1)])
    await collection(db).create_index([('institute_id', 1), ('created_at', -1)])
    await collection(db).create_index([
        ('institute_id', 1), ('scope_key', 1), ('report_type', 1), ('created_at', -1)])


async def active_build(db, institute_id, scope_key, report_type="attainment"):
    return await collection(db).find_one({'active_key': report_store.head_id(institute_id, scope_key, report_type)})


async def request_build(db, institute_id, programme=None, batch=None, semester=None, automatic=False, requested_revision=None, report_type="attainment"):
    from app.services.reports_attainment_runs import scope_key
    if report_type not in ('attainment', 'consolidated-co', 'direct-po', 'pso-attainment', 'indirect-po', 'final-po', 'faculty-performance'):
        from app.services.report_views import require_enabled
        require_enabled(report_type)
    for value in (programme, batch):
        if value and not ObjectId.is_valid(value):
            raise HTTPException(400, 'Invalid report scope')
    if not automatic:
        for value, name in ((programme, 'programmeDetails'), (batch, 'batchDetails')):
            if value and not await db[name].find_one({'_id': ObjectId(value), 'institute_id': ObjectId(institute_id)}):
                raise HTTPException(404, 'Report scope is no longer available')
    key = scope_key(institute_id, programme, batch, semester)
    for _ in range(3):
        job = {'_id': uuid.uuid4().hex, 'institute_id': str(institute_id), 'scope_key': key,
               'active_key': report_store.head_id(institute_id, key, report_type), 'report_type': report_type,
               'programme': programme, 'batch': batch, 'semester': semester, 'state': 'queued',
               'attempts': 0, 'created_at': now(),
               'next_attempt_at': now() + timedelta(seconds=3 if automatic else 0),
               'requested_revision': requested_revision, 'progress': {}}
        try:
            await collection(db).insert_one(job)
            event('report.build.requested', job_id=job['_id'])
            return job
        except DuplicateKeyError:
            existing = await active_build(db, institute_id, key, report_type)
            if existing:
                if automatic and requested_revision is not None:
                    await collection(db).update_one({'_id': existing['_id'], 'state': 'queued', '$or': [
                        {'requested_revision': {'$lt': requested_revision}}, {'requested_revision': None}]},
                        {'$set': {'next_attempt_at': now() + timedelta(seconds=3),
                                  'requested_revision': requested_revision}})
                return existing
    raise HTTPException(503, 'Report update could not be queued; retry shortly')


async def get_build(db, institute_id, job_id):
    if not isinstance(job_id, str) or len(job_id) != 32 or any(c not in '0123456789abcdef' for c in job_id):
        raise HTTPException(404, 'Report update not found')
    job = await collection(db).find_one({'_id': job_id, 'institute_id': str(institute_id)})
    if not job:
        raise HTTPException(404, 'Report update not found')
    return job


def public_status(job):
    return {'job_id': job['_id'], 'state': job['state'], 'attempts': job['attempts'],
            'progress': job.get('progress', {}), 'report_id': job.get('report_id')}


async def dispatch(job, pool=None):
    """Transport failure cannot lose a MongoDB job. Recovery dispatches it again."""
    from arq import create_pool
    from arq.connections import RedisSettings
    owned = pool is None
    try:
        if owned:
            config = RedisSettings.from_dsn(settings.REDIS_URL)
            config.conn_timeout, config.conn_retries = 1, 0
            pool = await asyncio.wait_for(create_pool(config), timeout=1.5)
        await asyncio.wait_for(pool.enqueue_job('run_attainment_build', job['_id'],
            _queue_name=QUEUE, _job_id=f"report:{job['_id']}:{job['attempts']}:{int(time.time() // 5)}"), timeout=1)
    except Exception as exc:
        event('report.build.dispatch_deferred', job_id=job['_id'], error_type=type(exc).__name__)
    finally:
        if owned and pool is not None:
            try:
                await asyncio.wait_for(pool.aclose(), timeout=.5)
            except Exception:
                event('report.build.transport_close_deferred')


def due_query():
    return {'$or': [{'state': 'queued', 'next_attempt_at': {'$lte': now()}},
                    {'state': 'running', 'lease_until': {'$lte': now()}}]}


async def recover_reports(ctx):
    from app.services import report_outbox, report_reconcile
    try:
        await report_outbox.dispatch_outbox(ctx)
    except Exception as exc:
        event('report.outbox.recovery_deferred', error_type=type(exc).__name__)
    report_reconcile.kick(ctx)
    jobs = await collection(ctx['db']).find(due_query()).to_list(length=100)
    for job in jobs:
        await dispatch(job, ctx['redis'])


async def claim(db, job_id):
    token = uuid.uuid4().hex
    job = await collection(db).find_one_and_update({'_id': job_id, **due_query(), 'attempts': {'$lt': MAX_ATTEMPTS}},
        {'$set': {'state': 'running', 'lease_token': token,
                  'lease_until': now() + timedelta(seconds=LEASE_SECONDS), 'updated_at': now()},
         '$inc': {'attempts': 1}}, return_document=ReturnDocument.AFTER)
    if not job:
        await collection(db).update_one({'_id': job_id, **due_query(), 'attempts': {'$gte': MAX_ATTEMPTS}},
            {'$set': {'state': 'failed', 'finished_at': now()},
             '$unset': {'active_key': '', 'lease_token': '', 'lease_until': ''}})
    return job


def ownership(job):
    return {'_id': job['_id'], 'state': 'running', 'lease_token': job['lease_token'],
            'lease_until': {'$gt': now()}}


async def heartbeat(db, job):
    while True:
        await asyncio.sleep(HEARTBEAT_SECONDS)
        result = await collection(db).update_one(ownership(job),
            {'$set': {'lease_until': now() + timedelta(seconds=LEASE_SECONDS), 'updated_at': now()}})
        if result.matched_count != 1:
            current = await collection(db).find_one({'_id': job['_id']})
            if current and current['state'] == 'complete':
                return
            raise LeaseLost()


async def run_attainment_build(ctx, job_id):
    from app.services import reports_attainment_runs as runs
    from app.services import report_outbox
    db = ctx['db']
    job = await claim(db, job_id)
    if not job:
        return
    await db['report_source_revisions'].update_one({'_id': job['institute_id']},
        {'$setOnInsert': {'revision': 0}}, upsert=True)
    expected_revision = await report_outbox.revision(db, job['institute_id'])
    await collection(db).update_one(ownership(job), {'$set': {'input_revision': expected_revision}})
    event('report.build.started', job_id=job_id, attempt=job['attempts'])

    async def commit(advance, report):
        async def publish(session):
            await report_outbox.fence(db, job['institute_id'], expected_revision, session)
            result = await collection(db).update_one(ownership(job), {'$set': {
                'state': 'complete', 'report_id': report['report_id'], 'finished_at': now()},
                '$unset': {'active_key': '', 'lease_token': '', 'lease_until': ''}}, session=session)
            if result.matched_count != 1:
                raise LeaseLost()
            await advance(session)
        # Only this short final publication uses a transaction, never the calculation.
        await transaction(db, publish)

    async def calculate():
        if job.get('report_type') == 'faculty-performance':
            from app.services import report_faculty_performance
            await report_faculty_performance.calculate(db, job, expected_revision, commit)
            return
        if job.get('report_type') == 'final-po':
            from app.services import report_final_po
            await report_final_po.calculate(db, job, expected_revision, commit)
            return
        if job.get('report_type') == 'indirect-po':
            from app.services import report_indirect_po
            await report_indirect_po.calculate(db, job, expected_revision, commit)
            return
        if job.get('report_type') == 'pso-attainment':
            from app.services import report_pso_attainment
            await report_pso_attainment.calculate(db, job, expected_revision, commit)
            return
        if job.get('report_type') == 'direct-po':
            from app.services import report_direct_po
            await report_direct_po.calculate(db, job, expected_revision, commit)
            return
        if job.get('report_type') == 'consolidated-co':
            from app.services import report_consolidated_co
            await report_consolidated_co.calculate(db, job, expected_revision, commit)
            return
        if job.get('report_type', 'attainment') != 'attainment':
            from app.services import report_views
            await report_views.calculate(db, job, expected_revision, commit)
            return
        last = 0
        completed = False
        async for message in runs.calculate_report(db, ObjectId(job['institute_id']),
                job['programme'], job['batch'], job['semester'], refresh=True, commit=commit,
                source_revision=expected_revision, incremental=settings.REPORT_COURSE_FACTS_ENABLED):
            if not message.startswith('event:'):
                continue
            kind = message.splitlines()[0][7:]
            value = json.loads(message.splitlines()[1][6:])
            if kind == 'error':
                raise RuntimeError('Report calculation failed')
            if kind == 'progress' and (time.monotonic() - last >= 1 or value.get('processed') == value.get('total') == 0):
                progress = {k: value[k] for k in ('state', 'processed', 'total') if k in value}
                result = await collection(db).update_one(ownership(job), {'$set': {'progress': progress}})
                if result.matched_count != 1:
                    raise LeaseLost()
                last = time.monotonic()
            if kind == 'complete':
                completed = True
        if not completed:
            raise RuntimeError('Report calculation did not publish')

    tasks = [asyncio.create_task(calculate()), asyncio.create_task(heartbeat(db, job))]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
        event('report.build.completed', job_id=job_id)
    except asyncio.CancelledError:
        # Process termination leaves durable work for lease-expiry recovery.
        raise
    except Exception as exc:
        from app.services.report_views import DependencyPending
        obsolete = isinstance(exc, (report_outbox.SourceChanged, DependencyPending))
        terminal = not obsolete and job['attempts'] >= MAX_ATTEMPTS
        update = {'$set': {'state': 'failed' if terminal else 'queued',
                          'next_attempt_at': now() + timedelta(seconds=2 ** job['attempts']),
                          'error_type': type(exc).__name__, 'progress': {}},
                  '$unset': {'lease_token': '', 'lease_until': ''}}
        if obsolete:
            update['$inc'] = {'attempts': -1,
                              'dependency_waits' if isinstance(exc, DependencyPending) else 'source_restarts': 1}
            update['$set']['next_attempt_at'] = now() + timedelta(seconds=5)
        if terminal:
            update['$unset']['active_key'] = ''
        # A lost owner must not modify the replacement owner's job.
        await collection(db).update_one(ownership(job), update)
        event('report.build.retry' if not terminal else 'report.build.failed',
              job_id=job_id, error_type=type(exc).__name__)
    finally:
        for task in tasks:
            if not task.done(): task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
