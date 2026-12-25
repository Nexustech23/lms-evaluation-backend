"""Saved report views. Web requests observe; the dedicated report worker builds.

Disabled until the deferred integration/tenant/privacy checks can run. A snapshot
is immutable and tenant-bound; changing search/page never recalculates grades.
"""
from copy import deepcopy
import hashlib
import json
import re
import uuid
from datetime import datetime, timezone

from bson import ObjectId
from fastapi import HTTPException

from app.core.config import settings
from app.services import report_jobs, report_outbox, report_store
from app.services.reports_attainment_runs import scope_key

KINDS = frozenset(('overview', 'result-analysis', 'data-check', 'backlog-at-risk', 'board', 'scorecard'))


class DependencyPending(Exception):
    """A scorecard waits for a saved dependency without consuming a retry."""


def require_enabled(kind):
    if not settings.REPORT_VIEWS_ENABLED or kind not in KINDS:
        raise HTTPException(404, 'Saved report views are not enabled')


def age_seconds(report):
    try:
        calculated = datetime.fromisoformat(report['snapshot']['calculated_at'].replace('Z', '+00:00'))
        if calculated.tzinfo is None:
            calculated = calculated.replace(tzinfo=timezone.utc)
        return max(0, (datetime.now(timezone.utc) - calculated).total_seconds())
    except (KeyError, TypeError, ValueError):
        return float('inf')


async def read(db, institute, kind, programme=None, batch=None, semester=None, report_id=None):
    require_enabled(kind)
    key = scope_key(institute, programme, batch, semester)
    selected = report_id or await report_store.latest_id(db, institute, key, kind)
    report = await report_store.load(db, institute, selected, key, kind) if selected else None
    revision = await report_outbox.revision(db, institute)
    # Live operational ages and target-review dates can change without a source write.
    max_age = 5 if kind == 'board' else 3600 if kind == 'scorecard' else 86400
    stale = not report or report['snapshot'].get('source_revision') != revision or age_seconds(report) > max_age
    # An explicit rebuild must stay observable even when the old generation's
    # source revision is still current (e.g. a manual refresh of operational ages).
    job = await report_jobs.active_build(db, institute, key, kind) if not report_id else None
    if stale and not report_id and not job:
        job = await report_jobs.collection(db).find_one(
            {'institute_id': str(institute), 'scope_key': key, 'report_type': kind}, sort=[('created_at', -1)])
        if not job or job['state'] != 'failed' or job.get('input_revision') != revision:
            job = await report_jobs.request_build(db, institute, programme, batch, semester,
                                                  report_type=kind, requested_revision=revision)
            await report_jobs.dispatch(job)
    state = 'failed' if job and job['state'] == 'failed' else 'updating' if report and job else 'ready' if report else 'preparing'
    return {'state': state,
            'report_id': selected, 'data': report,
            'job': report_jobs.public_status(job) if job else None,
            'source_revision': revision, 'stale': stale}


async def dependency(db, institute, kind, programme, batch, semester, revision, requested_at, tolerate=False):
    """The saved report this build depends on, calculated from the same records.

    tolerate=True (records kept changing during the build) accepts the latest saved copy from the
    last day even if newer records exist; the parent then also records an older revision.
    """
    key = scope_key(institute, programme, batch, semester)
    selected = await report_store.latest_id(db, institute, key, kind)
    if selected:
        report = await report_store.load(db, institute, selected, key, kind)
        current = report['snapshot'].get('source_revision') == revision
        if (current or tolerate and report['snapshot'].get('source_revision') is not None) and age_seconds(report) <= 86400:
            return report
    previous = await report_jobs.collection(db).find_one(
        {'institute_id': str(institute), 'scope_key': key, 'report_type': kind}, sort=[('created_at', -1)])
    if previous and previous['state'] == 'failed' and previous.get('input_revision') == revision:
        created = previous['created_at']
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        # One new dependency attempt per new parent request, not per poll/retry.
        if created >= requested_at:
            raise RuntimeError('Saved report dependency failed; explicitly rebuild the scorecard')
    job = await report_jobs.request_build(db, institute, programme, batch, semester,
                                          report_type=kind, requested_revision=revision)
    await report_jobs.dispatch(job)
    if job['state'] == 'failed':
        raise RuntimeError('Saved report dependency failed')
    raise DependencyPending()


async def calculate(db, job, revision, commit):
    kind = job['report_type']
    require_enabled(kind)
    institute = ObjectId(job['institute_id'])
    programme, batch, semester = job.get('programme'), job.get('batch'), job.get('semester')
    scope = dict(programme=programme, batch=batch, semester=semester)
    generation = await report_store.reserve(db, institute, job['scope_key'], scope, kind)
    if kind == 'scorecard':
        from app.services.reports_scorecard import compose_scorecard, get_targets
        created = job['created_at']
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        if (datetime.now(timezone.utc) - created).total_seconds() > 1800:
            raise RuntimeError('Saved report dependencies were not ready in time')
        overview = await dependency(db, institute, 'overview', programme, batch, semester, revision, created)
        attainment = await dependency(db, institute, 'attainment', programme, batch,
                                      overview['scope']['semester'], revision, created)
        report = compose_scorecard(overview, attainment, await get_targets(db, institute))
    elif kind == 'backlog-at-risk':
        from app.services.reports_backlog import build_backlog
        report = await build_backlog(db, institute, programme, batch, semester, segment='everyone', limit=None)
    else:
        from app.services.reports_overview import build_overview
        from app.services.reports_result_analysis import build_result_analysis
        from app.services.reports_data_check import build_data_check
        from app.services.reports_board import build_board
        builder = {'overview': build_overview, 'result-analysis': build_result_analysis,
                   'data-check': build_data_check, 'board': build_board}[kind]
        report = await builder(db, institute, programme, batch, semester, **({'limit': None} if kind in ('board', 'data-check') else {}))
    report_id = uuid.uuid4().hex
    await stage_sections(db, institute, report_id, kind, report)
    await report_store.publish(db, institute, job['scope_key'], generation, report,
                               commit=commit, source_revision=revision, report_type=kind, report_id=report_id)


def row_hash(row):
    return hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


async def stage_sections(db, institute, report_id, kind, report):
    """Persist indexed rows before the manifest becomes visible. Never truncate stored lists."""
    sections = ('students', 'not_cleared') if kind == 'backlog-at-risk' else ('courses',) if kind == 'board' else (
        'courses', 'exams', 'evaluation', 'stale') if kind == 'data-check' else ()
    from app.services.reports_backlog import failure_band, cgpa_band
    collection = report_store._write_collection(db, 'report_view_sections')
    for section in sections:
        original = report[section]
        rows = original['items']
        pending = []
        for position, row in enumerate(rows):
            entry = dict(institute_id=str(institute), manifest_id=report_id, section=section,
                         position=position, row=row, sha256=row_hash(row))
            if section == 'students':
                entry.update(backlog=row['backlog'], at_risk=row['at_risk'],
                    failed_band=failure_band(row['failed']), gpa_band=cgpa_band(row['cgpa']),
                    search=' '.join(str(row.get(f) or '') for f in ('name', 'student_id', 'roll_no', 'enrollment_no')).casefold(),
                    course_keys=[s['course_key'] for s in row['subjects']])
            pending.append(entry)
            if len(pending) == 256:
                await collection.insert_many(pending)
                pending = []
        if pending:
            await collection.insert_many(pending)
        report[section] = {**original, 'items': [], 'total': len(rows), 'truncated': bool(rows),
                           'storage': 'indexed_rows'}


async def section_page(db, institute, report, section, page=1, page_size=6, filters=None):
    allowed = {k for k, v in report.items() if isinstance(v, dict) and v.get('storage') == 'indexed_rows'}
    if section not in allowed:
        raise HTTPException(404, 'Report section not found')
    query = dict(institute_id=str(institute), manifest_id=report['report_id'], section=section)
    query.update(filters or {})
    rows = db['report_view_sections']
    stored = await rows.count_documents(dict(institute_id=str(institute), manifest_id=report['report_id'], section=section))
    if stored != report[section]['total']:
        raise HTTPException(503, 'Saved report rows are incomplete')
    total = await rows.count_documents(query) if filters else stored
    values = await rows.find(query, {'row': 1, 'sha256': 1}).sort('position', 1).skip((page-1)*page_size).limit(page_size).to_list(length=page_size)
    if any(row_hash(v['row']) != v.get('sha256') for v in values):
        raise HTTPException(503, 'Saved report rows could not be verified')
    return dict(items=[v['row'] for v in values], total=total, page=page, page_size=page_size, truncated=total > page_size)


def backlog_filters(segment='all', search='', failed_band='', gpa_band='', course=''):
    """Shared list/export predicates; never accept caller-supplied Mongo queries."""
    if segment not in ('all', 'backlog', 'at-risk', 'everyone'):
        raise HTTPException(400, 'Invalid student segment')
    if failed_band not in ('', '0', '1', '2', '3-4', '5+') or gpa_band not in ('', 'below5', '5-6', '6-7', '7-8', '8+', 'unknown'):
        raise HTTPException(400, 'Invalid chart selection')
    filters = {}
    if segment == 'all': filters['$or'] = [{'backlog': True}, {'at_risk': True}]
    elif segment == 'backlog': filters['backlog'] = True
    elif segment == 'at-risk': filters['at_risk'] = True
    if search.strip(): filters['search'] = {'$regex': re.escape(search.strip().casefold())}
    if failed_band: filters['failed_band'] = failed_band
    if gpa_band: filters['gpa_band'] = gpa_band
    if course: filters['course_keys'] = course
    return filters


async def hydrate(db, institute, kind, report, segment='all', search='', failed_band='', gpa_band='', course='', page=1, page_size=6):
    result = deepcopy(report)
    if kind == 'backlog-at-risk':
        filters = backlog_filters(segment, search, failed_band, gpa_band, course)
        result['students'] = await section_page(db, institute, report, 'students', page, page_size, filters)
        result['not_cleared'] = await section_page(db, institute, report, 'not_cleared', 1, page_size)
        result['summary']['listed'] = result['students']['total']
        result['segment'] = segment
        result['selection'] = dict(search=search, failed_band=failed_band, gpa_band=gpa_band, course=course)
    else:
        for section, value in report.items():
            if isinstance(value, dict) and value.get('storage') == 'indexed_rows':
                result[section] = await section_page(db, institute, report, section, page, 100)
    return result
