"""Atomic source/outbox writes, tenant moves, reconciliation and publication fences. No network."""
import asyncio
from datetime import timedelta

import pytest
from bson import ObjectId
from pymongo import ReturnDocument

from app.db.reporting import Database
from app.services import report_outbox as outbox, report_reconcile as reconcile, report_store, report_jobs as jobs
from tests.report_store_fakes import StoreDb, Collection

A, B, SUBJECT, EXAM, ANSWER, USER = [ObjectId() for _ in range(6)]


def run(operation): return asyncio.run(operation)


def setup():
    raw = StoreDb()
    raw.database.instituteDetails.insert_many([{'_id': A}, {'_id': B}])
    raw.database.subjectDetails.insert_one({'_id': SUBJECT, 'institute_id': A})
    raw.database.newsavedDocs.insert_one({'_id': EXAM, 'subject_id': SUBJECT})
    raw.database.answerDetails.insert_one({'_id': ANSWER, 'exam_id': str(EXAM), 'total_final_marks': 5})
    return raw, Database(raw)


def test_legacy_answer_links_emit_atomic_tenant_event_without_persisting_answer_content():
    async def scenario():
        raw, db = setup()
        await db['answerDetails'].update_one({'_id': ANSWER}, {'$set': {'total_final_marks': 8}})
        assert await outbox.revision(db, A) == 1 and await outbox.revision(db, B) == 0
        receipt = raw.database.report_write_receipts.find_one()
        assert set(receipt) == {'_id', 'collection', 'identity', 'hash', 'deleted', 'institutes', 'checked_at'}
        assert raw.database.report_outbox.count_documents({'state': 'pending'}) == 1
        await db['answerDetails'].update_one({'_id': ANSWER}, {'$set': {'total_final_marks': 8, 'feedback': 'private'}})
        assert await outbox.revision(db, A) == 1
    run(scenario())


def test_outbox_failure_rolls_back_the_source_write(monkeypatch):
    original = Collection.__getattr__
    def attribute(collection, name):
        if collection.name == 'report_outbox' and name == 'insert_one':
            async def fail(*args, **kwargs): raise RuntimeError('synthetic outbox failure')
            return fail
        return original(collection, name)
    monkeypatch.setattr(Collection, '__getattr__', attribute)
    async def scenario():
        raw, db = setup()
        with pytest.raises(RuntimeError):
            await db['answerDetails'].update_one({'_id': ANSWER}, {'$set': {'total_final_marks': 8}})
        assert raw.database.answerDetails.find_one({'_id': ANSWER})['total_final_marks'] == 5
        assert await outbox.revision(db, A) == 0
    run(scenario())


def test_transaction_batches_events_and_includes_old_and_new_institutes():
    async def scenario():
        raw, db = setup()
        async def move(session):
            await db['subjectDetails'].update_one({'_id': SUBJECT}, {'$set': {'institute_id': B}}, session=session)
            await db['answerDetails'].update_one({'_id': ANSWER}, {'$set': {'total_final_marks': 9}}, session=session)
        async with await db.client.start_session() as session:
            await session.with_transaction(move)
        assert await outbox.revision(db, A) == await outbox.revision(db, B) == 1
        assert raw.database.report_outbox.count_documents({}) == 2
    run(scenario())


def test_update_then_delete_in_same_transaction_records_final_deleted_state():
    async def scenario():
        raw, db = setup()
        async def remove(session):
            await db['subjectDetails'].update_one({'_id': SUBJECT}, {'$set': {'name': 'renamed'}}, session=session)
            await db['subjectDetails'].delete_one({'_id': SUBJECT}, session=session)
        async with await db.client.start_session() as session:
            await session.with_transaction(remove)
        receipt = raw.database.report_write_receipts.find_one({'collection': 'subjectDetails'})
        assert receipt['deleted'] and await outbox.revision(db, A) == 1
    run(scenario())


@pytest.mark.parametrize('collection,field', [
    ('subjectDetails', 'co_po_matrix'), ('programmeDetails', 'co_target'),
    ('newsavedDocs', 'is_archived'), ('answerDetails', 'attendance_status'),
    ('evaluationDetails', 'questionEvaluationDetails'), ('academic_transcripts', 'is_stale'),
    ('reportTargets', 'value'), ('StudentSubjectRelationModel', 'batch_id'),
    ('studentDetails', 'roll_no'), ('schoolGradings', 'grades'), ('relativeGradings', 'bands')])
def test_report_input_families_share_the_write_boundary(collection, field):
    async def scenario():
        raw, db = setup(); identity = ObjectId()
        raw.database[collection].insert_one({'_id': identity, 'institute_id': A})
        await db[collection].update_one({'_id': identity}, {'$set': {field: 'changed'}})
        assert await outbox.revision(db, A) == 1
    run(scenario())


def test_user_identity_resolves_through_student_record_and_credentials_do_not_invalidate():
    async def scenario():
        raw, db = setup()
        raw.database.users.insert_one({'_id': USER, 'fullName': 'Student 1', 'password': 'hidden'})
        raw.database.studentDetails.insert_one({'user_id': USER, 'institute_id': A})
        await db['users'].update_one({'_id': USER}, {'$set': {'password': 'changed'}})
        assert await outbox.revision(db, A) == 0
        await db['users'].update_one({'_id': USER}, {'$set': {'fullName': 'Student 2'}})
        assert await outbox.revision(db, A) == 1
    run(scenario())


def test_standard_mutation_methods_preserve_results_and_invalidate():
    async def scenario():
        raw, db = setup()
        inserted = await db['subjectDetails'].insert_many([{'institute_id': A, 'name': 'X'}, {'institute_id': A, 'name': 'Y'}])
        assert len(inserted.inserted_ids) == 2
        await db['subjectDetails'].update_many({'institute_id': A}, {'$set': {'name': 'Updated'}})
        row = await db['subjectDetails'].find_one_and_update({'_id': SUBJECT}, {'$set': {'name': 'Final'}}, return_document=ReturnDocument.AFTER)
        assert row['name'] == 'Final'
        await db['subjectDetails'].replace_one({'_id': SUBJECT}, {'_id': SUBJECT, 'institute_id': B})
        await db['subjectDetails'].delete_many({'institute_id': A})
        assert await outbox.revision(db, A) == 5 and await outbox.revision(db, B) == 1
    run(scenario())


def test_revision_fence_rejects_old_inputs_and_leaves_last_good_head_unchanged():
    async def scenario():
        raw, db = setup()
        await db['report_source_revisions'].insert_one({'_id': str(A), 'revision': 0})
        await db['subjectDetails'].update_one({'_id': SUBJECT}, {'$set': {'co_target': 2}})
        async with await db.client.start_session() as session:
            with pytest.raises(outbox.SourceChanged):
                await session.with_transaction(lambda active: outbox.fence(db, A, 0, active))
        assert await outbox.revision(db, A) == 1
    run(scenario())


def test_direct_database_update_insert_and_delete_are_reconciled_without_timestamps():
    async def scenario():
        raw, db = setup()
        await reconcile.reconcile(db)  # establish projected input hashes
        before = await outbox.revision(db, A)
        raw.database.subjectDetails.update_one({'_id': SUBJECT}, {'$set': {'co_target': 2.5}})
        await reconcile.reconcile(db)
        assert await outbox.revision(db, A) > before
        before = await outbox.revision(db, A)
        await reconcile.reconcile(db)
        assert await outbox.revision(db, A) == before
        raw.database.subjectDetails.delete_one({'_id': SUBJECT})
        await reconcile.reconcile(db)
        assert await outbox.revision(db, A) > before
        raw.database.subjectDetails.insert_one({'institute_id': B, 'name': 'Direct import'})
        await reconcile.reconcile(db)
        assert await outbox.revision(db, B) > 0
    run(scenario())


def test_dispatch_replays_safely_and_keeps_failed_deliveries_pending(monkeypatch):
    from tests.test_reports_attainment import standard
    from tests.report_store_fakes import attach_store
    attach_store(monkeypatch)
    async def dispatch(*args, **kwargs): pass
    monkeypatch.setattr(jobs, 'dispatch', dispatch)
    async def scenario():
        db, _ = standard(); await jobs.ensure_indexes(db)
        key = 'testscope'
        generation = await report_store.reserve(db, A, key, {'programme': None, 'batch': None, 'semester': 1})
        await report_store.publish(db, A, key, generation, {'scope': {'programme': None, 'batch': None, 'semester': 1}})
        await outbox.changed(db, [A], 'test', None)
        await outbox.dispatch_outbox({'db': db, 'redis': object()})
        job = await jobs.active_build(db, A, __import__('app.services.reports_attainment_runs', fromlist=['scope_key']).scope_key(A, None, None, 1))
        assert job
        await db['report_outbox'].update_many({}, {'$set': {'state': 'pending'}})
        await outbox.dispatch_outbox({'db': db, 'redis': object()})
        assert (await jobs.active_build(db, A, job['scope_key']))['_id'] == job['_id']
    run(scenario())


def test_source_change_during_worker_build_requeues_without_publishing_old_inputs(monkeypatch):
    from app.services import reports_attainment as calculation
    from tests.test_reports_attainment import standard
    from tests.test_reports_overview import INSTITUTE
    async def scenario():
        fixture, subject = standard(); raw = StoreDb()
        for name, collection in fixture.c.items():
            if collection.docs: raw.database[name].insert_many(collection.docs)
        db = Database(raw); await jobs.ensure_indexes(db)
        job = await jobs.request_build(db, INSTITUTE)
        original = calculation.prepare_attainment
        async def changed_during_build(*args, **kwargs):
            await db['subjectDetails'].update_one({'_id': subject['_id']}, {'$set': {'subject_name': 'Changed during build'}})
            return await original(*args, **kwargs)
        monkeypatch.setattr(calculation, 'prepare_attainment', changed_during_build)
        await jobs.run_attainment_build({'db': db}, job['_id'])
        stored = await jobs.get_build(db, INSTITUTE, job['_id'])
        assert stored['state'] == 'queued' and stored['source_restarts'] == 1 and stored['attempts'] == 0
        assert await report_store.latest_id(db, INSTITUTE, job['scope_key']) is None
        monkeypatch.setattr(calculation, 'prepare_attainment', original)
        await jobs.collection(db).update_one({'_id': job['_id']},
            {'$set': {'next_attempt_at': jobs.now() - timedelta(seconds=1)}})
        # The records have since been quiet for longer than the quiet period.
        await db['report_source_revisions'].update_one({'_id': str(INSTITUTE)},
            {'$set': {'changed_at': jobs.now() - timedelta(minutes=5)}})
        await jobs.run_attainment_build({'db': db}, job['_id'])
        stored = await jobs.get_build(db, INSTITUTE, job['_id'])
        assert stored['state'] == 'complete'
        snapshot = await report_store.load(db, INSTITUTE, stored['report_id'], job['scope_key'])
        assert snapshot['snapshot']['source_revision'] == await outbox.revision(db, INSTITUTE)
    run(scenario())


def test_deleted_scope_is_retired_and_restored_scope_is_scheduled_again(monkeypatch):
    async def dispatch(*args, **kwargs): pass
    monkeypatch.setattr(jobs, 'dispatch', dispatch)
    async def scenario():
        raw, db = setup(); batch = ObjectId()
        raw.database.batchDetails.insert_one({'_id': batch, 'institute_id': A})
        await jobs.ensure_indexes(db)
        from app.services.reports_attainment_runs import scope_key
        scope = {'programme': None, 'batch': str(batch), 'semester': 1}
        key = scope_key(A, **scope)
        generation = await report_store.reserve(db, A, key, scope)
        report = await report_store.publish(db, A, key, generation, {'scope': scope}, source_revision=0)
        await db['batchDetails'].delete_one({'_id': batch})
        await outbox.dispatch_outbox({'db': db, 'redis': None})
        assert await report_store.latest_id(db, A, key) is None
        assert await jobs.active_build(db, A, key) is None
        await db['batchDetails'].insert_one({'_id': batch, 'institute_id': A})
        await outbox.dispatch_outbox({'db': db, 'redis': None})
        assert await report_store.latest_id(db, A, key) == report['report_id']
        assert await jobs.active_build(db, A, key)
    run(scenario())


def test_replayed_event_does_not_keep_postponing_queued_work(monkeypatch):
    async def scenario():
        raw, db = setup(); await jobs.ensure_indexes(db)
        job = await jobs.request_build(db, A, automatic=True, requested_revision=2)
        past = jobs.now() - timedelta(seconds=1)
        await jobs.collection(db).update_one({'_id': job['_id']}, {'$set': {'next_attempt_at': past}})
        await jobs.request_build(db, A, automatic=True, requested_revision=2)
        stored = await jobs.get_build(db, A, job['_id'])
        assert stored['next_attempt_at'].replace(tzinfo=None) == past.replace(tzinfo=None, microsecond=past.microsecond // 1000 * 1000)
    run(scenario())


def test_core_attainment_sources_refresh_with_optional_views_disabled(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings,'REPORT_VIEWS_ENABLED',False)
    async def dispatch(*args,**kwargs): pass
    monkeypatch.setattr(jobs,'dispatch',dispatch)
    async def scenario():
        raw,db=setup();await jobs.ensure_indexes(db)
        from app.services.reports_attainment_runs import scope_key
        scope={'programme':None,'batch':None,'semester':None};key=scope_key(A,**scope)
        for kind in ('consolidated-co','direct-po','pso-attainment'):
            generation=await report_store.reserve(db,A,key,scope,kind)
            await report_store.publish(db,A,key,generation,{'scope':scope},source_revision=0,report_type=kind)
        await outbox.changed(db,[A],'source_edit',None)
        await outbox.dispatch_outbox({'db':db,'redis':None,'institute_id':str(A)})
        for kind in ('consolidated-co','direct-po','pso-attainment'):
            assert await jobs.active_build(db,A,key,kind)
        assert await db['report_outbox'].count_documents({'state':'pending'})==0
    run(scenario())


def test_find_and_modify_upsert_before_return_still_records_the_insert():
    async def scenario():
        raw, db = setup()
        result = await db['subjectDetails'].find_one_and_update({'code': 'NEW'},
            {'$set': {'code': 'CHANGED', 'institute_id': A}}, upsert=True)
        assert result is None
        assert raw.database.subjectDetails.find_one({'code': 'CHANGED'})
        assert await outbox.revision(db, A) == 1
    run(scenario())


def test_restoring_old_values_creates_a_new_revision_not_a_revision_rollback():
    async def scenario():
        raw, db = setup()
        await db['answerDetails'].update_one({'_id': ANSWER}, {'$set': {'total_final_marks': 9}})
        await db['answerDetails'].update_one({'_id': ANSWER}, {'$set': {'total_final_marks': 5}})
        assert await outbox.revision(db, A) == 2
    run(scenario())


def test_reconciliation_receipts_do_not_mix_tenants_in_a_shared_scan_batch():
    async def scenario():
        raw, db = setup()
        raw.database.subjectDetails.insert_one({'institute_id': B, 'name': 'Other institution'})
        await reconcile.reconcile(db)
        before = await outbox.revision(db, B)
        await db['subjectDetails'].update_one({'_id': SUBJECT}, {'$set': {'co_target': 2.2}})
        assert await outbox.revision(db, B) == before
    run(scenario())


def test_database_dependency_wraps_motor_sources_and_preserves_read_cursors(monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorCursor
    from app.db import mongodb
    from app.db.reporting import Collection as ReportingCollection
    client = AsyncIOMotorClient('mongodb://127.0.0.1:1', connect=False)
    try:
        monkeypatch.setattr(mongodb, '_db', client['isolated_no_network'])
        db = mongodb.get_database()
        assert isinstance(db['answerDetails'], ReportingCollection)
        assert isinstance(db.answerDetails, ReportingCollection)
        assert isinstance(db.get_collection('answerDetails'), ReportingCollection)
        assert isinstance(db['answerDetails'].find({}), AsyncIOMotorCursor)
        assert not isinstance(db['report_outbox'], ReportingCollection)
    finally: client.close()


# --- Builds while records keep changing (exam marking) -------------------------------------
def busy_fixture():
    from tests.test_reports_attainment import standard
    from tests.test_reports_overview import INSTITUTE
    fixture, subject = standard(); raw = StoreDb()
    for name, collection in fixture.c.items():
        if collection.docs: raw.database[name].insert_many(collection.docs)
    return Database(raw), subject, INSTITUTE


def test_build_waits_for_a_quiet_moment_without_using_an_attempt():
    async def scenario():
        db, _, INSTITUTE = busy_fixture(); await jobs.ensure_indexes(db)
        job = await jobs.request_build(db, INSTITUTE)
        changed = jobs.now() - timedelta(seconds=5)
        await db['report_source_revisions'].update_one({'_id': str(INSTITUTE)},
            {'$set': {'revision': 3, 'changed_at': changed}}, upsert=True)
        await jobs.run_attainment_build({'db': db}, job['_id'])
        stored = await jobs.get_build(db, INSTITUTE, job['_id'])
        assert stored['state'] == 'queued' and stored['attempts'] == 0 and stored['quiet_waits'] == 1
        wait = jobs.aware(stored['next_attempt_at']) - changed
        assert abs(wait.total_seconds() - jobs.QUIET_SECONDS) < 1
        assert await report_store.latest_id(db, INSTITUTE, job['scope_key']) is None
    run(scenario())


def test_quiet_wait_has_a_limit_so_busy_records_cannot_postpone_a_build_forever():
    async def scenario():
        db, _, INSTITUTE = busy_fixture(); await jobs.ensure_indexes(db)
        job = await jobs.request_build(db, INSTITUTE)
        await jobs.collection(db).update_one({'_id': job['_id']},
            {'$set': {'created_at': jobs.now() - timedelta(seconds=jobs.MAX_QUIET_WAIT + 1)}})
        await db['report_source_revisions'].update_one({'_id': str(INSTITUTE)},
            {'$set': {'revision': 0, 'changed_at': jobs.now()}}, upsert=True)
        await jobs.run_attainment_build({'db': db}, job['_id'])
        assert (await jobs.get_build(db, INSTITUTE, job['_id']))['state'] == 'complete'
    run(scenario())


def test_after_repeated_changes_the_build_publishes_an_honestly_older_copy(monkeypatch):
    from app.services import reports_attainment as calculation
    async def scenario():
        db, subject, INSTITUTE = busy_fixture(); await jobs.ensure_indexes(db)
        job = await jobs.request_build(db, INSTITUTE)
        await jobs.collection(db).update_one({'_id': job['_id']},
            {'$set': {'source_restarts': jobs.TOLERATE_AFTER_RESTARTS, 'created_at': jobs.now() - timedelta(seconds=jobs.MAX_QUIET_WAIT + 1)}})
        original = calculation.prepare_attainment
        async def changed_during_build(*args, **kwargs):
            await db['subjectDetails'].update_one({'_id': subject['_id']}, {'$set': {'subject_name': 'Changed again'}})
            return await original(*args, **kwargs)
        monkeypatch.setattr(calculation, 'prepare_attainment', changed_during_build)
        started = await outbox.revision(db, INSTITUTE)
        await jobs.run_attainment_build({'db': db}, job['_id'])
        stored = await jobs.get_build(db, INSTITUTE, job['_id'])
        assert stored['state'] == 'complete' and stored['tolerate_changes'] is True
        snapshot = await report_store.load(db, INSTITUTE, stored['report_id'], job['scope_key'])
        current = await outbox.revision(db, INSTITUTE)
        # The copy keeps the revision it started from, so it reads as older than the latest records.
        assert snapshot['snapshot']['source_revision'] == started and current > started
    run(scenario())


def test_strict_fence_still_refuses_and_lenient_fence_accepts():
    async def scenario():
        _, db = setup()
        await db['report_source_revisions'].insert_one({'_id': 'inst', 'revision': 5})
        with pytest.raises(outbox.SourceChanged):
            await outbox.fence(db, 'inst', 4, None)
        await outbox.fence(db, 'inst', 5, None)
        await outbox.fence(db, 'inst', None, None)
        with pytest.raises(outbox.SourceChanged):
            await outbox.fence(db, 'unknown', None, None)
    run(scenario())


def test_tolerant_dependency_accepts_a_recent_older_copy_only_when_asked(monkeypatch):
    from app.services import report_views
    from app.services.reports_attainment_runs import scope_key
    async def scenario():
        _, db = setup(); institute = ObjectId()
        async def no_dispatch(*args, **kwargs): pass
        monkeypatch.setattr(jobs, 'dispatch', no_dispatch)
        key = scope_key(institute, None, None, None)
        generation = await report_store.reserve(db, institute, key, {}, 'consolidated-co')
        await report_store.publish(db, institute, key, generation, {'generated_at': jobs.now().isoformat(), 'courses': []},
                                   source_revision=7, report_type='consolidated-co')
        with pytest.raises(report_views.DependencyPending):
            await report_views.dependency(db, institute, 'consolidated-co', None, None, None, 9, jobs.now())
        found = await report_views.dependency(db, institute, 'consolidated-co', None, None, None, 9, jobs.now(), tolerate=True)
        assert found['snapshot']['source_revision'] == 7
    run(scenario())
