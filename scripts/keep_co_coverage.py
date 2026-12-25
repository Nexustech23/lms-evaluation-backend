"""Keep the small parts of one college's current CO reports that other pages read: the coverage part (PO/PSO trend)
the assessment part (Assessment Methodology / Continuous Assessment) and the summary and per-course pieces
(Consolidated CO and its level-wise student view), so they never read a whole CO report.

    python scripts/keep_co_coverage.py --institute <id>

New CO builds keep this part themselves; this fills it in for reports built before that (or by an older worker).
It only adds small derived documents and changes no results. Set DIRECT_CONNECTION=1 outside Docker.
"""
import argparse
import asyncio
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from motor.motor_asyncio import AsyncIOMotorClient  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.services import outcome_trends as t, report_assessment_analysis as aa, report_consolidated_co as co, report_store  # noqa: E402


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--institute', required=True)
    args = parser.parse_args()
    uri = settings.MONGODB_URI
    if os.environ.get('DIRECT_CONNECTION') == '1' and 'directConnection' not in uri:
        uri += ('&' if '?' in uri else '?') + 'directConnection=true'
    db = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=8000, socketTimeoutMS=180000)[settings.DB_NAME]
    heads = await db['report_heads'].find({'institute_id': args.institute, 'report_type': t.CO_KIND,
                                           'retired': {'$ne': True}}, {'manifest_id': 1, 'scope_key': 1}).to_list(None)
    for head in heads:
        rid, key = head.get('manifest_id'), head.get('scope_key')
        if not rid or (await db[t.COVERAGE].find_one({'_id': rid, 'institute_id': args.institute}, {'_id': 1})
                       and await db[aa.PARTS].find_one({'_id': rid, 'institute_id': args.institute}, {'_id': 1})
                       and await db[co.SUMMARIES].find_one({'_id': rid, 'institute_id': args.institute}, {'_id': 1})):
            continue
        start = time.time()
        report = await report_store.load(db, args.institute, rid, key, t.CO_KIND)
        await t.keep_co_coverage(db, args.institute, report, key)
        await aa.keep_part(db, args.institute, report, key)
        await co.keep_pieces(db, args.institute, report, key)
        print('kept', rid, f'{time.time() - start:.1f}s', flush=True)
    print('done:', len(heads), 'CO reports checked')


if __name__ == '__main__':
    asyncio.run(main())
