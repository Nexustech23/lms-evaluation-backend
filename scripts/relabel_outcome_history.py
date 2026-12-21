"""Save one college's PO/PSO yearly records as its own data (no "demo" label), so they show and compare as one series.

    python scripts/relabel_outcome_history.py --institute <id>                              # dry run
    python scripts/relabel_outcome_history.py --institute <id> --apply --backup <file.json>  # backup, then relabel
    python scripts/relabel_outcome_history.py --institute <id> --restore <file.json>         # put the labels back

Only the classification label changes; results, dates and sources stay as they are. Set DIRECT_CONNECTION=1 outside Docker.
"""
import argparse
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bson import json_util  # noqa: E402
from motor.motor_asyncio import AsyncIOMotorClient  # noqa: E402
from pymongo import UpdateOne  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.services.outcome_trends import COLLECTION  # noqa: E402


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--institute', required=True)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--backup')
    parser.add_argument('--restore')
    args = parser.parse_args()
    uri = settings.MONGODB_URI
    if os.environ.get('DIRECT_CONNECTION') == '1' and 'directConnection' not in uri:
        uri += ('&' if '?' in uri else '?') + 'directConnection=true'
    db = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=8000)[settings.DB_NAME]
    institute = args.institute

    if args.restore:
        with open(args.restore, encoding='utf-8') as handle:
            saved = json_util.loads(handle.read())
        if saved.get('institute') != institute:
            sys.exit('This backup is for another institute.')
        writes = [UpdateOne({'_id': r['_id'], 'institute_id': institute}, {'$set': {'classification': r['classification']}})
                  for r in saved['records']]
        if writes:
            await db[COLLECTION].bulk_write(writes)
        print('restored', len(writes), 'records')
        return

    rows = await db[COLLECTION].find({'institute_id': institute, 'classification': 'synthetic_demo'},
                                     {'classification': 1}).to_list(None)
    print('records labelled demo:', len(rows))
    if not args.apply:
        print('dry run: nothing written')
        return
    if not args.backup:
        sys.exit('--apply needs --backup <file.json>')
    with open(args.backup, 'w', encoding='utf-8') as handle:
        handle.write(json_util.dumps({'institute': institute, 'records': rows}))
    result = await db[COLLECTION].update_many({'_id': {'$in': [r['_id'] for r in rows]}, 'institute_id': institute},
                                              {'$set': {'classification': 'institution'}})
    print('relabelled', result.modified_count, 'records; backup at', args.backup)


if __name__ == '__main__':
    asyncio.run(main())
