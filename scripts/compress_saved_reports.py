"""Convert one college's existing saved report copies to the compressed storage format.

Saved copies written before compression are plain JSON (one Consolidated CO copy is 44 MB). This rewrites only
their storage: the content, its size and its SHA-256 checksum stay exactly the same, and report_store.load
verifies the checksum on every read. Each copy is first checked, then backed up as a .json.gz file, then swapped
in one transaction (old parts removed, compressed parts added, manifest marked encoding='zlib').

    python scripts/compress_saved_reports.py --institute <id>                         # dry run
    python scripts/compress_saved_reports.py --institute <id> --apply --backup-dir <dir>
    python scripts/compress_saved_reports.py --restore <dir>                          # put the original parts back
"""
import argparse
import asyncio
import gzip
import hashlib
import json
import os
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bson import Binary  # noqa: E402
from motor.motor_asyncio import AsyncIOMotorClient  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.services.report_store import CHUNK_BYTES  # noqa: E402


def client():
    uri = settings.MONGODB_URI
    if 'directConnection' not in uri:
        uri += ('&' if '?' in uri else '?') + 'directConnection=true'
    return AsyncIOMotorClient(uri, socketTimeoutMS=600000)


async def original(db, manifest):
    parts = await db['report_rows'].find({'institute_id': manifest['institute_id'], 'manifest_id': manifest['_id']}).sort('part', 1).to_list(None)
    if len(parts) != manifest['parts'] or any(p['part'] != i for i, p in enumerate(parts)):
        return None
    body = b''.join(bytes(p['payload']) for p in parts)
    if len(body) != manifest['bytes'] or hashlib.sha256(body).hexdigest() != manifest['sha256']:
        return None
    return body


async def swap(mongo, db, manifest, new_parts, stored_len):
    async def operation(session):
        await db['report_rows'].delete_many({'institute_id': manifest['institute_id'], 'manifest_id': manifest['_id']}, session=session)
        if new_parts:
            await db['report_rows'].insert_many(new_parts, session=session)
        if manifest.get('_target_encoding') == 'zlib':
            change = {'$set': {'parts': len(new_parts), 'encoding': 'zlib', 'stored_bytes': stored_len}}
        else:
            change = {'$set': {'parts': len(new_parts)}, '$unset': {'encoding': '', 'stored_bytes': ''}}
        result = await db['report_manifests'].update_one({'_id': manifest['_id'], 'sha256': manifest['sha256']}, change, session=session)
        if result.matched_count != 1:
            raise RuntimeError('manifest changed during conversion')
    async with await mongo.start_session() as session:
        await session.with_transaction(operation)


def chunks(manifest, data):
    return [{'institute_id': manifest['institute_id'], 'manifest_id': manifest['_id'], 'part': i // CHUNK_BYTES,
             'payload': Binary(data[i:i + CHUNK_BYTES])} for i in range(0, len(data), CHUNK_BYTES)]


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--institute')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--backup-dir')
    parser.add_argument('--restore')
    args = parser.parse_args()
    mongo = client();db = mongo[settings.DB_NAME]
    if args.restore:
        done = 0
        for name in sorted(os.listdir(args.restore)):
            if not name.endswith('.json.gz'):
                continue
            body = gzip.decompress(open(os.path.join(args.restore, name), 'rb').read())
            manifest = await db['report_manifests'].find_one({'_id': name[:-len('.json.gz')]})
            if not manifest or hashlib.sha256(body).hexdigest() != manifest['sha256']:
                print('skip', name);continue
            manifest['_target_encoding'] = None
            await swap(mongo, db, manifest, chunks(manifest, body), len(body));done += 1
        print('restored', done);return
    query = {'institute_id': str(args.institute), 'state': 'complete', 'encoding': {'$exists': False}}
    manifests = await db['report_manifests'].find(query, {'institute_id': 1, 'parts': 1, 'bytes': 1, 'sha256': 1, 'report_type': 1}).to_list(None)
    total = sum(m['bytes'] for m in manifests)
    print('copies to convert', len(manifests), '| total', total // 1024 // 1024, 'MB',
          '| by report', {t: sum(1 for m in manifests if m['report_type'] == t) for t in sorted({m['report_type'] for m in manifests})})
    if not args.apply:
        return
    if not args.backup_dir:
        raise SystemExit('--backup-dir is required with --apply')
    os.makedirs(args.backup_dir, exist_ok=True)
    converted = skipped = before = after = 0
    for m in sorted(manifests, key=lambda m: m['bytes']):
        body = await original(db, m)
        if body is None:
            skipped += 1;print('skip (not intact)', m['_id']);continue
        with open(os.path.join(args.backup_dir, m['_id'] + '.json.gz'), 'wb') as f:
            f.write(gzip.compress(body, 6))
        stored = zlib.compress(body, 6)
        m['_target_encoding'] = 'zlib'
        try:
            await swap(mongo, db, m, chunks(m, stored), len(stored))
        except Exception as exc:
            skipped += 1;print('skip (', type(exc).__name__, ')', m['_id']);continue
        converted += 1;before += len(body);after += len(stored)
    print(json.dumps({'converted': converted, 'skipped': skipped, 'before_mb': round(before / 1048576, 1), 'after_mb': round(after / 1048576, 1)}))


if __name__ == '__main__':
    asyncio.run(main())
