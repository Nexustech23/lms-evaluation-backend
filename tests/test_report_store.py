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
    import base64, os
    report = save(db, value='हिंदी' + base64.b64encode(os.urandom(6000)).decode())  # random text does not compress away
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


# --- Cleanup of old saved copies --------------------------------------------------------------
from datetime import datetime, timedelta, timezone
from bson import ObjectId


def publish(db, scope='all', kind='attainment', institute='A', age_days=0, **body):
    async def operation():
        generation = await store.reserve(db, institute, scope, {}, kind)
        report = await store.publish(db, institute, scope, generation, {'generated_at': '2026-01-01', **body},
                                     source_revision=1, report_type=kind)
        db.database.report_manifests.update_one({'_id': report['report_id']},
            {'$set': {'created_at': datetime.now(timezone.utc) - timedelta(days=age_days)}})
        return report['report_id']
    return run(operation())


def exists(db, rid):
    return db.database.report_manifests.count_documents({'_id': rid}) == 1 and db.database.report_rows.count_documents({'manifest_id': rid}) > 0


def test_cleanup_keeps_current_newest_recent_and_removes_old_copies():
    db = StoreDb()
    old = [publish(db, age_days=30 - i) for i in range(6)]  # oldest first; the last one is the current copy
    recent = publish(db, age_days=1)
    result = run(store.cleanup(db))
    assert result['deleted_copies'] == 4
    assert [exists(db, r) for r in old] == [False, False, False, False, True, True]
    assert exists(db, recent) and run(store.latest_id(db, 'A', 'all')) == recent
    assert run(store.load(db, 'A', recent, 'all'))['report_id'] == recent


def test_cleanup_keeps_whatever_a_kept_copy_depends_on():
    db = StoreDb()
    co = publish(db, scope='s', kind='consolidated-co', age_days=40)
    for i in range(4):  # newer CO copies push the original out of the newest three
        publish(db, scope='s', kind='consolidated-co', age_days=30 - i)
    direct = publish(db, scope='s', kind='direct-po', age_days=20, dependency={'report_id': co})
    final = publish(db, scope='s', kind='final-po', age_days=10, dependencies={'direct': {'report_id': direct}, 'indirect': None})
    run(store.cleanup(db))
    assert exists(db, co) and exists(db, direct) and exists(db, final)
    assert db.database.report_manifests.find_one({'_id': direct})['depends_on'] == [co]


def test_cleanup_learns_sources_of_copies_saved_before_the_field_existed():
    db = StoreDb()
    co = publish(db, scope='s', kind='consolidated-co', age_days=40)
    for i in range(4):
        publish(db, scope='s', kind='consolidated-co', age_days=30 - i)
    direct = publish(db, scope='s', kind='direct-po', age_days=20, dependency={'report_id': co})
    db.database.report_manifests.update_one({'_id': direct}, {'$unset': {'depends_on': ''}})
    result = run(store.cleanup(db))
    assert result['backfilled'] >= 1 and exists(db, co)


def test_cleanup_keeps_copies_used_by_exports_and_removes_unfinished_and_orphans():
    db = StoreDb()
    exported = publish(db, age_days=60)
    for i in range(4):
        publish(db, age_days=30 - i)
    db.database.report_exports.insert_one({'_id': 'x', 'report_id': exported})
    db.database.report_manifests.insert_one({'_id': 'unfinished', 'institute_id': 'A', 'state': 'prepared',
        'created_at': datetime.now(timezone.utc) - timedelta(days=2), 'scope_key': 'all', 'report_type': 'attainment'})
    db.database.report_rows.insert_one({'_id': ObjectId.from_datetime(datetime.now(timezone.utc) - timedelta(days=2)),
        'institute_id': 'A', 'manifest_id': 'unfinished', 'part': 0, 'payload': b'x'})
    db.database.report_rows.insert_one({'_id': ObjectId.from_datetime(datetime.now(timezone.utc) - timedelta(days=3)),
        'institute_id': 'A', 'manifest_id': 'no-manifest', 'part': 0, 'payload': b'x'})
    db.database.report_rows.insert_one({'institute_id': 'A', 'manifest_id': 'being-written-now', 'part': 0, 'payload': b'x'})
    result = run(store.cleanup(db))
    assert exists(db, exported)
    assert db.database.report_manifests.count_documents({'_id': 'unfinished'}) == 0
    assert db.database.report_rows.count_documents({'manifest_id': {'$in': ['unfinished', 'no-manifest']}}) == 0
    assert db.database.report_rows.count_documents({'manifest_id': 'being-written-now'}) == 1
    assert result['orphan_rows'] == 1


def test_cleanup_never_touches_another_institutes_current_copy_and_runs_once_per_hour():
    db = StoreDb()
    mine = [publish(db, institute='A', age_days=30 - i) for i in range(5)]
    theirs = publish(db, institute='B', age_days=90)
    run(store.cleanup(db))
    assert exists(db, theirs) and exists(db, mine[-1])
    first = run(store.cleanup_job({'db': db}))
    second = run(store.cleanup_job({'db': db}))
    assert first is not None and second is None


def test_saved_copies_are_stored_compressed_and_read_back_exactly():
    db = StoreDb()
    big = [{'student': f'S{i}', 'history': [{'semester': s, 'status': 'passed'} for s in range(8)]} for i in range(200)]
    saved = save(db, students=big)
    manifest = db.database.report_manifests.find_one({'_id': saved['report_id']})
    assert manifest['encoding'] == 'zlib' and manifest['stored_bytes'] < manifest['bytes'] / 5
    loaded = run(store.load(db, 'A', saved['report_id'], 'all'))
    assert loaded['students'] == big and loaded['report_id'] == saved['report_id']
