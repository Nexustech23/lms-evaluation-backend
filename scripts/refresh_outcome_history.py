"""Recalculate one college's automatic PO/PSO yearly records from its current Direct PO and PSO reports.

    python scripts/refresh_outcome_history.py --institute <id>

Automatic records normally stop changing once their academic year ends (30 June). After seeded marks have been
regenerated, the frozen records still hold the old results, so this one-off run lets them follow the current reports
once, using the app's own record rules. Records saved by hand are never touched, nothing is deleted, and records with
no complete result are left as they are. Back up outcome_period_history first. Set DIRECT_CONNECTION=1 outside Docker.
"""
import argparse
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from motor.motor_asyncio import AsyncIOMotorClient  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.services import outcome_trends as t  # noqa: E402


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--institute', required=True)
    args = parser.parse_args()
    uri = settings.MONGODB_URI
    if os.environ.get('DIRECT_CONNECTION') == '1' and 'directConnection' not in uri:
        uri += ('&' if '?' in uri else '?') + 'directConnection=true'
    db = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=8000, socketTimeoutMS=180000)[settings.DB_NAME]
    from bson import ObjectId
    institute = ObjectId(args.institute)
    t.year_closed = lambda academic_year, today: False          # this run only: let ended years follow once
    heads = await db['report_heads'].find({'institute_id': args.institute, 'report_type': {'$in': ['direct-po', 'pso-attainment']},
                                           'retired': {'$ne': True}}, {'report_type': 1, 'scope_key': 1}).to_list(None)
    for head in heads:
        family = 'PO' if head['report_type'] == 'direct-po' else 'PSO'
        written = await t.auto_save(db, institute, head['scope_key'], family)
        print(family, head['scope_key'][:10], 'records updated:', written, flush=True)


if __name__ == '__main__':
    asyncio.run(main())
