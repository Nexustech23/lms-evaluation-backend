"""Give one college's seeded semester results a realistic spread, and take "(Demo)" out of their subject names.

    python scripts/refresh_seeded_results.py --institute <id>                                  # dry run: shows before/after
    python scripts/refresh_seeded_results.py --institute <id> --apply --backup <file.json>     # saves a backup, then writes
    python scripts/refresh_seeded_results.py --institute <id> --restore <file.json>            # puts the backup back

Only records marked synthetic are changed. Everything is written in one transaction, and the institute's report revision
is moved on, so saved reports are worked out again from the new results. Set DIRECT_CONNECTION=1 outside Docker.
"""
import argparse
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bson import ObjectId, json_util  # noqa: E402
from motor.motor_asyncio import AsyncIOMotorClient  # noqa: E402
from pymongo import UpdateOne  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.services import report_outbox, seeded_results as sr  # noqa: E402


def client():
    uri = settings.MONGODB_URI
    if os.environ.get('DIRECT_CONNECTION') == '1' and 'directConnection' not in uri:
        uri += ('&' if '?' in uri else '?') + 'directConnection=true'
    return AsyncIOMotorClient(uri, serverSelectionTimeoutMS=8000)


async def write(mongo, db, institute, updates, reason):
    async def operation(session):
        await db[sr.TRANSCRIPTS].bulk_write(updates, ordered=True, session=session)
        await report_outbox.changed(db, [institute], reason, session)
    async with await mongo.start_session() as session:
        await session.with_transaction(operation)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--institute', required=True)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--backup')
    parser.add_argument('--restore')
    args = parser.parse_args()
    mongo = client()
    db, institute = mongo[settings.DB_NAME], ObjectId(args.institute)

    if args.restore:
        with open(args.restore, encoding='utf-8') as handle:
            saved = json_util.loads(handle.read())
        if saved.get('institute') != str(institute) or saved.get('seed') != sr.SEED:
            sys.exit('This backup is for another institute or another refresh.')
        updates = [UpdateOne({'_id': row['_id'], 'institute_id': institute},
                             {'$set': {k: row[k] for k in sr.SAVED_FIELDS if k in row}}) for row in saved['records']]
        await write(mongo, db, institute, updates, 'seeded-results-restore')
        print('restored', len(updates), 'records')
        return

    docs, order = await sr.load(db, institute)
    changes = sr.refresh(docs, order)
    for (batch, semester), row in sr.summary(docs, changes).items():
        print(batch[-6:], f"sem {semester}", row)
    renamed = sum(1 for d in docs for s in d['subjects'] if isinstance(s, dict) and sr.clean_name(s.get('subject')) != s.get('subject'))
    print('records', len(docs), '| subject names tidied', renamed)
    if not args.apply:
        print('dry run: nothing written')
        return
    if not args.backup:
        sys.exit('--apply needs --backup <file.json>')
    with open(args.backup, 'w', encoding='utf-8') as handle:
        handle.write(json_util.dumps({'institute': str(institute), 'seed': sr.SEED, 'records': [
            {'_id': d['_id'], **{k: d[k] for k in sr.SAVED_FIELDS if k in d}} for d in docs]}))
    updates = [UpdateOne({'_id': _id, 'institute_id': institute}, {'$set': fields}) for _id, fields in changes.items()]
    await write(mongo, db, institute, updates, 'seeded-results-refresh')
    print('applied to', len(updates), 'records; backup at', args.backup)


if __name__ == '__main__':
    asyncio.run(main())
