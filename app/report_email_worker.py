"""Dedicated email queue. Does not register or execute AI jobs."""
import sys
from arq.connections import RedisSettings
from arq.cron import cron
from app.core.config import settings
from app.db.mongodb import connect_to_mongo, ping_mongo, get_database, close_mongo_connection
from app.services import email_reports, report_store

async def startup(ctx):
    connect_to_mongo()
    await ping_mongo()
    ctx['db'] = get_database()
    await email_reports.ensure_indexes(ctx['db'])
    await report_store.ensure_indexes(ctx['db'])

async def shutdown(ctx):
    close_mongo_connection()

class WorkerSettings:
    functions = [email_reports.prepare_email_report, email_reports.send_email_report]
    cron_jobs = [cron(email_reports.recover, second={0,30}, run_at_startup=True)]
    queue_name = email_reports.QUEUE
    redis_settings = RedisSettings.from_dsn(settings.REDIS_URL)
    on_startup = startup
    on_shutdown = shutdown
    max_jobs = 1
    max_tries = 1
    job_timeout = 900
    keep_result = 0
    handle_signals = sys.platform != 'win32'
