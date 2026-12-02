"""Generation-specific export jobs and private durable artifacts. No live grading.

Only the dedicated reporting worker renders files. Publication is fenced by a
lease, not the current source revision: an export intentionally freezes its
selected complete manifest even after the source data changes.
"""
import asyncio
import hashlib
import json
import time
import uuid
from copy import deepcopy
from datetime import timedelta

from bson import Binary
from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.config import settings
from app.core.diagnostics import event
from app.services import report_jobs, report_store, report_views
from app.services.result_revision import transaction

RENDERER_VERSION = 'reports-export-2026-12-v2'
QUEUE = 'arq:report-exports'
FORMATS = {
    'attainment': ('xlsx', 'pdf'), 'result-analysis': ('xlsx', 'pdf'),
    'data-check': ('pdf',), 'scorecard': ('pdf',), 'backlog-at-risk': ('xlsx',),
}
XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
MAX_BYTES = 64 * 1024 * 1024
MAX_ROWS = 50000


def require_enabled():
    if not settings.REPORT_EXPORTS_ENABLED:
        raise HTTPException(404, 'Background report exports are not enabled')


def collection(db):
    return report_store._write_collection(db, 'report_exports')


async def ensure_indexes(db):
    await collection(db).create_index([('state', 1), ('next_attempt_at', 1)])
    await collection(db).create_index([('state', 1), ('lease_until', 1)])
    await db['report_export_parts'].create_index(
        [('institute_id', 1), ('export_id', 1), ('attempt_id', 1), ('part', 1)], unique=True)


def canonical_options(kind, options):
    if kind != 'backlog-at-risk':
        if any(value for key, value in options.items() if key != 'segment'):
            raise HTTPException(400, 'Filters are not supported for this export')
        return {}
    values = {key: str(options.get(key) or '') for key in ('search', 'failed_band', 'gpa_band', 'course')}
    values['segment'] = options.get('segment') or 'all'
    values['search'] = values['search'].strip()
    if values['segment'] not in ('all', 'everyone', 'backlog', 'at-risk'):
        raise HTTPException(400, 'Invalid student segment')
    if values['failed_band'] not in ('', '0', '1', '2', '3-4', '5+'):
        raise HTTPException(400, 'Invalid failure band')
    if values['gpa_band'] not in ('', 'below5', '5-6', '6-7', '7-8', '8+', 'unknown'):
        raise HTTPException(400, 'Invalid CGPA band')
    if len(values['search']) > 150 or len(values['course']) > 1000:
        raise HTTPException(400, 'Export filter is too long')
    return values


def public_status(job):
    return {key: job.get(key) for key in
            ('state', 'report_id', 'kind', 'format', 'filename', 'bytes', 'sha256')} | {'export_id': job['_id']}


async def request(db, institute, user_id, generated_by, kind, report_id, output_format,
                  programme=None, batch=None, semester=None, options=None, retry=False):
    require_enabled()
    if output_format not in FORMATS.get(kind, ()):
        raise HTTPException(400, 'This report does not support that export format')
    if len(report_id) != 32 or any(c not in '0123456789abcdef' for c in report_id):
        raise HTTPException(404, 'Report snapshot not found')
    from app.services.reports_attainment_runs import scope_key
    key = scope_key(institute, programme, batch, semester)
    # No fallback to a current report, live builder or another report family.
    report = await report_store.load(db, institute, report_id, key, kind)
    manifest = await db['report_manifests'].find_one({'_id': report_id, 'institute_id': str(institute)})
    if not manifest:
        raise HTTPException(404, 'Report snapshot not found')
    options = canonical_options(kind, options or {})
    identity = [str(institute), str(user_id), generated_by, kind, report_id,
                output_format, options, RENDERER_VERSION, report['snapshot']['rules_version']]
    export_id = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    job = dict(_id=export_id, institute_id=str(institute), user_id=str(user_id), generated_by=generated_by,
               kind=kind, report_id=report_id, scope_key=key, snapshot_sha256=manifest['sha256'],
               format=output_format, options=options, renderer_version=RENDERER_VERSION,
               state='queued', attempts=0, created_at=report_jobs.now(), next_attempt_at=report_jobs.now(),
               filename=f'{kind}-{report_id[:12]}.{output_format}')
    try:
        await collection(db).insert_one(job)
    except DuplicateKeyError:
        if retry:
            await collection(db).update_one({'_id': export_id, 'institute_id': str(institute),
                                             'user_id': str(user_id), 'state': 'failed'},
                {'$set': {'state': 'queued', 'attempts': 0, 'next_attempt_at': report_jobs.now()},
                 '$unset': {'error_type': '', 'lease_token': '', 'lease_until': ''}})
        job = await collection(db).find_one({'_id': export_id, 'institute_id': str(institute), 'user_id': str(user_id)})
    if job['state'] in ('queued', 'running'):
        await dispatch(job)
    return job


async def authorized(db, institute, user_id, export_id):
    require_enabled()
    if len(export_id) != 64 or any(c not in '0123456789abcdef' for c in export_id):
        raise HTTPException(404, 'Report export not found')
    job = await collection(db).find_one({'_id': export_id, 'institute_id': str(institute), 'user_id': str(user_id)})
    if not job:
        raise HTTPException(404, 'Report export not found')
    manifest = await db['report_manifests'].find_one({
        '_id': job['report_id'], 'institute_id': str(institute), 'report_type': job['kind'],
        'scope_key': job['scope_key'], 'state': 'complete', 'schema': report_store.SCHEMA})
    if not manifest or manifest.get('sha256') != job['snapshot_sha256']:
        raise HTTPException(404, 'Report snapshot is no longer available')
    return job


async def dispatch(job, pool=None):
    from arq import create_pool
    from arq.connections import RedisSettings
    owned = pool is None
    try:
        if owned:
            config = RedisSettings.from_dsn(settings.REDIS_URL)
            config.conn_timeout, config.conn_retries = 1, 0
            pool = await asyncio.wait_for(create_pool(config), 1.5)
        await asyncio.wait_for(pool.enqueue_job('run_report_export', job['_id'], _queue_name=QUEUE,
            _job_id=f"export:{job['_id']}:{job['attempts']}:{int(time.time() // 5)}"), 1)
    except Exception as exc:
        event('report.export.dispatch_deferred', export_id=job['_id'], error_type=type(exc).__name__)
    finally:
        if owned and pool is not None:
            try:
                await asyncio.wait_for(pool.aclose(), .5)
            except Exception:
                event('report.export.transport_close_deferred')


async def recover_exports(ctx):
    if not settings.REPORT_EXPORTS_ENABLED:
        return
    jobs = await collection(ctx['db']).find(report_jobs.due_query()).to_list(length=50)
    for job in jobs:
        await dispatch(job, ctx['redis'])


async def heartbeat(db, job):
    while True:
        await asyncio.sleep(report_jobs.HEARTBEAT_SECONDS)
        updated = await collection(db).update_one(report_jobs.ownership(job),
            {'$set': {'lease_until': report_jobs.now() + timedelta(seconds=report_jobs.LEASE_SECONDS)}})
        if updated.matched_count != 1:
            current = await collection(db).find_one({'_id': job['_id']})
            if current and current['state'] == 'complete':
                return
            raise report_jobs.LeaseLost()


async def full_section(db, institute, report, section, filters=None):
    base = dict(institute_id=str(institute), manifest_id=report['report_id'], section=section)
    rows = db['report_view_sections']
    stored = await rows.count_documents(base)
    if stored != report[section]['total']:
        raise RuntimeError('Export rows are incomplete')
    query = {**base, **(filters or {})}
    total = await rows.count_documents(query) if filters else stored
    if total > MAX_ROWS:
        raise ValueError('Export exceeds the supported row limit')
    items = []
    # A single bounded cursor avoids repeated counts and deep offset pagination.
    cursor = rows.find(query, {'row': 1, 'sha256': 1}).sort('position', 1).limit(MAX_ROWS + 1).batch_size(256)
    async for value in cursor:
        if report_views.row_hash(value['row']) != value.get('sha256'):
            raise RuntimeError('Export row checksum did not match')
        items.append(value['row'])
    if len(items) != total:
        raise RuntimeError('Export rows are incomplete')
    return dict(items=items, total=total, page=1, page_size=len(items), truncated=False)


async def load_for_render(db, job):
    if job.get('renderer_version') != RENDERER_VERSION:
        raise ValueError('Export renderer changed; request a new export')
    report = await report_store.load(db, job['institute_id'], job['report_id'], job['scope_key'], job['kind'])
    sections = [key for key, value in report.items()
                if isinstance(value, dict) and value.get('storage') == 'indexed_rows']
    filters = None
    if job['kind'] == 'backlog-at-risk':
        # Use precisely the same filter semantics as the saved student list.
        options = job['options']
        filters = report_views.backlog_filters(**options)
        report['segment'] = options['segment']
        report['selection'] = {k: v for k, v in options.items() if k != 'segment'}
    for section in sections:
        report[section] = await full_section(db, job['institute_id'], report, section,
                                             filters if section == 'students' else None)
    if job['kind'] == 'backlog-at-risk':
        report['summary']['listed'] = report['students']['total']
    return report


def render(job, report):
    """Pure renderer adapters: only the selected saved payload enters these functions."""
    from app.services import reports_attainment, reports_backlog, reports_pdf, reports_result_analysis
    from app.services.pdf_render import render_html_to_pdf
    institute = report['stamp'].get('institute') or '-'
    author = job['generated_by']
    if job['format'] == 'xlsx':
        builder = {'attainment': reports_attainment.build_workbook,
                   'result-analysis': reports_result_analysis.build_workbook,
                   'backlog-at-risk': reports_backlog.build_workbook}[job['kind']]
        return builder(report, institute, author)
    renderer = {'attainment': reports_pdf.attainment_html, 'result-analysis': reports_pdf.result_analysis_html,
                'data-check': reports_pdf.data_check_html, 'scorecard': reports_pdf.scorecard_html}[job['kind']]
    return render_html_to_pdf(renderer(report, institute, author), reports_pdf.footer_for(report))


async def run_report_export(ctx, export_id):
    if not settings.REPORT_EXPORTS_ENABLED:
        return
    db = ctx['db']
    job = await collection(db).find_one_and_update(
        {'_id': export_id, **report_jobs.due_query(), 'attempts': {'$lt': report_jobs.MAX_ATTEMPTS}},
        {'$set': {'state': 'running', 'lease_token': uuid.uuid4().hex,
                  'lease_until': report_jobs.now() + timedelta(seconds=report_jobs.LEASE_SECONDS)},
         '$inc': {'attempts': 1}}, return_document=ReturnDocument.AFTER)
    if not job:
        await collection(db).update_one(
            {'_id': export_id, **report_jobs.due_query(), 'attempts': {'$gte': report_jobs.MAX_ATTEMPTS}},
            {'$set': {'state': 'failed', 'finished_at': report_jobs.now()},
             '$unset': {'lease_token': '', 'lease_until': ''}})
        return

    async def calculate():
        report = await load_for_render(db, job)
        content = await asyncio.to_thread(render, job, deepcopy(report))
        if not content or len(content) > MAX_BYTES:
            raise ValueError('Export exceeds the supported file size')
        # Each lease gets private parts. A late worker cannot overwrite new parts.
        attempt_id = uuid.uuid4().hex
        parts = report_store._write_collection(db, 'report_export_parts')
        for index in range(0, len(content), report_store.CHUNK_BYTES):
            await parts.insert_one(dict(institute_id=job['institute_id'], export_id=export_id,
                attempt_id=attempt_id, part=index // report_store.CHUNK_BYTES,
                payload=Binary(content[index:index + report_store.CHUNK_BYTES])))
        metadata = dict(attempt_id=attempt_id, parts=(len(content)+report_store.CHUNK_BYTES-1)//report_store.CHUNK_BYTES,
                        bytes=len(content), sha256=hashlib.sha256(content).hexdigest(),
                        rows=(len(report['students']['items']) + len(report['not_cleared']['items']))
                             if job['kind'] == 'backlog-at-risk' else 0,
                        report_scope=report['scope'])

        async def publish(session):
            updated = await collection(db).update_one(report_jobs.ownership(job),
                {'$set': {**metadata, 'state': 'complete', 'finished_at': report_jobs.now()},
                 '$unset': {'lease_token': '', 'lease_until': '', 'error_type': ''}}, session=session)
            if updated.matched_count != 1:
                raise report_jobs.LeaseLost()
        await transaction(db, publish)

    tasks = [asyncio.create_task(calculate()), asyncio.create_task(heartbeat(db, job))]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
        event('report.export.completed', export_id=export_id)
    except asyncio.CancelledError:
        raise  # A worker restart leaves the lease available for recovery.
    except Exception as exc:
        # Unsupported size/version is deterministic; retrying it burns worker
        # capacity. Renderer/transient failures retain the bounded retry policy.
        terminal = isinstance(exc, ValueError) or job['attempts'] >= report_jobs.MAX_ATTEMPTS
        await collection(db).update_one(report_jobs.ownership(job),
            {'$set': {'state': 'failed' if terminal else 'queued', 'error_type': type(exc).__name__,
                      'next_attempt_at': report_jobs.now() + timedelta(seconds=2 ** job['attempts'])},
             '$unset': {'lease_token': '', 'lease_until': ''}})
        event('report.export.failed' if terminal else 'report.export.retry',
              export_id=export_id, error_type=type(exc).__name__)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def content(db, job):
    if job['state'] != 'complete':
        raise HTTPException(409, 'Report export is not ready')
    if not 0 < job.get('bytes', 0) <= MAX_BYTES:
        raise HTTPException(503, 'Report export could not be verified')
    if job.get('parts') != (job['bytes'] + report_store.CHUNK_BYTES - 1) // report_store.CHUNK_BYTES:
        raise HTTPException(503, 'Report export could not be verified')
    parts = await db['report_export_parts'].find({
        'institute_id': job['institute_id'], 'export_id': job['_id'], 'attempt_id': job['attempt_id']
    }).sort('part', 1).to_list(length=job['parts'] + 1)
    if len(parts) != job['parts'] or any(p['part'] != i for i, p in enumerate(parts)):
        raise HTTPException(503, 'Report export is incomplete')
    body = b''.join(bytes(p['payload']) for p in parts)
    if len(body) != job['bytes'] or hashlib.sha256(body).hexdigest() != job['sha256']:
        raise HTTPException(503, 'Report export could not be verified')
    return body
