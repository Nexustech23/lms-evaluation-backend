"""Dedicated deterministic report worker using the existing durable Mongo queue.

No web-process calculation, Redis emulator, general AI registry or SMTP worker.
Claims, retries, dependency waits and publication fences are shared with ARQ.
"""
import argparse
import asyncio
import logging
import os
import time
import uuid
from datetime import timedelta

from bson import ObjectId

from app.core.config import settings
from app.core.diagnostics import configure_logging
from app.db.mongodb import connect_to_mongo, ping_mongo, get_database, close_mongo_connection
from app.services import report_jobs, report_store, report_outbox, report_reconcile

log = logging.getLogger(__name__)


async def step(ctx, running, capacity):
    """Start only available slots; Mongo leases arbitrate across worker processes."""
    for key, task in list(running.items()):
        if task.done():
            try:
                task.result()
            except asyncio.CancelledError:
                pass
            except Exception:
                log.exception('Report worker task failed before durable handling')
            del running[key]
    available = max(0, capacity - len(running))
    if not available:
        return
    query = report_jobs.due_query()
    if ctx.get('institute_id'):
        query['institute_id'] = str(ctx['institute_id'])
    jobs = await report_jobs.collection(ctx['db']).find(query).sort('next_attempt_at', 1).to_list(100)
    priority = {'consolidated-co': 0, 'direct-po': 1, 'pso-attainment': 1}
    jobs.sort(key=lambda j: priority.get(j.get('report_type'), 2))
    for job in jobs:
        if job['_id'] not in running:
            running[job['_id']] = asyncio.create_task(report_jobs.run_attainment_build(ctx, job['_id']))
            available -= 1
            if not available:
                break


async def maintain(ctx):
    await report_outbox.dispatch_outbox(ctx)
    await report_jobs.repair_stale_sources(ctx)
    if not ctx.get('institute_id'):
        report_reconcile.kick(ctx)


async def serve(ctx, stop=None):
    running, maintenance = {}, None
    last_maintenance = -5
    worker = uuid.uuid4().hex
    try:
        while stop is None or not stop.is_set():
            try:
                await step(ctx, running, settings.REPORT_WORKER_MAX_JOBS)
                if maintenance and maintenance.done():
                    try:
                        maintenance.result()
                    except Exception:
                        log.exception('Report outbox maintenance deferred')
                    maintenance = None
                if maintenance is None and time.monotonic() - last_maintenance >= 5:
                    last_maintenance = time.monotonic()
                    maintenance = asyncio.create_task(maintain(ctx))
                await ctx['db']['report_worker_status'].update_one({'_id': worker}, {'$set': {
                    'transport': 'mongo', 'pid': os.getpid(), 'institute_id': ctx.get('institute_id'),
                    'last_seen': report_jobs.now(), 'expires_at': report_jobs.now()+timedelta(seconds=120),
                    'active_jobs': len(running)}}, upsert=True)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception('Report queue polling deferred')
            await asyncio.sleep(2)
    finally:
        tasks = [*running.values(), maintenance, ctx.get('report_reconciliation')]
        for task in tasks:
            if task and not task.done():
                task.cancel()
        await asyncio.gather(*(t for t in tasks if t), return_exceptions=True)


async def main(institute=None):
    if institute and not ObjectId.is_valid(institute):
        raise ValueError('Invalid institute ID')
    settings.REPORT_QUEUE_TRANSPORT = 'mongo'
    configure_logging()
    connect_to_mongo()
    try:
        await ping_mongo()
        db = get_database()
        await report_store.ensure_indexes(db)
        await report_jobs.ensure_indexes(db)
        await report_outbox.ensure_indexes(db)
        await db['report_worker_status'].create_index('expires_at', expireAfterSeconds=0)
        ctx = {'db': db, 'redis': None, 'institute_id': institute}
        # Scoped maintenance deliberately leaves other institutions untouched.
        if not institute:
            await report_reconcile.bootstrap(db)
        log.info('Dedicated Mongo report worker started; institute=%s', institute or 'all')
        await serve(ctx)
    finally:
        close_mongo_connection()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--institute', help='Restrict processing to one institution')
    try:
        asyncio.run(main(parser.parse_args().institute))
    except KeyboardInterrupt:
        pass
