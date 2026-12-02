"""Private snapshot export queue; never drains report calculations or AI jobs."""
import asyncio
import sys
from concurrent.futures import ThreadPoolExecutor

from arq.connections import RedisSettings
from arq.cron import cron

from app.core.config import settings
from app.core.diagnostics import configure_logging
from app.core.observability import install_slow_query_logging
from app.core.redis_client import connect_to_redis, close_redis_connection
from app.db.mongodb import connect_to_mongo, ping_mongo, get_database, close_mongo_connection
from app.services import report_exports


async def startup(ctx):
    if not settings.REPORT_EXPORTS_ENABLED:
        raise RuntimeError('Background report exports are disabled')
    configure_logging()
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=1, thread_name_prefix='report-exports'))
    install_slow_query_logging()
    connect_to_mongo()
    await ping_mongo()
    connect_to_redis()
    ctx['db'] = get_database()
    await report_exports.ensure_indexes(ctx['db'])
    await report_exports.recover_exports(ctx)


async def shutdown(ctx):
    await close_redis_connection()
    close_mongo_connection()


class WorkerSettings:
    functions = [report_exports.run_report_export]
    cron_jobs = [cron(report_exports.recover_exports, second=set(range(0, 60, 5)), run_at_startup=True)]
    queue_name = report_exports.QUEUE
    redis_settings = RedisSettings.from_dsn(settings.REDIS_URL)
    on_startup = startup
    on_shutdown = shutdown
    max_jobs = 1  # Chromium/openpyxl cannot consume both academic-report worker slots.
    max_tries = 1
    job_timeout = 900
    keep_result = 0
    job_completion_wait = 5
    handle_signals = sys.platform != 'win32'
