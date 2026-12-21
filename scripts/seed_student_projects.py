"""Fill (or remove) realistic team projects for one college's project courses.

    python scripts/seed_student_projects.py --institute <id>            # dry run: shows what would be created
    python scripts/seed_student_projects.py --institute <id> --apply    # create them (skips courses that have projects)
    python scripts/seed_student_projects.py --institute <id> --remove   # delete exactly the seeded projects again

A course is a project course when its name says project or dissertation. Every record passes the register's own
validation before anything is written. Set DIRECT_CONNECTION=1 outside Docker.
"""
import argparse
import asyncio
import os
import sys
from collections import Counter
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bson import ObjectId  # noqa: E402
from motor.motor_asyncio import AsyncIOMotorClient  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.services import demo_student_projects as demo, seeded_answers, student_projects as sp  # noqa: E402
from app.services.outcome_trends import today_india  # noqa: E402

ACTIVE = {'is_deleted': {'$ne': True}, 'deleted': {'$ne': True}}


async def touch(db, subject_id):
    await db['project_source_revisions'].update_one({'_id': str(subject_id)}, {'$inc': {'revision': 1}}, upsert=True)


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
        seeded = {'institute_id': institute, 'seed_id': demo.SEED}
        courses = await db[sp.COLLECTION].distinct('subject_id', seeded)
        result = await db[sp.COLLECTION].delete_many(seeded)
        for sid in courses:
            await touch(db, sid)
        print('removed', result.deleted_count, 'seeded projects')
        return

    owner = await db['instituteDetails'].find_one({'_id': institute}, {'user_id': 1})
    identity = {'role': 2, 'user_id': str(owner['user_id'])}
    subjects = await db['subjectDetails'].find({'institute_id': institute, **ACTIVE,
        'subject_name': {'$regex': 'project|dissertation', '$options': 'i'}}).to_list(None)
    batches = {b['_id']: b for b in await db['batchDetails'].find({'_id': {'$in': [s.get('batch_id') for s in subjects]}},
                                                                  {'batch_name': 1, 'start_year': 1}).to_list(None)}
    transcripts = await db['academic_transcripts'].find({'institute_id': institute, **ACTIVE},
        {'student_id': 1, 'semester_no': 1, 'subjects.subject_code': 1, 'subjects.marks': 1}).to_list(None)
    students = await db['studentDetails'].find({'institute_id': institute}, {'enrollment_no': 1}).to_list(None)
    tables = seeded_answers.bases(transcripts, students)
    created = 0
    for subject in sorted(subjects, key=lambda s: (s.get('semester') or 0, str(s.get('batch_id')))):
        batch = batches.get(subject.get('batch_id')) or {}
        label = f"{subject.get('subject_name')} S{subject.get('semester')} {batch.get('batch_name')}"
        if type(batch.get('start_year')) is not int or type(subject.get('semester')) is not int:
            print(label, '-> skipped: no batch start year or semester')
            continue
        if await db[sp.COLLECTION].count_documents({'institute_id': institute, 'subject_id': subject['_id'], **ACTIVE}):
            print(label, '-> skipped: already has projects')
            continue
        _, ctx = await sp.context(db, identity, str(subject['_id']))
        payloads = demo.plan_course(subject, ctx, batch['start_year'], tables, today_india())
        now, records = datetime.now(timezone.utc), []
        for payload in payloads:
            checked = sp.ProjectWrite.model_validate(payload)
            sp.validate(checked, ctx)
            body = checked.model_dump(mode='json', exclude={'context_token', 'revision'})
            records.append({**body, '_id': ObjectId(), 'subject_id': subject['_id'], 'institute_id': institute, 'revision': 1,
                            'outcome_definitions': ctx['cos'], 'created_at': now, 'updated_at': now, 'created_by': identity['user_id'],
                            'updated_by': identity['user_id'], 'is_deleted': False, 'seed_id': demo.SEED,
                            'request_fingerprint': sp.digest(body)})
        results = [sp.calculate(r) for r in records]
        means = [r['team_mean'] for r in results if r['team_mean'] is not None]
        print(label, '-> projects', len(records), dict(Counter(r['status'] for r in results)),
              'team mean', f"{min(means):.0f}-{max(means):.0f}%" if means else '-')
        if args.apply and records:
            await db[sp.COLLECTION].insert_many(records)
            await touch(db, subject['_id'])
        created += len(records)
    print('created' if args.apply else 'dry run: would create', created, 'projects')


if __name__ == '__main__':
    asyncio.run(main())
