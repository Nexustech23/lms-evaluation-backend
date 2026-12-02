"""Offline parity, isolation and durable export behavior for phases 5–7."""
import asyncio
import copy
import io
from datetime import timedelta

import pytest
from bson import ObjectId
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from openpyxl import load_workbook

from app.core.config import settings
from app.services import report_exports as exports, report_facts as facts, report_jobs as jobs
from app.services import report_store as store, report_views as views, reports_attainment as attainment
from app.services import reports_backlog, reports_scorecard
from tests.report_store_fakes import StoreDb, Collection
from tests.test_reports_attainment import standard, run, course, exam, answer, world
from tests.test_reports_overview import INSTITUTE, OTHER_INSTITUTE, ADMIN_USER
from tests.test_reports_backlog import sample
from tests.reports_fixtures import small_thresholds  # noqa: F401


def raw(source):
    db = StoreDb()
    for name, collection in source.c.items():
        if collection.docs:
            db.database[name].insert_many(copy.deepcopy(collection.docs))
    return db


@pytest.fixture(autouse=True)
def flags(monkeypatch):
    monkeypatch.setattr(settings, 'REPORT_VIEWS_ENABLED', True)
    monkeypatch.setattr(settings, 'REPORT_EXPORTS_ENABLED', True)
    monkeypatch.setattr(settings, 'REPORT_COURSE_FACTS_ENABLED', True)
    async def dispatch(*args, **kwargs): pass
    monkeypatch.setattr(jobs, 'dispatch', dispatch)
    monkeypatch.setattr(exports, 'dispatch', dispatch)


async def build(db, kind):
    await store.ensure_indexes(db)
    await jobs.ensure_indexes(db)
    job = await jobs.request_build(db, INSTITUTE, report_type=kind)
    await jobs.run_attainment_build({'db': db}, job['_id'])
    job = await jobs.get_build(db, INSTITUTE, job['_id'])
    assert job['state'] == 'complete', job
    return await store.load(db, INSTITUTE, job['report_id'], job['scope_key'], kind)


@pytest.mark.parametrize('link', ['exam_id', 'evaluation_id', 'newsaved_id'])
@pytest.mark.parametrize('alias', ['questionwise_marking', 'questions', 'questionDetails', 'question_details'])
def test_bulk_course_inputs_match_original_math_and_cache_reuses_identical_inputs(link, alias):
    async def scenario():
        original, subject = standard()
        for row in original.c['answerDetails'].docs:
            row[link] = row.pop('exam_id') if link != 'exam_id' else row['exam_id']
            if alias != 'questionwise_marking': row[alias] = row.pop('questionwise_marking')
        db = raw(original)
        expected = await attainment.subject_attainment(db, subject)
        calls = []
        async def calculator(inputs, course):
            calls.append(course['_id'])
            return await attainment.subject_attainment(inputs, course)
        first = [v async for v in facts.course_rows(db, INSTITUTE, [subject], calculator)]
        second = [v async for v in facts.course_rows(db, INSTITUTE, [subject], calculator)]
        assert first == second == [expected]
        assert calls == [subject['_id']]
    run(scenario())


def test_one_course_change_recalculates_only_its_fact_and_corrupt_fact_is_not_reused():
    async def scenario():
        s1, s2 = course('Maths'), course('Physics')
        e1, e2 = exam(s1), exam(s2)
        a1, a2 = answer(e1, 'S1', {'CO1': 80}), answer(e2, 'S1', {'CO1': 80})
        db = raw(world(s1, [e1, e2], [a1, a2]))
        await db['subjectDetails'].insert_one(s2)
        calls = []
        async def calculator(inputs, subject):
            calls.append(subject['_id'])
            return await attainment.subject_attainment(inputs, subject)
        async def rows(): return [v async for v in facts.course_rows(db, INSTITUTE, [s1, s2], calculator)]
        await rows(); calls.clear()
        await db['answerDetails'].update_one({'_id': a1['_id']}, {'$set': {'questionwise_marking.0.cos.0.ai_marks': 20}})
        await rows()
        assert calls == [s1['_id']]
        calls.clear()
        await db['report_course_facts'].update_many({'subject_id': str(s2['_id'])}, {'$set': {'row.status': 'corrupt'}})
        await rows()
        assert calls == [s2['_id']]
    run(scenario())


def test_500_course_bulk_reads_are_bounded_and_warm_facts_do_not_recalculate(monkeypatch):
    async def scenario():
        original, _ = standard(); original.c['answerDetails'].docs.clear(); original.c['newsavedDocs'].docs.clear()
        subjects = [course(f'Course {i}') for i in range(500)]
        original.c['subjectDetails'].docs[:] = subjects
        db = raw(original); queries = []; calculated = []
        find = Collection.find
        def counted(collection, *args, **kwargs):
            queries.append(collection.name)
            return find(collection, *args, **kwargs)
        monkeypatch.setattr(Collection, 'find', counted)
        async def calculator(inputs, subject):
            calculated.append(subject['_id'])
            return await attainment.subject_attainment(inputs, subject)
        first = [v async for v in facts.course_rows(db, INSTITUTE, subjects, calculator)]
        assert len(first) == len(calculated) == 500
        assert queries.count('newsavedDocs') == 13 and queries.count('programmeDetails') == 1
        calculated.clear()
        second = [v async for v in facts.course_rows(db, INSTITUTE, subjects, calculator)]
        assert len(second) == 500 and not calculated
    run(scenario())


def test_worker_registries_keep_exports_and_calculations_separate_and_disabled_startup_refuses(monkeypatch):
    from app import report_export_worker, report_worker
    assert report_export_worker.WorkerSettings.queue_name != report_worker.WorkerSettings.queue_name
    assert report_export_worker.WorkerSettings.functions == [exports.run_report_export]
    assert report_worker.WorkerSettings.functions == [jobs.run_attainment_build]
    assert report_export_worker.WorkerSettings.max_jobs == 1
    monkeypatch.setattr(settings, 'REPORT_EXPORTS_ENABLED', False)
    with pytest.raises(RuntimeError, match='disabled'): run(report_export_worker.startup({}))


@pytest.mark.parametrize('limit', ['rows', 'bytes'])
def test_export_limits_fail_without_publishing_a_partial_artifact(monkeypatch, limit):
    async def scenario():
        db = raw(sample()); saved = await build(db, 'backlog-at-risk')
        monkeypatch.setattr(exports, 'MAX_ROWS' if limit == 'rows' else 'MAX_BYTES', 1)
        job = await exports.request(db, INSTITUTE, ADMIN_USER, 'Admin', 'backlog-at-risk', saved['report_id'], 'xlsx')
        await exports.run_report_export({'db': db}, job['_id'])
        result = await exports.authorized(db, INSTITUTE, ADMIN_USER, job['_id'])
        assert result['state'] == 'failed' and result['attempts'] == 1
        assert await db['report_export_parts'].count_documents({'export_id': job['_id']}) == 0
    run(scenario())


@pytest.mark.parametrize('kind', ['overview', 'result-analysis', 'data-check', 'board', 'backlog-at-risk', 'attainment'])
def test_saved_views_publish_in_worker_and_are_kind_tenant_and_scope_bound(kind):
    async def scenario():
        db = raw(sample())
        report = await build(db, kind)
        with pytest.raises(HTTPException):
            await store.load(db, OTHER_INSTITUTE, report['report_id'], jobs_key(db), kind)
        key = next(iter(db.database.report_heads.find({'report_type': kind})))['scope_key']
        with pytest.raises(HTTPException): await store.load(db, INSTITUTE, report['report_id'], key, 'other-kind')
        with pytest.raises(HTTPException): await store.load(db, INSTITUTE, report['report_id'], 'other-scope', kind)
        if kind != 'attainment':
            result = await views.read(db, INSTITUTE, kind)
            assert result['state'] == 'ready' and result['report_id'] == report['report_id']
    run(scenario())


def jobs_key(db): return db.database.report_heads.find_one()['scope_key']


def test_manual_refresh_remains_observable_even_for_current_source_revision():
    async def scenario():
        db = raw(sample()); first = await build(db, 'overview')
        queued = await jobs.request_build(db, INSTITUTE, report_type='overview')
        result = await views.read(db, INSTITUTE, 'overview')
        assert result['state'] == 'updating' and result['job']['job_id'] == queued['_id']
        assert result['report_id'] == first['report_id']
    run(scenario())


def test_scorecard_composes_existing_dependencies_without_recalculating_attainment(monkeypatch):
    async def scenario():
        original, _ = standard(); db = raw(original)
        legacy = await reports_scorecard.build_scorecard(db, INSTITUTE)
        await build(db, 'overview'); await build(db, 'attainment')
        async def forbidden(*args, **kwargs): raise AssertionError('Scorecard rebuilt attainment')
        monkeypatch.setattr(attainment, 'build_attainment', forbidden)
        saved = await build(db, 'scorecard')
        assert saved['kpis'] == legacy['kpis'] and saved['gaps'] == legacy['gaps']
    run(scenario())


@pytest.mark.parametrize('selection', [dict(segment='everyone'), dict(segment='backlog'), dict(segment='at-risk'),
    dict(segment='all', search='chi'), dict(segment='all', search='.*'), dict(segment='all', failed_band='2'),
    dict(segment='all', gpa_band='below5')])
def test_saved_student_pages_and_full_export_preserve_original_filters(selection):
    async def scenario():
        db = raw(sample()); saved = await build(db, 'backlog-at-risk')
        expected = await reports_backlog.build_backlog(db, INSTITUTE, limit=None, **selection)
        page = await views.hydrate(db, INSTITUTE, 'backlog-at-risk', saved, page_size=1, **selection)
        assert page['students']['items'] == expected['students']['items'][:1]
        job = await exports.request(db, INSTITUTE, ADMIN_USER, 'Demo Admin', 'backlog-at-risk',
                                    saved['report_id'], 'xlsx', options=selection)
        report = await exports.load_for_render(db, job)
        assert report['students']['items'] == expected['students']['items']
        assert report['summary']['listed'] == expected['summary']['listed']
        assert report['not_cleared']['total'] == expected['not_cleared']['total']
    run(scenario())


def test_export_coalesces_reuses_bytes_and_does_not_follow_changed_sources(monkeypatch):
    async def scenario():
        db = raw(sample()); saved = await build(db, 'backlog-at-risk')
        await exports.ensure_indexes(db)
        async def request(): return await exports.request(db, INSTITUTE, ADMIN_USER, 'Admin', 'backlog-at-risk', saved['report_id'], 'xlsx')
        first, second = await asyncio.gather(request(), request())
        assert first['_id'] == second['_id']
        await db['academic_transcripts'].delete_many({})
        await exports.run_report_export({'db': db}, first['_id'])
        finished = await exports.authorized(db, INSTITUTE, ADMIN_USER, first['_id'])
        assert finished['state'] == 'complete', finished
        content = await exports.content(db, finished)
        book = load_workbook(io.BytesIO(content))
        cells = [c.value for row in book['Students'] for c in row]
        assert 'Chitra' in cells and 'Bina' in cells and 'Dev' in cells and 'Asha' not in cells
        again = await request()
        assert again['state'] == 'complete' and await exports.content(db, again) == content
        with pytest.raises(HTTPException): await exports.authorized(db, OTHER_INSTITUTE, ADMIN_USER, first['_id'])
        with pytest.raises(HTTPException): await exports.authorized(db, INSTITUTE, ObjectId(), first['_id'])
        async def forbidden(*args, **kwargs): raise AssertionError('Cached artifact rendered again')
        monkeypatch.setattr(exports, 'load_for_render', forbidden)
        await exports.run_report_export({'db': db}, first['_id'])
    run(scenario())


def test_corrupt_artifact_and_missing_rows_fail_closed():
    async def scenario():
        db = raw(sample()); saved = await build(db, 'backlog-at-risk')
        job = await exports.request(db, INSTITUTE, ADMIN_USER, 'Admin', 'backlog-at-risk', saved['report_id'], 'xlsx')
        await exports.run_report_export({'db': db}, job['_id'])
        job = await exports.authorized(db, INSTITUTE, ADMIN_USER, job['_id'])
        await db['report_export_parts'].update_one({'export_id': job['_id']}, {'$set': {'payload': b'corrupt'}})
        with pytest.raises(HTTPException): await exports.content(db, job)
        await db['report_view_sections'].delete_one({'section': 'students'})
        with pytest.raises(RuntimeError, match='incomplete'): await exports.load_for_render(db, job)
    run(scenario())


def test_expired_export_lease_recovers_and_failed_render_has_bounded_retries(monkeypatch):
    async def scenario():
        db = raw(sample()); saved = await build(db, 'backlog-at-risk')
        job = await exports.request(db, INSTITUTE, ADMIN_USER, 'Admin', 'backlog-at-risk', saved['report_id'], 'xlsx')
        await exports.collection(db).update_one({'_id': job['_id']}, {'$set': {'state': 'running',
            'lease_token': 'expired-owner', 'lease_until': jobs.now()-timedelta(seconds=1)}})
        def broken(*args): raise RuntimeError('synthetic renderer failure')
        monkeypatch.setattr(exports, 'render', broken)
        for attempt in range(3):
            await exports.run_report_export({'db': db}, job['_id'])
            await exports.collection(db).update_one({'_id': job['_id']}, {'$set': {'next_attempt_at': jobs.now()}})
        failed = await exports.authorized(db, INSTITUTE, ADMIN_USER, job['_id'])
        assert failed['state'] == 'failed' and failed['attempts'] == 3
        retry = await exports.request(db, INSTITUTE, ADMIN_USER, 'Admin', 'backlog-at-risk', saved['report_id'], 'xlsx', retry=True)
        assert retry['state'] == 'queued' and retry['attempts'] == 0
    run(scenario())


@pytest.mark.parametrize('mode', ['absent', 'malpractice', 'pending_review', 'review_flag', 'zero', 'no_targets', 'no_matrix'])
def test_incremental_calculation_preserves_missing_review_and_zero_boundaries(mode):
    async def scenario():
        original, subject = standard()
        if mode in ('absent', 'malpractice'):
            original.c['answerDetails'].docs[0]['attendance_status'] = mode
        elif mode == 'pending_review': original.c['answerDetails'].docs[0]['evaluation_status'] = mode
        elif mode == 'review_flag': original.c['answerDetails'].docs[0]['questionwise_marking'][0]['flags'] = {'needs_review': True}
        elif mode == 'zero':
            for answer in original.c['answerDetails'].docs:
                for question in answer['questionwise_marking']: question['cos'][0]['ai_marks'] = 0
        elif mode == 'no_targets': original.c['programmeDetails'].docs[0]['targets'] = []
        elif mode == 'no_matrix': subject['co_po_matrix'] = {}
        db = raw(original)
        expected = await attainment.subject_attainment(db, subject)
        actual = [v async for v in facts.course_rows(db, INSTITUTE, [subject], attainment.subject_attainment)]
        assert actual == [expected]
    run(scenario())


def test_student_downloads_audit_every_cache_hit_and_deny_access_if_logging_fails(monkeypatch):
    from app.api.routers import reports_exports as router
    from app.api.deps import get_current_identity
    from app.db.mongodb import get_database
    async def scenario():
        db = raw(sample()); saved = await build(db, 'backlog-at-risk')
        app = FastAPI(); app.include_router(router.router)
        identity = {'role': 2, 'user_id': str(ADMIN_USER)}
        app.dependency_overrides[get_current_identity] = lambda: identity
        app.dependency_overrides[get_database] = lambda: db
        async with AsyncClient(transport=ASGITransport(app), base_url='http://offline') as client:
            requested = await client.post('/reports/exports', json={
                'kind': 'backlog-at-risk', 'report_id': saved['report_id'], 'format': 'xlsx'})
            assert requested.status_code == 202, requested.text
            export_id = requested.json()['export_id']
            await exports.run_report_export({'db': db}, export_id)
            url = f'/reports/exports/{export_id}/download'
            first = await client.get(url); second = await client.get(url)
            assert first.status_code == second.status_code == 200 and first.content == second.content
            assert first.headers['x-report-id'] == saved['report_id'] and first.headers['cache-control'] == 'no-store'
            assert await db[reports_backlog.ACCESS_LOG].count_documents({'action': 'export'}) == 2
            original = Collection.__getattr__
            def failed_log(collection, name):
                if collection.name == reports_backlog.ACCESS_LOG and name == 'insert_one':
                    async def fail(*args, **kwargs): raise RuntimeError('synthetic log failure')
                    return fail
                return original(collection, name)
            monkeypatch.setattr(Collection, '__getattr__', failed_log)
            denied = await client.get(url)
            assert denied.status_code == 503 and b'Chitra' not in denied.content
            identity['role'] = 3
            assert (await client.get(url)).status_code == 403
            identity['role'] = 2
            await db['instituteDetails'].update_one({'_id': INSTITUTE}, {'$set': {'institute_type': 'school'}})
            assert (await client.get(url)).status_code == 403
    run(scenario())


def test_late_export_owner_cannot_publish_its_file(monkeypatch):
    async def scenario():
        db = raw(sample()); saved = await build(db, 'backlog-at-risk')
        job = await exports.request(db, INSTITUTE, ADMIN_USER, 'Admin', 'backlog-at-risk', saved['report_id'], 'xlsx')
        load = exports.load_for_render
        async def replacement(db, owned):
            result = await load(db, owned)
            await exports.collection(db).update_one({'_id': owned['_id']}, {'$set': {
                'lease_token': 'replacement-owner', 'lease_until': jobs.now()+timedelta(seconds=90)}})
            return result
        monkeypatch.setattr(exports, 'load_for_render', replacement)
        await exports.run_report_export({'db': db}, job['_id'])
        current = await exports.authorized(db, INSTITUTE, ADMIN_USER, job['_id'])
        assert current['state'] == 'running' and current['lease_token'] == 'replacement-owner'
        with pytest.raises(HTTPException): await exports.content(db, current)
    run(scenario())


@pytest.mark.parametrize('kind,title', [('attainment', 'CO / PO Attainment'), ('result-analysis', 'Result Analysis'),
                                       ('data-check', 'Data Check'), ('scorecard', 'Committee Scorecard')])
def test_actual_pdf_export_keeps_snapshot_reference_and_reuses_identical_artifact(kind, title):
    from pathlib import Path
    import json
    fitz = pytest.importorskip('fitz', reason='PDF visual QA needs PyMuPDF')
    from playwright.sync_api import sync_playwright
    with sync_playwright() as browser_runtime:
        if not Path(browser_runtime.chromium.executable_path).is_file():
            pytest.skip('Local Chromium is not installed for PDF visual QA')
    async def scenario():
        original, _ = standard(); db = raw(original)
        if kind == 'scorecard':
            await build(db, 'overview'); await build(db, 'attainment')
        saved = await build(db, kind)
        job = await exports.request(db, INSTITUTE, ADMIN_USER, 'Offline QA', kind, saved['report_id'], 'pdf')
        await exports.run_report_export({'db': db}, job['_id'])
        finished = await exports.authorized(db, INSTITUTE, ADMIN_USER, job['_id'])
        assert finished['state'] == 'complete', finished
        content = await exports.content(db, finished)
        document = fitz.open(stream=content, filetype='pdf')
        if kind == 'attainment': assert len(document) == 1, 'Short report has an orphaned final page'
        text = '\n'.join(page.get_text() for page in document)
        assert title in text and saved['stamp']['run_ref'] in text and 'Offline QA' in text
        assert 'nan' not in text.casefold() and 'Infinity' not in text
        artifact = Path(r'D:/LMS github/output/pdf/phase8')
        artifact.mkdir(parents=True, exist_ok=True)
        (artifact / f'{kind}.pdf').write_bytes(content)
        (artifact / f'{kind}.json').write_text(json.dumps(saved), encoding='utf-8')
        for index, page in enumerate(document):
            page.get_pixmap(matrix=fitz.Matrix(1.3, 1.3)).save(str(artifact / f'{kind}-{index+1}.png'))
        again = await exports.request(db, INSTITUTE, ADMIN_USER, 'Offline QA', kind, saved['report_id'], 'pdf')
        assert again['state'] == 'complete' and await exports.content(db, again) == content
    run(scenario())
