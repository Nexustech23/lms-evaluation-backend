"""Deterministic aggregate calculations and snapshot permissions; no network, paid models or live DB."""
import asyncio
import json
import pytest
from bson import ObjectId
from fastapi import HTTPException
from app.services import reports_attainment as ra, reports_attainment_runs as runs
from tests.test_reports_attainment import standard, course, TARGETS, run, call
from tests.test_reports_overview import database, INSTITUTE, OTHER_INSTITUTE
from tests.report_store_fakes import attach_store


@pytest.fixture(autouse=True)
def storage(monkeypatch):
    attach_store(monkeypatch)


class Redis:
    def __init__(self): self.values = {}; self.writes = []
    async def get(self, key): return self.values.get(key)
    async def setex(self, key, ttl, value): self.values[key] = value; self.writes.append((key, ttl))


@pytest.fixture
def cache(monkeypatch):
    redis = Redis()
    monkeypatch.setattr(runs, "get_redis", lambda: redis)
    return redis


async def collect(db, **kwargs):
    events = [item async for item in runs.calculate_report(db, INSTITUTE, **kwargs)]
    return [(item.splitlines()[0][7:], json.loads(item.splitlines()[1][6:])) for item in events if item.startswith('event:')]


def test_500_courses_complete_and_progress_never_publishes_partial_aggregate_totals(cache):
    db = database(subjectDetails=[course(f"Course {i}") for i in range(500)])
    events = run(collect(db))
    assert events[0] == ("progress", {"state": "preparing"})
    progress = [value for kind, value in events if kind == "progress" and "processed" in value]
    assert [value["processed"] for value in progress] == list(range(501))
    assert all("overall" not in value and "counts" not in value for value in progress)
    kind, report = events[-1]
    assert kind == "complete" and len(report["subjects"]) == 500
    assert report["counts"]["no_data"] == 500 and report["counts"]["computed"] == 0
    assert len(cache.writes) == 1 and all(ttl == 900 for _, ttl in cache.writes)
    assert all(col.updates == 0 for col in db.c.values())


def test_completed_snapshot_is_reused_and_refresh_recalculates(cache, monkeypatch):
    db, _ = standard()
    first = run(collect(db))[-1][1]
    second = run(collect(db))
    assert len(second) == 1 and second[0][1]["cached"] is True
    assert first["report_id"] == second[0][1]["report_id"]
    third = run(collect(db, refresh=True))[-1][1]
    assert third["report_id"] != first["report_id"] and third["cached"] is False


def test_preparing_status_precedes_scope_queries_and_timings_cover_cold_and_warm(cache, monkeypatch):
    db, _ = standard()
    recorded = []
    monkeypatch.setattr(runs, 'diagnostic_event', lambda name, **fields: recorded.append((name, fields)))
    original = ra.prepare_attainment
    preparation_started = False
    async def prepare(*args, **kwargs):
        nonlocal preparation_started
        preparation_started = True
        return await original(*args, **kwargs)
    monkeypatch.setattr(ra, 'prepare_attainment', prepare)
    async def cold():
        iterator = runs.calculate_report(db, INSTITUTE)
        assert await anext(iterator) == runs.event('progress', {'state': 'preparing'})
        assert preparation_started is False
        return [item async for item in iterator]
    run(cold())
    cold_metrics = recorded[-1][1]
    assert cold_metrics['state'] == 'complete' and cold_metrics['cached'] is False
    assert cold_metrics['processed'] == cold_metrics['total'] == 1
    assert all(cold_metrics[key] >= 0 for key in
               ['cache_ms', 'prepare_ms', 'courses_ms', 'assemble_ms', 'publish_ms', 'duration_ms'])
    recorded.clear()
    run(collect(db))
    assert recorded[-1][1]['cached'] is True
    assert 'courses_ms' not in recorded[-1][1]
    assert 'cache_ms' in recorded[-1][1]


def test_stream_headers_disable_proxy_compression_and_buffering():
    db, _ = standard()
    response = call('reports_attainment_stream', db)
    assert response.media_type == 'text/event-stream'
    assert 'no-transform' in response.headers['cache-control']
    assert 'no-store' in response.headers['cache-control']
    assert response.headers['x-accel-buffering'] == 'no'


def test_failure_logs_safe_outcome_without_publishing_partial_report(cache, monkeypatch):
    recorded = []
    monkeypatch.setattr(runs, 'diagnostic_event', lambda name, **fields: recorded.append((name, fields)))
    async def fail(*args, **kwargs): raise RuntimeError('private database details')
    monkeypatch.setattr(ra, 'prepare_attainment', fail)
    result = run(collect(database()))
    assert result[-1][0] == 'error' and cache.writes == []
    assert recorded[-1][1]['state'] == 'error'
    assert 'private' not in json.dumps(recorded) + json.dumps(result)


def test_snapshot_export_is_institute_and_scope_bound_and_missing_ids_fail_closed(cache):
    db, _ = standard()
    report = run(collect(db))[-1][1]
    assert run(runs.saved_report(db, INSTITUTE, report["report_id"]))["overall"] == report["overall"]
    for institute, programme, code in [(OTHER_INSTITUTE, None, 404), (INSTITUTE, str(ObjectId()), 409)]:
        with pytest.raises(HTTPException) as error:
            run(runs.saved_report(db, institute, report["report_id"], programme=programme))
        assert error.value.status_code == code
    cache.values.clear()
    assert run(runs.saved_report(db, INSTITUTE, report['report_id']))['report_id'] == report['report_id']
    run(db['report_manifests'].delete_one({'_id': report['report_id']}))
    cache.values.clear()
    with pytest.raises(HTTPException): run(runs.saved_report(db, INSTITUTE, report['report_id']))


def test_redis_eviction_and_process_cache_reset_reuse_mongo_without_calculation(cache, monkeypatch):
    db, _ = standard()
    report = run(collect(db))[-1][1]
    cache.values.clear()
    async def forbidden(*args, **kwargs): raise AssertionError('must not recalculate')
    monkeypatch.setattr(ra, 'prepare_attainment', forbidden)
    result = run(collect(db))
    assert len(result) == 1 and result[0][1]['report_id'] == report['report_id']
    assert result[0][1]['cached'] is True and result[0][1]['expires_at'] is None
    assert cache.values  # best-effort cache warming after Mongo retrieval


def test_redis_outage_still_saves_reads_and_exports_durable_reports(cache, monkeypatch):
    db, _ = standard()
    def unavailable(): raise ConnectionError('offline')
    monkeypatch.setattr(runs, 'get_redis', unavailable)
    report = run(collect(db))[-1][1]
    assert run(collect(db))[-1][1]['report_id'] == report['report_id']
    assert run(runs.saved_report(db, INSTITUTE, report['report_id']))['overall'] == report['overall']


def test_corrupt_cache_falls_back_to_durable_snapshot(cache):
    db, _ = standard(); report = run(collect(db))[-1][1]
    cache.values[runs.PREFIX + report['report_id']] = '{invalid'
    assert run(collect(db))[-1][1]['report_id'] == report['report_id']


def test_slow_redis_is_bounded_and_cannot_block_durable_report_read(cache, monkeypatch):
    db, _ = standard(); report = run(collect(db))[-1][1]
    class Slow:
        async def get(self, *args): await asyncio.sleep(60)
        async def setex(self, *args): await asyncio.sleep(60)
    monkeypatch.setattr(runs, 'get_redis', lambda: Slow())
    monkeypatch.setattr(runs, 'CACHE_TIMEOUT', .001)
    async def scenario():
        return await asyncio.wait_for(collect(db), timeout=1)
    assert run(scenario())[-1][1]['report_id'] == report['report_id']


def test_failed_refresh_retains_previous_completed_head(cache, monkeypatch):
    db, _ = standard(); report = run(collect(db))[-1][1]
    async def fail(*args, **kwargs): raise RuntimeError('synthetic failure')
    monkeypatch.setattr(ra, 'prepare_attainment', fail)
    assert run(collect(db, refresh=True))[-1][0] == 'error'
    assert run(collect(db))[-1][1]['report_id'] == report['report_id']


def test_existing_open_pages_can_export_legacy_snapshot_until_original_ttl(cache):
    import uuid
    db = database(); report_id = uuid.uuid4().hex
    old = {'report_id': report_id, 'expires_at': '2026-11-30T10:00:00+00:00', 'overall': {}}
    cache.values[runs.LEGACY_PREFIX + report_id] = json.dumps({
        'institute_id': str(INSTITUTE), 'scope_key': runs.scope_key(INSTITUTE, None, None, None), 'report': old})
    assert run(runs.saved_report(db, INSTITUTE, report_id)) == old
    with pytest.raises(HTTPException): run(runs.saved_report(db, OTHER_INSTITUTE, report_id))
    cache.values.clear()
    with pytest.raises(HTTPException): run(runs.saved_report(db, INSTITUTE, report_id))


def test_unexpected_course_failure_is_visible_and_excluded_not_zero(monkeypatch):
    db, _ = standard()
    async def broken(*args): raise RuntimeError('synthetic failure')
    monkeypatch.setattr(ra, 'subject_attainment', broken)
    report = run(ra.build_attainment(db, INSTITUTE))
    assert report['counts']['calculation_error'] == 1
    assert report['counts']['computed'] == 0 and report['overall']['co_total'] == 0
    assert report['counts']['attention'] == 1


def test_unequal_mapping_weights_use_sum_over_sum_not_course_percentage_mean():
    rows = [{'co': [], 'po': {'PO1': {'percent': 100, 'attained_weight': 1, 'total_weight': 1}}},
            {'co': [], 'po': {'PO1': {'percent': 0, 'attained_weight': 0, 'total_weight': 9}}}]
    value = ra._roll_up(rows)['po']['PO1']
    assert value['percent'] == 10 and value['mean_of_courses_percent'] == 50


def test_course_concurrency_is_bounded_and_cancellation_cleans_pending_tasks(monkeypatch):
    active = maximum = 0
    async def one(db, subject):
        nonlocal active, maximum
        active += 1; maximum = max(maximum, active)
        try: await asyncio.sleep(.01); return subject
        finally: active -= 1
    monkeypatch.setattr(ra, 'subject_attainment', one)
    async def scenario():
        iterator = ra.course_batches(None, [course(str(i)) for i in range(50)])
        await anext(iterator)
        await iterator.aclose()
    run(scenario())
    assert maximum <= ra.CONCURRENT_COURSES and active == 0


def test_po_target_counts_programme_po_pairs_and_missing_target_stays_unknown():
    db, _ = standard()
    report = run(ra.build_attainment(db, INSTITUTE))
    assert report['counts']['po_total'] == 2 and report['counts']['po_met'] is None


def test_snapshot_export_does_not_recalculate_after_saved_marks_change(cache):
    import io
    from openpyxl import load_workbook
    db, _ = standard()
    report = run(collect(db))[-1][1]
    db['answerDetails'].docs.clear()
    response = call('reports_attainment_export', db, report_id=report['report_id'])
    workbook = load_workbook(io.BytesIO(response.body))
    assert 'CO2 3.0/1.8 attained' in workbook['Courses']['G2'].value
    assert workbook['CO details']['E2'].value == 1


def test_pdf_export_reads_original_durable_snapshot_after_eviction_and_source_change(cache, monkeypatch):
    from app.api.routers import reports_overview as router
    db, _ = standard(); report = run(collect(db))[-1][1]
    db['answerDetails'].docs.clear()
    cache.values.clear()
    async def rendered(html, filename, snapshot):
        assert filename == 'co-po-attainment' and html
        return snapshot
    monkeypatch.setattr(router, '_pdf', rendered)
    exported = call('reports_attainment_pdf', db, report_id=report['report_id'])
    assert exported['report_id'] == report['report_id'] and exported['overall'] == report['overall']


def test_no_positive_po_weights_preserves_co_results_with_an_explicit_gap():
    db, subject = standard()
    subject['co_po_matrix'] = {'CO1': {'PO1': 0}, 'CO2': {'PO1': -1}}
    report = run(ra.build_attainment(db, INSTITUTE))
    assert report['subjects'][0]['status'] == 'no_po_weights'
    assert report['counts']['computed'] == 1 and report['counts']['with_po'] == 0
    assert report['counts']['no_po_weights'] == 1 and report['overall']['co_total'] == 2
