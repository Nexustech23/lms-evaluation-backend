"""Bounded-memory reconciliation for direct database maintenance that bypasses hooks."""
import asyncio
import time
import uuid
from datetime import timedelta

from pymongo.errors import BulkWriteError, DuplicateKeyError
from app.core.diagnostics import event
from app.services import report_outbox as outbox
from app.services.result_revision import transaction

INTERVAL = 300
BATCH = 128


async def bootstrap(db):
    for institute in await db['report_heads'].distinct('institute_id'):
        async def initialize(session):
            row = await db['report_source_revisions'].find_one({'_id': institute}, session=session)
            if not row or not row.get('automatic_updates'):
                await db['report_source_revisions'].update_one({'_id': institute},
                    {'$set': {'automatic_updates': True}}, upsert=True, session=session)
                await outbox.changed(db, [institute], 'automatic_updates_enabled', session)
        await transaction(db, initialize)


async def repair(db, name, identity):
    async def change(session):
        row = await db[name].find_one({'_id': identity}, outbox.projection(name), session=session)
        key = outbox.receipt_id(name, identity)
        receipt = await db['report_write_receipts'].find_one({'_id': key}, session=session)
        digest = outbox.fingerprint(row)
        if receipt and receipt['hash'] == digest: return
        current_owners = await outbox.institutes_for(db, [(name, row)], session) if row else set()
        tenants = set((receipt or {}).get('institutes', [])) | current_owners
        if not tenants:
            tenants.update(await db['report_heads'].distinct('institute_id', session=session))
        await outbox.changed(db, tenants, 'reconciled_source_write', session)
        await db['report_write_receipts'].update_one({'_id': key}, {'$set': {
            'collection': name, 'identity': identity, 'hash': digest, 'deleted': row is None,
            'institutes': sorted(current_owners if row else tenants), 'checked_at': outbox.now()}}, upsert=True, session=session)
    await transaction(db, change)


async def reconcile(db):
    owner, scan = uuid.uuid4().hex, uuid.uuid4().hex
    locks = db['report_reconciliations']
    try:
        lock = await locks.find_one_and_update({'_id': 'lease', '$or': [
            {'lease_until': {'$lte': outbox.now()}}, {'lease_until': {'$exists': False}}]},
            {'$set': {'owner': owner, 'lease_until': outbox.now() + timedelta(seconds=120)}}, upsert=True)
    except DuplicateKeyError:
        return
    state = await locks.find_one({'_id': 'baseline'})
    baseline = not (state or {}).get('initialized')
    lost = asyncio.Event()
    async def renew():
        try:
            while True:
                await asyncio.sleep(20)
                result = await locks.update_one({'_id': 'lease', 'owner': owner,
                    'lease_until': {'$gt': outbox.now()}},
                    {'$set': {'lease_until': outbox.now() + timedelta(seconds=120)}})
                if result.matched_count != 1:
                    lost.set(); return
        except Exception:
            lost.set()
    renew_task = asyncio.create_task(renew())
    try:
        for name in sorted(outbox.WATCHED):
            cursor = db[name].find({}, outbox.projection(name)).batch_size(BATCH)
            batch = []
            async def check(rows):
                if lost.is_set(): raise RuntimeError('Reconciliation lease lost')
                lease = await locks.update_one({'_id': 'lease', 'owner': owner,
                    'lease_until': {'$gt': outbox.now()}},
                    {'$set': {'lease_until': outbox.now() + timedelta(seconds=120)}})
                if lease.matched_count != 1: raise RuntimeError('Reconciliation lease lost')
                keyed = {outbox.receipt_id(name, row['_id']): row for row in rows}
                receipts = {receipt['_id']: receipt for receipt in await db['report_write_receipts'].find(
                    {'_id': {'$in': list(keyed)}}).to_list(length=BATCH)}
                missing = []
                for key, row in keyed.items():
                    receipt = receipts.get(key)
                    if receipt is None and baseline:
                        missing.append({'_id': key, 'collection': name, 'identity': row['_id'],
                            'hash': outbox.fingerprint(row), 'deleted': False, 'checked_at': outbox.now()})
                    elif receipt is None or receipt['hash'] != outbox.fingerprint(row):
                        await repair(db, name, row['_id'])
                if missing:
                    owners = await outbox.owners_for(db, [(name, keyed[item['_id']]) for item in missing])
                    for item, tenants in zip(missing, owners): item['institutes'] = sorted(tenants)
                    try:
                        await db['report_write_receipts'].insert_many(missing, ordered=False)
                    except BulkWriteError as exc:
                        if exc.details.get('writeConcernErrors') or any(
                            error.get('code') != 11000 for error in exc.details.get('writeErrors', [])): raise
                await db['report_write_receipts'].update_many({'_id': {'$in': list(keyed)}},
                    {'$set': {'last_seen_scan': scan}})
                await asyncio.sleep(0)
            async for row in cursor:
                batch.append(row)
                if len(batch) == BATCH:
                    await check(batch); batch = []
            if batch: await check(batch)
            missing_rows = await db['report_write_receipts'].find({'collection': name, 'deleted': False,
                'last_seen_scan': {'$ne': scan}}).to_list(length=None)
            for receipt in missing_rows:
                await repair(db, name, receipt['identity'])
        if baseline:
            async def finish(session):
                lease = await locks.update_one({'_id': 'lease', 'owner': owner,
                    'lease_until': {'$gt': outbox.now()}}, {'$set': {'completed_at': outbox.now()}}, session=session)
                if lease.matched_count != 1: raise RuntimeError('Reconciliation lease lost')
                await outbox.changed(db, await db['report_heads'].distinct('institute_id', session=session),
                                     'reconciliation_baseline_completed', session)
                await locks.update_one({'_id': 'baseline'}, {'$set': {'initialized': True}}, upsert=True, session=session)
            await transaction(db, finish)
        event('report.reconciliation.completed', baseline=baseline)
    finally:
        renew_task.cancel()
        await asyncio.gather(renew_task, return_exceptions=True)
        await locks.update_one({'_id': 'lease', 'owner': owner}, {'$set': {'lease_until': outbox.now()}})


def kick(ctx):
    task = ctx.get('report_reconciliation')
    if task and not task.done(): return
    if time.monotonic() - ctx.get('report_reconcile_started', -INTERVAL) < INTERVAL: return
    ctx['report_reconcile_started'] = time.monotonic()
    async def safe():
        try: await reconcile(ctx['db'])
        except asyncio.CancelledError: raise
        except Exception as exc: event('report.reconciliation.failed', error_type=type(exc).__name__)
    ctx['report_reconciliation'] = asyncio.create_task(safe())
