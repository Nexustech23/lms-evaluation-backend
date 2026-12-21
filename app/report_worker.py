"""Report-only ARQ process. Never imports or drains the general AI job registry."""
import sys
from concurrent.futures import ThreadPoolExecutor

from arq.connections import RedisSettings
from arq.cron import cron

from app.core.config import settings
from app.core.diagnostics import configure_logging
from app.core.observability import install_slow_query_logging
from app.core.redis_client import connect_to_redis, close_redis_connection
from app.db.mongodb import connect_to_mongo, ping_mongo, get_database, close_mongo_connection
from app.services import report_store
from app.services.report_store import ensure_indexes
from app.services import report_jobs
from app.services import report_outbox, report_reconcile


async def startup(ctx):
    import asyncio
    configure_logging()
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=8, thread_name_prefix='reports'))
    install_slow_query_logging()
    connect_to_mongo()
    await ping_mongo()
    connect_to_redis()
    ctx['db'] = get_database()
    await ensure_indexes(ctx['db'])
    await report_jobs.ensure_indexes(ctx['db'])
    await report_outbox.ensure_indexes(ctx['db'])
    if settings.REPORT_COURSE_FACTS_ENABLED:
        from app.services.report_facts import ensure_indexes as ensure_fact_indexes
        await ensure_fact_indexes(ctx['db'])
    await report_reconcile.bootstrap(ctx['db'])
    await report_jobs.recover_reports(ctx)


async def shutdown(ctx):
    task = ctx.get('report_reconciliation')
    if task and not task.done():
        import asyncio
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    await close_redis_connection()
    close_mongo_connection()


class WorkerSettings:
    functions = [report_jobs.run_attainment_build]
    cron_jobs = [cron(report_jobs.recover_reports, second=set(range(0, 60, 5)), run_at_startup=True),
                 # Hourly removal of old saved report copies; a database lock lets one worker run it.
                 cron(report_store.cleanup_job, minute=17, second=0)]
    queue_name = report_jobs.QUEUE
    redis_settings = RedisSettings.from_dsn(settings.REDIS_URL)
    on_startup = startup
    on_shutdown = shutdown
    max_jobs = settings.REPORT_WORKER_MAX_JOBS
    max_tries = 1  # Durable Mongo attempts, not transport retries, own the retry policy.
    job_timeout = 900
    keep_result = 0
    job_completion_wait = 5
    handle_signals = sys.platform != 'win32'


if __name__ == '__main__':
    if settings.REPORT_QUEUE_TRANSPORT == 'mongo':
        import asyncio
        from app.report_mongo_worker import main
        asyncio.run(main())
    else:
        from arq.worker import run_worker
        run_worker(WorkerSettings)
