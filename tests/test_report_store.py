"""Persistence, publication ordering, bounded storage and failure recovery. No network."""
import asyncio
import pytest
from fastapi import HTTPException

from app.services import report_store as store
from tests.report_store_fakes import StoreDb


def run(coro): return asyncio.run(coro)


def save(db, scope='all', institute='A', **values):
    async def operation():
        generation = await store.reserve(db, institute, scope)
        return await store.publish(db, institute, scope, generation, {'subjects': [], **values})
    return run(operation())


def test_restart_uses_durable_head_and_original_report_without_cache():
    db = StoreDb()
    report = save(db, generated_at='2026-11-30T10:00:00+00:00')
    assert run(store.latest_id(db, 'A', 'all')) == report['report_id']
    assert run(store.load(db, 'A', report['report_id'], 'all')) == report
    assert report['expires_at'] is None
    assert report['snapshot']['freshness_checked'] is False
    assert report['snapshot']['calculated_at'] == report['generated_at']


def test_older_build_finishing_last_cannot_replace_newer_completed_generation():
    db = StoreDb()
    first = run(store.reserve(db, 'A', 'all'))
    second = run(store.reserve(db, 'A', 'all'))
    newer = run(store.publish(db, 'A', 'all', second, {'value': 'new'}))
    older = run(store.publish(db, 'A', 'all', first, {'value': 'old'}))
    assert run(store.latest_id(db, 'A', 'all')) == newer['report_id']
    assert run(store.load(db, 'A', older['report_id'], 'all'))['value'] == 'old'


def test_unfinished_generation_keeps_previous_report_and_scope_and_tenant_are_isolated():
    db = StoreDb()
    report = save(db)
    run(store.reserve(db, 'A', 'all'))
    assert run(store.latest_id(db, 'A', 'all')) == report['report_id']
    for institute, scope, code in [('B', 'all', 404), ('A', 'semester1', 409)]:
        with pytest.raises(HTTPException) as error:
            run(store.load(db, institute, report['report_id'], scope))
        assert error.value.status_code == code
    assert run(store.latest_id(db, 'B', 'all')) is None


def test_large_snapshot_is_chunked_below_bson_limit_and_integrity_is_verified(monkeypatch):
    db = StoreDb()
    monkeypatch.setattr(store, 'CHUNK_BYTES', 1000)
    report = save(db, value='हिंदी' * 1000)
    parts = list(db.database.report_rows.find({'manifest_id': report['report_id']}))
    assert len(parts) > 1 and all(len(row['payload']) <= 1000 for row in parts)
    assert run(store.load(db, 'A', report['report_id'], 'all')) == report
    db.database.report_rows.update_one({'_id': parts[0]['_id']}, {'$set': {'payload': b'corrupt'}})
    with pytest.raises(HTTPException) as error: run(store.load(db, 'A', report['report_id'], 'all'))
    assert error.value.status_code == 503


def test_missing_chunk_never_returns_a_partial_report():
    db = StoreDb(); report = save(db)
    db.database.report_rows.delete_many({'manifest_id': report['report_id']})
    with pytest.raises(HTTPException) as error: run(store.load(db, 'A', report['report_id'], 'all'))
    assert error.value.status_code == 503


def test_failed_manifest_write_keeps_previous_head(monkeypatch):
    db = StoreDb(); previous = save(db)
    from tests.report_store_fakes import Collection
    original = Collection.__getattr__
    def getattribute(collection, name):
        if name == 'insert_one' and collection.collection.name == 'report_manifests':
            async def fail(*args, **kwargs): raise RuntimeError('synthetic disk failure')
            return fail
        return original(collection, name)
    monkeypatch.setattr(Collection, '__getattr__', getattribute)
    with pytest.raises(RuntimeError): save(db)
    assert run(store.latest_id(db, 'A', 'all')) == previous['report_id']


def test_rules_change_requires_new_latest_but_old_exact_snapshot_can_still_be_read(monkeypatch):
    db = StoreDb(); report = save(db)
    monkeypatch.setattr(store, 'RULES_VERSION', 'next-rules')
    assert run(store.latest_id(db, 'A', 'all')) is None
    assert run(store.load(db, 'A', report['report_id'], 'all')) == report


def test_indexes_enforce_unique_part_identity():
    db = StoreDb(); run(store.ensure_indexes(db))
    rows = db.database.report_rows.index_information()
    assert any(index.get('unique') and index['key'] == [('institute_id', 1), ('manifest_id', 1), ('part', 1)]
               for index in rows.values())
