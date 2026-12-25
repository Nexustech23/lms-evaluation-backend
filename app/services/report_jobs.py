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
SOURCE_KINDS = frozenset(('attainment', 'consolidated-co', 'direct-po', 'pso-attainment',
                          'indirect-po', 'final-po', 'faculty-performance'))
AUTOMATIC_RETRY_SECONDS = 300
MAX_ATTEMPTS = 3
LEASE_SECONDS = 90
HEARTBEAT_SECONDS = 15
# While records keep changing (for example during exam marking) a build waits for a quiet moment,
# but never longer than MAX_QUIET_WAIT after it was requested.
QUIET_SECONDS = 20
MAX_QUIET_WAIT = 120
# After this many restarts caused by changed records, or this long after the request, the build
# publishes anyway. The copy keeps the revision it started from, so it is shown as not up to date.
TOLERATE_AFTER_RESTARTS = 2
TOLERATE_AFTER_SECONDS = 600


class LeaseLost(Exception):
    pass


def now(): return datetime.now(timezone.utc)


def aware(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def waited_seconds(job):
    return (now() - aware(job['created_at'])).total_seconds()


def tolerates_changes(job):
    return job.get('source_restarts', 0) >= TOLERATE_AFTER_RESTARTS or waited_seconds(job) >= TOLERATE_AFTER_SECONDS


async def quiet_wait(db, job):
    """Requeue without using an attempt while the institute's records changed in the last few seconds."""
    if waited_seconds(job) >= MAX_QUIET_WAIT:
        return False
    source = await db['report_source_revisions'].find_one({'_id': job['institute_id']}, {'changed_at': 1})
    changed = (source or {}).get('changed_at')
    if not changed:
        return False
    until = aware(changed) + timedelta(seconds=QUIET_SECONDS)
    if until <= now():
        return False
    result = await collection(db).update_one(ownership(job), {
        '$set': {'state': 'queued', 'next_attempt_at': until, 'progress': {'state': 'waiting_for_quiet'}},
        '$inc': {'attempts': -1, 'quiet_waits': 1}, '$unset': {'lease_token': '', 'lease_until': ''}})
    if result.matched_count == 1:
        event('report.build.quiet_wait', job_id=job['_id'])
    return True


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
    if report_type not in SOURCE_KINDS:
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
    if settings.REPORT_QUEUE_TRANSPORT == 'mongo':
        return  # The dedicated Mongo worker claims the durable job directly.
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
    await repair_stale_sources(ctx)
    if not ctx.get('institute_id'):
        report_reconcile.kick(ctx)
    query = due_query()
    if ctx.get('institute_id'):
        query['institute_id'] = str(ctx['institute_id'])
    jobs = await collection(ctx['db']).find(query).to_list(length=100)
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
    if await quiet_wait(db, job):
        return
    expected_revision = await report_outbox.revision(db, job['institute_id'])
    tolerant = tolerates_changes(job)
    job['tolerate_changes'] = tolerant
    await collection(db).update_one(ownership(job), {'$set': {'input_revision': expected_revision, 'tolerate_changes': tolerant}})
    event('report.build.started', job_id=job_id, attempt=job['attempts'], tolerate_changes=tolerant)

    async def commit(advance, report):
        async def publish(session):
            # A tolerant build still records expected_revision on its copy, so readers see it as older.
            await report_outbox.fence(db, job['institute_id'], None if tolerant else expected_revision, session)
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
            update['$set']['finished_at'] = now()
        # A lost owner must not modify the replacement owner's job.
        await collection(db).update_one(ownership(job), update)
        event('report.build.retry' if not terminal else 'report.build.failed',
              job_id=job_id, error_type=type(exc).__name__)
    finally:
        for task in tasks:
            if not task.done(): task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def ensure_refresh(db, institute_id, programme=None, batch=None, semester=None,
                         *, report_type, revision):
    """Coalesced read-side repair, including a bounded retry of terminal jobs.

    No report calculation runs on the HTTP request. A failed revision is retried
    at most once per cooldown; unavailable transport leaves one durable job.
    """
    from app.services.reports_attainment_runs import scope_key
    key = scope_key(institute_id, programme, batch, semester)
    active = await active_build(db, institute_id, key, report_type)
    if active:
        return active
    previous = await collection(db).find_one({'institute_id': str(institute_id),
        'scope_key': key, 'report_type': report_type}, sort=[('created_at', -1)])
    if previous and previous['state'] == 'failed' and previous.get('input_revision') == revision:
        stamp = previous.get('finished_at') or previous.get('created_at')
        if stamp and (now() - aware(stamp)).total_seconds() < AUTOMATIC_RETRY_SECONDS:
            return previous
    job = await request_build(db, institute_id, programme, batch, semester,
                              automatic=True, requested_revision=revision, report_type=report_type)
    await dispatch(job)
    return job


async def repair_stale_sources(ctx):
    """Bounded recovery even when an outbox event was consumed before a failure.

    Revision comparisons and the cooldown avoid busy rebuild loops. This runs
    independently of a user keeping the report page open.
    """
    if time.monotonic() - ctx.get('report_repair_started', -60) < 60:
        return
    ctx['report_repair_started'] = time.monotonic()
    kinds = set(SOURCE_KINDS)
    if settings.REPORT_VIEWS_ENABLED:
        from app.services.report_views import KINDS
        kinds.update(KINDS)
    query = {'report_type': {'$in': sorted(kinds)}, 'retired': {'$ne': True}}
    if ctx.get('institute_id'):
        query['institute_id'] = str(ctx['institute_id'])
    if ctx.get('report_repair_cursor'):
        query['_id'] = {'$gt': ctx['report_repair_cursor']}
    db = ctx['db']
    heads = await db['report_heads'].find(query).sort('_id', 1).to_list(100)
    ctx['report_repair_cursor'] = heads[-1]['_id'] if len(heads) == 100 else None
    owners = list({h['institute_id'] for h in heads})
    revisions = {r['_id']: r.get('revision', 0) for r in await db['report_source_revisions'].find(
        {'_id': {'$in': owners}}).to_list(len(owners))} if owners else {}
    for head in heads:
        revision = revisions.get(head['institute_id'], 0)
        if head.get('source_revision') is not None and head['source_revision'] >= revision:
            continue
        scope = head.get('requested_scope')
        if scope is None:
            continue  # Outbox replay recovers the original legacy selection.
        try:
            await ensure_refresh(db, head['institute_id'], **scope,
                report_type=head.get('report_type', 'attainment'), revision=revision)
        except Exception as exc:
            event('report.repair.deferred', error_type=type(exc).__name__)
