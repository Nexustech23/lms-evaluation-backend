"""Remove "[DEMO]" / "SYNTHETIC DEMO" wording from one college's seeded exams and their marking schemes.

Only exams flagged is_synthetic_demo for that college are touched, and only their visible text:
exam_title, folder_name, examination_details, question_paper.text and the question text/guidelines in
their marking schemes. Marks, versions and the internal demo_seed/is_synthetic_demo flags are kept.
Every original value is written to a backup file first; --restore puts them back.

    python scripts/clean_seeded_labels.py --institute <id>                     # dry run
    python scripts/clean_seeded_labels.py --institute <id> --apply --backup <file.json>
    python scripts/clean_seeded_labels.py --restore <file.json>
"""
import argparse
import asyncio
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bson import ObjectId, json_util  # noqa: E402
from motor.motor_asyncio import AsyncIOMotorClient  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.services import demo_question_tags  # noqa: E402

DETAILS = ('SYNTHETIC DEMO: question-level assessment evidence generated from existing synthetic transcript percentages. '
           'Not an uploaded or officially marked answer script.')


def clean(text):
    if not isinstance(text, str):
        return text
    text = text.replace(DETAILS, 'Question-level assessment record.')
    text = re.sub(r'\[SYNTHETIC DEMO\]\s*Demonstrate\s+(\[DEMO\]\s*)?(?=[A-Z])', '', text)
    text = re.sub(r'\[SYNTHETIC DEMO\]\s*', '', text)
    text = re.sub(r'\[DEMO\]\s*', '', text)
    text = text.replace(' (Demo)', '').replace('SYNTHETIC DEMO ASSESSMENT', 'ASSESSMENT')
    if text.startswith('DEMO ONLY — '):
        text = text[len('DEMO ONLY — '):]
        text = text[:1].upper() + text[1:]
    return text


def clean_rubric_items(items):
    out = []
    for item in items if isinstance(items, list) else []:
        out.append({k: clean(v) if k in ('question_text', 'guidelines') else v for k, v in item.items()} if isinstance(item, dict) else item)
    return out


def client():
    uri = settings.MONGODB_URI
    if 'directConnection' not in uri:
        uri += ('&' if '?' in uri else '?') + 'directConnection=true'
    return AsyncIOMotorClient(uri, socketTimeoutMS=120000)[settings.DB_NAME]


async def plan(db, institute):
    changes = []
    exams = [d async for d in await demo_question_tags.demo_exams(db, institute)]
    for d in exams:
        sets, before = {}, {}
        for key in ('exam_title', 'folder_name', 'examination_details'):
            if isinstance(d.get(key), str) and clean(d[key]) != d[key]:
                sets[key], before[key] = clean(d[key]), d[key]
        text = (d.get('question_paper') or {}).get('text')
        if isinstance(text, str) and clean(text) != text:
            sets['question_paper.text'], before['question_paper.text'] = clean(text), text
        if sets:
            changes.append(('newsavedDocs', d['_id'], sets, before))
    ids = [d['_id'] for d in exams]
    async for r in db['evaluationDetails'].find({'exam_id': {'$in': ids + [str(i) for i in ids]}}, {'questionEvaluationDetails': 1}):
        items = r.get('questionEvaluationDetails')
        cleaned = clean_rubric_items(items)
        if isinstance(items, list) and cleaned != items:
            changes.append(('evaluationDetails', r['_id'], {'questionEvaluationDetails': cleaned}, {'questionEvaluationDetails': items}))
    return changes


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--institute')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--backup')
    parser.add_argument('--restore')
    args = parser.parse_args()
    db = client()
    if args.restore:
        rows = json_util.loads(open(args.restore, encoding='utf-8').read())
        for row in rows:
            await db[row['collection']].update_one({'_id': row['_id']}, {'$set': row['before']})
        print('restored', len(rows))
        return
    changes = await plan(db, ObjectId(args.institute))
    count = {}
    for coll, *_ in changes:
        count[coll] = count.get(coll, 0) + 1
    print('apply' if args.apply else 'dry run', count)
    for coll, _id, sets, before in changes[:2]:
        for k in sets:
            print('  ', coll, k, '|', str(before[k])[:90].replace('\n', ' / '), '=>', str(sets[k])[:90].replace('\n', ' / '))
    if not args.apply:
        return
    if not args.backup:
        raise SystemExit('--backup <file> is required with --apply')
    with open(args.backup, 'w', encoding='utf-8') as f:
        f.write(json_util.dumps([{'collection': c, '_id': i, 'before': b} for c, i, _, b in changes]))
    for coll, _id, sets, _ in changes:
        await db[coll].update_one({'_id': _id}, {'$set': sets})
    print('backup written to', args.backup)


if __name__ == '__main__':
    asyncio.run(main())
