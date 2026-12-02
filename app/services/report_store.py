"""Durable completed report generations. No source data writes or model calls."""
import hashlib
import json
import uuid
from datetime import datetime, timezone

from bson import Binary
from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.write_concern import WriteConcern

from app.services.reports_privacy import RULES_VERSION

SCHEMA = 1
REPORT_TYPE = "attainment"
CHUNK_BYTES = 1024 * 1024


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
    parts = [{'institute_id': institute_id, 'manifest_id': report_id,
              'part': index // CHUNK_BYTES, 'payload': Binary(body[index:index + CHUNK_BYTES])}
             for index in range(0, len(body), CHUNK_BYTES)]
    await _write_collection(db, 'report_rows').insert_many(parts)
    await _write_collection(db, 'report_manifests').insert_one({
        '_id': report_id, 'institute_id': institute_id, 'report_type': report_type,
        'scope_key': scope_key, 'generation': generation, 'schema': SCHEMA,
        'rules_version': RULES_VERSION, 'created_at': datetime.now(timezone.utc),
        'calculated_at': calculated_at, 'state': 'prepared', 'parts': len(parts),
        'bytes': len(body), 'sha256': digest, 'source_revision': source_revision,
        'freshness_checked': source_revision is not None})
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
    if len(body) != manifest['bytes'] or hashlib.sha256(body).hexdigest() != manifest['sha256']:
        raise HTTPException(503, 'Report snapshot integrity check failed; refresh the report')
    return json.loads(body)
