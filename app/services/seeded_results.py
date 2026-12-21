"""Make one college's seeded (synthetic) semester results look like a real cohort, and tidy their subject names.

The first seed gave every semester almost the same pass % (about 95%), an average SGPA above 9, and the same few
students failing every time. This works out new marks from a simple, repeatable model instead:

    marks = student's ability + their drift over the semesters + how hard the subject is + how the semester went + chance

Grades, grade points, credit points, earned credits, SGPA and CGPA are then worked out from the new marks with the
app's own rules (5-mark grade bands, app/utils/grade_points.py, CGPA = all credit points / all credits so far).
"(Demo)" is taken out of subject names. Only records marked synthetic are touched; real results never are.
The same seed always gives the same numbers, and the script keeps a backup so it can be undone exactly.
"""
import random
import re
from collections import defaultdict
from datetime import datetime, timezone

from app.utils.grade_points import GRADE_POINTS

SEED = 'du-results-refresh-20261218-v1'
TRANSCRIPTS = 'academic_transcripts'
BANDS = [(90, 'A+'), (80, 'A'), (75, 'A-'), (70, 'B+'), (65, 'B'), (60, 'B-'), (55, 'C+'), (50, 'C'), (45, 'C-'),
         (40, 'D')]                                    # below 40 is U (a fail)
BATCH_MEANS = (63.5, 65.5, 67.0)                       # oldest batch first: each newer intake a little stronger
HARD = re.compile(r'mathemat|statistic|physics|probabilit|algorithm|optimi[sz]', re.I)
PRACTICAL = re.compile(r'project|lab\b|laboratory|internship|seminar|practical', re.I)
DEMO = re.compile(r'\s*\((?:demo|synthetic)\)', re.I)
SAVED_FIELDS = ('subjects', 'total_credit_points', 'earned_credits', 'overall_total', 'sgpa', 'tgpa', 'cgpa',
                'updated_at', 'demo_seed')


def grade_for(marks):
    return next((grade for floor, grade in BANDS if marks >= floor), 'U')


def clean_name(name):
    return DEMO.sub('', name).strip() if isinstance(name, str) else name


def synthetic(doc):
    return doc.get('is_synthetic_demo') is True or (isinstance(doc.get('demo_seed'), dict)
                                                    and doc['demo_seed'].get('synthetic') is True)


def _rng(*parts):
    return random.Random(':'.join([SEED, *map(str, parts)]))


def _clamp(value, low, high):
    return max(low, min(high, value))


class Model:
    """The repeatable parts of the model: one value per student, per subject and per batch-semester."""

    def __init__(self, batch_order):
        self.batch_mean = {batch: BATCH_MEANS[min(i, len(BATCH_MEANS) - 1)] for i, batch in enumerate(batch_order)}
        self.students, self.subjects, self.semesters = {}, {}, {}

    def student(self, batch, student):
        if student not in self.students:
            r = _rng('student', student)
            ability = r.gauss(self.batch_mean.get(batch, 65.0), 9.0)
            if r.random() < 0.08:                      # a few students who struggle throughout
                ability -= 9
            self.students[student] = (ability, r.gauss(0, 0.9))
        return self.students[student]

    def subject(self, code, name):
        key = code or name
        if key not in self.subjects:
            r = _rng('subject', key)
            shift = r.gauss(0, 4.0) - (3.5 if HARD.search(name or '') else 0) + (7 if PRACTICAL.search(name or '') else 0)
            self.subjects[key] = (shift, 4.0 if PRACTICAL.search(name or '') else 7.0)
        return self.subjects[key]

    def semester(self, batch, number):
        if (batch, number) not in self.semesters:
            self.semesters[(batch, number)] = _rng('semester', batch, number).gauss(0, 2.6) - (2.0 if number == 1 else 0)
        return self.semesters[(batch, number)]

    def marks(self, batch, student, number, code, name):
        ability, drift = self.student(batch, student)
        shift, spread = self.subject(code, name)
        chance = _rng('result', student, number, code or name).gauss(0, spread)
        return round(_clamp(ability + drift * (number - 1) + shift + self.semester(batch, number) + chance, 18, 99.5), 2)


def _co_breakdown(old, marks, r):
    out = {}
    for co, value in old.items():
        if not isinstance(value, dict) or not value.get('max'):
            out[co] = value
            continue
        pct = round(_clamp(marks + r.gauss(0, 4), 0, 100), 2)
        out[co] = {**value, 'obtained': round(value['max'] * pct / 100, 2), 'percentage': pct}
    return out


def refresh(docs, batch_order, now=None):
    """New values for each record, as {_id: {field: value}}. docs: the college's active synthetic records."""
    model, now = Model(batch_order), now or datetime.now(timezone.utc)
    changes, by_student = {}, defaultdict(list)
    for doc in docs:
        by_student[doc['student_id']].append(doc)
    for student, rows in by_student.items():
        points = credits = 0.0
        for doc in sorted(rows, key=lambda d: d.get('semester_no') or 0):
            number, batch = doc.get('semester_no') or 1, doc.get('batch_id')
            subjects, total_points, earned, total_marks = [], 0.0, 0.0, 0.0
            for subject in doc.get('subjects') or []:
                if not isinstance(subject, dict):
                    subjects.append(subject)
                    continue
                name = clean_name(subject.get('subject'))
                marks = model.marks(batch, student, number, subject.get('subject_code'), name)
                grade = grade_for(marks)
                weight = float(subject.get('credits') or 0)
                new = {**subject, 'subject': name, 'marks': marks, 'grade': grade, 'gradePoint': GRADE_POINTS[grade],
                       'creditPoints': round(weight * GRADE_POINTS[grade], 2)}
                if isinstance(subject.get('coBreakdown'), dict):
                    new['coBreakdown'] = _co_breakdown(subject['coBreakdown'], marks,
                                                       _rng('co', student, number, subject.get('subject_code')))
                subjects.append(new)
                total_points += new['creditPoints']
                earned += weight if grade != 'U' else 0
                total_marks += marks
            weight = sum(float(s.get('credits') or 0) for s in subjects if isinstance(s, dict))
            points, credits = points + total_points, credits + weight
            sgpa = round(total_points / weight, 2) if weight else None
            seed = {**(doc.get('demo_seed') or {}), 'refreshed_by': SEED}
            changes[doc['_id']] = {'subjects': subjects, 'total_credit_points': round(total_points, 2),
                                   'earned_credits': earned, 'overall_total': round(total_marks, 2), 'sgpa': sgpa,
                                   'tgpa': sgpa, 'cgpa': round(points / credits, 2) if credits else None,
                                   'updated_at': now, 'demo_seed': seed}
    return changes


def summary(docs, changes):
    """Pass % and average SGPA by batch and semester, before and after, for the dry run."""
    out = defaultdict(lambda: {'n': 0, 'before_pass': 0, 'after_pass': 0, 'before_sgpa': 0.0, 'after_sgpa': 0.0})
    for doc in docs:
        new = changes[doc['_id']]
        row = out[(str(doc.get('batch_id')), doc.get('semester_no'))]
        row['n'] += 1
        row['before_pass'] += all(s.get('grade') != 'U' for s in doc['subjects'])
        row['after_pass'] += all(s.get('grade') != 'U' for s in new['subjects'])
        row['before_sgpa'] += doc.get('sgpa') or 0
        row['after_sgpa'] += new['sgpa'] or 0
    return {key: {'n': r['n'], 'pass_before': round(100 * r['before_pass'] / r['n'], 1),
                  'pass_after': round(100 * r['after_pass'] / r['n'], 1),
                  'sgpa_before': round(r['before_sgpa'] / r['n'], 2), 'sgpa_after': round(r['after_sgpa'] / r['n'], 2)}
            for key, r in sorted(out.items())}


async def load(db, institute):
    """The college's active synthetic records and its batches, oldest first."""
    query = {'institute_id': institute, 'is_deleted': {'$ne': True}, 'deleted': {'$ne': True}}
    docs = [d for d in await db[TRANSCRIPTS].find(query).to_list(None) if synthetic(d)]
    batches = await db['batchDetails'].find({'_id': {'$in': list({d['batch_id'] for d in docs})}},
                                            {'start_year': 1, 'batch_name': 1}).to_list(None)
    order = [b['_id'] for b in sorted(batches, key=lambda b: (b.get('start_year') or 0, b.get('batch_name') or ''))]
    return docs, order
