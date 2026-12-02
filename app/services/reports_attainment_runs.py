"""Stream local calculations; publish durable completed snapshots with optional Redis acceleration. No AI."""
import asyncio
import hashlib
import json
import time
from contextlib import aclosing

from fastapi import HTTPException
from app.core.redis_client import get_redis
from app.core.diagnostics import event as diagnostic_event
from app.services import reports_attainment as calculation
from app.services import report_store

TTL = 900
PREFIX = "reports:attainment:v2:"
LEGACY_PREFIX = "reports:attainment:v1:"
CACHE_TIMEOUT = .5


def scope_key(institute_id, programme, batch, semester):
    return hashlib.sha256(json.dumps([str(institute_id), programme or None, batch or None, semester]).encode()).hexdigest()


async def _cache_get(key):
    try:
        return await asyncio.wait_for(get_redis().get(key), timeout=CACHE_TIMEOUT)
    except Exception:
        diagnostic_event('report.cache.unavailable', operation='read')
        return None


async def _cache_put(key, snapshot):
    try:
        await asyncio.wait_for(get_redis().setex(key, TTL, json.dumps(snapshot, allow_nan=False)), timeout=CACHE_TIMEOUT)
    except Exception:
        diagnostic_event('report.cache.unavailable', operation='write')


async def saved_report(db, institute_id, report_id, programme=None, batch=None, semester=None):
    if not isinstance(report_id, str) or len(report_id) != 32 or any(c not in "0123456789abcdef" for c in report_id):
        raise HTTPException(404, "Report snapshot not found")
    key = scope_key(institute_id, programme, batch, semester)
    payload = await _cache_get(PREFIX + report_id)
    try:
        snapshot = json.loads(payload) if payload else None
        if (isinstance(snapshot, dict) and snapshot.get('schema') == report_store.SCHEMA
                and snapshot.get('institute_id') == str(institute_id)
                and snapshot.get('scope_key') == key
                and snapshot.get('report', {}).get('report_id') == report_id):
            return snapshot['report']
    except (ValueError, TypeError, AttributeError):
        pass
    try:
        report = await report_store.load(db, institute_id, report_id, key)
    except HTTPException as error:
        if error.status_code != 404:
            raise
        # During rollout, an already-open page may still export its old TTL-bound snapshot.
        legacy = await _cache_get(LEGACY_PREFIX + report_id)
        try:
            legacy = json.loads(legacy) if legacy else None
            if isinstance(legacy, dict) and legacy.get('institute_id') == str(institute_id):
                if legacy.get('scope_key') != key:
                    raise HTTPException(409, 'Report snapshot does not match the selected scope')
                if legacy.get('report', {}).get('report_id') == report_id:
                    return legacy['report']
        except (ValueError, TypeError, AttributeError):
            pass
        raise error
    await _cache_put(PREFIX + report_id, {'schema': report_store.SCHEMA,
        'institute_id': str(institute_id), 'scope_key': key, 'report': report})
    return report


def event(kind, value):
    return f"event: {kind}\ndata: {json.dumps(value, allow_nan=False)}\n\n"


async def calculate_report(db, institute_id, programme=None, batch=None, semester=None, refresh=False, commit=None, source_revision=None, incremental=False):
    started = time.perf_counter()
    timings = {}
    state = "cancelled"
    cached = False
    processed = total = 0
    diagnostic_event("report.attainment.started", refresh=refresh)
    key = scope_key(institute_id, programme, batch, semester)
    try:
        phase_started = time.perf_counter()
        if not refresh:
            # The indexed durable head is authoritative, even during concurrent refreshes.
            report_id = await report_store.latest_id(db, institute_id, key)
            if report_id:
                report = await saved_report(db, institute_id, report_id, programme, batch, semester)
                timings["cache_ms"] = round((time.perf_counter() - phase_started) * 1000, 2)
                cached, state = True, "complete"
                yield event("complete", {**report, "cached": True})
                return
        timings["cache_ms"] = round((time.perf_counter() - phase_started) * 1000, 2)
        # Flush an immediate status before the potentially slow scope queries.
        yield event("progress", {"state": "preparing"})
        phase_started = time.perf_counter()
        generation = await report_store.reserve(db, institute_id, key,
            {'programme': programme, 'batch': batch, 'semester': semester})
        options = {'lightweight': True} if incremental else {}
        ctx, subjects, base = await calculation.prepare_attainment(db, institute_id, programme, batch, semester, **options)
        timings["prepare_ms"] = round((time.perf_counter() - phase_started) * 1000, 2)
        total = len(subjects)
        diagnostic_event("report.attainment.prepared", total=total, **timings)
        yield event("progress", {**base, "processed": 0, "total": len(subjects), "state": "processing"})
        rows = []
        if incremental:
            from app.services.report_facts import course_rows
            async def calculate(inputs, subject):
                try: return await calculation.subject_attainment(inputs, subject)
                except Exception:
                    return {'id': str(subject['_id']), 'name': subject.get('subject_name'),
                        'code': subject.get('subject_code'), 'programme_id': subject.get('programme_id'),
                        'batch_id': subject.get('batch_id'), 'semester': subject.get('semester'),
                        'status': 'calculation_error', 'co': [], 'po': {}}
            iterator = course_rows(db, institute_id, subjects, calculate,
                batch_size=calculation.MAX_SUBJECTS, concurrency=calculation.CONCURRENT_COURSES)
        else:
            iterator = calculation.course_batches(db, subjects)
        pending = None
        phase_started = time.perf_counter()
        try:
            while True:
                pending = asyncio.create_task(anext(iterator))
                while not pending.done():
                    await asyncio.wait({pending}, timeout=2)
                    if not pending.done():
                        yield ": keep-alive\n\n"
                try:
                    rows.append(pending.result())
                except StopAsyncIteration:
                    break
                processed = len(rows)
                yield event("progress", {"processed": len(rows), "total": len(subjects), "state": "processing"})
        finally:
            if pending and not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
            await iterator.aclose()
        timings["courses_ms"] = round((time.perf_counter() - phase_started) * 1000, 2)
        phase_started = time.perf_counter()
        report = await calculation.assemble_attainment(db, institute_id, ctx, base, rows)
        timings["assemble_ms"] = round((time.perf_counter() - phase_started) * 1000, 2)
        # Store the completed report before publishing it. Never export a partial or client-supplied result.
        phase_started = time.perf_counter()
        report = await report_store.publish(db, institute_id, key, generation, report,
                                            commit=commit, source_revision=source_revision)
        await _cache_put(PREFIX + report['report_id'], {'schema': report_store.SCHEMA,
            'institute_id': str(institute_id), 'scope_key': key, 'report': report})
        timings["publish_ms"] = round((time.perf_counter() - phase_started) * 1000, 2)
        state = "complete"
        yield event("complete", {**report, "cached": False})
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        from app.services.report_outbox import SourceChanged
        if isinstance(exc, SourceChanged):
            raise
        state = "error"
        # No database errors, URIs or student identifiers are sent to the browser.
        yield event("error", {"message": "The attainment report could not be completed. Please retry."})
    finally:
        diagnostic_event("report.attainment.finished", state=state, cached=cached,
                         processed=processed, total=total,
                         duration_ms=round((time.perf_counter() - started) * 1000, 2), **timings)


async def stream_report(db, institute_id, programme=None, batch=None, semester=None, refresh=False):
    try:
        async with aclosing(_observe_report(db, institute_id, programme, batch, semester, refresh)) as observer:
            async for message in observer:
                yield message
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        diagnostic_event('report.observer.failed', error_type=type(exc).__name__)
        yield event('error', {'message': 'The report update could not be loaded. Please retry.'})


async def _observe_report(db, institute_id, programme=None, batch=None, semester=None, refresh=False):
    """Observe durable work only. Closing this stream never cancels the calculation."""
    from app.services import report_jobs
    key = scope_key(institute_id, programme, batch, semester)
    current = await report_store.latest_id(db, institute_id, key)
    active = await report_jobs.active_build(db, institute_id, key)
    if current:
        report = await saved_report(db, institute_id, current, programme, batch, semester)
        from app.services import report_outbox
        current_revision = await report_outbox.revision(db, institute_id)
        report = {**report, 'snapshot': {**report.get('snapshot', {}),
            'freshness': 'current' if report.get('snapshot', {}).get('source_revision') == current_revision else 'stale'}}
        if not refresh and not active and report['snapshot']['freshness'] == 'current':
            yield event('complete', {**report, 'cached': True})
            return
    job = active or await report_jobs.request_build(db, institute_id, programme, batch, semester)
    # Persist work before sending a saved snapshot: immediate disconnect is safe.
    if current:
        yield event('snapshot', {**report, 'cached': True})
    # Best-effort wake-up; the report worker also recovers pending MongoDB jobs.
    await report_jobs.dispatch(job)
    previous = None
    while True:
        job = await report_jobs.get_build(db, institute_id, job['_id'])
        if job['state'] == 'complete':
            report = await saved_report(db, institute_id, job['report_id'], programme, batch, semester)
            yield event('complete', {**report, 'cached': False})
            return
        if job['state'] == 'failed':
            yield event('error', {'message': 'The report update failed. Your previous report is still available. Please retry.'})
            return
        progress = {**job.get('progress', {}), 'state': job['state'], 'job_id': job['_id']}
        if progress != previous:
            yield event('progress', progress)
            previous = progress
        else:
            yield ': keep-alive\n\n'
        await asyncio.sleep(2)
