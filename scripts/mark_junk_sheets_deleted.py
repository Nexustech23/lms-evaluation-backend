"""Mark the seeded answer sheets of leftover junk students as deleted, so reports count only real students.

    python scripts/mark_junk_sheets_deleted.py --institute <id> --batch <batch id>                              # dry run
    python scripts/mark_junk_sheets_deleted.py --institute <id> --batch <batch id> --apply --backup <file.json>  # write
    python scripts/mark_junk_sheets_deleted.py --institute <id> --restore <file.json>                            # undo

A junk student is one in the batch whose enrollment number is not the batch's real pattern (e.g. DS23001), such as
"Student_7" or "02_Student_11_Answer_Sheet" left over from early test uploads. Only their sheets marked synthetic are
marked deleted (a soft delete: nothing is removed). Sheets not marked synthetic are listed and left alone. The
institute's report revision is moved on so saved reports are worked out again. Set DIRECT_CONNECTION=1 outside Docker.
"""
import argparse
import asyncio
import collections
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bson import ObjectId, json_util  # noqa: E402
from motor.motor_asyncio import AsyncIOMotorClient  # noqa: E402
from pymongo import UpdateOne  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.services import report_outbox  # noqa: E402
from app.services.answer_identity import answer_student_id  # noqa: E402

REAL = re.compile(r'[A-Z]{2,4}\d{5}')          # e.g. DS23001: department, intake year, number


def synthetic(doc):
    return doc.get('is_synthetic_demo') is True or (isinstance(doc.get('demo_seed'), dict)
                                                    and doc['demo_seed'].get('synthetic') is True)


def split_junk(sheets, junk_ids):
    """Junk students' sheets: the synthetic ones to mark deleted, and the others, left alone."""
    mine = [a for a in sheets if answer_student_id(a) in junk_ids]
    return [a for a in mine if synthetic(a)], [a for a in mine if not synthetic(a)]


async def bump(mongo, db, institute, reason):
    async def op(session):
        await report_outbox.changed(db, [institute], reason, session)
    async with await mongo.start_session() as session:
        await session.with_transaction(op)


async def write(db, updates):
    for start in range(0, len(updates), 1000):
        await db['answerDetails'].bulk_write(updates[start:start + 1000], ordered=False)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--institute', required=True)
    parser.add_argument('--batch')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--backup')
    parser.add_argument('--restore')
    args = parser.parse_args()
    uri = settings.MONGODB_URI
    if os.environ.get('DIRECT_CONNECTION') == '1' and 'directConnection' not in uri:
        uri += ('&' if '?' in uri else '?') + 'directConnection=true'
    mongo = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=8000, socketTimeoutMS=180000)
    db, institute = mongo[settings.DB_NAME], ObjectId(args.institute)

    if args.restore:
        with open(args.restore, encoding='utf-8') as handle:
            saved = json_util.loads(handle.read())
        if saved.get('institute') != str(institute):
            sys.exit('This backup is for another institute.')
        await write(db, [UpdateOne({'_id': r['_id']}, {'$set': {'is_deleted': r.get('is_deleted', False)}}) for r in saved['sheets']])
        await bump(mongo, db, institute, 'junk-sheets-restore')
        print('restored', len(saved['sheets']), 'answer sheets')
        return

    if not args.batch:
        sys.exit('--batch is required')
    students = await db['studentDetails'].find({'institute_id': institute, 'batch_id': ObjectId(args.batch)},
                                               {'enrollment_no': 1}).to_list(None)
    junk_ids = {str(s.get('enrollment_no')) for s in students if not REAL.fullmatch(str(s.get('enrollment_no') or ''))}
    subjects = [s['_id'] for s in await db['subjectDetails'].find({'institute_id': institute, 'batch_id': ObjectId(args.batch)},
                                                                 {'_id': 1}).to_list(None)]
    exams = [e['_id'] for e in await db['newsavedDocs'].find({'subject_id': {'$in': subjects}}, {'_id': 1}).to_list(None)]
    sheets = await db['answerDetails'].find({'exam_id': {'$in': exams}, 'is_deleted': {'$ne': True}, 'deleted': {'$ne': True}},
        {'student_id': 1, 'filename': 1, 'is_synthetic_demo': 1, 'demo_seed.synthetic': 1, 'is_deleted': 1}).to_list(None)
    junk, kept = split_junk(sheets, junk_ids)
    print('junk students', len(junk_ids), '| their synthetic sheets to mark deleted', len(junk), '| other sheets left alone', len(kept))
    print('  left alone:', collections.Counter(answer_student_id(a) for a in kept).most_common(5))
    if not args.apply:
        print('dry run: nothing written')
        return
    if not args.backup:
        sys.exit('--apply needs --backup <file.json>')
    with open(args.backup, 'w', encoding='utf-8') as handle:
        handle.write(json_util.dumps({'institute': str(institute),
                                      'sheets': [{'_id': a['_id'], 'is_deleted': a.get('is_deleted', False)} for a in junk]}))
    print('backup saved:', args.backup)
    await write(db, [UpdateOne({'_id': a['_id']}, {'$set': {'is_deleted': True}}) for a in junk])
    await bump(mongo, db, institute, 'junk-sheets-deleted')
    print('marked', len(junk), 'answer sheets deleted')


if __name__ == '__main__':
    asyncio.run(main())
