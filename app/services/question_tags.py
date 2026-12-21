"""Faculty tagging of their own question papers: Bloom level, difficulty, topic and unit per question.

Tags are stored apart from the paper (questionPaperMetadata, source='faculty'), so no exam,
marking scheme or mark changes. Each save is tied to the paper version it was made for; an edited
paper needs tagging again. A faculty member can only read and tag papers they own.
"""
import asyncio
from datetime import datetime, timezone

from bson import ObjectId
from fastapi import HTTPException

from app.services import question_paper_quality as report
from app.services import report_assessment_coverage as coverage
from app.services.graduation_success import ACTIVE

KINDS = {'saved': 'questionPaperDetails', 'exam': 'newsavedDocs'}
DIFFICULTY = ('easy', 'medium', 'hard')
LIMIT = 200


async def faculty_of(db, identity):
    if not ObjectId.is_valid(identity.get('user_id')):
        raise HTTPException(401, 'Invalid user id')
    faculty = await db['facultyDetails'].find_one({'user_id': ObjectId(identity['user_id']), **ACTIVE})
    if not faculty:
        raise HTTPException(403, 'Only faculty can tag questions')
    return faculty


def owner(faculty):
    refs = [r for r in (faculty['_id'], faculty.get('user_id')) if r]
    return {'faculty_id': {'$in': refs + [str(r) for r in refs]}, **ACTIVE}


def institute_of(faculty):
    value = faculty.get('institute_id')
    return ObjectId(value) if isinstance(value, str) and ObjectId.is_valid(value) else value


async def papers(db, identity):
    faculty = await faculty_of(db, identity)
    institute = institute_of(faculty)
    fields = {'subject_id': 1, 'subject_name': 1, 'exam_title': 1, 'folder_name': 1, 'exam_type': 1, 'created_at': 1}
    found = await asyncio.gather(*(db[name].find(owner(faculty), fields).sort('_id', -1).limit(LIMIT).to_list(LIMIT) for name in KINDS.values()))
    docs = [(kind, d) for kind, items in zip(KINDS, found) for d in items]
    subject_ids = list({d.get('subject_id') for _, d in docs if isinstance(d.get('subject_id'), ObjectId)})
    subjects = {s['_id']: s for s in await db['subjectDetails'].find({'_id': {'$in': subject_ids}}, {'subject_name': 1, 'semester': 1}).to_list(None)}
    tags = await db[report.METADATA].find({'institute_id': institute, '$or': [
        {'exam_id': {'$in': [d['_id'] for k, d in docs if k == 'exam']}},
        {'paper_id': {'$in': [d['_id'] for k, d in docs if k == 'saved']}, 'kind': 'saved'}]},
        {'exam_id': 1, 'paper_id': 1, 'source': 1, 'questions': 1}).to_list(None)
    status = {str(t.get('exam_id') or t.get('paper_id')): t.get('source') for t in tags}
    out = []
    for kind, d in docs:
        subject = subjects.get(d.get('subject_id')) or {}
        out.append({'id': f"{kind}:{d['_id']}", 'kind': kind,
                    'name': str(d.get('exam_title') or d.get('folder_name') or d.get('exam_type') or d.get('subject_name') or 'Unnamed paper'),
                    'course': subject.get('subject_name') or d.get('subject_name') or 'Unknown course', 'semester': subject.get('semester'),
                    'created_at': d.get('created_at'),
                    'tagged_by': status.get(str(d['_id']))})
    return {'papers': out, 'truncated': any(len(items) >= LIMIT for items in found)}


async def load(db, faculty, paper):
    kind, _, pid = (paper or '').partition(':')
    if kind not in KINDS or not ObjectId.is_valid(pid):
        raise HTTPException(400, 'Invalid paper')
    doc = await db[KINDS[kind]].find_one({**owner(faculty), '_id': ObjectId(pid)})
    if not doc:
        raise HTTPException(404, 'Paper not found among your papers')
    subject = await db['subjectDetails'].find_one({'_id': doc.get('subject_id')}, {'co': 1, 'subject_name': 1}) or {}
    raw, _ = coverage.outcome_rows(subject.get('co'))
    known = {coverage.normal_code(c['code']): c['statement'] for c in raw if not c['issues']}
    institute = institute_of(faculty)
    if not institute:
        raise HTTPException(400, 'Your faculty profile has no college; ask the admin to fix it')
    rows, issues, *_rest, source = await report.paper_rows(db, institute, kind, doc, known)
    return kind, doc, institute, rows, issues, source, subject


def view(paper, kind, doc, rows, issues, source, subject):
    return {'paper': {'id': paper, 'kind': kind, 'course': subject.get('subject_name') or doc.get('subject_name'),
                      'name': str(doc.get('exam_title') or doc.get('folder_name') or doc.get('exam_type') or 'Unnamed paper'),
                      'version': report.paper_version(kind, doc), 'tagged_by': source},
            'questions': [{k: r[k] for k in ('id', 'label', 'section', 'text', 'marks', 'cos', 'bloom', 'difficulty', 'topic', 'unit')} for r in rows],
            'issues': issues}


async def read(db, identity, paper):
    faculty = await faculty_of(db, identity)
    kind, doc, _, rows, issues, source, subject = await load(db, faculty, paper)
    return view(paper, kind, doc, rows, issues, source, subject)


def clean(item):
    bloom, difficulty = item.get('bloom_level'), item.get('difficulty')
    if bloom is not None and (type(bloom) is not int or not 1 <= bloom <= 6):
        raise HTTPException(400, 'Bloom level must be 1 to 6')
    if difficulty is not None and difficulty not in DIFFICULTY:
        raise HTTPException(400, 'Difficulty must be easy, medium or hard')
    text = {}
    for key in ('topic', 'unit'):
        value = item.get(key)
        if value is not None and not isinstance(value, str):
            raise HTTPException(400, f'Invalid {key}')
        value = (value or '').strip()
        if len(value) > 120:
            raise HTTPException(400, f'{key.title()} must be at most 120 characters')
        text[key] = value or None
    return {'id': item['id'], 'bloom_level': bloom, 'difficulty': difficulty, **text}


async def save(db, identity, paper, version, questions):
    faculty = await faculty_of(db, identity)
    kind, doc, institute, rows, issues, _, subject = await load(db, faculty, paper)
    if version != report.paper_version(kind, doc):
        raise HTTPException(409, 'This paper changed after you opened it; reload it before saving')
    ids = {r['id'] for r in rows}
    if len(questions) > 1000 or any(not isinstance(q.get('id'), str) or q['id'] not in ids for q in questions):
        raise HTTPException(400, 'Tags must match the questions of this paper')
    tags = [clean(q) for q in questions]
    if len({t['id'] for t in tags}) != len(tags):
        raise HTTPException(400, 'A question is tagged twice')
    now = datetime.now(timezone.utc)
    await db[report.METADATA].update_one(report.tag_key(kind, doc, institute), {
        '$set': {'paper_version': version, 'source': 'faculty', 'questions': tags, 'updated_at': now, 'updated_by': faculty['_id']},
        '$setOnInsert': {'created_at': now}}, upsert=True)
    kind, doc, _, rows, issues, source, subject = await load(db, faculty, paper)
    return view(paper, kind, doc, rows, issues, source, subject)
