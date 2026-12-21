"""Durable completed report generations. No source data writes or model calls."""
import hashlib
import zlib
import json
import uuid
from datetime import datetime, timezone

from datetime import timedelta

from bson import Binary, ObjectId
from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from pymongo.write_concern import WriteConcern

from app.services.reports_privacy import RULES_VERSION

SCHEMA = 1
REPORT_TYPE = "attainment"
CHUNK_BYTES = 1024 * 1024
# Cleanup of old saved copies. A copy is kept while it is the current one, one of the newest
# KEEP_LATEST for its report and scope, younger than KEEP_DAYS, used by an export, or depended on by
# another kept copy. Copies that were never published are removed after UNFINISHED_HOURS.
KEEP_LATEST = 3
KEEP_DAYS = 7
UNFINISHED_HOURS = 24
CLEANUP_BATCH = 200
BACKFILL_BATCH = 50
CLEANUP_LOCK_MINUTES = 55


def _write_collection(db, name):
    return db[name].with_options(write_concern=WriteConcern(w='majority'))


def head_id(institute_id, scope_key, report_type=REPORT_TYPE):
    return hashlib.sha256(f"{institute_id}:{report_type}:{scope_key}".encode()).hexdigest()


async def ensure_indexes(db):
    # _id already gives manifests and heads their unique identity.
    await db['report_manifests'].create_index([('institute_id', 1), ('created_at', -1)])
    await db['report_rows'].create_index(
        [('institute_id', 1), ('manifest_id', 1), ('part', 1)], unique=True)
    await db['report_view_sections'].create_index(
        [('institute_id', 1), ('manifest_id', 1), ('section', 1), ('position', 1)], unique=True)


async def reserve(db, institute_id, scope_key, requested_scope=None, report_type=REPORT_TYPE):
    """Allocate build order before calculation; late old builds cannot replace newer ones."""
    institute_id = str(institute_id)
    head = await _write_collection(db, 'report_heads').find_one_and_update(
        {'_id': head_id(institute_id, scope_key, report_type)},
        {'$inc': {'allocated_generation': 1}, '$set': {'requested_scope': requested_scope} if requested_scope is not None else {}, '$setOnInsert': {
            'institute_id': institute_id, 'report_type': report_type, 'scope_key': scope_key}},
        upsert=True, return_document=ReturnDocument.AFTER)
    return head['allocated_generation']


async def publish(db, institute_id, scope_key, generation, report, commit=None, source_revision=None, report_type=REPORT_TYPE, report_id=None):
    """Write all bounded parts, then immutable manifest, then atomically advance the head.

    A crash before head publication leaves the previous completed report readable.
    Unreferenced candidate parts are not published; cleanup is deliberately separate.
    """
    institute_id = str(institute_id)
    report_id = report_id or uuid.uuid4().hex
    calculated_at = report.get('generated_at') or datetime.now(timezone.utc).isoformat()
    report = {**report, 'report_id': report_id, 'expires_at': None,
              'snapshot': {'storage': 'mongodb', 'generation': generation,
                  'calculated_at': calculated_at, 'rules_version': RULES_VERSION,
                  'source_revision': source_revision, 'freshness': 'saved_snapshot',
                  'freshness_checked': source_revision is not None,
                  'refresh_mode': 'automatic' if source_revision is not None else 'manual'}}
    body = json.dumps(report, allow_nan=False, ensure_ascii=False).encode('utf-8')
    digest = hashlib.sha256(body).hexdigest()
    # Stored compressed: saved copies are repetitive JSON, so this cuts their size (and load time) several times over.
    stored = zlib.compress(body, 6)
    parts = [{'institute_id': institute_id, 'manifest_id': report_id,
              'part': index // CHUNK_BYTES, 'payload': Binary(stored[index:index + CHUNK_BYTES])}
             for index in range(0, len(stored), CHUNK_BYTES)]
    await _write_collection(db, 'report_rows').insert_many(parts)
    await _write_collection(db, 'report_manifests').insert_one({
        '_id': report_id, 'institute_id': institute_id, 'report_type': report_type,
        'scope_key': scope_key, 'generation': generation, 'schema': SCHEMA,
        'rules_version': RULES_VERSION, 'created_at': datetime.now(timezone.utc),
        'calculated_at': calculated_at, 'state': 'prepared', 'parts': len(parts),
        'bytes': len(body), 'sha256': digest, 'encoding': 'zlib', 'stored_bytes': len(stored), 'source_revision': source_revision,
        'freshness_checked': source_revision is not None, 'depends_on': depends_on(report)})
    async def advance(session=None):
        await _write_collection(db, 'report_manifests').update_one(
            {'_id': report_id, 'institute_id': institute_id, 'state': 'prepared'},
            {'$set': {'state': 'complete'}}, session=session)
        await _write_collection(db, 'report_heads').update_one(
            {'_id': head_id(institute_id, scope_key, report_type), 'institute_id': institute_id,
             '$or': [{'published_generation': {'$lt': generation}},
                     {'published_generation': {'$exists': False}}]},
            {'$set': {'manifest_id': report_id, 'published_generation': generation,
                      'schema': SCHEMA, 'rules_version': RULES_VERSION,
                      'source_revision': source_revision}}, session=session)
    if commit:
        await commit(advance, report)
    else:
        await advance()
    return report


async def latest_id(db, institute_id, scope_key, report_type=REPORT_TYPE):
    head = await db['report_heads'].find_one({
        '_id': head_id(institute_id, scope_key, report_type), 'institute_id': str(institute_id),
        'schema': SCHEMA, 'rules_version': RULES_VERSION, 'retired': {'$ne': True}})
    return head.get('manifest_id') if head else None


async def load(db, institute_id, report_id, scope_key, report_type=REPORT_TYPE):
    manifest = await db['report_manifests'].find_one({
        '_id': report_id, 'institute_id': str(institute_id),
        'report_type': report_type, 'state': 'complete', 'schema': SCHEMA})
    if not manifest:
        raise HTTPException(404, 'Report snapshot not found')
    if manifest['scope_key'] != scope_key:
        raise HTTPException(409, 'Report snapshot does not match the selected scope')
    # An old immutable snapshot can still be exported using its exact saved values.
    parts = await db['report_rows'].find({
        'institute_id': str(institute_id), 'manifest_id': report_id}).sort('part', 1).to_list(length=manifest['parts'] + 1)
    if len(parts) != manifest['parts'] or any(part['part'] != i for i, part in enumerate(parts)):
        raise HTTPException(503, 'Report snapshot is incomplete; refresh the report')
    body = b''.join(bytes(part['payload']) for part in parts)
    if manifest.get('encoding') == 'zlib':
        try:
            body = zlib.decompress(body)
        except zlib.error:
            raise HTTPException(503, 'Report snapshot integrity check failed; refresh the report')
    if len(body) != manifest['bytes'] or hashlib.sha256(body).hexdigest() != manifest['sha256']:
        raise HTTPException(503, 'Report snapshot integrity check failed; refresh the report')
    return json.loads(body)


def depends_on(report):
    """Saved copies this report was calculated from (Direct PO -> CO, Final PO -> Direct and Indirect PO)."""
    found = set()
    single = report.get('dependency')
    if isinstance(single, dict) and single.get('report_id'):
        found.add(str(single['report_id']))
    for value in (report.get('dependencies') or {}).values():
        if isinstance(value, dict) and value.get('report_id'):
            found.add(str(value['report_id']))
    return sorted(found)


def _aware(value, fallback):
    if not isinstance(value, datetime):
        return fallback
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


async def cleanup(db, now=None):
    """Delete old saved copies that nothing can still open. Writes no report and reads no student data."""
    now = now or datetime.now(timezone.utc)
    manifests = await db['report_manifests'].find({}, {
        'institute_id': 1, 'report_type': 1, 'scope_key': 1, 'state': 1, 'created_at': 1, 'depends_on': 1}).to_list(None)
    created = lambda m: _aware(m.get('created_at'), now)
    keep = {h.get('manifest_id') for h in await db['report_heads'].find({}, {'manifest_id': 1}).to_list(None)}
    keep.update(str(i) for i in await db['report_exports'].distinct('report_id'))
    groups = {}
    for m in manifests:
        if m.get('state') == 'complete':
            groups.setdefault((m.get('institute_id'), m.get('report_type'), m.get('scope_key')), []).append(m)
    for rows in groups.values():
        rows.sort(key=created, reverse=True)
        keep.update(m['_id'] for m in rows[:KEEP_LATEST])
        keep.update(m['_id'] for m in rows if now - created(m) < timedelta(days=KEEP_DAYS))
    # A kept copy keeps whatever it was calculated from, through chains of any length.
    by_id = {m['_id']: m for m in manifests}
    pending, seen, backfilled, unknown = list(keep), set(), 0, 0
    while pending:
        rid = pending.pop()
        manifest = by_id.get(rid)
        if rid in seen or not manifest or manifest.get('state') != 'complete':
            continue
        seen.add(rid)
        parents = manifest.get('depends_on')
        if parents is None:
            # Copies saved before this field existed: read the copy once and remember the answer.
            if backfilled >= BACKFILL_BATCH:
                unknown += 1
                continue
            try:
                parents = depends_on(await load(db, manifest['institute_id'], rid, manifest['scope_key'],
                                                manifest.get('report_type') or REPORT_TYPE))
            except HTTPException:
                parents = []  # An unreadable copy cannot be opened, so nothing is reached through it.
            await _write_collection(db, 'report_manifests').update_one({'_id': rid}, {'$set': {'depends_on': parents}})
            backfilled += 1
        keep.update(parents)
        pending.extend(parents)
    unfinished_before = now - timedelta(hours=UNFINISHED_HOURS)
    doomed = []
    for m in sorted(manifests, key=created):
        if len(doomed) >= CLEANUP_BATCH:
            break
        if m['_id'] in keep:
            continue
        if m.get('state') == 'complete':
            if not unknown:  # Until every kept copy's sources are known, no published copy is removed.
                doomed.append(m)
        elif created(m) < unfinished_before:
            doomed.append(m)
    for m in doomed:
        result = await _write_collection(db, 'report_manifests').delete_one(
            {'_id': m['_id'], 'institute_id': m.get('institute_id'), 'state': m.get('state')})
        if result.deleted_count:
            await _write_collection(db, 'report_rows').delete_many({'institute_id': m.get('institute_id'), 'manifest_id': m['_id']})
            await _write_collection(db, 'report_view_sections').delete_many({'institute_id': m.get('institute_id'), 'manifest_id': m['_id']})
    # Pieces whose copy never got a manifest (the build stopped before writing it), older than a day.
    known = {m['_id'] for m in manifests}
    orphans = [i for i in await db['report_rows'].distinct('manifest_id') if i not in known][:CLEANUP_BATCH]
    orphan_rows = 0
    if orphans:
        result = await _write_collection(db, 'report_rows').delete_many(
            {'manifest_id': {'$in': orphans}, '_id': {'$lt': ObjectId.from_datetime(unfinished_before)}})
        orphan_rows = result.deleted_count
    return {'deleted_copies': len(doomed), 'kept_copies': len(keep & known), 'orphan_rows': orphan_rows,
            'backfilled': backfilled, 'waiting_for_backfill': unknown}


async def cleanup_job(ctx):
    """Hourly worker task. One worker at a time, however many report workers are running."""
    from app.core.diagnostics import event
    db, now = ctx['db'], datetime.now(timezone.utc)
    try:
        await db['report_maintenance'].find_one_and_update(
            {'_id': 'cleanup', '$or': [{'until': {'$lt': now}}, {'until': {'$exists': False}}]},
            {'$set': {'until': now + timedelta(minutes=CLEANUP_LOCK_MINUTES), 'started_at': now}}, upsert=True)
    except DuplicateKeyError:
        return None  # Another worker holds this hour's cleanup.
    try:
        result = await cleanup(db, now)
        event('report.cleanup.completed', **result)
        return result
    except Exception as exc:
        event('report.cleanup.deferred', error_type=type(exc).__name__)
        return None
