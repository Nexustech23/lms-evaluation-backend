"""Give one college's seeded students plain names (no "DEMO"), and mark leftover junk student records deleted.

    python scripts/tidy_seeded_students.py --institute <id> --junk-batch <batch id>                                  # dry run
    python scripts/tidy_seeded_students.py --institute <id> --junk-batch <batch id> --apply --backup <file.json>     # write
    python scripts/tidy_seeded_students.py --institute <id> --restore <file.json>                                    # undo

Names: "DEMO Student 002" becomes "Student 01 (DS 2023)" (from the enrollment number, as other batches already are) or
"Student 001 (CSE 2025)" (from the old number and batch). The same new name is written on that student's answer sheets
where the old name said DEMO. Enrollment numbers and file names are never changed: they link sheets to students.
Junk: in --junk-batch, synthetic student records whose enrollment number is not the batch's real pattern are marked
deleted (soft delete: reversible, nothing is removed). Only synthetic records are touched. Set DIRECT_CONNECTION=1.
"""
import argparse
import asyncio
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

DEMO = re.compile(r'demo', re.I)
REAL = re.compile(r'([A-Z]{2,4})(\d{2})(\d{3})')          # e.g. DS23001: department, intake year, number


def synthetic(doc):
    return doc.get('is_synthetic_demo') is True or (isinstance(doc.get('demo_seed'), dict)
                                                    and doc['demo_seed'].get('synthetic') is True)


def new_name(student, batch_name):
    real = REAL.fullmatch(str(student.get('enrollment_no') or ''))
    if real:
        return f'Student {int(real.group(3)):02d} ({real.group(1)} 20{real.group(2)})'
    number = re.search(r'(\d+)\s*$', str(student.get('name') or ''))
    short = ' '.join(str(batch_name or '').split('-')[0].split()) or 'Batch'
    return f'Student {number.group(1) if number else "?"} ({short})'


def client():
    uri = settings.MONGODB_URI
    if os.environ.get('DIRECT_CONNECTION') == '1' and 'directConnection' not in uri:
        uri += ('&' if '?' in uri else '?') + 'directConnection=true'
    return AsyncIOMotorClient(uri, serverSelectionTimeoutMS=8000, socketTimeoutMS=180000)


async def bump(mongo, db, institute, reason):
    async def op(session):
        await report_outbox.changed(db, [institute], reason, session)
    async with await mongo.start_session() as session:
        await session.with_transaction(op)


async def write(db, name, updates):
    for start in range(0, len(updates), 1000):
        await db[name].bulk_write(updates[start:start + 1000], ordered=False)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--institute', required=True)
    parser.add_argument('--junk-batch')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--backup')
    parser.add_argument('--restore')
    args = parser.parse_args()
    mongo = client()
    db, institute = mongo[settings.DB_NAME], ObjectId(args.institute)

    if args.restore:
        with open(args.restore, encoding='utf-8') as handle:
            saved = json_util.loads(handle.read())
        if saved.get('institute') != str(institute):
            sys.exit('This backup is for another institute.')
        await write(db, 'studentDetails', [UpdateOne({'_id': s['_id'], 'institute_id': institute},
            {'$set': {'name': s['name'], 'is_deleted': s.get('is_deleted', False)}}) for s in saved['students']])
        await write(db, 'answerDetails', [UpdateOne({'_id': a['_id']}, {'$set': {'student_name': a['student_name']}})
                                          for a in saved['sheets']])
        await bump(mongo, db, institute, 'seeded-students-restore')
        print('restored', len(saved['students']), 'students and', len(saved['sheets']), 'answer sheets')
        return

    students = await db['studentDetails'].find({'institute_id': institute}).to_list(None)
    batches = {b['_id']: b.get('batch_name') for b in await db['batchDetails'].find(
        {'_id': {'$in': list({s.get('batch_id') for s in students if s.get('batch_id')})}}, {'batch_name': 1}).to_list(None)}
    junk_batch = ObjectId(args.junk_batch) if args.junk_batch else None
    junk = [s for s in students if junk_batch and s.get('batch_id') == junk_batch and synthetic(s)
            and not REAL.fullmatch(str(s.get('enrollment_no') or '')) and s.get('is_deleted') is not True]
    junk_ids = {s['_id'] for s in junk}
    renamed = {s['_id']: new_name(s, batches.get(s.get('batch_id'))) for s in students
               if s['_id'] not in junk_ids and synthetic(s) and DEMO.search(str(s.get('name') or ''))}
    by_enrollment = {str(s.get('enrollment_no')): renamed[s['_id']] for s in students if s['_id'] in renamed}
    print('students to rename', len(renamed), '| junk students to mark deleted', len(junk))
    for s in [s for s in students if s['_id'] in renamed][:3]:
        print('  ', s['name'], '->', renamed[s['_id']], '|', s.get('enrollment_no'))
    print('   junk:', [s.get('enrollment_no') for s in junk][:6], '...')
    if len(set(by_enrollment.values())) != len(by_enrollment):
        sys.exit('Two students would get the same name; nothing written.')

    subjects = [s['_id'] for s in await db['subjectDetails'].find({'institute_id': institute}, {'_id': 1}).to_list(None)]
    exams = [e['_id'] for e in await db['newsavedDocs'].find({'subject_id': {'$in': subjects}}, {'_id': 1}).to_list(None)]
    sheets = [a for a in await db['answerDetails'].find({'exam_id': {'$in': exams}, 'student_name': {'$regex': 'demo', '$options': 'i'}},
              {'student_id': 1, 'filename': 1, 'student_name': 1}).to_list(None) if answer_student_id(a) in by_enrollment]
    print('answer sheets to rename', len(sheets))
    if not args.apply:
        print('dry run: nothing written')
        return
    if not args.backup:
        sys.exit('--apply needs --backup <file.json>')
    with open(args.backup, 'w', encoding='utf-8') as handle:
        handle.write(json_util.dumps({'institute': str(institute),
            'students': [{'_id': s['_id'], 'name': s.get('name'), 'is_deleted': s.get('is_deleted', False)}
                         for s in students if s['_id'] in renamed or s['_id'] in junk_ids],
            'sheets': [{'_id': a['_id'], 'student_name': a.get('student_name')} for a in sheets]}))
    print('backup saved:', args.backup)
    await write(db, 'studentDetails', [UpdateOne({'_id': i, 'institute_id': institute}, {'$set': {'name': n}})
                                       for i, n in renamed.items()])
    await write(db, 'studentDetails', [UpdateOne({'_id': i, 'institute_id': institute}, {'$set': {'is_deleted': True}})
                                       for i in junk_ids])
    await write(db, 'answerDetails', [UpdateOne({'_id': a['_id']}, {'$set': {'student_name': by_enrollment[answer_student_id(a)]}})
                                      for a in sheets])
    await bump(mongo, db, institute, 'seeded-students-tidied')
    print('renamed', len(renamed), 'students and', len(sheets), 'answer sheets; marked', len(junk), 'junk students deleted')


if __name__ == '__main__':
    asyncio.run(main())
