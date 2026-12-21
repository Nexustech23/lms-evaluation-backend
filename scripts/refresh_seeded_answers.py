"""Spread one college's seeded answer-sheet CO marks realistically, matched to its semester results.

    python scripts/refresh_seeded_answers.py --institute <id>                                    # dry run with a preview
    python scripts/refresh_seeded_answers.py --institute <id> --apply --backup <file.json.gz>    # backup, then write
    python scripts/refresh_seeded_answers.py --institute <id> --restore <file.json.gz>           # put the backup back

Only synthetic answer sheets of synthetic exams change (never course-exit surveys or archived exams). Writes go in
chunks; the institute's report revision is moved on at the end so saved reports are worked out again.
Set DIRECT_CONNECTION=1 outside Docker. Run refresh_seeded_results.py first, as the marks follow its results.
"""
import argparse
import asyncio
import gzip
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bson import ObjectId, json_util  # noqa: E402
from motor.motor_asyncio import AsyncIOMotorClient  # noqa: E402
from pymongo import UpdateOne  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.services import report_outbox, seeded_answers as sa  # noqa: E402

CHUNK = 2000


def client():
    uri = settings.MONGODB_URI
    if os.environ.get('DIRECT_CONNECTION') == '1' and 'directConnection' not in uri:
        uri += ('&' if '?' in uri else '?') + 'directConnection=true'
    return AsyncIOMotorClient(uri, serverSelectionTimeoutMS=8000, socketTimeoutMS=120000)


async def write(mongo, db, institute, updates, reason):
    for start in range(0, len(updates), CHUNK):
        await db[sa.ANSWERS].bulk_write(updates[start:start + CHUNK], ordered=False)
        print('  written', min(start + CHUNK, len(updates)), 'of', len(updates), flush=True)

    async def bump(session):
        await report_outbox.changed(db, [institute], reason, session)
    async with await mongo.start_session() as session:
        await session.with_transaction(bump)


async def load(db, institute):
    active = {'is_deleted': {'$ne': True}, 'deleted': {'$ne': True}}
    subjects = {s['_id']: s for s in await db['subjectDetails'].find(
        {'institute_id': institute, **active}, {'subject_code': 1, 'semester': 1, 'batch_id': 1}).to_list(None)}
    exams = {e['_id']: e for e in await db['newsavedDocs'].find({'subject_id': {'$in': list(subjects)}, **active},
        {'subject_id': 1, 'exam_type': 1, 'weightage': 1, 'is_synthetic_demo': 1, 'demo_seed': 1, 'is_archived': 1,
         'is_course_exit_summary': 1}).to_list(None)
        if sa.synthetic(e) and not e.get('is_archived') and not e.get('is_course_exit_summary')
        and str(e.get('exam_type') or '').upper() != 'CES'}
    answers = await db[sa.ANSWERS].find({'exam_id': {'$in': list(exams)}, **active},
        {'exam_id': 1, 'student_id': 1, 'filename': 1, 'questionwise_marking': 1, 'total_final_marks': 1,
         'total_ai_marks': 1, 'demo_seed': 1, 'is_synthetic_demo': 1}).to_list(None)
    transcripts = await db['academic_transcripts'].find({'institute_id': institute, **active},
        {'student_id': 1, 'semester_no': 1, 'subjects.subject_code': 1, 'subjects.marks': 1}).to_list(None)
    students = await db['studentDetails'].find({'institute_id': institute}, {'enrollment_no': 1}).to_list(None)
    programme = await db['programmeDetails'].find_one({'institute_id': institute, 'targets': {'$exists': True}},
                                                      {'targets': 1, 'coAttainmentTarget': 1})
    return subjects, exams, answers, sa.bases(transcripts, students), programme or {}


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
        with gzip.open(args.restore, 'rt', encoding='utf-8') as handle:
            saved = json_util.loads(handle.read())
        if saved.get('institute') != str(institute) or saved.get('seed') != sa.SEED:
            sys.exit('This backup is for another institute or another refresh.')
        updates = [UpdateOne({'_id': row['_id']}, {'$set': {k: row[k] for k in sa.SAVED_FIELDS if k in row}})
                   for row in saved['records']]
        await write(mongo, db, institute, updates, 'seeded-answers-restore')
        print('restored', len(updates), 'answer sheets')
        return

    subjects, exams, answers, tables, programme = await load(db, institute)
    changes, skipped = sa.plan(answers, exams, subjects, tables)
    print('exams', len(exams), '| answer sheets', len(answers), '| to change', len(changes), '| skipped', skipped)
    bands = programme.get('targets') or [{'min_percentage': 0, 'max_percentage': 40, 'level': 1},
                                         {'min_percentage': 41, 'max_percentage': 60, 'level': 2},
                                         {'min_percentage': 61, 'max_percentage': 100, 'level': 3}]
    target = float(programme.get('coAttainmentTarget') or 2.1)
    print('preview (batch, semester): share of course COs at or above target', target)
    for key, row in sa.simulate(answers, changes, exams, subjects, bands, target).items():
        print(' ', key[0][-6:], 'sem', key[1], row)
    if not args.apply:
        print('dry run: nothing written')
        return
    if not args.backup:
        sys.exit('--apply needs --backup <file.json.gz>')
    keep = [{'_id': a['_id'], **{k: a[k] for k in sa.SAVED_FIELDS if k in a}} for a in answers if a['_id'] in changes]
    with gzip.open(args.backup, 'wt', encoding='utf-8') as handle:
        handle.write(json_util.dumps({'institute': str(institute), 'seed': sa.SEED, 'records': keep}))
    print('backup saved:', args.backup, len(keep), 'sheets')
    updates = [UpdateOne({'_id': _id}, {'$set': fields}) for _id, fields in changes.items()]
    await write(mongo, db, institute, updates, 'seeded-answers-refresh')
    print('applied to', len(updates), 'answer sheets')


if __name__ == '__main__':
    asyncio.run(main())
