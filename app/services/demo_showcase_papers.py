"""Showcase [DEMO] generated question papers for a demo college.

Built from fixed templates (no AI, no cost) so the Question Paper Quality report has realistic
papers to show: three sections, choice questions, mixed marks, every Bloom level and uneven
units. Every paper is marked is_synthetic_demo with a seed id, appears with a [DEMO] title, and
remove() deletes exactly these papers again. No other record is read for writing or changed.
"""
from datetime import datetime, timezone
import html

from app.services import paper_quality_metadata as meta
from app.services import report_assessment_coverage as coverage

SEED = 'qpq-showcase-20261217-v1'
TITLE = 'End Semester Examination'

TOPICS = {
    'Data Structures': ['arrays', 'linked lists', 'stacks', 'queues', 'binary trees', 'binary search trees', 'graphs', 'graph traversal', 'hashing', 'sorting'],
    'Database Management Systems': ['the ER model', 'the relational model', 'SQL queries', 'joins', 'normalisation', 'functional dependencies', 'transactions', 'concurrency control', 'indexing', 'query optimisation'],
    'Operating Systems': ['processes', 'threads', 'CPU scheduling', 'deadlocks', 'memory management', 'paging', 'file systems', 'disk scheduling', 'process synchronisation', 'semaphores'],
    'Computer Networks': ['the OSI model', 'the TCP/IP model', 'the data link layer', 'error detection', 'routing', 'IP addressing', 'TCP', 'UDP', 'DNS', 'HTTP'],
    'Machine Learning Fundamentals': ['linear regression', 'gradient descent', 'logistic regression', 'classification metrics', 'decision trees', 'random forests', 'k-means clustering', 'PCA', 'overfitting', 'cross-validation'],
    'Python for Data Science': ['Python data types', 'functions', 'NumPy arrays', 'vectorisation', 'pandas DataFrames', 'data cleaning', 'data visualisation', 'matplotlib', 'exploratory data analysis', 'feature engineering'],
    'Design and Analysis of Algorithms': ['asymptotic notation', 'recurrence relations', 'divide and conquer', 'merge sort', 'greedy algorithms', 'Huffman coding', 'dynamic programming', 'the 0/1 knapsack problem', 'NP-completeness', 'backtracking'],
    'Basic Electrical Engineering': ["Ohm's law", "Kirchhoff's laws", 'network theorems', "Thevenin's theorem", 'AC circuits', 'phasors', 'transformers', 'magnetic circuits', 'DC machines', 'induction motors'],
    'Engineering Mathematics I': ['limits', 'continuity', 'differentiation', 'mean value theorems', 'integration', 'definite integrals', 'matrices', 'eigenvalues', 'differential equations', 'linear ODEs'],
    'Deep Learning': ['neural networks', 'backpropagation', 'activation functions', 'optimisers', 'convolutional neural networks', 'pooling layers', 'recurrent neural networks', 'LSTM networks', 'regularisation', 'dropout'],
}
TEMPLATES = {
    1: ['Define {t}.', 'State two key features of {t}.', 'What is meant by {t}?', 'Write short notes on {t}.'],
    2: ['Explain {t} with a suitable example.', 'Describe the working of {t}.', 'Summarise the role of {t} in {c}.', 'Illustrate {t} with a neat diagram.'],
    3: ['Apply {t} to a problem of your choice and show each step.', 'Solve a worked example based on {t}, showing each step.',
        'Show, step by step, how to use {t} in a practical case.'],
    4: ['Compare {t} and {u}, giving two advantages of each.', 'Analyse the strengths and limitations of {t}.',
        'Differentiate between {t} and {u} with examples.'],
    5: ['In which situations would you choose {t} over {u}? Justify your answer.', 'Critically assess the use of {t} in a real application.'],
    6: ['Design a solution to a real-world problem using {t} and {u}.', 'Propose a complete approach that combines {t} and {u}, and justify each step.'],
}
# (label, attempt, marks per question, [(unit, bloom, difficulty), ...])
LAYOUT = [
    ('Section A', None, 2, [(1, 1, 'easy'), (1, 2, 'easy'), (2, 1, 'easy'), (2, 2, 'medium'), (3, 1, 'easy'), (3, 2, 'easy'), (4, 1, 'easy'), (5, 2, 'medium')]),
    ('Section B', 4, 6, [(1, 3, 'medium'), (3, 2, 'easy'), (3, 4, 'medium'), (4, 3, 'medium'), (5, 4, 'hard')]),
    ('Section C', 2, 10, [(2, 5, 'hard'), (3, 6, 'hard'), (4, 4, 'medium')]),
]
PLAN = [{'label': 'Section A', 'percent': 25, 'bloomLevels': [1, 2]},
        {'label': 'Section B', 'percent': 40, 'bloomLevels': [2, 3, 4]},
        {'label': 'Section C', 'percent': 35, 'bloomLevels': [4, 5, 6]}]


def build(course, codes, offset=0):
    """One paper: editor HTML plus question metadata bound to that exact HTML."""
    topics = TOPICS[course]
    used = {}
    parts = [f'<h1>{html.escape(TITLE)}</h1><p>Course: {html.escape(course)}</p>']
    sections = []
    total = 0
    number = 0
    for label, attempt, marks, items in LAYOUT:
        count = len(items)
        take = attempt or count
        total += take * marks
        rule = f'Answer all questions. ({count} × {marks} = {count * marks} marks)' if not attempt else f'Answer any {take} of {count}. ({take} × {marks} = {take * marks} marks)'
        parts.append(f'<h2>{label}</h2><p>{rule}</p>')
        questions = []
        for unit, bloom, difficulty in items:
            number += 1
            unit = (unit - 1 + offset) % 5 + 1
            t, u = topics[(unit - 1) * 2], topics[(unit - 1) * 2 + 1]
            options = TEMPLATES[bloom]
            k = used.get(bloom, 0)
            used[bloom] = k + 1
            pick = (k + offset) % len(options)
            text = options[pick].format(t=t if k % 2 == 0 else u, u=u if k % 2 == 0 else t, c=course)
            text = text[0].upper() + text[1:]
            co = codes[(unit - 1) % len(codes)] if codes else None
            tags = f' [{co}]' if co else ''
            parts.append(f'<p>Q{number}. {html.escape(text)} [{marks} Marks]{tags}</p>')
            questions.append({'number': number, 'text': text, 'marks': marks, 'bloom_level': bloom,
                              'co_codes': [co] if co else [], 'difficulty': difficulty,
                              'topic': t, 'unit': f'Unit {unit}'})
        sections.append({'label': label, 'attempt_count': take, 'questions': questions})
    content = ''.join(parts)
    quality = meta.normalize({'sourceHtml': content, 'blueprint': {'sections': sections}, 'plannedSections': PLAN})
    return content, quality, total


async def targets(db, institute):
    """Latest offering of each showcase course, with a faculty member who already teaches it."""
    picked = []
    for i, name in enumerate(TOPICS):
        subjects = await db['subjectDetails'].find({'institute_id': institute, 'subject_name': name,
                                                    'deleted': {'$ne': True}, 'is_deleted': {'$ne': True}}).sort('_id', -1).to_list(20)
        for subject in subjects:
            exam = await db['newsavedDocs'].find_one({'subject_id': {'$in': [subject['_id'], str(subject['_id'])]},
                                                      'institute_id': {'$in': [institute, str(institute)]}, 'faculty_id': {'$ne': None}})
            if not exam:
                continue
            ref = exam['faculty_id']
            faculty = await db['facultyDetails'].find_one({'institute_id': institute, '$or': [{'_id': ref}, {'user_id': ref}]})
            if faculty:
                picked.append((i, name, subject, faculty))
                break
    return picked


async def seed(db, institute, apply=False):
    stats = {'courses': 0, 'created': 0, 'already_there': 0, 'questions': 0, 'missing_courses': []}
    institute_doc = await db['instituteDetails'].find_one({'_id': institute}, {'institute_name': 1})
    picked = await targets(db, institute)
    stats['missing_courses'] = [n for n in TOPICS if n not in {p[1] for p in picked}]
    for i, name, subject, faculty in picked:
        stats['courses'] += 1
        if await db['questionPaperDetails'].find_one({'subject_id': subject['_id'], 'demo_seed.seed_id': SEED}):
            stats['already_there'] += 1
            continue
        raw, _ = coverage.outcome_rows(subject.get('co'))
        codes = [coverage.normal_code(c['code']) for c in raw if not c['issues']]
        content, quality, total = build(name, codes, offset=i)
        now = datetime.now(timezone.utc)
        doc = {'subject_id': subject['_id'], 'faculty_id': faculty['_id'], 'institute_id': institute,
               'editor_content': content, 'subject_name': name, 'generation_source': 'demo_seed', 'prompt_used': None,
               'is_ai_generated': False, 'is_deleted': False, 'is_active': True, 'created_at': now, 'updated_at': now,
               'created_by': faculty.get('user_id') or faculty['_id'],
               'institute_name': (institute_doc or {}).get('institute_name'), 'department_name': subject.get('department_name') or '',
               'exam_type': TITLE, 'academic_year': '2025-26', 'semester': subject.get('semester'), 'total_marks': total,
               'duration': '3 Hours', 'folder_name': TITLE, 'quality_metadata': quality,
               'is_synthetic_demo': True, 'demo_seed': {'seed_id': SEED, 'synthetic': True,
                                                        'notice': 'Synthetic demo paper built from templates; not written by faculty.'}}
        for key in ('programme_id', 'department_id', 'batch_id', 'school_id'):
            if subject.get(key):
                doc[key] = subject[key]
        stats['questions'] += sum(len(s['questions']) for s in quality['blueprint']['sections'])
        stats['created'] += 1
        if apply:
            await db['questionPaperDetails'].insert_one(doc)
    return stats


async def refresh(db, institute):
    """Rebuild the wording of papers this seed already created, in place (same papers, no deletes)."""
    count = 0
    async for doc in db['questionPaperDetails'].find({'institute_id': institute, 'demo_seed.seed_id': SEED}):
        name = doc.get('subject_name')
        if name not in TOPICS:
            continue
        subject = await db['subjectDetails'].find_one({'_id': doc['subject_id']}, {'co': 1}) or {}
        raw, _ = coverage.outcome_rows(subject.get('co'))
        codes = [coverage.normal_code(c['code']) for c in raw if not c['issues']]
        content, quality, total = build(name, codes, offset=list(TOPICS).index(name))
        await db['questionPaperDetails'].update_one({'_id': doc['_id']}, {'$set': {
            'editor_content': content, 'quality_metadata': quality, 'total_marks': total, 'exam_type': TITLE, 'folder_name': TITLE,
            'updated_at': datetime.now(timezone.utc)}})
        count += 1
    return count


async def remove(db, institute):
    result = await db['questionPaperDetails'].delete_many({'institute_id': institute, 'demo_seed.seed_id': SEED})
    return result.deleted_count
