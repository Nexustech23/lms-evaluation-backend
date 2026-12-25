"""Atomic report invalidation and replayable dispatch. Metadata contains no answer text."""
import contextvars
import hashlib
import uuid
from datetime import datetime, timedelta, timezone

from bson import ObjectId, json_util
from pymongo import ReturnDocument
from app.core.diagnostics import event as diagnostic_event

WATCHED = frozenset({'users', 'studentDetails', 'facultyDetails', 'instituteDetails',
    'schoolDetails', 'programmeDetails', 'departmentDetails', 'batchDetails', 'subjectDetails',
    'newsavedDocs', 'answerDetails', 'evaluationDetails', 'academic_transcripts',
    'StudentSubjectRelationModel', 'schoolGradings', 'relativeGradings', 'reportTargets',
    'indirectSurveys', 'indirectSurveyResponses', 'finalPoPolicies', 'facultyTeachingFeedback'})
IGNORED = frozenset({'password', 'password_hash', 'last_login', 'last_seen', 'updated_at', 'project_write_revision', 'graduation_write_revision',
    'text', 'extracted_text', 'extractedText', 'raw_text', 'ocr_text', 'raw_response', 'raw_provider_response',
    'feedback', 'reasoning', 'improvement_suggestions', 'extracted_answers', 'file_bytes', 'pdf_bytes'})
PROJECTION = {key: 0 for key in IGNORED}
for alias in ('questionwise_marking', 'questions', 'questionDetails', 'question_details'):
    for key in ('feedback', 'reasoning', 'improvement_suggestions', 'student_answer', 'answer_text'):
        PROJECTION[f'{alias}.{key}'] = 0


def projection(name):
    if name == 'users':
        return {key: 1 for key in ('_id', 'fullName', 'full_name', 'name', 'role',
                                  'is_deleted', 'is_active', 'institute_id', 'university_id')}
    return PROJECTION


def relevant_update(name, update):
    if not isinstance(update, dict) or not all(str(key).startswith('$') for key in update): return True
    fields = set()
    for operator, values in update.items():
        if not isinstance(values, dict): return True
        fields.update(str(key).split('.')[0] for key in values)
        if operator == '$rename': fields.update(str(value).split('.')[0] for value in values.values())
    if name == 'users': return bool(fields.intersection(projection(name)))
    return bool(fields.difference(IGNORED))

_capture = contextvars.ContextVar('report_source_capture', default=None)


class SourceChanged(Exception):
    pass


def now(): return datetime.now(timezone.utc)


def canonical(value):
    if isinstance(value, dict):
        return {key: canonical(item) for key, item in value.items() if key not in IGNORED}
    if isinstance(value, list): return [canonical(item) for item in value]
    return value


def fingerprint(doc):
    return hashlib.sha256(json_util.dumps(canonical(doc), sort_keys=True,
        json_options=json_util.CANONICAL_JSON_OPTIONS).encode()).hexdigest()


def receipt_id(name, identity): return fingerprint({'collection': name, 'identity': identity})


async def ensure_indexes(db):
    await db['report_outbox'].create_index([('state', 1), ('created_at', 1)])
    await db['report_outbox'].create_index([('state', 1), ('next_attempt_at', 1), ('created_at', 1)])
    await db['report_outbox'].create_index([('institute_id', 1), ('revision', 1)])
    await db['report_write_receipts'].create_index([('collection', 1), ('deleted', 1)])


async def revision(db, institute_id, session=None):
    row = await db['report_source_revisions'].find_one({'_id': str(institute_id)}, session=session)
    return row.get('revision', 0) if row else 0


async def changed(db, institutes, reason, session):
    for institute in sorted(set(map(str, institutes))):
        row = await db['report_source_revisions'].find_one_and_update({'_id': institute},
            {'$inc': {'revision': 1}, '$set': {'changed_at': now()}}, upsert=True,
            return_document=ReturnDocument.AFTER, session=session)
        await db['report_outbox'].insert_one({'_id': uuid.uuid4().hex,
            'institute_id': institute, 'revision': row['revision'], 'reason': reason,
            'created_at': now(), 'state': 'pending'}, session=session)


async def fence(db, institute_id, expected, session):
    """A write, not merely a snapshot read: concurrent source commits conflict here.

    expected=None publishes even though inputs changed during the build. The caller saves the
    revision it started from, so readers still see the copy as older than the latest records.
    """
    query = {'_id': str(institute_id)}
    if expected is not None:
        query['revision'] = expected
    result = await db['report_source_revisions'].update_one(
        query, {'$inc': {'publication_fence': 1}}, session=session)
    if result.matched_count != 1:
        raise SourceChanged('Report inputs changed')


def variants(values):
    result = set()
    for value in values:
        if value is None or isinstance(value, (dict, list)): continue
        result.add(value)
        if ObjectId.is_valid(str(value)):
            result.update((str(value), ObjectId(str(value))))
    return list(result)


async def owners_for(db, roots, session=None):
    """Resolve both sides of moves through batched legacy/current foreign keys."""
    owners, seen = [set() for _ in roots], {}
    pending = [(name, row, {index}) for index, (name, row) in enumerate(roots)]
    identity_projection = {key: 1 for key in ('_id', 'institute_id', 'university_id', 'subject_id',
        'exam_id', 'evaluation_id', 'newsaved_id', 'batch_id', 'programme_id', 'school_id',
        'department_id', 'faculty_id', 'student_id', 'user_id')}
    for _ in range(8):
        references = {}
        for name, row, origins in pending:
            marker = (name, str(row.get('_id')), fingerprint(row))
            origins = origins.difference(seen.setdefault(marker, set()))
            if not origins: continue
            seen[marker].update(origins)
            direct = set()
            for key in ('institute_id', 'university_id'):
                if row.get(key): direct.add(str(row[key]))
            if name == 'instituteDetails': direct.add(str(row['_id']))
            for origin in origins: owners[origin].update(direct)
            def reference(target, field, value):
                references.setdefault((target, field), {}).setdefault(str(value), [value, set()])[1].update(origins)
            for field, target in [('subject_id', 'subjectDetails'), ('exam_id', 'newsavedDocs'),
                ('evaluation_id', 'newsavedDocs'), ('newsaved_id', 'newsavedDocs'),
                ('batch_id', 'batchDetails'), ('programme_id', 'programmeDetails'),
                ('school_id', 'schoolDetails'), ('department_id', 'departmentDetails'),
                ('faculty_id', 'facultyDetails'), ('student_id', 'studentDetails')]:
                if row.get(field): reference(target, '_id', row[field])
            user = row.get('_id') if name == 'users' else row.get('user_id')
            if user:
                for target in ('instituteDetails', 'facultyDetails', 'studentDetails'):
                    reference(target, 'user_id', user)
            if row.get('faculty_id'):
                reference('facultyDetails', 'user_id', row['faculty_id'])
        pending = []
        for (name, field), values in references.items():
            rows = await db[name].find({field: {'$in': variants(item[0] for item in values.values())}}, identity_projection,
                                        session=session).to_list(length=None)
            pending.extend((name, row, values[str(row[field])][1]) for row in rows)
        if not pending: break
    fallback = None
    for index, (name, _) in enumerate(roots):
        owners[index] = {value for value in owners[index] if ObjectId.is_valid(value)}
        if not owners[index] and name != 'users':
            if fallback is None: fallback = set(await db['report_heads'].distinct('institute_id', session=session))
            owners[index].update(fallback)
    return owners


async def institutes_for(db, roots, session=None):
    return set().union(*await owners_for(db, roots, session))


class Capture:
    def __init__(self, db, session): self.db, self.session, self.rows = db, session, {}
    def add(self, name, before, after):
        for row in before:
            key = receipt_id(name, row['_id'])
            self.rows.setdefault(key, [name, row, None])
            self.rows[key][2] = None
        for row in after:
            key = receipt_id(name, row['_id'])
            self.rows.setdefault(key, [name, None, None])[2] = row
    async def flush(self):
        from pymongo import UpdateOne
        modified = [(key, name, before, after) for key, (name, before, after) in self.rows.items()
                    if fingerprint(before) != fingerprint(after)]
        if not modified: return
        roots = [(name, row) for _, name, before, after in modified for row in (before, after) if row]
        owners = await owners_for(self.db, roots, self.session)
        tenants = set().union(*owners)
        by_image = {(name, fingerprint(row)): owner for (name, row), owner in zip(roots, owners)}
        receipts = await self.db['report_write_receipts'].find({'_id': {'$in': [item[0] for item in modified]}},
            {'institutes': 1}, session=self.session).to_list(length=None)
        tenants.update(institute for receipt in receipts for institute in receipt.get('institutes', []))
        await changed(self.db, tenants, 'source_write', self.session)
        updates = [UpdateOne({'_id': key}, {'$set': {'collection': name,
            'identity': (after or before)['_id'], 'hash': fingerprint(after), 'deleted': after is None,
            'institutes': sorted(by_image[(name, fingerprint(after or before))]), 'checked_at': now()}}, upsert=True)
            for key, name, before, after in modified]
        await self.db['report_write_receipts'].bulk_write(updates, ordered=True, session=self.session)


async def captured(db, session, operation):
    tracker = Capture(db, session)
    token = _capture.set(tracker)
    try:
        result = await operation(session)
        await tracker.flush()
        return result
    finally: _capture.reset(token)


async def record(db, session, name, before, after):
    tracker = _capture.get()
    if tracker is not None and tracker.session is session:
        tracker.add(name, before, after)
    else:
        tracker = Capture(db, session); tracker.add(name, before, after)
        await tracker.flush()


async def dispatch_outbox(ctx):
    db = ctx['db']
    query = {'state': 'pending', '$or': [
        {'next_attempt_at': {'$exists': False}}, {'next_attempt_at': {'$lte': now()}}
    ]}
    if ctx.get('institute_id'):
        query['institute_id'] = str(ctx['institute_id'])
    events = await db['report_outbox'].find(query).sort('created_at', 1).to_list(length=100)
    for institute in sorted({event['institute_id'] for event in events}):
        handled = True
        for head in await db['report_heads'].find({'institute_id': institute}).to_list(length=None):
            try:
                await dispatch_head(ctx, institute, head,
                    max(item['revision'] for item in events if item['institute_id'] == institute))
            except Exception as exc:
                handled = False
                diagnostic_event('report.outbox.deferred', error_type=type(exc).__name__)
        ids = [event['_id'] for event in events if event['institute_id'] == institute]
        if not handled:
            await db['report_outbox'].update_many({'_id': {'$in': ids}},
                {'$set': {'next_attempt_at': now() + timedelta(seconds=30)}, '$inc': {'dispatch_failures': 1}})
            continue
        await db['report_outbox'].update_many({'_id': {'$in': ids}},
            {'$set': {'state': 'dispatched', 'dispatched_at': now()}})


async def dispatch_head(ctx, institute, head, event_revision):
    from app.services import report_jobs, report_store
    db = ctx['db']
    if head.get('source_revision') is not None and head['source_revision'] >= event_revision:
        return
    scope = head.get('requested_scope')
    if scope is None:
        if not head.get('manifest_id'): return
        # Recover original selection, never an inferred latest-semester default.
        report = await report_store.load(db, institute, head['manifest_id'], head['scope_key'], head.get('report_type', 'attainment'))
        scope = dict(report['scope'])
        if scope.pop('semester_defaulted', False): scope['semester'] = None
        await db['report_heads'].update_one({'_id': head['_id']}, {'$set': {'requested_scope': scope}})
    valid = True
    for field, name in (('programme', 'programmeDetails'), ('batch', 'batchDetails')):
        if scope.get(field) and not await db[name].find_one({
            '_id': ObjectId(scope[field]), 'institute_id': ObjectId(institute)}): valid = False
    await db['report_heads'].update_one({'_id': head['_id']}, {'$set': {'retired': not valid}})
    if not valid: return
    report_type = head.get('report_type', 'attainment')
    if report_type not in report_jobs.SOURCE_KINDS:
        from app.core.config import settings
        from app.services.report_views import KINDS
        if not settings.REPORT_VIEWS_ENABLED or report_type not in KINDS: return
    job = await report_jobs.request_build(db, institute, **scope, automatic=True, requested_revision=event_revision, report_type=report_type)
    await report_jobs.dispatch(job, ctx['redis'])
