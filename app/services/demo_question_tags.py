"""Demo-only Bloom level and difficulty tags for synthetic demo exams.

Values come from the question wording with fixed rules: no AI, no cost. They are saved in a
separate collection marked source='demo_fill', so no exam, rubric or mark is changed and
remove() takes them all out again. Real (non-demo) exams are never touched.
"""
import re
from datetime import datetime, timezone

from app.services import question_paper_quality as report
from app.services import report_assessment_coverage as coverage

SOURCE = 'demo_fill'
# Highest level first, so "Design and explain" counts as Create.
VERBS = [
    (6, 'design develop construct propose formulate create compose plan invent devise build'),
    (5, 'evaluate justify critique critically assess judge defend recommend appraise argue'),
    (4, 'analyse analyze compare contrast differentiate distinguish examine investigate categorise categorize inspect'),
    (3, 'apply solve calculate compute implement use demonstrate determine find derive prove write construct execute'),
    (2, 'explain describe discuss summarise summarize illustrate interpret classify outline elaborate why how'),
    (1, 'define list state name identify recall mention label what which who when'),
]
DIFFICULTY = {1: 'easy', 2: 'easy', 3: 'medium', 4: 'medium', 5: 'hard', 6: 'hard'}


def clean(text):
    """Drop demo markers such as '[SYNTHETIC DEMO] Demonstrate [DEMO]' so the real verb is read."""
    text = re.sub(r'\[[^\]]*\]', ' ', text or '')
    text = re.sub(r'^\s*(Q\s*\d+[.)]?\s*)?', '', text, flags=re.I)
    text = re.sub(r'^\s*demonstrate\s+(?=[A-Za-z])', '', text.strip(), flags=re.I)
    return re.sub(r'\s+', ' ', text).strip()


# Without any question text, levels follow the question's position within a range that suits its marks.
NO_TEXT = [(2, [1, 2, 1, 2, 3]), (5, [2, 3, 2, 4, 3]), (10, [2, 3, 4, 3, 5]), (None, [2, 3, 4, 5, 6])]


def bloom_for(text, marks, position=0):
    if not clean(text):
        for limit, levels in NO_TEXT:
            if limit is None or (marks or 0) <= limit:
                return levels[position % len(levels)]
    words = re.findall(r'[a-z]+', clean(text).lower())
    first = words[:6]
    for level, verbs in VERBS:
        if any(w in verbs.split() for w in first):
            return level
    for level, verbs in VERBS:
        if any(w in verbs.split() for w in words):
            return level
    marks = marks or 0
    return 1 if marks <= 2 else 2 if marks <= 5 else 3 if marks <= 10 else 4


def tags_for(rows, known):
    out = []
    for position, r in enumerate(rows):
        level = bloom_for(r['text'], r['marks'], position)
        co = r['cos'][0] if r['cos'] else None
        number = re.search(r'\d+', co or '')
        out.append({'id': r['id'], 'bloom_level': level, 'difficulty': DIFFICULTY[level],
                    'topic': (known.get(co) or '')[:120] or None if co else None,
                    'unit': f'Unit {number.group()}' if number else None})
    return out


async def demo_exams(db, institute):
    """This college's synthetic demo exams, including older ones saved without a college id
    (those count only when set by this college's own faculty, as in the report)."""
    staff = await db['facultyDetails'].find({'institute_id': institute, 'deleted': {'$ne': True}, 'is_deleted': {'$ne': True}},
                                            {'user_id': 1}).to_list(None)
    aliases = [v for s in staff for ref in (s['_id'], s.get('user_id')) if ref for v in (ref, str(ref))]
    return db['newsavedDocs'].find({'is_synthetic_demo': True, 'deleted': {'$ne': True}, 'is_deleted': {'$ne': True},
                                    '$or': [{'institute_id': {'$in': [institute, str(institute)]}},
                                            {'institute_id': {'$exists': False}, 'faculty_id': {'$in': aliases}}]})


async def fill(db, institute, apply=False):
    """Dry run unless apply=True. Returns counts; never edits an existing record."""
    stats = {'exams': 0, 'filled': 0, 'questions': 0, 'skipped_no_rows': 0, 'skipped_real': 0, 'bloom': {}}
    subjects = {}
    async for doc in await demo_exams(db, institute):
        stats['exams'] += 1
        if doc.get('is_synthetic_demo') is not True:
            stats['skipped_real'] += 1
            continue
        sid = doc.get('subject_id')
        if sid not in subjects:
            subject = await db['subjectDetails'].find_one({'_id': sid}, {'co': 1})
            raw, _ = coverage.outcome_rows((subject or {}).get('co'))
            subjects[sid] = {coverage.normal_code(c['code']): c['statement'] for c in raw if not c['issues']}
        known = subjects[sid]
        rows, *_ = await report.exam_rows(db, institute, doc, known)
        if not rows:
            stats['skipped_no_rows'] += 1
            continue
        tags = tags_for(rows, known)
        for t in tags:
            stats['bloom'][t['bloom_level']] = stats['bloom'].get(t['bloom_level'], 0) + 1
        stats['filled'] += 1
        stats['questions'] += len(tags)
        if apply:
            await db[report.METADATA].update_one(
                {'exam_id': doc['_id'], 'institute_id': institute},
                {'$set': {'paper_version': (doc.get('question_paper') or {}).get('version'), 'source': SOURCE,
                          'questions': tags, 'updated_at': datetime.now(timezone.utc)},
                 '$setOnInsert': {'created_at': datetime.now(timezone.utc)}}, upsert=True)
    return stats


async def remove(db, institute):
    result = await db[report.METADATA].delete_many({'institute_id': institute, 'source': SOURCE})
    return result.deleted_count
