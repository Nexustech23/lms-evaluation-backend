"""Fill (or remove) demo Bloom level and difficulty tags for one college's synthetic demo exams.

    python scripts/fill_demo_question_tags.py --institute <id>            # dry run, writes nothing
    python scripts/fill_demo_question_tags.py --institute <id> --apply    # save the demo tags
    python scripts/fill_demo_question_tags.py --institute <id> --remove   # delete them all again
"""
import argparse
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bson import ObjectId  # noqa: E402
from motor.motor_asyncio import AsyncIOMotorClient  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.services import demo_question_tags  # noqa: E402


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--institute', required=True)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--apply', action='store_true')
    group.add_argument('--remove', action='store_true')
    args = parser.parse_args()
    uri = settings.MONGODB_URI
    if os.environ.get('DIRECT_CONNECTION') == '1' and 'directConnection' not in uri:
        uri += ('&' if '?' in uri else '?') + 'directConnection=true'
    db = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=8000)[settings.DB_NAME]
    institute = ObjectId(args.institute)
    if args.remove:
        print('removed', await demo_question_tags.remove(db, institute))
    else:
        print('applied' if args.apply else 'dry run', await demo_question_tags.fill(db, institute, apply=args.apply))


if __name__ == '__main__':
    asyncio.run(main())
