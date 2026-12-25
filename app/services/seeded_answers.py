"""Give one college's seeded (synthetic) answer-sheet marks a realistic spread, matched to its semester results.

The first seed scored almost every CO at 85-95%, so every student passed every CO, every CO reached the top level and
every PO and PSO showed 95-100%: the outcome reports had nothing to show. This works out each CO mark again:

    CO % = the student's semester mark in that course + how hard that CO was in this offering
           + how that exam went + chance

so a strong student stays strong, a course that went badly shows up in its COs, and the marks agree with Result
Analysis. Question marks and sheet totals are added up again from the CO marks. Maximum marks, questions, COs and
everything else on the sheet stay as they are. Only synthetic answer sheets of synthetic exams are touched, never real
ones, and never course-exit surveys. The same seed always gives the same marks, and the script keeps a backup.
"""
import random
import re
from collections import defaultdict

from app.services.answer_identity import answer_student_id

SEED = 'du-answers-refresh-20261219-v1'
ANSWERS = 'answerDetails'
SAVED_FIELDS = ('questionwise_marking', 'total_final_marks', 'total_ai_marks', 'demo_seed')
EASY = re.compile(r'quiz|ass', re.I)
END = re.compile(r'^(esa|ese|end)', re.I)
TYPICAL = 66.0                         # the cohort's average semester mark, for sheets not linked to a student


def synthetic(doc):
    return doc.get('is_synthetic_demo') is True or (isinstance(doc.get('demo_seed'), dict)
                                                    and doc['demo_seed'].get('synthetic') is True)


def _rng(*parts):
    return random.Random(':'.join([SEED, *map(str, parts)]))


def _clamp(value, low, high):
    return max(low, min(high, value))


def co_shift(subject_id, co):
    """How hard this CO was in this course offering: most near the course mark, some clearly harder."""
    return _rng('co', subject_id, co).gauss(4.0, 6.5)


def exam_shift(exam):
    kind = str(exam.get('exam_type') or '')
    base = 4.0 if EASY.search(kind) else (-3.0 if END.search(kind) else 0.0)
    return base + _rng('exam', exam['_id']).gauss(0, 4.0)


def refresh_answer(answer, exam, base):
    """New marks for one sheet, as {field: value}, or None when it has no CO marks to change."""
    questions = answer.get('questionwise_marking')
    if not isinstance(questions, list) or not questions:
        return None
    shift = exam_shift(exam)
    total, new_questions, changed = 0.0, [], False
    for q in questions:
        if not isinstance(q, dict) or not isinstance(q.get('co_marks'), list):
            new_questions.append(q)
            continue
        cos, q_total = [], 0.0
        for co in q['co_marks']:
            maximum = co.get('max_marks') if isinstance(co, dict) else None
            if not isinstance(maximum, (int, float)) or isinstance(maximum, bool) or maximum <= 0:
                cos.append(co)
                continue
            chance = _rng('mark', answer['_id'], q.get('question_no'), co.get('co_code')).gauss(0, 9.0)
            pct = _clamp(base + co_shift(exam.get('subject_id'), co.get('co_code')) + shift + chance, 0, 100)
            obtained = round(maximum * pct / 100, 2)
            cos.append({**co, 'obtained_marks': obtained})
            q_total += obtained
            changed = True
        new_q = {**q, 'co_marks': cos}
        if 'final_marks' in q:
            new_q['final_marks'] = round(q_total, 2)
        total += q_total
        new_questions.append(new_q)
    if not changed:
        return None
    seed = {**(answer.get('demo_seed') or {}), 'refreshed_by': SEED}
    return {'questionwise_marking': new_questions, 'total_final_marks': round(total, 2),
            'total_ai_marks': round(total, 2), 'demo_seed': seed}


def bases(transcripts, students):
    """Semester marks by (enrollment, course code), with fallbacks by (enrollment, semester) and by enrollment."""
    enrol = {s['_id']: str(s.get('enrollment_no') or '').strip() for s in students}
    by_code, by_sem, by_student = {}, defaultdict(list), defaultdict(list)
    for t in transcripts:
        sid = t.get('student_id')
        # Some seeded results store the enrollment number itself as the student id.
        number = enrol.get(sid) or (sid.strip() if isinstance(sid, str) else None)
        if not number:
            continue
        for s in t.get('subjects') or []:
            if isinstance(s, dict) and isinstance(s.get('marks'), (int, float)):
                by_code[(number, s.get('subject_code'))] = s['marks']
                by_sem[(number, t.get('semester_no'))].append(s['marks'])
                by_student[number].append(s['marks'])
    mean = lambda v: sum(v) / len(v)
    return by_code, {k: mean(v) for k, v in by_sem.items()}, {k: mean(v) for k, v in by_student.items()}


def base_for(tables, number, code, semester):
    by_code, by_sem, by_student = tables
    for value in (by_code.get((number, code)), by_sem.get((number, semester)), by_student.get(number)):
        if value is not None:
            return value
    return None


def plan(answers, exams, subjects, tables):
    """All changes, as {answer _id: fields}, plus how many sheets were skipped and why."""
    changes, skipped = {}, defaultdict(int)
    for answer in answers:
        exam = exams.get(answer.get('exam_id'))
        if not exam or not synthetic(answer):
            skipped['not synthetic'] += 1
            continue
        subject = subjects.get(exam.get('subject_id')) or {}
        base = base_for(tables, answer_student_id(answer), subject.get('subject_code'), subject.get('semester'))
        if base is None:                    # a sheet not linked to a known student: a typical mark of its own
            base = _clamp(_rng('typical', answer['_id']).gauss(TYPICAL, 11.0), 20, 98)
            skipped['typical mark (no semester result)'] += 1
        new = refresh_answer(answer, exam, base)
        if new is None:
            skipped['no CO marks'] += 1
            continue
        changes[answer['_id']] = new
    return changes, dict(skipped)


def simulate(answers, changes, exams, subjects, bands, target, comparison=60.0):
    """A rough preview of CO and PO results before writing: share of students reaching the comparison % on each CO
    in each exam, the band level, and a weighted level per course CO. The real reports are rebuilt afterwards."""
    share = defaultdict(lambda: [0, 0])
    for answer in answers:
        new = changes.get(answer['_id'])
        if not new:
            continue
        per_co = defaultdict(lambda: [0.0, 0.0])
        for q in new['questionwise_marking']:
            for co in (q.get('co_marks') or []) if isinstance(q, dict) else []:
                if isinstance(co, dict) and co.get('max_marks'):
                    per_co[co['co_code']][0] += co['obtained_marks']
                    per_co[co['co_code']][1] += co['max_marks']
        for code, (got, out_of) in per_co.items():
            cell = share[(answer['exam_id'], code)]
            cell[0] += got / out_of * 100 >= comparison
            cell[1] += 1

    def level(pct):
        return next((b['level'] for b in bands if b['min_percentage'] <= pct <= b['max_percentage'] + 0.999), 1)
    course = defaultdict(lambda: [0.0, 0.0])
    for (exam_id, code), (met, n) in share.items():
        exam = exams[exam_id]
        weight = float(exam.get('weightage') or 1)
        cell = course[(exam['subject_id'], code)]
        cell[0] += level(met / n * 100) * weight
        cell[1] += weight
    levels = {key: round(total / weight, 2) for key, (total, weight) in course.items() if weight}
    by_offering = defaultdict(list)
    for (subject_id, code), value in levels.items():
        by_offering[(str((subjects.get(subject_id) or {}).get('batch_id')), (subjects.get(subject_id) or {}).get('semester'))].append(value)
    return {key: {'cos': len(v), 'attained_pct': round(100 * sum(x >= target for x in v) / len(v), 1),
                  'mean_level': round(sum(v) / len(v), 2)} for key, v in sorted(by_offering.items(), key=str)}
