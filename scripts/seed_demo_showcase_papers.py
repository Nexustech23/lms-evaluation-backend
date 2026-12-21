"""Add (or remove) showcase [DEMO] generated question papers for one demo college.

    python scripts/seed_demo_showcase_papers.py --institute <id>            # dry run, writes nothing
    python scripts/seed_demo_showcase_papers.py --institute <id> --apply    # create the demo papers
    python scripts/seed_demo_showcase_papers.py --institute <id> --remove   # delete exactly these demo papers
    python scripts/seed_demo_showcase_papers.py --institute <id> --refresh  # rewrite their wording in place
"""
import argparse
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bson import ObjectId  # noqa: E402
from motor.motor_asyncio import AsyncIOMotorClient  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.services import demo_showcase_papers  # noqa: E402


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--institute', required=True)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--apply', action='store_true')
    group.add_argument('--remove', action='store_true')
    group.add_argument('--refresh', action='store_true')
    args = parser.parse_args()
    uri = settings.MONGODB_URI
    if os.environ.get('DIRECT_CONNECTION') == '1' and 'directConnection' not in uri:
        uri += ('&' if '?' in uri else '?') + 'directConnection=true'
    db = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=8000)[settings.DB_NAME]
    institute = ObjectId(args.institute)
    if args.refresh:
        print('refreshed', await demo_showcase_papers.refresh(db, institute))
    elif args.remove:
        print('removed', await demo_showcase_papers.remove(db, institute))
    else:
        print("applied" if args.apply else "dry run", await demo_showcase_papers.seed(db, institute, apply=args.apply))


if __name__ == '__main__':
    asyncio.run(main())
