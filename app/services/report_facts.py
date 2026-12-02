"""Content-addressed course facts with bounded bulk inputs. No model calls.

The existing Excel-compatible calculation remains the calculator. This module
changes where its inputs come from and reuses a result only for identical inputs.
"""
import asyncio
import copy
import hashlib
from datetime import datetime, timezone

from bson import json_util
from pymongo.errors import BulkWriteError, DuplicateKeyError

from app.core.diagnostics import event
from app.services import report_outbox
from app.services.reports_privacy import RULES_VERSION

SCHEMA = 1
LINKS = ('exam_id', 'evaluation_id', 'newsaved_id')
QUESTION_ALIASES = ('questionwise_marking', 'questions', 'questionDetails', 'question_details')
ANSWER_FIELDS = {key: 1 for key in ('_id', *LINKS, 'student_name', 'studentName', 'name',
    'filename', 'file_name', 'originalName', 'attendance_status', 'evaluation_status',
    'review_policy', 'total_final_marks')}
for alias in QUESTION_ALIASES:
    for field in ('question_no', 'questionNo', 'q_no', 'number', 'flags',
                  'co_marks', 'cos', 'co_details', 'coDetails', 'course_outcomes'):
        ANSWER_FIELDS[f'{alias}.{field}'] = 1


def digest(value):
    return hashlib.sha256(json_util.dumps(value, sort_keys=True,
        json_options=json_util.CANONICAL_JSON_OPTIONS).encode()).hexdigest()


def matches(row, query):
    return all(row.get(key) == value for key, value in query.items())


class Cursor:
    def __init__(self, rows): self.rows = rows
    def __aiter__(self):
        async def iterate():
            for row in self.rows: yield copy.deepcopy(row)
        return iterate()


class Collection:
    def __init__(self, rows): self.rows = rows
    def find(self, query): return Cursor([row for row in self.rows if matches(row, query)])
    async def find_one(self, query):
        return next((copy.deepcopy(row) for row in self.rows if matches(row, query)), None)


class Inputs:
    """Only the four read collections used by the existing course calculator."""
    def __init__(self, subject, exams, answers, programmes):
        self.collections = {'subjectDetails': Collection([subject]), 'newsavedDocs': Collection(exams),
            'answerDetails': Collection(answers), 'programmeDetails': Collection(programmes)}
    def __getitem__(self, name): return self.collections[name]


async def ensure_indexes(db):
    await db['report_course_facts'].create_index([('institute_id', 1), ('subject_id', 1), ('created_at', -1)])
    await db['report_student_facts'].create_index([('institute_id', 1), ('student_id', 1), ('semester', 1)])
    # Existing exam_id index covers the primary link; these cover the legacy fallbacks.
    await db['answerDetails'].create_index('evaluation_id')
    await db['answerDetails'].create_index('newsaved_id')


async def course_rows(db, institute_id, subjects, calculator, batch_size=40, concurrency=4):
    if any(str(subject.get('institute_id')) != str(institute_id) for subject in subjects):
        raise ValueError('Course does not belong to the institute')
    programme_ids = list({subject.get('programme_id') for subject in subjects if subject.get('programme_id')})
    programmes = [row async for row in db['programmeDetails'].find({'_id': {'$in': programme_ids}},
        {'_id': 1, 'targets': 1, 'po_targets': 1, 'coAttainmentTarget': 1})] if programme_ids else []
    programme_map = {row['_id']: row for row in programmes}
    reused = calculated = 0
    semaphore = asyncio.Semaphore(concurrency)
    for start in range(0, len(subjects), batch_size):
        batch = subjects[start:start + batch_size]
        exams = [row async for row in db['newsavedDocs'].find(
            {'subject_id': {'$in': [subject['_id'] for subject in batch]}},
            {'_id': 1, 'subject_id': 1, 'folder_name': 1, 'weightage': 1,
             'is_course_exit_summary': 1, 'exam_type': 1})]
        exam_ids = [row['_id'] for row in exams]
        links = report_outbox.variants(exam_ids)
        answers = [row async for row in db['answerDetails'].find(
            {'$or': [{field: {'$in': links}} for field in LINKS]}, ANSWER_FIELDS)] if links else []
        exam_map, answer_map = {}, {}
        for exam in exams: exam_map.setdefault(exam.get('subject_id'), []).append(exam)
        for answer in answers:
            for identity in {str(answer.get(field)) for field in LINKS if answer.get(field) is not None}:
                answer_map.setdefault(identity, []).append(answer)
        work = []
        for subject in batch:
            selected_exams = exam_map.get(subject['_id'], [])
            selected_answers = {}
            for exam in selected_exams:
                for answer in answer_map.get(str(exam['_id']), []): selected_answers[answer['_id']] = answer
            selected_answers = list(selected_answers.values())
            selected_programme = programme_map.get(subject.get('programme_id'))
            payload = {'schema': SCHEMA, 'rules': RULES_VERSION,
                'subject': report_outbox.canonical(subject), 'exams': selected_exams,
                'answers': sorted(selected_answers, key=lambda row: str(row['_id'])),
                'programme': selected_programme}
            fingerprint = digest(payload)
            identity = digest([str(institute_id), str(subject['_id']), fingerprint])
            work.append((identity, fingerprint, subject, Inputs(subject, selected_exams,
                selected_answers, [selected_programme] if selected_programme else [])))
        known = {row['_id']: row for row in [row async for row in db['report_course_facts'].find({
            '_id': {'$in': [item[0] for item in work]}, 'institute_id': str(institute_id),
            'schema': SCHEMA, 'rules_version': RULES_VERSION})]
            if row.get('row_hash') and row['row_hash'] == digest(row.get('row'))}
        pending, cached_rows = [], []
        async def one(item):
            identity, fingerprint, subject, inputs = item
            async with semaphore:
                result = await calculator(inputs, subject)
                return identity, fingerprint, subject, result
        for item in work:
            if item[0] in known:
                reused += 1
                cached_rows.append(copy.deepcopy(known[item[0]]['row']))
            else:
                pending.append(asyncio.create_task(one(item)))
        facts = []
        try:
            for row in cached_rows: yield row
            for task in asyncio.as_completed(pending):
                identity, fingerprint, subject, row = await task
                calculated += 1
                if row['status'] != 'calculation_error':
                    facts.append({'_id': identity, 'institute_id': str(institute_id),
                        'subject_id': str(subject['_id']), 'input_hash': fingerprint,
                        'schema': SCHEMA, 'rules_version': RULES_VERSION,
                        'created_at': datetime.now(timezone.utc), 'row_hash': digest(row), 'row': row})
                yield row
        finally:
            for task in pending:
                if not task.done(): task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        if facts:
            try:
                await db['report_course_facts'].insert_many(facts, ordered=False)
            except BulkWriteError as exc:
                if exc.details.get('writeConcernErrors') or any(
                    error.get('code') != 11000 for error in exc.details.get('writeErrors', [])): raise
    event('report.course_facts.completed', reused=reused, calculated=calculated, total=len(subjects))


async def student_fact(db, institute_id, transcript):
    """Name-free transcript facts for phase 6's result/risk builders; not a new grading rule."""
    if str(transcript.get('institute_id')) != str(institute_id):
        raise ValueError('Transcript does not belong to the institute')
    payload = {key: transcript.get(key) for key in ('student_id', 'batch_id', 'semester_no',
        'sgpa', 'cgpa', 'is_stale', 'results_stale', 'cgpa_stale')}
    payload['subjects'] = [{key: subject.get(key) for key in ('subject_id', 'subject', 'subject_name',
        'subject_code', 'grade', 'credits', 'grade_point', 'marks')} for subject in (transcript.get('subjects') or [])]
    identity = digest([str(institute_id), 'student', SCHEMA, RULES_VERSION, payload])
    fact = {'_id': identity, 'institute_id': str(institute_id),
        'student_id': str(payload['student_id']), 'semester': payload['semester_no'],
        'schema': SCHEMA, 'rules_version': RULES_VERSION, 'row_hash': digest(payload), 'row': payload}
    try: await db['report_student_facts'].insert_one(fact)
    except DuplicateKeyError: pass
    return fact
